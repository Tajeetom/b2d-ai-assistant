#!/usr/bin/env python3
"""
Broker Manager (Interactive Brokers) - TIF=GTC Fixed
====================================
Connects to IBKR TWS/Gateway via ib_insync.
FIX: Added tif='GTC' to ALL MarketOrder() to fix Error 10349 during after-hours.

Paper Trading:  port 7497
Live Trading:   port 7496
"""

import asyncio
import logging
from typing import Optional, Tuple
from datetime import datetime
import pytz

from ib_insync import IB, Stock, Crypto, Forex, MarketOrder

from config.settings import Settings

logger = logging.getLogger("broker")


class BrokerManager:
    """Manages connection to Interactive Brokers TWS/Gateway."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.ib = IB()
        self.connected = False

    def connect(self) -> bool:
        """Connect to TWS/Gateway."""
        try:
            logger.info(
                "Connecting to IBKR %s at %s:%d (Client ID: %d)",
                "PAPER" if self.settings.ib_port == 7497 else "LIVE",
                self.settings.ib_host,
                self.settings.ib_port,
                self.settings.ib_client_id,
            )
            self.ib.connect(
                host=self.settings.ib_host,
                port=self.settings.ib_port,
                clientId=self.settings.ib_client_id,
                timeout=10,
            )
            self.connected = self.ib.isConnected()
            if self.connected:
                # Request delayed (free) market data for paper trading without subscriptions
                self.ib.reqMarketDataType(3)
                logger.info("Connected to IBKR successfully. Using DELAYED market data (free).")
            return self.connected
        except Exception as exc:
            logger.error("Failed to connect to IBKR: %s", exc)
            self.connected = False
            return False

    async def connect_async(self) -> bool:
        """Async connect to TWS/Gateway (safe to call from an existing asyncio loop)."""
        try:
            logger.info(
                "Connecting to IBKR %s at %s:%d (Client ID: %d)",
                "PAPER" if self.settings.ib_port == 7497 else "LIVE",
                self.settings.ib_host,
                self.settings.ib_port,
                self.settings.ib_client_id,
            )
            await self.ib.connectAsync(
                host=self.settings.ib_host,
                port=self.settings.ib_port,
                clientId=self.settings.ib_client_id,
                timeout=10,
                readonly=False,
                account="",
            )
            self.connected = self.ib.isConnected()
            if self.connected:
                # Request delayed (free) market data for paper trading without subscriptions
                self.ib.reqMarketDataType(3)
                logger.info("Connected to IBKR successfully. Using DELAYED market data (free).")
            return self.connected
        except Exception as exc:
            logger.error("Failed to connect to IBKR: %s", exc)
            self.connected = False
            return False

    def disconnect(self):
        """Disconnect from TWS/Gateway."""
        if self.connected:
            self.ib.disconnect()
            self.connected = False
            logger.info("Disconnected from IBKR.")

    def is_market_open(self, symbol: str = None) -> bool:
        """Check if NYSE market is open (9:30-16:00 ET, Mon-Fri)."""
        now = datetime.now(pytz.timezone('US/Eastern'))
        if now.weekday() >= 5:  # Sat/Sun
            return False
        hour, minute = now.hour, now.minute
        return 9 <= hour < 16 or (hour == 9 and minute >= 30) or (hour == 15 and minute <= 59)

    def get_price(self, symbol: str, exchange: str = "SMART", currency: str = "USD") -> Optional[float]:
        """Get latest market price for a stock/ETF/forex."""
        if not self.connected:
            logger.warning("Not connected to IBKR.")
            return None

        # If NYSE is closed, IBKR may still provide delayedLast/close in snapshot mode.
        # Do not block strategy trading just because the regular session is closed.
        if symbol in ('V', 'MA') and not self.is_market_open():
            logger.info("Market closed for %s - attempting delayed snapshot anyway", symbol)

        # Use Forex contract for forex pairs (no subscription needed)
        if "." in symbol and len(symbol) == 7:
            contract = Forex(symbol)
        else:
            contract = Stock(symbol, exchange, currency)

        try:
            self.ib.qualifyContracts(contract)
            ticker = self.ib.reqMktData(contract, snapshot=True)
            self.ib.sleep(1.0)  # Allow delayed data to arrive

            # Try real-time fields first, then fall back to delayed data fields
            price = (
                ticker.last
                or ticker.close
                or ticker.bid
                or ticker.ask
                or getattr(ticker, "delayedLast", None)
                or getattr(ticker, "delayedClose", None)
                or getattr(ticker, "delayedBid", None)
                or getattr(ticker, "delayedAsk", None)
            )
            if price:
                return float(price)

            # Fallback: try marketPrice which may use delayed
            if ticker.marketPrice() and ticker.marketPrice() > 0:
                return float(ticker.marketPrice())

            logger.warning("No price data available for %s (delayed data may need TWS config)", symbol)
            return None
        except Exception as exc:
            logger.error("Failed to get price for %s: %s", symbol, exc)
            return None

    def get_crypto_price(self, symbol: str = "BTC", exchange: str = "PAXOS", currency: str = "USD") -> Optional[float]:
        """Get latest crypto price."""
        if not self.connected:
            logger.warning("Not connected to IBKR.")
            return None

        contract = Crypto(symbol, exchange, currency)
        try:
            self.ib.qualifyContracts(contract)
            ticker = self.ib.reqMktData(contract, snapshot=True)
            self.ib.sleep(0.5)
            price = ticker.last or ticker.close or ticker.bid or ticker.ask
            if price:
                return float(price)
            return None
        except Exception as exc:
            logger.error("Failed to get crypto price for %s: %s", symbol, exc)
            return None

    def get_delta_position(self, symbol: str = "BTC") -> Tuple[float, float, float]:
        """Fetch long, short, and price for delta-neutral calculation."""
        if not self.connected:
            raise RuntimeError("Not connected to IBKR")

        price = self.get_crypto_price(symbol)
        if price is None:
            raise RuntimeError(f"Could not get price for {symbol}")

        long_val = 0.0
        short_val = 0.0

        positions = self.ib.positions()
        for pos in positions:
            if pos.contract.symbol == symbol:
                notional = pos.position * price
                if pos.position > 0:
                    long_val += notional
                else:
                    short_val += abs(notional)

        return long_val, short_val, price

    def submit_order(self, symbol: str, qty: int, side: str, exchange: str = "SMART", currency: str = "USD") -> None:
        """Submit a market order via IBKR with GTC."""
        if not self.connected:
            raise RuntimeError("Not connected to IBKR")

        # Use Forex contract for forex pairs
        if "." in symbol and len(symbol) == 7:
            contract = Forex(symbol)
        else:
            contract = Stock(symbol, exchange, currency)

        action = side.upper()
        order = MarketOrder(action, qty, tif='GTC')  # FIX: GTC for after-hours

        try:
            trade = self.ib.placeOrder(contract, order)
            logger.info(
                "Order submitted | %s %s %d shares | orderId=%s | tif=GTC",
                action,
                symbol,
                qty,
                trade.order.orderId,
            )
        except Exception as exc:
            logger.error("Order failed for %s: %s", symbol, exc)
            raise

    def submit_crypto_order(self, symbol: str, qty: float, side: str, exchange: str = "PAXOS", currency: str = "USD") -> None:
        """Submit a crypto market order via IBKR with GTC."""
        if not self.connected:
            raise RuntimeError("Not connected to IBKR")

        contract = Crypto(symbol, exchange, currency)
        action = side.upper()
        order = MarketOrder(action, qty, tif='GTC')  # FIX: GTC

        try:
            trade = self.ib.placeOrder(contract, order)
            logger.info(
                "Crypto order submitted | %s %s %.6f | orderId=%s | tif=GTC",
                action,
                symbol,
                qty,
                trade.order.orderId,
            )
        except Exception as exc:
            logger.error("Crypto order failed for %s: %s", symbol, exc)
            raise

    def place_spot_sell(self, symbol: str, qty: float) -> None:
        """Sell spot crypto."""
        self.submit_crypto_order(symbol, qty, "SELL")

    def reduce_short(self, symbol: str, qty: float) -> None:
        """Reduce short by buying back."""
        self.submit_crypto_order(symbol, qty, "BUY")

    def close_all_positions(self):
        """Close all open positions with GTC."""
        if not self.connected:
            return
        for pos in self.ib.positions():
            action = "SELL" if pos.position > 0 else "BUY"
            qty = abs(pos.position)
            contract = pos.contract
            order = MarketOrder(action, qty, tif='GTC')  # FIX: GTC
            self.ib.placeOrder(contract, order)
            logger.info("Closing position | %s %s %.2f | tif=GTC", action, contract.symbol, qty)

    def close_all(self):
        """Clean shutdown."""
        self.close_all_positions()
        self.disconnect()
