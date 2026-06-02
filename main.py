#!/usr/bin/env python3
"""
Trading System Main Entry Point
================================
Supports two modes:
    - SIMULATION: Mock market data, no broker needed
    - LIVE (IBKR): Connects to TWS/Gateway

Features:
    - Interactive risk-level selection (Low/Average/High)
    - Automatic stop-loss monitoring
    - In-place live P&L dashboard (overwrites terminal, no scrolling)

Usage:
    SIMULATION_MODE=true INITIAL_CAPITAL=1000 python main.py
    python main.py   # requires TWS running
"""

import sys
import time
import signal
import logging
import asyncio
import inspect
from typing import List, Optional, Dict, Any

from config.settings import Settings
from utils.logger import setup_logger
from execution.order_manager import OrderManager
from risk.risk_manager import RiskManager
from strategies.pairs import PairsStrategy
from strategies.delta_neutral import DeltaNeutralStrategy
from strategies.volatility import VolatilityStrategy

_solana_import_error: Optional[Exception] = None
try:
    # Optional: requires solana/solders dependencies that may not be installed correctly.
    from strategies.solana_sniper import SolanaSniperStrategy  # type: ignore
except Exception as _exc:
    SolanaSniperStrategy = None  # type: ignore
    _solana_import_error = _exc

_dex_momentum_import_error: Optional[Exception] = None
try:
    from strategies.dex_sniper import DexMomentumStrategy  # type: ignore
except Exception as _exc:
    DexMomentumStrategy = None  # type: ignore
    _dex_momentum_import_error = _exc

logger = logging.getLogger("trading_system")


# ── ANSI Terminal Helpers ───────────────────────────────────────────────────

class LiveDisplay:
    """In-place terminal dashboard that overwrites itself each update."""

    def __init__(self):
        self.lines_printed = 0

    def _clear(self):
        """Move cursor to top and clear screen."""
        print("\033[2J\033[H", end="")
        self.lines_printed = 0

    def _line(self, text: str = ""):
        print(text)
        self.lines_printed += 1

    def render(
        self,
        tick: int,
        mode: str,
        risk_level: str,
        stop_loss: float,
        summary: Dict[str, Any],
        positions: Dict[str, Any],
        stop_triggered: bool = False,
    ):
        """Render the full dashboard in-place."""
        self._clear()

        # Header
        self._line("╔" + "═" * 58 + "╗")
        self._line("║" + " TRADING SYSTEM LIVE DASHBOARD".center(58) + "║")
        self._line("╠" + "═" * 58 + "╣")

        # Mode & Risk
        mode_str = f"Mode: {mode.upper()}"
        risk_str = f"Risk: {risk_level.upper()}"
        stop_str = f"Stop-Loss: ${stop_loss:.2f}"
        self._line(f"║ {mode_str:<18} {risk_str:<18} {stop_str:<18} ║")
        self._line("╠" + "═" * 58 + "╣")

        # Tick & Time
        self._line(f"║  Tick: #{tick:<6}  Time: {time.strftime('%H:%M:%S'):<18}          ║")
        self._line("╠" + "═" * 58 + "╣")

        # P&L Section
        cash = summary.get("cash", 0)
        mv = summary.get("market_value", 0)
        realized = summary.get("realized_pnl", 0)
        unrealized = summary.get("unrealized_pnl", 0)
        total = summary.get("total_pnl", 0)

        total_emoji = "🟢" if total >= 0 else "🔴"
        self._line(f"║  CASH:           ${cash:>12.2f}                            ║")
        self._line(f"║  MARKET VALUE:   ${mv:>12.2f}                            ║")
        self._line(f"║  REALIZED P&L:   ${realized:>+12.4f}                            ║")
        self._line(f"║  UNREALIZED P&L: ${unrealized:>+12.4f}                            ║")
        self._line("╠" + "═" * 58 + "╣")
        self._line(f"║  {total_emoji} TOTAL P&L:      ${total:>+12.4f}                            ║")
        self._line("╠" + "═" * 58 + "╣")

        # Positions
        if positions:
            self._line("║  OPEN POSITIONS:                                        ║")
            for sym, pos in positions.items():
                side = pos.side.upper()
                qty = pos.qty
                entry = pos.entry_price
                self._line(f"║    {side:<5} {sym:<10} qty={qty:>6.2f}  @ {entry:>8.4f}              ║")
        else:
            self._line("║  OPEN POSITIONS:  (none)                                ║")

        self._line("╠" + "═" * 58 + "╣")

        # Stop-loss status
        if stop_triggered:
            self._line("║  🚨 STOP-LOSS TRIGGERED — TRADING HALTED                ║")
        else:
            loss = -total if total < 0 else 0
            pct = (loss / stop_loss * 100) if stop_loss > 0 else 0
            bar_len = 20
            filled = int(min(pct / 100, 1.0) * bar_len)
            bar = "█" * filled + "░" * (bar_len - filled)
            self._line(f"║  Stop-Loss Buffer: [{bar}] {pct:>5.1f}% used              ║")

        self._line("╚" + "═" * 58 + "╝")
        self._line("")
        self._line("  Press Ctrl+C to exit")


# ── Trading System ──────────────────────────────────────────────────────────

class TradingSystem:
    """Main trading system orchestrator."""

    def __init__(self):
        self.settings = Settings()
        self.logger = setup_logger("trading_system", self.settings.log_level)
        self.running = False
        self.display = LiveDisplay()

        self.broker_manager = None
        self.order_manager = None
        self.risk_manager = RiskManager(self.settings)
        self.strategies: List[Any] = []

        # Signal handlers
        signal.signal(signal.SIGINT, self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)

    def _shutdown(self, signum, frame):
        self.logger.info("Shutdown signal received. Stopping...")
        self.running = False

    def _ask_risk_level(self) -> str:
        """Interactive prompt for risk level selection."""
        print("\n" + "=" * 60)
        print("  SELECT RISK LEVEL")
        print("=" * 60)
        print("  [1] LOW     — Stop-Loss at 10% loss  (Conservative)")
        print("  [2] AVERAGE — Stop-Loss at 20% loss  (Balanced)")
        print("  [3] HIGH    — Stop-Loss at 30% loss  (Aggressive)")
        print("=" * 60)

        # Check env var first
        env_risk = self.settings.risk_level
        if env_risk in ("low", "average", "high"):
            print(f"  Using RISK_LEVEL from environment: {env_risk.upper()}")
            return env_risk

        # If running non-interactively (no TTY), avoid blocking on input().
        if not sys.stdin.isatty():
            print("  Non-interactive mode detected. Defaulting to AVERAGE risk.")
            return "average"

        while True:
            try:
                choice = input("  Enter choice (1/2/3): ").strip()
                mapping = {"1": "low", "2": "average", "3": "high"}
                if choice in mapping:
                    return mapping[choice]
                print("  Invalid choice. Please enter 1, 2, or 3.")
            except (EOFError, KeyboardInterrupt):
                print("\n  Defaulting to AVERAGE risk.")
                return "average"

    async def _maybe_await(self, maybe_coro: Any) -> None:
        """Await if the given value is awaitable/coroutine."""
        if maybe_coro is None:
            return
        if inspect.isawaitable(maybe_coro):
            await maybe_coro

    async def _setup_simulation(self) -> bool:
        """Initialize simulation mode with mock broker and data."""
        from utils.simulator import SimulatedBroker

        # Risk selection
        risk = self._ask_risk_level()
        self.settings.risk_level = risk
        self.risk_manager.set_stop_loss(
            self.settings.initial_capital,
            self.settings.stop_loss_pct,
        )

        self.logger.info("=" * 60)
        self.logger.info("🎮 SIMULATION MODE")
        self.logger.info("💰 Starting Capital: $%.2f", self.settings.initial_capital)
        self.logger.info("🛡️  Risk Level: %s (%.0f%% stop-loss)", risk.upper(), self.settings.stop_loss_pct * 100)
        self.logger.info("=" * 60)

        initial_prices = {
            "V": 1.0850,
            "MA": 1.1800,
        }

        # Simulator implementation is hardcoded for V/MA (see utils/simulator.py).
        self.sim_broker = SimulatedBroker(
            symbols=("V", "MA"),
            initial_prices=initial_prices,
            initial_cash=self.settings.initial_capital,
        )

        if not self.sim_broker.connect():
            return False

        self.order_manager = OrderManager(self.sim_broker)
        await self._init_strategies()
        return True

    async def _setup_live(self) -> bool:
        """Initialize live IBKR mode."""
        from execution.broker_fixed import BrokerManager

        # Risk selection
        risk = self._ask_risk_level()
        self.settings.risk_level = risk
        self.risk_manager.set_stop_loss(
            self.settings.initial_capital,
            self.settings.stop_loss_pct,
        )

        error = self.settings.validate()
        if error:
            self.logger.error("Configuration error: %s", error)
            return False

        self.logger.info("=" * 60)
        self.logger.info("Trading System Starting")
        self.logger.info("Mode: %s", "PAPER" if self.settings.ib_port == 7497 else "LIVE")
        self.logger.info(
            "IBKR Gateway: %s:%d (Client ID: %d)",
            self.settings.ib_host,
            self.settings.ib_port,
            self.settings.ib_client_id,
        )
        self.logger.info("Risk Level: %s (%.0f%% stop-loss)", risk.upper(), self.settings.stop_loss_pct * 100)
        self.logger.info("=" * 60)

        self.broker_manager = BrokerManager(self.settings)
        if not self.broker_manager.connect():
            self.logger.error("Failed to connect to IBKR.")
            return False

        self.order_manager = OrderManager(self.broker_manager)
        await self._init_strategies()
        return True

    async def _init_strategies(self):
        """Load strategies based on settings."""
        self.strategies = []

        if self.settings.pairs_enabled:
            self.strategies.append(
                PairsStrategy(self.settings, self.order_manager, self.risk_manager)
            )
        if self.settings.delta_neutral_enabled:
            self.strategies.append(
                DeltaNeutralStrategy(self.settings, self.order_manager, self.risk_manager)
            )
        if self.settings.volatility_enabled:
            self.strategies.append(
                VolatilityStrategy(self.settings, self.order_manager, self.risk_manager)
            )

        # Solana Sniper (always enabled for live/demo, if available)
        if (not self.settings.simulation_mode) and (SolanaSniperStrategy is not None):
            self.strategies.append(
                SolanaSniperStrategy(self.settings, self.order_manager, self.risk_manager)
            )
        elif (not self.settings.simulation_mode) and SolanaSniperStrategy is None:
            self.logger.warning(
                "SolanaSniperStrategy disabled due to missing/broken dependencies: %s",
                _solana_import_error,
            )

        # DEX Momentum Sniper - enabled for live mode when configured
        if self.settings.dex_momentum_enabled and (DexMomentumStrategy is not None):
            self.strategies.append(
                DexMomentumStrategy(self.settings)
            )
        elif self.settings.dex_momentum_enabled and DexMomentumStrategy is None:
            self.logger.warning(
                "DexMomentumStrategy disabled due to missing/broken dependencies: %s",
                _dex_momentum_import_error,
            )

        for strategy in self.strategies:
            self.logger.info("Strategy loaded: %s", getattr(strategy, "name", type(strategy).__name__))
            await self._maybe_await(strategy.initialize())

    def _get_summary_and_positions(self) -> tuple:
        """Get current portfolio summary and positions."""
        if self.settings.simulation_mode:
            prices = self.sim_broker.price_gen.prices
            summary = self.sim_broker.get_portfolio_summary(prices)
            positions = self.sim_broker.portfolio.positions
            return summary, positions
        # Live mode — currently simplified dashboard
        return {"cash": 0, "market_value": 0, "realized_pnl": 0, "unrealized_pnl": 0, "total_pnl": 0}, {}

    def _strategy_is_active(self, strategy: Any) -> bool:
        """Support both sync and async strategies with slightly different interfaces."""
        is_active = getattr(strategy, "is_active", None)
        if callable(is_active):
            return bool(is_active())
        return bool(getattr(strategy, "active", True))

    async def _run_simulation(self):
        """Simulation event loop with live display and stop-loss."""
        tick = 0
        display_interval = 1  # Update display every tick

        try:
            while self.running:
                tick += 1

                # Generate mock price tick
                _ = self.sim_broker.on_tick()

                # Run strategies
                for strategy in self.strategies:
                    if self._strategy_is_active(strategy):
                        try:
                            await self._maybe_await(strategy.on_tick(tick))
                        except Exception as exc:
                            self.logger.exception("Error in strategy %s: %s", getattr(strategy, "name", type(strategy).__name__), exc)

                # Risk checks
                self.risk_manager.check_global_limits()

                # Get portfolio state
                summary, positions = self._get_summary_and_positions()
                total_pnl = summary.get("total_pnl", 0)

                # Stop-loss check
                if self.risk_manager.check_stop_loss(total_pnl):
                    self.display.render(
                        tick=tick,
                        mode="simulation",
                        risk_level=self.settings.risk_level,
                        stop_loss=self.risk_manager.stop_loss_threshold,
                        summary=summary,
                        positions=positions,
                        stop_triggered=True,
                    )
                    self.logger.critical("🚨 STOP-LOSS EXECUTED — Shutting down.")
                    self.running = False
                    break

                # Live display update
                if tick % display_interval == 0:
                    self.display.render(
                        tick=tick,
                        mode="simulation",
                        risk_level=self.settings.risk_level,
                        stop_loss=self.risk_manager.stop_loss_threshold,
                        summary=summary,
                        positions=positions,
                        stop_triggered=False,
                    )

                await asyncio.sleep(self.settings.poll_interval)

        except Exception as exc:
            self.logger.exception("Fatal error: %s", exc)
        finally:
            self._cleanup()

    async def _run_live(self):
        """Live IBKR event loop."""
        tick = 0

        try:
            while self.running:
                tick += 1

                # Strategies may do async network I/O (DEX/Solana)
                for strategy in self.strategies:
                    if self._strategy_is_active(strategy):
                        try:
                            await self._maybe_await(strategy.on_tick(tick))
                        except Exception as exc:
                            self.logger.exception("Error in strategy %s: %s", getattr(strategy, "name", type(strategy).__name__), exc)

                self.risk_manager.check_global_limits()

                # Let IBKR process events
                if self.broker_manager is not None:
                    self.broker_manager.ib.sleep(self.settings.poll_interval)
                else:
                    await asyncio.sleep(self.settings.poll_interval)

        except Exception as exc:
            self.logger.exception("Fatal error: %s", exc)
        finally:
            self._cleanup()

    def _cleanup(self):
        """Shutdown all components."""
        self.logger.info("Shutting down strategies...")
        for strategy in self.strategies:
            try:
                strategy.shutdown()
            except Exception as exc:
                self.logger.exception("Error during strategy shutdown: %s", exc)

        if self.broker_manager:
            try:
                self.broker_manager.close_all()
            except Exception as exc:
                self.logger.exception("Error closing broker positions: %s", exc)

        if hasattr(self, "sim_broker"):
            try:
                self.sim_broker.disconnect()
            except Exception:
                pass

        # Final summary for simulation
        if self.settings.simulation_mode and hasattr(self, "sim_broker"):
            prices = self.sim_broker.price_gen.prices
            summary = self.sim_broker.get_portfolio_summary(prices)
            total_pnl = summary["total_pnl"]
            emoji = "🎉 PROFIT" if total_pnl >= 0 else "📉 LOSS"

            print("\n" + "=" * 60)
            print("  📊 FINAL RESULTS")
            print("=" * 60)
            print(f"  Starting Capital : ${self.settings.initial_capital:.2f}")
            print(f"  Final Cash       : ${summary['cash']:.2f}")
            print(f"  Market Value     : ${summary['market_value']:.2f}")
            print(f"  Realized P&L     : ${summary['realized_pnl']:+.4f}")
            print(f"  Unrealized P&L   : ${summary['unrealized_pnl']:+.4f}")
            print(f"  TOTAL P&L        : {emoji} ${total_pnl:+.4f}")
            print(f"  Total Trades     : {len(self.sim_broker.portfolio.trades)}")
            print("=" * 60)

        self.logger.info("Trading System stopped.")

    async def run_async(self):
        """Entry point — route to simulation or live mode."""
        if self.settings.simulation_mode:
            if not await self._setup_simulation():
                sys.exit(1)
            self.running = True
            await self._run_simulation()
        else:
            if not await self._setup_live():
                sys.exit(1)
            self.running = True
            await self._run_live()

    def run(self):
        """Entry point wrapper for asyncio."""
        asyncio.run(self.run_async())


def main():
    try:
        system = TradingSystem()
        system.run()
    except Exception as exc:
        logging.error("Failed to start trading system: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
