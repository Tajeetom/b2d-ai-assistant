#!/usr/bin/env python3
"""
DexScreener Live Bot
====================
Runs the DexMomentumStrategy against live Dexscreener data.

This runner is intentionally conservative:
- live mode only
- Jupiter live sends enabled
- fixed runtime with periodic status output
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

from config.settings import Settings
from strategies.dex_sniper import DexMomentumStrategy


def _format_positions(strategy: DexMomentumStrategy) -> str:
    if not strategy.positions:
        return "none"

    parts = []
    for token, pos in list(strategy.positions.items())[:5]:
        symbol = getattr(pos, "symbol", token)
        entry_price = float(getattr(pos, "entry_price", 0.0))
        last_price = float(getattr(pos, "last_price", entry_price))
        parts.append(f"{symbol}@{last_price:.6f} (entry {entry_price:.6f})")
    return ", ".join(parts)


def _print_status(strategy: DexMomentumStrategy, tick: int, start_time: float) -> None:
    elapsed = time.time() - start_time
    summary = strategy.get_paper_pnl_summary()

    print("=" * 72)
    print(f"Tick: {tick} | Elapsed: {elapsed:6.1f}s | Open Positions: {len(strategy.positions)}")
    print(
        "Equity: ${equity:.2f} | Realized: ${realized_pnl:+.4f} | Unrealized: ${unrealized_pnl:+.4f} | Total: ${total_pnl:+.4f}".format(
            **summary
        )
    )
    print(f"Positions: {_format_positions(strategy)}")
    print("=" * 72)


async def run_sniper() -> None:
    """Run the Dexscreener-backed momentum bot in live mode."""
    settings = Settings()
    settings.jupiter_live_enabled = True

    runtime_seconds = int(os.getenv("DEX_RUNTIME_SECONDS", "0"))
    tick_interval = float(os.getenv("DEX_TICK_INTERVAL", "1.0"))

    print("=" * 72)
    print("  DEXSCREENER LIVE BOT")
    print("=" * 72)
    print(f"  Capital:      ${settings.initial_capital:.2f}")
    print(f"  Runtime:      {'CONTINUOUS' if runtime_seconds <= 0 else f'{runtime_seconds} seconds'}")
    print(f"  Tick interval:{tick_interval:.1f}s")
    print("  Mode:         LIVE")
    print("=" * 72)

    strategy = DexMomentumStrategy(settings)
    await strategy.initialize()

    start_time = time.time()
    tick = 0

    try:
        while runtime_seconds <= 0 or time.time() - start_time < runtime_seconds:
            tick += 1
            await strategy.on_tick(tick)

            if tick % 10 == 0:
                _print_status(strategy, tick, start_time)

            await asyncio.sleep(tick_interval)

    except KeyboardInterrupt:
        print("\nInterrupted by user.")
    finally:
        strategy.shutdown()
        _print_status(strategy, tick, start_time)

        summary = strategy.get_paper_pnl_summary()
        print("\n" + "=" * 72)
        print("  FINAL RESULTS")
        print("=" * 72)
        print(f"  Start Equity: ${summary['starting_capital']:.2f}")
        print(f"  Final Equity: ${summary['equity']:.2f}")
        print(f"  Realized PnL: ${summary['realized_pnl']:+.4f}")
        print(f"  Unrealized PnL: ${summary['unrealized_pnl']:+.4f}")
        print(f"  Total PnL: ${summary['total_pnl']:+.4f}")
        print(f"  Open Positions: {len(strategy.positions)}")
        print("=" * 72)


if __name__ == "__main__":
    asyncio.run(run_sniper())
