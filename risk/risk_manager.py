#!/usr/bin/env python3
"""
Risk Manager
============
Enforces trading limits, stop-loss, and risk controls.
"""

import logging
from typing import Optional

from config.settings import Settings

logger = logging.getLogger("risk_manager")


class RiskManager:
    """Global and per-trade risk controls with stop-loss."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.daily_pnl = 0.0
        self.open_exposure = 0.0
        self.order_count = 0

        # Stop-loss state
        self.initial_capital = 0.0
        self.stop_loss_threshold = 0.0
        self.stop_loss_triggered = False

    def set_stop_loss(self, initial_capital: float, risk_pct: float):
        """Configure stop-loss based on initial capital and risk percentage."""
        self.initial_capital = initial_capital
        self.stop_loss_threshold = initial_capital * risk_pct
        logger.info(
            "🛡️  STOP-LOSS SET | Capital: $%.2f | Risk: %.0f%% | Threshold: $%.2f",
            initial_capital,
            risk_pct * 100,
            self.stop_loss_threshold,
        )

    def check_stop_loss(self, current_total_pnl: float) -> bool:
        """
        Check if total P&L has breached the stop-loss threshold.
        Returns True if stop-loss is triggered.
        """
        if self.stop_loss_triggered:
            return True

        loss = -current_total_pnl
        if loss >= self.stop_loss_threshold:
            self.stop_loss_triggered = True
            logger.critical(
                "🚨 STOP-LOSS TRIGGERED | Loss: $%.2f | Threshold: $%.2f | Risk Level: %s",
                loss,
                self.stop_loss_threshold,
                self.settings.risk_level.upper(),
            )
            return True
        return False

    def allow_trade(self, symbol: str, side: str, qty: float, price: Optional[float] = None) -> bool:
        """
        Check if a proposed trade passes risk limits.

        If a price is provided, use it to estimate notional exposure accurately.
        Otherwise fall back to the previous rough estimate.
        """
        if self.stop_loss_triggered:
            logger.warning("RISK BLOCK | Stop-loss triggered — trading halted.")
            return False

        estimate_price = abs(price) if price is not None else 100.0
        notional = abs(qty) * estimate_price
        side_normalized = side.lower()

        projected_exposure = self.open_exposure
        if side_normalized in ("buy", "cover", "rebalance"):
            projected_exposure += notional
        elif side_normalized in ("sell", "short"):
            projected_exposure = max(self.open_exposure - notional, 0.0)
        else:
            projected_exposure += notional

        if projected_exposure > self.settings.max_position_size:
            logger.warning(
                "RISK BLOCK | Position size limit | %.2f > %.2f",
                projected_exposure,
                self.settings.max_position_size,
            )
            return False

        if self.order_count >= self.settings.max_open_orders:
            logger.warning(
                "RISK BLOCK | Max open orders reached | %d",
                self.order_count,
            )
            return False

        logger.debug(
            "RISK OK | %s %s qty=%.4f notional=$%.2f projected_exposure=$%.2f",
            side,
            symbol,
            qty,
            notional,
            projected_exposure,
        )
        return True

    def check_global_limits(self):
        """Periodic check of portfolio-wide risk limits."""
        if abs(self.daily_pnl) > self.settings.max_daily_loss:
            logger.error(
                "RISK ALERT | Daily loss limit breached | %.2f",
                self.daily_pnl,
            )

    def record_fill(self, side: str, qty: float, price: float):
        """Update internal state on order fill."""
        notional = qty * price
        if side == "buy":
            self.open_exposure += notional
        else:
            self.open_exposure -= notional
        self.order_count += 1

    def reset_daily(self):
        """Reset daily counters."""
        self.daily_pnl = 0.0
        self.order_count = 0
