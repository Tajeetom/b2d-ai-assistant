#!/usr/bin/env python3
"""
Order Manager
=============
High-level order management with validation and tracking.

Designed to be usable both with:
- IBKR broker implementation (ib_insync-based)
- Local simulation broker (no ib_insync dependency)

So: this module must not import ib_insync at runtime.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Protocol

logger = logging.getLogger("order_manager")


class BrokerLike(Protocol):
    def submit_order(
        self,
        symbol: str,
        qty: int,
        side: str,
        exchange: str = "SMART",
        currency: str = "USD",
    ) -> None: ...


class CryptoBrokerLike(Protocol):
    def submit_crypto_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        exchange: str = "PAXOS",
        currency: str = "USD",
    ) -> None: ...


class OrderManager:
    """Manages order lifecycle and tracks open orders."""

    def __init__(self, broker: BrokerLike):
        self.broker = broker
        self.open_orders: List[Dict] = []

    def submit(
        self,
        symbol: str,
        qty: int,
        side: str,
        exchange: str = "SMART",
        currency: str = "USD",
    ) -> Optional[str]:
        """Submit a single stock/ETF order."""
        try:
            self.broker.submit_order(symbol, qty, side, exchange, currency)
            order_record = {
                "symbol": symbol,
                "qty": qty,
                "side": side,
                "exchange": exchange,
                "status": "submitted",
            }
            self.open_orders.append(order_record)
            return "submitted"
        except Exception as exc:
            logger.error("Order submission failed: %s", exc)
            return None

    def submit_crypto(
        self,
        symbol: str,
        qty: float,
        side: str,
        exchange: str = "PAXOS",
        currency: str = "USD",
    ) -> Optional[str]:
        """Submit a single crypto order.

        Simulation fallback:
        - If broker doesn't implement submit_crypto_order, fall back to submit_order.
        """
        try:
            if hasattr(self.broker, "submit_crypto_order"):
                # Broker implements crypto orders (IBKR-like)
                getattr(self.broker, "submit_crypto_order")(symbol, qty, side, exchange, currency)  # type: ignore[attr-defined]
            else:
                # Simulation broker: only supports submit_order (stock-style); cast qty safely
                cast_qty = int(qty) if float(qty).is_integer() else qty  # type: ignore[assignment]
                self.broker.submit_order(symbol, cast_qty, side, exchange, currency)  # type: ignore[arg-type]

            order_record = {
                "symbol": symbol,
                "qty": qty,
                "side": side,
                "exchange": exchange,
                "status": "submitted",
            }
            self.open_orders.append(order_record)
            return "submitted"
        except Exception as exc:
            logger.error("Crypto order submission failed: %s", exc)
            return None

    def submit_pair(
        self,
        sym_a: str,
        action_a: str,
        sym_b: str,
        action_b: str,
        qty: int,
        exchange: str = "SMART",
        currency: str = "USD",
    ) -> bool:
        """Submit paired orders for statistical arbitrage."""
        logger.info(
            "Pair trade | %s %s / %s %s | qty=%d",
            action_a.upper(),
            sym_a,
            action_b.upper(),
            sym_b,
            qty,
        )
        res_a = self.submit(sym_a, qty, action_a, exchange, currency)
        res_b = self.submit(sym_b, qty, action_b, exchange, currency)
        return res_a is not None and res_b is not None

    def close_all_positions(self) -> None:
        """Close all open positions if the underlying broker supports it."""
        logger.info("Closing all positions via broker.")
        if hasattr(self.broker, "close_all_positions"):
            getattr(self.broker, "close_all_positions")()
        elif hasattr(self.broker, "close_all"):
            getattr(self.broker, "close_all")()
        self.open_orders.clear()

    def cancel_all(self) -> None:
        """Cancel all tracked open orders."""
        logger.info("Cancelling all open orders.")
        self.open_orders.clear()
