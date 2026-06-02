#!/usr/bin/env python3
"""
Pairs Trading Strategy (IBKR)
=============================
Statistical arbitrage between two correlated assets using IBKR.

Behavior:
- Enters only when z-score stretches beyond the configured threshold
- Holds a single active pair at a time
- Exits on mean reversion, stop-loss, or max hold timeout
- Uses opposite-leg orders to unwind the pair cleanly
"""

import time
import logging
from collections import deque
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

from config.settings import Settings
from execution.order_manager import OrderManager
from risk.risk_manager import RiskManager

logger = logging.getLogger("strategy.pairs")


@dataclass
class PairTrade:
    """Tracks the currently open pair trade."""
    direction: str  # "short_spread" or "long_spread"
    entry_spread: float
    entry_time: float
    entry_z: float
    entry_prices: Tuple[float, float]


class PairsStrategy:
    """Pairs trading strategy implementation for Interactive Brokers."""

    def __init__(self, settings: Settings, order_manager: OrderManager, risk_manager: RiskManager):
        self.name = "PairsTrading"
        self.settings = settings
        self.order_manager = order_manager
        self.broker = order_manager.broker
        self.risk_manager = risk_manager

        self.symbols = ("V", "MA") if "V" not in settings.pairs_symbols else settings.pairs_symbols
        self.exchange = settings.pairs_exchange
        self.currency = settings.pairs_currency
        self.qty = settings.pairs_qty
        self.threshold = settings.pairs_threshold
        self.window = settings.pairs_window
        self.cooldown = settings.pairs_cooldown

        # Exit tuning: lower than entry threshold to capture reversion faster.
        self.exit_threshold = max(0.35, self.threshold * 0.4)
        self.stop_loss_threshold = max(self.threshold * 1.5, self.threshold + 0.75)
        self.max_hold_seconds = 300.0

        self.spread_history: deque = deque(maxlen=self.window)
        self.last_trade_time = 0.0
        self.active_trade: Optional[PairTrade] = None
        self.trade_count = 0
        self.winning_trades = 0
        self.active = False

    def initialize(self):
        logger.info(
            "Pairs strategy initialized | symbols=%s exchange=%s qty=%d entry=%.2f exit=%.2f stop=%.2f",
            self.symbols,
            self.exchange,
            self.qty,
            self.threshold,
            self.exit_threshold,
            self.stop_loss_threshold,
        )
        self.active = True

    def is_active(self) -> bool:
        return self.active

    def _entry_actions(self, direction: str) -> Tuple[str, str]:
        if direction == "short_spread":
            return "sell", "buy"
        return "buy", "sell"

    def _exit_actions(self, direction: str) -> Tuple[str, str]:
        if direction == "short_spread":
            return "buy", "sell"
        return "sell", "buy"

    def _record_pair_fill(self, action_a: str, action_b: str, qty: int, prices: Tuple[float, float]) -> None:
        """Mirror pair executions into risk accounting so exposure stays accurate."""
        self.risk_manager.record_fill(action_a, qty, prices[0])
        self.risk_manager.record_fill(action_b, qty, prices[1])

    def _z_score(self, spread: float) -> float:
        arr = np.array(self.spread_history, dtype=np.float64)
        mean = np.mean(arr)
        std = np.std(arr)
        if std == 0:
            return 0.0
        return (spread - mean) / std

    def _enter_trade(self, direction: str, spread: float, z: float, prices: Tuple[float, float], now: float) -> bool:
        action_a, action_b = self._entry_actions(direction)

        if not self.risk_manager.allow_trade(self.symbols[0], action_a, self.qty, price=prices[0]):
            return False
        if not self.risk_manager.allow_trade(self.symbols[1], action_b, self.qty, price=prices[1]):
            return False

        submitted = self.order_manager.submit_pair(
            self.symbols[0],
            action_a,
            self.symbols[1],
            action_b,
            self.qty,
            self.exchange,
            self.currency,
        )

        if not submitted:
            logger.warning(
                "ENTRY FAILED | %s / %s | dir=%s z=%.3f",
                self.symbols[0],
                self.symbols[1],
                direction,
                z,
            )
            return False

        self._record_pair_fill(action_a, action_b, self.qty, prices)

        self.active_trade = PairTrade(
            direction=direction,
            entry_spread=spread,
            entry_time=now,
            entry_z=z,
            entry_prices=prices,
        )
        self.last_trade_time = now
        self.trade_count += 1

        logger.info(
            "ENTRY | %s | z=%.3f spread=%.4f | %s %s / %s %s",
            direction.upper(),
            z,
            spread,
            action_a.upper(),
            self.symbols[0],
            action_b.upper(),
            self.symbols[1],
        )
        return True

    def _close_trade(self, spread: float, z: float, now: float, reason: str, prices: Tuple[float, float]) -> bool:
        trade = self.active_trade
        if trade is None:
            return False

        action_a, action_b = self._exit_actions(trade.direction)
        submitted = self.order_manager.submit_pair(
            self.symbols[0],
            action_a,
            self.symbols[1],
            action_b,
            self.qty,
            self.exchange,
            self.currency,
        )

        if not submitted:
            logger.warning(
                "EXIT FAILED | %s | dir=%s z=%.3f spread=%.4f",
                reason,
                trade.direction,
                z,
                spread,
            )
            return False

        self._record_pair_fill(action_a, action_b, self.qty, (prices[0], prices[1]))

        pnl_per_unit = (trade.entry_spread - spread) if trade.direction == "short_spread" else (spread - trade.entry_spread)
        held_seconds = now - trade.entry_time
        if pnl_per_unit > 0:
            self.winning_trades += 1

        logger.info(
            "EXIT | %s | dir=%s z=%.3f spread=%.4f pnl/spread=%.4f held=%.1fs | %s %s / %s %s",
            reason,
            trade.direction,
            z,
            spread,
            pnl_per_unit,
            held_seconds,
            action_a.upper(),
            self.symbols[0],
            action_b.upper(),
            self.symbols[1],
        )

        self.active_trade = None
        self.last_trade_time = now
        return True

    def _manage_open_trade(self, spread: float, z: float, now: float, prices: Tuple[float, float]) -> None:
        trade = self.active_trade
        if trade is None:
            return

        held_seconds = now - trade.entry_time

        if trade.direction == "short_spread":
            if z <= self.exit_threshold:
                self._close_trade(spread, z, now, "MEAN_REVERSION", prices)
            elif z >= self.stop_loss_threshold:
                self._close_trade(spread, z, now, "STOP_LOSS", prices)
            elif held_seconds >= self.max_hold_seconds:
                self._close_trade(spread, z, now, "MAX_HOLD", prices)
        else:
            if z >= -self.exit_threshold:
                self._close_trade(spread, z, now, "MEAN_REVERSION", prices)
            elif z <= -self.stop_loss_threshold:
                self._close_trade(spread, z, now, "STOP_LOSS", prices)
            elif held_seconds >= self.max_hold_seconds:
                self._close_trade(spread, z, now, "MAX_HOLD", prices)

    def on_tick(self, tick: int):
        if not self.active:
            return

        prices = []
        for sym in self.symbols:
            price = self.order_manager.broker.get_price(sym, self.exchange, self.currency)
            if price is None:
                logger.warning("No price for %s; skipping tick.", sym)
                return
            prices.append(price)

        spread = prices[0] - prices[1]
        self.spread_history.append(spread)

        logger.debug(
            "Tick %d | %s=%.4f %s=%.4f spread=%.4f n=%d/%d",
            tick,
            self.symbols[0],
            prices[0],
            self.symbols[1],
            prices[1],
            spread,
            len(self.spread_history),
            self.window,
        )

        if len(self.spread_history) < self.window:
            return

        z = self._z_score(spread)
        now = time.time()

        logger.info(
            "Tick %d | z=%.3f spread=%.4f active=%s",
            tick,
            z,
            spread,
            "yes" if self.active_trade else "no",
        )

        if self.active_trade is not None:
            self._manage_open_trade(spread, z, now, (prices[0], prices[1]))
            return

        if now - self.last_trade_time < self.cooldown:
            return

        if z > self.threshold:
            self._enter_trade("short_spread", spread, z, (prices[0], prices[1]), now)
        elif z < -self.threshold:
            self._enter_trade("long_spread", spread, z, (prices[0], prices[1]), now)

    def shutdown(self):
        logger.info(
            "Pairs strategy shutting down | trades=%d wins=%d active=%s",
            self.trade_count,
            self.winning_trades,
            "yes" if self.active_trade else "no",
        )
        self.active = False
