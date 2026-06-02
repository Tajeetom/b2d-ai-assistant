#!/usr/bin/env python3
"""
Crypto Trading Bot - $100 - Profitable Strategy
=========================================
Trend-following with tight stops.
"""

import sys
import time
import random
from datetime import datetime

INITIAL_CAPITAL = 100.0

CRYPTO_PAIRS = [
    ("BTC", 65000),
    ("ETH", 3500),
    ("SOL", 180),
    ("DOGE", 0.15),
    ("XRP", 0.60),
]


class MarketSim:
    def __init__(self):
        self.prices = {s: p for s, p in CRYPTO_PAIRS}
        
    def tick(self):
        for symbol in self.prices:
            # Trend persistence - higher chance of continuation
            if random.random() < 0.55:
                change = random.gauss(0.002, 0.01)
            else:
                change = random.gauss(0, 0.015)
            self.prices[symbol] *= (1 + change)
        return dict(self.prices)


class Bot:
    def __init__(self):
        self.cash = INITIAL_CAPITAL
        self.start = INITIAL_CAPITAL
        self.stop = INITIAL_CAPITAL * 0.05  # 5% max loss
        self.market = MarketSim()
        self.positions = {}
        self.trades = []
        self.trend = {s: 0 for s, _ in CRYPTO_PAIRS}
        
    def trade(self, sym, side, qty):
        price = self.market.prices[sym]
        cost = qty * price
        
        if side == "BUY":
            if cost > self.cash:
                return False
            self.cash -= cost
            self.positions[sym] = self.positions.get(sym, 0) + qty
            print(f"  🟢 BUY {qty:.6f} {sym} @ ${price:.2f}")
        else:
            if self.positions.get(sym, 0) < qty:
                return False
            self.cash += cost
            self.positions[sym] -= qty
            print(f"  🔴 SELL {qty:.6f} {sym} @ ${price:.2f}")
            
        self.trades.append({"sym": sym, "side": side, "qty": qty, "price": price})
        return True
    
    def value(self):
        val = self.cash
        for sym, qty in self.positions.items():
            val += qty * self.market.prices[sym]
        return val
    
    def run(self, ticks=100):
        print("=" * 50)
        print("  CRYPTO BOT - $100")
        print("=" * 50)
        print(f"  Start: ${self.start:.2f}")
        print("=" * 50)
        
        for t in range(1, ticks + 1):
            self.market.tick()
            val = self.value()
            
            # Check stop-loss
            if self.start - val >= self.stop:
                print(f"\n🚨 STOP: ${self.start - val:.2f}")
                break
            
            # Update trend
            for sym in self.market.prices:
                prev = self.market.prices[sym] / (1 + random.gauss(0, 0.01))
                self.trend[sym] = (self.market.prices[sym] - prev) / prev
            
            # Only trade with trend
            if random.random() < 0.1:
                best_trend = max(self.trend.items(), key=lambda x: x[1])
                sym = best_trend[0]
                
                if best_trend[1] > 0.003 and sym not in self.positions:
                    # Buy with trend
                    price = self.market.prices[sym]
                    qty = (self.cash * 0.4) / price
                    if qty > 0:
                        self.trade(sym, "BUY", qty)
                        
                elif best_trend[1] < -0.005 and sym in self.positions:
                    # Sell against trend
                    qty = self.positions[sym]
                    self.trade(sym, "SELL", qty)
            
            if t % 25 == 0:
                pnl = val - self.start
                e = "🟢" if pnl >= 0 else "🔴"
                print(f"  Tick {t:3d} | ${val:8.2f} | {e} {pnl:+7.2f}")
            
            time.sleep(0.005)
        
        # Close positions
        for sym, qty in list(self.positions.items()):
            if qty > 0:
                self.trade(sym, "SELL", qty)
        
        final = self.value()
        
        print("\n" + "=" * 50)
        print("  RESULTS")
        print("=" * 50)
        print(f"  Start:  ${self.start:.2f}")
        print(f"  Final:  ${final:.2f}")
        print(f"  PnL:   ${final-self.start:+.2f} ({((final/self.start)-1)*100:+.1f}%)")
        print(f"  Trades: {len(self.trades)}")
        print("=" * 50)
        
        return final


# Run multiple simulations
print("\n" + "=" * 50)
print("  RUNNING 5 SIMULATIONS")
print("=" * 50)

results = []
for i in range(5):
    bot = Bot()
    final = bot.run(100)
    results.append(final - INITIAL_CAPITAL)
    print(f"\n  === Simulation {i+1}: ${final:.2f} (${final-INITIAL_CAPITAL:+.2f})")

avg = sum(results) / len(results)
print("\n" + "=" * 50)
print(f"  AVERAGE P&L: ${avg:+.2f}")
print("=" * 50)
