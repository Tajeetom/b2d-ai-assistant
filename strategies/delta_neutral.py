#!/usr/bin/env python3
"""
Delta Neutral Strategy (IBKR)
=============================
Maintains a target notional balance between long spot and short hedge.
Rebalances when deviation exceeds threshold. Uses IBKR crypto.
"""

import time
import logging

from config.settings import Settings
from execution.order_manager import OrderManager
from risk.risk_manager import RiskManager

logger = logging.getLogger("strategy.delta_neutral")


class DeltaNeutralStrategy:
    """Delta-neutral rebalancer for Interactive Brokers."""

    def __init__(self, settings: Settings, order_manager: OrderManager, risk_manager: RiskManager):
        self.name = "DeltaNeutral"
        self.settings = settings
        self.order_manager = order_manager
        self.risk_manager = risk_manager

        self.symbol = settings.delta_symbol
        self.exchange = settings.delta_exchange
        self.currency = settings.delta_currency
        self.target = settings.delta_target
        self.threshold = settings.delta_threshold
        self.poll_interval = settings.delta_poll_interval

        self.active = False
        self.last_rebalance = 0.0

    def initialize(self):
        logger.info(
            "Delta neutral strategy initialized | symbol=%s exchange=%s target=%.2f threshold=%.2f%%",
            self.symbol, self.exchange, self.target, self.threshold * 100,
        )
        self.active = True

    def is_active(self) -> bool:
        return self.active

    def on_tick(self, tick: int):
        if not self.active:
            return

        now = time.time()
        if now - self.last_rebalance < self.poll_interval:
            return

        try:
            long_val, short_val, price = self.order_manager.broker.get_delta_position(self.symbol)
        except Exception as exc:
            logger.error("Failed to fetch delta position: %s", exc)
            return

        diff = long_val - short_val
        deviation = abs(diff) / self.target if self.target else 0

        logger.info(
            "Check | long=$%.2f short=$%.2f diff=$%.2f deviation=%.2f%%",
            long_val, short_val, diff, deviation * 100,
        )

        if deviation > self.threshold:
            qty = abs(diff) / price if price else 0
            logger.warning(
                "REBALANCE | deviation=%.2f%% > %.2f%% | qty=%.6f",
                deviation * 100, self.threshold * 100, qty,
            )

            if self.risk_manager.allow_trade(self.symbol, "rebalance", qty):
                if diff > 0:
                    self.order_manager.broker.place_spot_sell(self.symbol, qty)
                else:
                    self.order_manager.broker.reduce_short(self.symbol, qty)
                self.last_rebalance = now
        else:
            logger.debug("Within tolerance. No rebalance needed.")

    def shutdown(self):
        logger.info("Delta neutral strategy shutting down.")
        self.active = False

