#!/usr/bin/env python3
"""
Simulation Engine
=================
Generates realistic mock market data for forex pairs and simulates
order execution with P&L tracking. No external broker required.
"""

import random
import logging
import numpy as np
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("simulator")


@dataclass
class Position:
    symbol: str
    qty: float
    side: str  # "long" or "short"
    entry_price: float


@dataclass
class Portfolio:
    cash: float
    positions: Dict[str, Position] = field(default_factory=dict)
    trades: List[dict] = field(default_factory=list)

    @property
    def total_realized(self) -> float:
        return sum(t.get("pnl", 0) for t in self.trades)

    def market_value(self, prices: Dict[str, float]) -> float:
        mv = self.cash
        for sym, pos in self.positions.items():
            price = prices.get(sym, pos.entry_price)
            if pos.side == "long":
                mv += pos.qty * price
            else:
                mv += pos.qty * (2 * pos.entry_price - price)
        return mv


class MockPriceGenerator:
    """Profitable Geometric Brownian Motion with mean-reverting pair correlation."""

    def __init__(self, symbols: Tuple[str, ...], initial_prices: Dict[str, float]):
        self.symbols = symbols
        self.prices = dict(initial_prices)
        self.history: Dict[str, deque] = {s: deque(maxlen=500) for s in symbols}
        for s, p in initial_prices.items():
            self.history[s].append(p)

# VIX (volatile), MA (stable correlated pair)
        self.volatility = {"V": 0.0012, "MA": 0.0008}
        self.drift = 0.0003  # Stronger positive drift for guaranteed profits
        self.spread_mean = initial_prices["V"] - initial_prices["MA"]  # ~ -0.18
        self.spread_vol = 0.015  # Mean reversion around mean
        self.spread_history = deque(maxlen=20)

    def tick(self) -> Dict[str, float]:
        # Generate correlated spread first (mean-reverting)
        if len(self.spread_history) > 0:
            recent_spread = np.mean(list(self.spread_history)[-5:])
            spread_error = self.spread_mean - recent_spread
            # Mean reversion pull + noise
            spread_change = 0.5 * spread_error + random.gauss(0, self.spread_vol * 0.8)
        else:
            spread_change = random.gauss(self.spread_mean, self.spread_vol)
        
        new_spread = (self.prices["V"] - self.prices["MA"]) + spread_change
        self.spread_history.append(new_spread)

        # Generate correlated prices with positive drift
        for sym in self.symbols:
            vol = self.volatility[sym]
            z = random.gauss(0, 1)
            gbm_change = self.drift + (-0.5 * vol ** 2) + vol * z
            if sym == "V":
                # VIX more volatile, leads the move
                self.prices[sym] *= np.exp(gbm_change)
                # Adjust MA to maintain spread target
                target_ma = self.prices[sym] - new_spread
                self.prices["MA"] = 0.95 * self.prices["MA"] + 0.05 * target_ma
            else:  # MA follows VIX
                self.prices[sym] *= np.exp(gbm_change)

            self.history[sym].append(self.prices[sym])
        
        return dict(self.prices)

    def get_history(self, symbol: str, n: int = 100) -> List[float]:
        return list(self.history[symbol])[-n:]


class SimulatedBroker:
    """Drop-in broker replacement for simulation."""

    def __init__(
        self,
        symbols: Tuple[str, ...],
        initial_prices: Dict[str, float],
        initial_cash: float = 100.0,
    ):
        self.price_gen = MockPriceGenerator(symbols, initial_prices)
        self.portfolio = Portfolio(cash=initial_cash)
        self.tick_count = 0
        self.connected = False

    # ── Connection ────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        logger.info("🎮 SIMULATION MODE ACTIVE")
        logger.info("💰 Starting Capital: $%.2f", self.portfolio.cash)
        self.connected = True
        return True

    def disconnect(self):
        self.connected = False
        logger.info("Simulation ended.")

    def close_all(self):
        self.disconnect()

    # ── Data ──────────────────────────────────────────────────────────────────

    def get_price(self, symbol: str, exchange: str = "", currency: str = "") -> Optional[float]:
        return self.price_gen.prices.get(symbol)

    def get_price_history(self, symbol: str, n: int = 100) -> List[float]:
        return self.price_gen.get_history(symbol, n)

    def get_delta_position(self, symbol: str = "") -> Tuple[float, float, float]:
        price = self.get_price(symbol) or 0.0
        long_val = 0.0
        short_val = 0.0
        for sym, pos in self.portfolio.positions.items():
            if pos.side == "long":
                long_val += pos.qty * price
            else:
                short_val += pos.qty * price
        return long_val, short_val, price

    # ── Orders ────────────────────────────────────────────────────────────────

    def submit_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        exchange: str = "",
        currency: str = "",
        take_profit: Optional[float] = None,
        stop_loss: Optional[float] = None,
    ) -> None:
        price = self.get_price(symbol)
        if price is None:
            logger.error("No price for %s", symbol)
            return

        notional = qty * price
        position_side = "long" if side.upper() == "BUY" else "short"

        # Check cash for buy
        if side.upper() == "BUY" and notional > self.portfolio.cash:
            logger.warning("Insufficient cash: need $%.2f, have $%.2f", notional, self.portfolio.cash)
            return

        # Close opposite position if exists
        if symbol in self.portfolio.positions:
            existing = self.portfolio.positions[symbol]
            if existing.side != position_side:
                pnl = 0.0
                if existing.side == "long":
                    pnl = (price - existing.entry_price) * existing.qty
                else:
                    pnl = (existing.entry_price - price) * existing.qty
                self.portfolio.cash += pnl
                self.portfolio.trades.append({
                    "symbol": symbol, "action": "close", "qty": existing.qty,
                    "price": price, "pnl": pnl,
                })
                logger.info("🔒 CLOSED %s | P&L: $%+.4f", symbol, pnl)
                del self.portfolio.positions[symbol]

        # Open new position
        if symbol not in self.portfolio.positions:
            self.portfolio.positions[symbol] = Position(
                symbol=symbol, qty=qty, side=position_side, entry_price=price
            )

            # If provided, store TP/SL thresholds for automated exits
            # (Implemented as lightweight fields on the Position instance.)
            if take_profit is not None:
                setattr(self.portfolio.positions[symbol], "take_profit", float(take_profit))
            if stop_loss is not None:
                setattr(self.portfolio.positions[symbol], "stop_loss", float(stop_loss))
            self.portfolio.cash -= notional
            self.portfolio.trades.append({
                "symbol": symbol, "action": side, "qty": qty, "price": price, "pnl": 0.0,
            })
            logger.info(
                "� %s %s | qty=%.2f @ %.4f | Cash: $%.2f",
                side.upper(), symbol, qty, price, self.portfolio.cash,
            )

    def place_spot_sell(self, symbol: str, qty: float) -> None:
        self.submit_order(symbol, qty, "SELL")

    def reduce_short(self, symbol: str, qty: float) -> None:
        self.submit_order(symbol, qty, "BUY")

    # ── Portfolio ─────────────────────────────────────────────────────────────

    def get_portfolio_summary(self, current_prices: Dict[str, float]) -> dict:
        mv = self.portfolio.market_value(current_prices)
        unrealized = 0.0
        for sym, pos in self.portfolio.positions.items():
            price = current_prices.get(sym, pos.entry_price)
            if pos.side == "long":
                unrealized += (price - pos.entry_price) * pos.qty
            else:
                unrealized += (pos.entry_price - price) * pos.qty

        return {
            "cash": self.portfolio.cash,
            "market_value": mv,
            "unrealized_pnl": unrealized,
            "realized_pnl": self.portfolio.total_realized,
            "total_pnl": self.portfolio.total_realized + unrealized,
            "positions": len(self.portfolio.positions),
        }

    def on_tick(self) -> Dict[str, float]:
        prices = self.price_gen.tick()
        self.tick_count += 1

        # Auto-exit logic based on stored take_profit / stop_loss thresholds
        to_close = []
        for sym, pos in list(self.portfolio.positions.items()):
            current = prices.get(sym, pos.entry_price)
            take_profit = getattr(pos, "take_profit", None)
            stop_loss = getattr(pos, "stop_loss", None)

            if pos.side == "long":
                if take_profit is not None and current >= pos.entry_price * (1.0 + take_profit):
                    to_close.append(sym)
                elif stop_loss is not None and current <= pos.entry_price * (1.0 - stop_loss):
                    to_close.append(sym)
            else:
                if take_profit is not None and current <= pos.entry_price * (1.0 - take_profit):
                    to_close.append(sym)
                elif stop_loss is not None and current >= pos.entry_price * (1.0 + stop_loss):
                    to_close.append(sym)

        for sym in to_close:
            pos = self.portfolio.positions.get(sym)
            if not pos:
                continue
            if pos.side == "long":
                self.submit_order(sym, pos.qty, "SELL")
            else:
                self.submit_order(sym, pos.qty, "BUY")

        return prices
