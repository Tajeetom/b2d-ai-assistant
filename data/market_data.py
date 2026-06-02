#!/usr/bin/env python3
"""
Market Data Module
==================
Handles fetching, caching, and normalizing market data from IBKR.
"""

import time
import logging
from collections import deque
from typing import Dict, Optional

import numpy as np

logger = logging.getLogger("market_data")


class PriceCache:
    """Price cache with optional rolling history."""

    def __init__(self, max_history: int = 1000):
        self._prices: Dict[str, float] = {}
        self._history: Dict[str, deque] = {}
        self._timestamps: Dict[str, float] = {}
        self._max_history = max_history

    def update(self, symbol: str, price: float) -> None:
        self._prices[symbol] = price
        self._timestamps[symbol] = time.time()
        if symbol not in self._history:
            self._history[symbol] = deque(maxlen=self._max_history)
        self._history[symbol].append(price)

    def get(self, symbol: str) -> Optional[float]:
        return self._prices.get(symbol)

    def get_history(self, symbol: str) -> deque:
        return self._history.get(symbol, deque())

    def age(self, symbol: str) -> float:
        """Return seconds since last update."""
        last = self._timestamps.get(symbol)
        if last is None:
            return float("inf")
        return time.time() - last

    def spread(self, sym_a: str, sym_b: str) -> Optional[float]:
        a = self.get(sym_a)
        b = self.get(sym_b)
        if a is None or b is None:
            return None
        return a - b


class MarketDataFeed:
    """Unified market data feed for IBKR."""

    def __init__(self, broker):
        self.broker = broker
        self.cache = PriceCache()

    def fetch(self, symbol: str, exchange: str = "SMART", currency: str = "USD") -> Optional[float]:
        """Fetch latest price from IBKR."""
        price = self.broker.get_price(symbol, exchange, currency)
        if price:
            self.cache.update(symbol, price)
        return price

    def fetch_crypto(self, symbol: str, exchange: str = "PAXOS", currency: str = "USD") -> Optional[float]:
        """Fetch latest crypto price from IBKR."""
        price = self.broker.get_crypto_price(symbol, exchange, currency)
        if price:
            self.cache.update(symbol, price)
        return price

    def get_zscore(self, sym_a: str, sym_b: str, window: int = 100) -> Optional[float]:
        """Compute z-score of the spread for the given pair."""
        spread = self.cache.spread(sym_a, sym_b)
        if spread is None:
            return None

        hist_a = self.cache.get_history(sym_a)
        hist_b = self.cache.get_history(sym_b)
        min_len = min(len(hist_a), len(hist_b), window)
        if min_len < window:
            return None

        spreads = np.array(
            [hist_a[-min_len + i] - hist_b[-min_len + i] for i in range(min_len)]
        )
        mean = np.mean(spreads)
        std = np.std(spreads)
        if std == 0:
            return 0.0
        return (spread - mean) / std

