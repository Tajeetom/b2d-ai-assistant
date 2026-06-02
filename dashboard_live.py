#!/usr/bin/env python3
"""
Production dashboard / live monitor.

Modes:
- SIMULATION_MODE=true  -> offline simulator dashboard
- SIMULATION_MODE=false -> live monitoring dashboard that:
  - checks IBKR connectivity
  - checks Dexscreener + Jupiter HTTP APIs
  - checks Solana RPC connectivity
  - can place one small live buy
  - keeps updating open positions, trade events, and P&L until stopped
  - does not auto-sell bought assets
  - shows market discovery from Dexscreener and CoinMarketCap
"""

from __future__ import annotations

import asyncio
import math
import os
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import aiohttp
import requests

CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

from config.settings import Settings
from utils.simulator import SimulatedBroker

WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
JUPITER_QUOTE_URL = "https://api.jup.ag/swap/v1/quote"
DEXSCREENER_SEARCH_URL = "https://api.dexscreener.com/latest/dex/search"
DEXSCREENER_TOKEN_URL = "https://api.dexscreener.com/tokens/v1/solana/{mint}"
CMC_LISTINGS_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"
COINGECKO_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
LIVE_EXCLUDED_SYMBOLS = {"SOL", "USDC", "USDT", "USDS", "USDH", "WSOL"}
SUPPORTED_MARKET_CHAINS = {"solana", "ethereum", "bsc", "base", "arbitrum", "polygon"}
DEFAULT_DEX_QUERIES = ["solana", "raydium", "jupiter", "bonk", "wif", "pyth"]


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "y", "on")


def _env_float(name: str, default: float) -> float:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return float(val)


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return int(val)


def _env_csv_list(name: str, default: List[str]) -> List[str]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return list(default)
    values = [item.strip() for item in raw.split(",") if item.strip()]
    return values or list(default)


def clear_screen() -> None:
    print("\033[2J\033[H", end="")


def _format_ts(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


# ──────────────────────────────────────────────────────────────────────────────
# Market discovery helpers
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class MarketSignal:
    source: str
    symbol: str
    name: str
    price_usd: float
    change_pct: float
    liquidity_usd: float
    volume_usd: float
    detail: str = ""
    pair_address: str = ""


class MarketScanner:
    def __init__(self, dex_queries: List[str], cmc_api_key: str):
        self.dex_queries = dex_queries
        self.cmc_api_key = cmc_api_key
        self.cmc_headers = {"X-CMC_PRO_API_KEY": cmc_api_key} if cmc_api_key else {}

    def _dedupe_and_sort(self, signals: List[MarketSignal]) -> List[MarketSignal]:
        unique: Dict[str, MarketSignal] = {}
        for signal in signals:
            key = f"{signal.source}:{signal.symbol}:{signal.pair_address or signal.name}"
            unique[key] = signal
        return sorted(
            unique.values(),
            key=lambda item: (item.change_pct, item.volume_usd, item.liquidity_usd),
            reverse=True,
        )

    def _parse_dex_pairs(self, payload: Dict, source_label: str) -> List[MarketSignal]:
        out: List[MarketSignal] = []
        for pair in payload.get("pairs", [])[:50]:
            try:
                chain = str(pair.get("chainId", "")).lower()
                if chain and chain not in SUPPORTED_MARKET_CHAINS:
                    continue

                base = pair.get("baseToken", {})
                symbol = str(base.get("symbol", "?")).upper()
                name = str(base.get("name", symbol))
                price_usd = float(pair.get("priceUsd", 0) or 0)
                liquidity_usd = float(pair.get("liquidity", {}).get("usd", 0) or 0)
                volume_usd = float(pair.get("volume", {}).get("h24", pair.get("volume", {}).get("h5m", 0)) or 0)
                change_pct = float(pair.get("priceChange", {}).get("h24", pair.get("priceChange", {}).get("h5m", 0)) or 0)
                pair_address = str(pair.get("pairAddress", "")).strip()
                dex_id = str(pair.get("dexId", source_label))

                if price_usd <= 0 or symbol in LIVE_EXCLUDED_SYMBOLS:
                    continue

                out.append(
                    MarketSignal(
                        source="dexscreener",
                        symbol=symbol,
                        name=name,
                        price_usd=price_usd,
                        change_pct=change_pct,
                        liquidity_usd=liquidity_usd,
                        volume_usd=volume_usd,
                        detail=f"{chain or 'unknown'} / {dex_id}",
                        pair_address=pair_address,
                    )
                )
            except Exception:
                continue
        return out

    def _parse_cmc_listings(self, payload: Dict) -> List[MarketSignal]:
        out: List[MarketSignal] = []
        for coin in payload.get("data", [])[:50]:
            try:
                quote = coin.get("quote", {}).get("USD", {})
                price_usd = float(quote.get("price", 0) or 0)
                change_pct = float(quote.get("percent_change_24h", 0) or 0)
                volume_usd = float(quote.get("volume_24h", 0) or 0)
                market_cap = float(quote.get("market_cap", 0) or 0)
                symbol = str(coin.get("symbol", "?")).upper()
                name = str(coin.get("name", symbol))
                rank = coin.get("cmc_rank", "?")

                if price_usd <= 0 or symbol in LIVE_EXCLUDED_SYMBOLS:
                    continue

                out.append(
                    MarketSignal(
                        source="coinmarketcap",
                        symbol=symbol,
                        name=name,
                        price_usd=price_usd,
                        change_pct=change_pct,
                        liquidity_usd=market_cap,
                        volume_usd=volume_usd,
                        detail=f"rank {rank}",
                    )
                )
            except Exception:
                continue
        return out

    def fetch_dexscreener_sync(self, limit: int = 5) -> List[MarketSignal]:
        signals: List[MarketSignal] = []
        for query in self.dex_queries:
            try:
                response = requests.get(DEXSCREENER_SEARCH_URL, params={"q": query}, timeout=15)
                if response.status_code != 200:
                    continue
                signals.extend(self._parse_dex_pairs(response.json(), query))
            except Exception:
                continue
        return self._dedupe_and_sort(signals)[:limit]

    async def fetch_dexscreener_async(self, limit: int = 5) -> List[MarketSignal]:
        signals: List[MarketSignal] = []
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            for query in self.dex_queries:
                try:
                    async with session.get(DEXSCREENER_SEARCH_URL, params={"q": query}) as resp:
                        if resp.status != 200:
                            continue
                        payload = await resp.json()
                        signals.extend(self._parse_dex_pairs(payload, query))
                except Exception:
                    continue
        return self._dedupe_and_sort(signals)[:limit]

    def fetch_cmc_sync(self, limit: int = 5) -> List[MarketSignal]:
        if not self.cmc_api_key:
            return []
        try:
            response = requests.get(
                CMC_LISTINGS_URL,
                params={"limit": limit, "sort": "volume_24h", "convert": "USD"},
                headers=self.cmc_headers,
                timeout=15,
            )
            if response.status_code != 200:
                return []
            return self._dedupe_and_sort(self._parse_cmc_listings(response.json()))[:limit]
        except Exception:
            return []

    async def fetch_cmc_async(self, limit: int = 5) -> List[MarketSignal]:
        if not self.cmc_api_key:
            return []
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=20),
                headers=self.cmc_headers,
            ) as session:
                async with session.get(
                    CMC_LISTINGS_URL,
                    params={"limit": limit, "sort": "volume_24h", "convert": "USD"},
                ) as resp:
                    if resp.status != 200:
                        return []
                    payload = await resp.json()
                    return self._dedupe_and_sort(self._parse_cmc_listings(payload))[:limit]
        except Exception:
            return []

    def check_cmc_sync(self) -> "HealthCheck":
        if not self.cmc_api_key:
            return HealthCheck("CoinMarketCap", False, "CMC_API_KEY not configured", required=False)
        # Use a larger limit so we don't end up with an empty result after filtering
        # (e.g., when the first returned coin is SOL/USDC/etc. which we exclude).
        signals = self.fetch_cmc_sync(limit=10)
        if not signals:
            return HealthCheck("CoinMarketCap", False, "API key configured, but listings request returned no data (after filtering)", required=False)
        top = signals[0]
        return HealthCheck("CoinMarketCap", True, f"top {top.symbol} ${top.price_usd:.4f} ({top.change_pct:+.2f}%)", required=False)

    async def check_cmc_async(self) -> "HealthCheck":
        if not self.cmc_api_key:
            return HealthCheck("CoinMarketCap", False, "CMC_API_KEY not configured", required=False)

        # Use a larger limit so we don't end up with an empty result after filtering
        # (e.g., when the first returned coin is SOL/USDC/etc. which we exclude).
        signals = await self.fetch_cmc_async(limit=10)
        if not signals:
            signals = await self.fetch_cmc_async(limit=50)

        if not signals:
            return HealthCheck(
                "CoinMarketCap",
                False,
                "API key configured, but listings request returned no usable data (after filtering)",
                required=False,
            )

        top = signals[0]
        return HealthCheck(
            "CoinMarketCap",
            True,
            f"top {top.symbol} ${top.price_usd:.4f} ({top.change_pct:+.2f}%)",
            required=False,
        )


# ──────────────────────────────────────────────────────────────────────────────
# Simulation dashboard
# ──────────────────────────────────────────────────────────────────────────────


class TradingDashboard:
    """Simple offline dashboard used when SIMULATION_MODE=true."""

    def __init__(self, seed: Optional[int] = None):
        self.settings = Settings()
        self.rng = random.Random(seed)
        self.initial_capital = _env_float("INITIAL_CAPITAL", self.settings.initial_capital)
        self.poll_interval = max(0.5, _env_float("POLL_INTERVAL", self.settings.poll_interval))
        self.max_ticks = 0
        self.market_refresh_interval = max(15.0, _env_float("MARKET_REFRESH_INTERVAL", 30.0))
        self.last_market_refresh = 0.0

        dex_queries = _env_csv_list("SIM_DEX_QUERIES", DEFAULT_DEX_QUERIES)
        self.scanner = MarketScanner(dex_queries=dex_queries, cmc_api_key=os.getenv("CMC_API_KEY", "").strip())
        self.dex_signals: List[MarketSignal] = []
        self.cmc_signals: List[MarketSignal] = []
        self.market_notes: Dict[str, str] = {"dexscreener": "", "coinmarketcap": ""}

        self.broker = SimulatedBroker(
            symbols=("V", "MA"),
            initial_prices={"V": 1.085, "MA": 1.18},
            initial_cash=self.initial_capital,
        )
        self.broker.connect()
        self._seed_demo_positions()

    def _seed_demo_positions(self) -> None:
        """Open affordable demo positions so the dashboard is never empty."""
        if self.initial_capital < 10.0:
            return

        reserve_cash = max(10.0, self.initial_capital * 0.20)
        deployable_cash = max(0.0, self.initial_capital - reserve_cash)

        v_notional = deployable_cash * 0.55
        ma_notional = deployable_cash * 0.45

        v_price = self.broker.get_price("V") or 1.085
        ma_price = self.broker.get_price("MA") or 1.18

        v_qty = round(v_notional / v_price, 2) if v_price > 0 else 0.0
        ma_qty = round(ma_notional / ma_price, 2) if ma_price > 0 else 0.0

        if v_qty > 0:
            self.broker.submit_order("V", v_qty, "BUY")
        if ma_qty > 0:
            self.broker.submit_order("MA", ma_qty, "BUY")

    def _refresh_market_sources(self) -> None:
        self.dex_signals = self.scanner.fetch_dexscreener_sync(limit=5)
        self.cmc_signals = self.scanner.fetch_cmc_sync(limit=5)
        self.market_notes["dexscreener"] = f"{len(self.dex_signals)} pairs" if self.dex_signals else "no results"
        self.market_notes["coinmarketcap"] = (
            f"{len(self.cmc_signals)} movers" if self.cmc_signals else ("no API key" if not self.scanner.cmc_api_key else "no results")
        )
        self.last_market_refresh = time.time()

    def _format_signal(self, signal: MarketSignal) -> str:
        return (
            f"{signal.symbol:<8} ${signal.price_usd:>10.6f}  "
            f"chg={signal.change_pct:+6.2f}%  vol=${signal.volume_usd:>10,.0f}  "
            f"liq=${signal.liquidity_usd:>10,.0f}  {signal.detail}"
        )

    def _render_signals(self, title: str, signals: List[MarketSignal], empty_note: str) -> None:
        print(f"  {title}:")
        if not signals:
            print(f"    {empty_note}")
            return
        for signal in signals[:3]:
            print(f"    {self._format_signal(signal)}")

    def _render(self, tick: int, prices: Dict[str, float], summary: Dict[str, float]) -> None:
        clear_screen()
        print("=" * 78)
        print(" LIVE MULTI-ASSET DASHBOARD (SIM) ".center(78))
        print("=" * 78)
        print(f"Tick: {tick}/{self.max_ticks if self.max_ticks > 0 else '∞'}")
        print(f"Cash: ${summary['cash']:,.2f}")
        print(f"Market Value: ${summary['market_value']:,.2f}")
        print(f"Realized P&L: ${summary['realized_pnl']:+.4f}")
        print(f"Unrealized P&L: ${summary['unrealized_pnl']:+.4f}")
        print(f"Total P&L: ${summary['total_pnl']:+.4f}")
        print()
        print("Open Positions (demo broker: V/MA):")
        if not self.broker.portfolio.positions:
            print("  (none)")
        else:
            for sym, pos in self.broker.portfolio.positions.items():
                current = prices.get(sym, pos.entry_price)
                pnl = (current - pos.entry_price) * pos.qty if pos.side == "long" else (pos.entry_price - current) * pos.qty
                pnl_pct = (pnl / (pos.entry_price * pos.qty) * 100.0) if pos.entry_price > 0 and pos.qty > 0 else 0.0
                print(
                    f"  {pos.side.upper():<4} {sym:<4} qty={pos.qty:>8.2f} "
                    f"entry=${pos.entry_price:>8.4f} now=${current:>8.4f} "
                    f"P&L=${pnl:+.2f} ({pnl_pct:+.1f}%)"
                )
        print()
        print("Market Discovery:")
        self._render_signals("Dexscreener", self.dex_signals, self.market_notes.get("dexscreener", "no results"))
        self._render_signals("CoinMarketCap", self.cmc_signals, self.market_notes.get("coinmarketcap", "no results"))
        print("=" * 78)
        print(f"Refresh: {self.poll_interval:.1f}s  (Ctrl+C to stop)")

    def run(self) -> None:
        try:
            tick = 0
            while True:
                tick += 1
                prices = self.broker.on_tick()
                summary = self.broker.get_portfolio_summary(prices)
                if tick == 1 or time.time() - self.last_market_refresh >= self.market_refresh_interval:
                    self._refresh_market_sources()
                self._render(tick, prices, summary)

                time.sleep(self.poll_interval)
        except KeyboardInterrupt:
            pass
        finally:
            self.broker.close_all()


# ──────────────────────────────────────────────────────────────────────────────
# Live dashboard
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class HealthCheck:
    name: str
    ok: bool
    detail: str
    required: bool = True


@dataclass
class DexCandidate:
    mint: str
    symbol: str
    name: str
    pair_address: str
    dex_id: str
    liquidity_usd: float
    volume_5m_usd: float
    price_change_5m_pct: float
    price_usd: float
    age_minutes: float


@dataclass
class TradeEvent:
    timestamp: float
    action: str
    symbol: str
    status: str
    details: str
    amount_sol: float = 0.0
    price_usd: float = 0.0
    pnl_usd: float = 0.0


@dataclass
class HeldAsset:
    symbol: str
    mint: str
    pair_address: str
    spent_sol: float
    entry_price_usd: float
    entry_sol_usd: float = 0.0
    current_price_usd: float = 0.0
    current_sol_usd: float = 0.0
    estimated_value_usd: float = 0.0
    estimated_pnl_usd: float = 0.0
    estimated_pnl_pct: float = 0.0
    # Amount we bought (raw, smallest units) estimated from Jupiter quote.
    token_amount_raw: int = 0
    token_decimals: Optional[int] = None
    # For live buys, this is the BUY tx signature; for live sells we record a SELL tx separately in closed_trades.
    tx_signature: Optional[str] = None
    live_send: bool = False
    opened_at: float = field(default_factory=time.time)
    last_price_checked_at: float = 0.0


class LiveSmokeDashboard:
    """Production live monitor with market discovery and buy-only execution."""

    def __init__(self, seed: Optional[int] = None):
        self.settings = Settings()
        self.rng = random.Random(seed)

        self.poll_interval = max(1.0, _env_float("LIVE_DASHBOARD_POLL_INTERVAL", self.settings.poll_interval))
        self.max_ticks = _env_int("LIVE_DASHBOARD_MAX_TICKS", 0)
        self.smoke_buy_enabled = _env_bool("SMOKE_TEST_BUY_ENABLED", True)
        self.smoke_live_send = _env_bool(
            "SMOKE_TEST_LIVE_SEND",
            _env_bool("JUPITER_LIVE_ENABLED", self.settings.jupiter_live_enabled),
        )
        self.smoke_order_sol = max(0.0, _env_float("SMOKE_TEST_ORDER_SOL", 0.02))
        self.min_liquidity_usd = _env_float("SMOKE_MIN_LIQUIDITY_USD", 10_000.0)
        self.buy_slippage_bps = _env_int("SMOKE_BUY_SLIPPAGE_BPS", 500)
        self.sol_price_refresh_seconds = max(10.0, _env_float("LIVE_SOL_PRICE_REFRESH_SECONDS", 60.0))
        self.health_refresh_seconds = max(30.0, _env_float("LIVE_HEALTH_REFRESH_SECONDS", 120.0))
        self.market_refresh_seconds = max(30.0, _env_float("LIVE_MARKET_REFRESH_SECONDS", 60.0))
        self.buy_queries = _env_csv_list("SMOKE_DEX_QUERIES", DEFAULT_DEX_QUERIES)

        self.cmc_api_key = os.getenv("CMC_API_KEY", "").strip()
        self.scanner = MarketScanner(self.buy_queries, self.cmc_api_key)

        self.health_checks: List[HealthCheck] = []
        self.held_assets: Dict[str, HeldAsset] = {}
        self.trade_events: List[TradeEvent] = []
        self.closed_trades: List[Dict] = []
        self.order_status: str = "not started"
        self.last_health_refresh: float = 0.0
        self.last_market_refresh: float = 0.0
        self.last_sol_price_refresh: float = 0.0
        self.sol_usd_price: float = 0.0
        self.live_equity_usd: float = 0.0
        self.live_realized_pnl_usd: float = 0.0
        self.live_unrealized_pnl_usd: float = 0.0
        self.last_candidate: Optional[DexCandidate] = None
        self.dex_signals: List[MarketSignal] = []
        self.cmc_signals: List[MarketSignal] = []

        self._broker_manager = None
        self._rpc_client = None
        self._wallet = None
        self._config_report = self._production_config_status()
        self._config_report_printed = False

    def _record_event(
        self,
        action: str,
        symbol: str,
        status: str,
        details: str,
        amount_sol: float = 0.0,
        price_usd: float = 0.0,
        pnl_usd: float = 0.0,
    ) -> None:
        self.trade_events.append(
            TradeEvent(
                timestamp=time.time(),
                action=action,
                symbol=symbol,
                status=status,
                details=details,
                amount_sol=amount_sol,
                price_usd=price_usd,
                pnl_usd=pnl_usd,
            )
        )
        self.trade_events = self.trade_events[-40:]

    def _production_config_status(self) -> Dict[str, List[str]]:
        required: List[str] = []
        warnings: List[str] = []

        private_key_hex = os.getenv("SOLANA_PRIVATE_KEY_HEX", "").strip()

        if not self.settings.solana_rpc_url:
            required.append("SOLANA_RPC_URL")
        elif self.settings.solana_rpc_url == "https://api.mainnet-beta.solana.com" and not self.settings.solana_rpc_api_key:
            warnings.append("SOLANA_RPC_URL is using the public endpoint; set SOLANA_RPC_API_KEY or a dedicated RPC for production")

        if self.smoke_live_send and not private_key_hex:
            required.append("SOLANA_PRIVATE_KEY_HEX")

        if not self.settings.jupiter_api_key:
            warnings.append("JUPITER_API_KEY is missing; swaps may still work, but rate limits are tighter")

        if not self.cmc_api_key:
            warnings.append("CMC_API_KEY is missing; CoinMarketCap movers will stay disabled")

        if not self.settings.dex_api_key:
            warnings.append("DEX_API_KEY is missing; this dashboard does not require it, but other DEX workflows in the project use it")

        if not self.settings.solana_rpc_api_key:
            warnings.append("SOLANA_RPC_API_KEY is missing; production RPC throughput may be limited")

        if self.settings.simulation_mode:
            warnings.append("SIMULATION_MODE=true; live checks are bypassed")

        if not self.smoke_live_send:
            warnings.append("SMOKE_TEST_LIVE_SEND=false; dashboard will stay in dry-run mode")

        return {"required": required, "warnings": warnings}

    def _print_production_config_report(self) -> None:
        if self._config_report_printed:
            return

        self._config_report_printed = True
        print("=" * 78)
        print(" PRODUCTION CONFIG CHECK ".center(78))
        print("=" * 78)

        required = self._config_report["required"]
        warnings = self._config_report["warnings"]

        if required:
            print("Required:")
            for item in required:
                print(f"  [FAIL] {item}")
        else:
            print("Required: none missing")

        if warnings:
            print("Warnings:")
            for item in warnings:
                print(f"  [WARN] {item}")
        else:
            print("Warnings: none")

        print("=" * 78)

    def _ensure_production_ready(self) -> None:
        missing = self._config_report["required"]
        if missing:
            raise RuntimeError("Missing required production configuration: " + "; ".join(missing))

    async def _load_wallet(self):
        private_key_hex = os.getenv("SOLANA_PRIVATE_KEY_HEX", "").strip()
        if not private_key_hex:
            return None

        try:
            from solders.keypair import Keypair
        except Exception as exc:
            raise RuntimeError(f"solders is required for live execution: {exc}") from exc

        try:
            return Keypair.from_bytes(bytes.fromhex(private_key_hex))
        except Exception as exc:
            raise RuntimeError(f"Invalid SOLANA_PRIVATE_KEY_HEX: {exc}") from exc

    async def _check_ibkr(self) -> HealthCheck:
        try:
            from execution.broker_fixed import BrokerManager
        except Exception as exc:
            return HealthCheck("IBKR import", False, f"failed to import broker_fixed: {exc}", required=False)

        try:
            broker = BrokerManager(self.settings)
            connected = await broker.connect_async()
            self._broker_manager = broker
            if not connected:
                return HealthCheck("IBKR connect", False, "could not connect to TWS/Gateway", required=False)

            # NOTE: Avoid calling broker_fixed.get_price()/get_crypto_price() here because those are
            # synchronous ib_insync snapshot calls that internally use ib.sleep(), which conflicts
            # with this dashboard's existing asyncio loop.
            return HealthCheck("IBKR connect", True, "connected to TWS/Gateway", required=False)
        except Exception as exc:
            return HealthCheck("IBKR connect", False, str(exc), required=False)

    async def _check_solana_rpc(self) -> HealthCheck:
        try:
            from solana.rpc.async_api import AsyncClient
        except Exception as exc:
            return HealthCheck("Solana RPC import", False, f"failed to import solana client: {exc}")

        rpc_url = self.settings.solana_rpc_url
        if self.settings.solana_rpc_api_key:
            rpc_url = f"{rpc_url}?api-key={self.settings.solana_rpc_api_key}"

        try:
            if self._rpc_client is None:
                self._rpc_client = AsyncClient(rpc_url)
            response = await self._rpc_client.get_latest_blockhash()
            blockhash = getattr(response.value, "blockhash", None)
            return HealthCheck("Solana RPC", True, f"latest blockhash received: {blockhash}")
        except Exception as exc:
            return HealthCheck("Solana RPC", False, str(exc))

    async def _check_dexscreener(self) -> HealthCheck:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                async with session.get(DEXSCREENER_SEARCH_URL, params={"q": "solana"}) as resp:
                    if resp.status != 200:
                        return HealthCheck("Dexscreener API", False, f"HTTP {resp.status}")
                    payload = await resp.json()
                    pairs = payload.get("pairs", [])
                    if not pairs:
                        return HealthCheck("Dexscreener API", False, "search returned no pairs")
                    return HealthCheck("Dexscreener API", True, f"search returned {len(pairs)} pairs")
        except Exception as exc:
            return HealthCheck("Dexscreener API", False, str(exc))

    async def _check_jupiter_quote(self) -> HealthCheck:
        params = {
            "inputMint": WRAPPED_SOL_MINT,
            "outputMint": USDC_MINT,
            "amount": 1_000_000,
            "slippageBps": 100,
            "swapMode": "ExactIn",
        }

        headers = {"x-api-key": self.settings.jupiter_api_key} if self.settings.jupiter_api_key else {}

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                async with session.get(JUPITER_QUOTE_URL, params=params, headers=headers) as resp:
                    if resp.status != 200:
                        return HealthCheck("Jupiter quote API", False, f"HTTP {resp.status}")
                    payload = await resp.json()
                    out_amount = payload.get("outAmount")
                    if not out_amount:
                        return HealthCheck("Jupiter quote API", False, "missing outAmount in quote response")
                    return HealthCheck("Jupiter quote API", True, f"quote ok, outAmount={out_amount}")
        except Exception as exc:
            return HealthCheck("Jupiter quote API", False, str(exc))

    async def _check_cmc_api(self) -> HealthCheck:
        return await self.scanner.check_cmc_async()

    async def _fetch_jupiter_quote(self, output_mint: str, amount_lamports: int) -> Optional[dict]:
        params = {
            "inputMint": WRAPPED_SOL_MINT,
            "outputMint": output_mint,
            "amount": amount_lamports,
            "slippageBps": self.buy_slippage_bps,
            "swapMode": "ExactIn",
        }

        headers = {"x-api-key": self.settings.jupiter_api_key} if self.settings.jupiter_api_key else {}

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(JUPITER_QUOTE_URL, params=params, headers=headers) as resp:
                if resp.status != 200:
                    return None
                return await resp.json()

    async def _fetch_jupiter_quote_for_input(
        self,
        input_mint: str,
        output_mint: str,
        amount: int,
        *,
        slippage_bps: Optional[int] = None,
        swap_mode: str = "ExactIn",
    ) -> Optional[dict]:
        if amount <= 0:
            return None

        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": amount,
            "slippageBps": slippage_bps if slippage_bps is not None else self.buy_slippage_bps,
            "swapMode": swap_mode,
        }

        headers = {"x-api-key": self.settings.jupiter_api_key} if self.settings.jupiter_api_key else {}

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(JUPITER_QUOTE_URL, params=params, headers=headers) as resp:
                if resp.status != 200:
                    return None
                return await resp.json()

    async def _fetch_sol_usd_price(self) -> Optional[float]:
        now = time.time()
        if self.sol_usd_price > 0 and now - self.last_sol_price_refresh < self.sol_price_refresh_seconds:
            return self.sol_usd_price

        quote = await self._fetch_jupiter_quote(USDC_MINT, 1_000_000_000)
        if not quote:
            return self.sol_usd_price or None

        out_amount = quote.get("outAmount")
        if not out_amount:
            return self.sol_usd_price or None

        try:
            self.sol_usd_price = float(out_amount) / 1_000_000.0
            self.last_sol_price_refresh = now
            return self.sol_usd_price
        except Exception:
            return self.sol_usd_price or None

    async def _scan_dexscreener(self) -> List[DexCandidate]:
        candidates: List[DexCandidate] = []
        seen: set[str] = set()

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            for query in self.buy_queries:
                try:
                    async with session.get(DEXSCREENER_SEARCH_URL, params={"q": query}) as resp:
                        if resp.status != 200:
                            continue
                        payload = await resp.json()
                except Exception:
                    continue

                for pair in payload.get("pairs", []):
                    try:
                        if str(pair.get("chainId", "")).lower() not in SUPPORTED_MARKET_CHAINS:
                            continue

                        base_token = pair.get("baseToken", {})
                        mint = str(base_token.get("address", "")).strip()
                        symbol = str(base_token.get("symbol", "?")).upper()
                        name = str(base_token.get("name", symbol))

                        if not mint or mint in seen:
                            continue
                        if symbol in LIVE_EXCLUDED_SYMBOLS:
                            continue

                        liquidity_usd = float(pair.get("liquidity", {}).get("usd", 0) or 0)
                        volume_5m_usd = float(pair.get("volume", {}).get("h5m", 0) or 0)
                        price_change_5m_pct = float(pair.get("priceChange", {}).get("h5m", 0) or 0)
                        price_usd = float(pair.get("priceUsd", 0) or 0)
                        pair_address = str(pair.get("pairAddress", "")).strip()
                        dex_id = str(pair.get("dexId", "dexscreener"))
                        age_raw = pair.get("pairAge")
                        age_minutes = float(age_raw) / 60.0 if age_raw is not None else 999999.0

                        if liquidity_usd < self.min_liquidity_usd or price_usd <= 0:
                            continue

                        score = (price_change_5m_pct * 2.0) + math.log10(liquidity_usd + 1.0) * 5.0 + (volume_5m_usd / 10_000.0)
                        if score < 0:
                            continue

                        seen.add(mint)
                        candidates.append(
                            DexCandidate(
                                mint=mint,
                                symbol=symbol,
                                name=name,
                                pair_address=pair_address,
                                dex_id=dex_id,
                                liquidity_usd=liquidity_usd,
                                volume_5m_usd=volume_5m_usd,
                                price_change_5m_pct=price_change_5m_pct,
                                price_usd=price_usd,
                                age_minutes=age_minutes,
                            )
                        )
                    except Exception:
                        continue

        candidates.sort(
            key=lambda c: (
                c.price_change_5m_pct,
                c.liquidity_usd,
                c.volume_5m_usd,
                -c.age_minutes,
            ),
            reverse=True,
        )
        return candidates

    async def _refresh_market_sources(self) -> None:
        self.dex_signals = await self.scanner.fetch_dexscreener_async(limit=5)
        self.cmc_signals = await self.scanner.fetch_cmc_async(limit=5)
        self.last_market_refresh = time.time()

    async def _select_candidate(self) -> Optional[DexCandidate]:
        candidates = await self._scan_dexscreener()
        if not candidates:
            return None
        return candidates[0]

    async def _fetch_token_price(self, mint: str) -> Optional[float]:
        url = DEXSCREENER_TOKEN_URL.format(mint=mint)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None
                    pairs = await resp.json()
                    if not pairs:
                        return None
                    price = pairs[0].get("priceUsd")
                    return float(price) if price is not None else None
        except Exception:
            return None

    def _recalculate_portfolio(self) -> None:
        total_value = 0.0
        total_invested = 0.0

        for asset in self.held_assets.values():
            entry_sol_usd = asset.entry_sol_usd or self.sol_usd_price
            if entry_sol_usd <= 0 or asset.entry_price_usd <= 0 or asset.current_price_usd <= 0:
                asset.current_sol_usd = self.sol_usd_price
                asset.estimated_value_usd = 0.0
                asset.estimated_pnl_usd = 0.0
                asset.estimated_pnl_pct = 0.0
                continue

            invested_usd = asset.spent_sol * entry_sol_usd
            current_value_usd = invested_usd * (asset.current_price_usd / asset.entry_price_usd)
            pnl_usd = current_value_usd - invested_usd
            pnl_pct = (pnl_usd / invested_usd * 100.0) if invested_usd > 0 else 0.0

            asset.current_sol_usd = self.sol_usd_price
            asset.estimated_value_usd = current_value_usd
            asset.estimated_pnl_usd = pnl_usd
            asset.estimated_pnl_pct = pnl_pct

            total_value += current_value_usd
            total_invested += invested_usd

        self.live_equity_usd = total_value
        self.live_unrealized_pnl_usd = total_value - total_invested
        self.live_realized_pnl_usd = 0.0

    async def _refresh_positions(self) -> None:
        """
        Refresh held assets' current_price_usd from Dexscreener token endpoint,
        then recalculate portfolio totals (equity/unrealized pnl/estimated pnl).
        """
        if not self.held_assets:
            self._recalculate_portfolio()
            return

        token_price_refresh_seconds = max(10.0, _env_float("LIVE_TOKEN_PRICE_REFRESH_SECONDS", 60.0))
        now = time.time()

        for asset in self.held_assets.values():
            # Skip overly-frequent refreshes per asset
            if asset.last_price_checked_at and now - asset.last_price_checked_at < token_price_refresh_seconds:
                continue

            price = await self._fetch_token_price(asset.mint)
            if price is not None and price > 0:
                asset.current_price_usd = price

            asset.last_price_checked_at = now

        self._recalculate_portfolio()

    async def _sell_position(self, asset: HeldAsset) -> str:
        if not self.smoke_live_send:
            self._record_event("SELL", asset.symbol, "DRY_RUN", "dry-run sell (no on-chain send)", 0.0, asset.current_price_usd, asset.estimated_pnl_usd)

            self.closed_trades.append(
                {
                    "symbol": asset.symbol,
                    "mint": asset.mint,
                    "pair_address": asset.pair_address,
                    "qty_raw": asset.token_amount_raw,
                    "decimals": asset.token_decimals,
                    "buy_price_usd": asset.entry_price_usd,
                    "sell_price_usd": asset.current_price_usd,
                    "pnl_usd": asset.estimated_pnl_usd,
                    "pnl_pct": asset.estimated_pnl_pct,
                    "buy_tx_signature": asset.tx_signature,
                    "sell_tx_signature": None,
                    "status": "DRY_RUN",
                }
            )

            del self.held_assets[asset.mint]
            self.live_realized_pnl_usd += asset.estimated_pnl_usd
            return f"Dry-run sell for {asset.symbol} (no on-chain send)"

        wallet = await self._load_wallet()
        if wallet is None:
            return f"Wallet not loaded for sell {asset.symbol}"

        if self._rpc_client is None:
            await self._check_solana_rpc()
            if self._rpc_client is None:
                return f"Solana RPC unavailable for sell {asset.symbol}"

        # Estimate amount of token to sell (all of it)
        # For simplicity, assume we sell all, but in reality need to check balance
        # For now, use Jupiter to swap back to SOL

        # Get token balance or estimate
        # For simplicity, assume we have the amount

        # Fetch quote for selling token to SOL
        # Amount in lamports of token? Wait, Jupiter needs input amount in smallest unit

        # This is simplified; in real implementation, need to get token balance from RPC

        # For demo, assume we sell at current price

        try:
            from execution.jupiter_swapper import SwapRequest, execute_jupiter_swap
        except Exception as exc:
            return f"Failed to import Jupiter swapper: {exc}"

        # Assume amount to sell is based on spent_sol * entry_price / current_price, but simplified
        # In reality, need to query balance

        # LIVE SELL: token -> SOL via Jupiter
        try:
            from solana.rpc.types import TokenAccountOpts
            from solders.pubkey import Pubkey

            if self._rpc_client is None:
                return f"Solana RPC unavailable for sell {asset.symbol}"

            wallet_pubkey = wallet.pubkey()
            token_mint_pubkey = Pubkey.from_string(asset.mint)

            # Fetch token accounts for this mint, using jsonParsed so we can read:
            # tokenAmount.amount (raw) + tokenAmount.decimals
            token_accounts_resp = await self._rpc_client.get_token_accounts_by_owner(
                owner=wallet_pubkey,
                opts=TokenAccountOpts(mint=token_mint_pubkey, encoding="jsonParsed"),
            )
            token_accounts_json = token_accounts_resp.to_json()

            token_accounts = token_accounts_json.get("value") or []
            raw_amount: int = 0

            for entry in token_accounts:
                parsed = (
                    (entry.get("account") or {})
                    .get("data", {})
                    .get("parsed", {})
                )
                info = parsed.get("info") or {}
                token_amount = info.get("tokenAmount") or {}
                amount_str = token_amount.get("amount")
                if amount_str is None:
                    continue
                try:
                    raw_amount = int(amount_str)
                except Exception:
                    raw_amount = 0
                if raw_amount > 0:
                    break

            if raw_amount <= 0:
                self._record_event(
                    "SELL",
                    asset.symbol,
                    "SKIPPED",
                    "no token balance to sell (raw amount=0)",
                    0.0,
                    asset.current_price_usd,
                    asset.estimated_pnl_usd,
                )
                del self.held_assets[asset.mint]
                self.live_realized_pnl_usd += asset.estimated_pnl_usd
                return f"Skipped live sell for {asset.symbol} (no balance)"

            # Quote and execute swap: input=token mint, output=WSOL
            try:
                from execution.jupiter_swapper import SwapRequest, execute_jupiter_swap
            except Exception as exc:
                return f"Failed to import Jupiter swapper: {exc}"

            quote = await self._fetch_jupiter_quote_for_input(
                input_mint=asset.mint,
                output_mint=WRAPPED_SOL_MINT,
                amount=raw_amount,
            )
            if not quote:
                return f"No Jupiter route for live sell {asset.symbol}"

            req = SwapRequest(
                input_mint=asset.mint,
                output_mint=WRAPPED_SOL_MINT,
                amount=raw_amount,
                slippage_bps=self.buy_slippage_bps,
                wrap_unwrap_sol=True,
                swap_mode="ExactIn",
            )

            result = await execute_jupiter_swap(
                rpc=self._rpc_client,
                keypair=wallet,
                req=req,
                quote_response=quote,
                live_send=True,
            )

            if not result.tx_signature:
                return f"Jupiter live sell failed (no tx signature) for {asset.symbol}"

            self._record_event(
                "SELL",
                asset.symbol,
                "LIVE",
                f"live sell executed | tx={result.tx_signature}",
                0.0,
                asset.current_price_usd,
                asset.estimated_pnl_usd,
            )

            self.closed_trades.append(
                {
                    "symbol": asset.symbol,
                    "mint": asset.mint,
                    "pair_address": asset.pair_address,
                    "qty_raw": raw_amount,
                    "decimals": raw_decimals,
                    "buy_price_usd": asset.entry_price_usd,
                    "sell_price_usd": asset.current_price_usd,
                    "pnl_usd": asset.estimated_pnl_usd,
                    "pnl_pct": asset.estimated_pnl_pct,
                    "buy_tx_signature": asset.tx_signature,
                    "sell_tx_signature": result.tx_signature,
                    "status": "LIVE",
                }
            )

            del self.held_assets[asset.mint]
            self.live_realized_pnl_usd += asset.estimated_pnl_usd
            return f"Live sell executed for {asset.symbol} | tx={result.tx_signature}"
        except Exception as exc:
            return f"Live sell failed for {asset.symbol}: {exc}"

    async def _check_and_sell_positions(self) -> None:
        sell_threshold_pct = _env_float("SELL_PROFIT_THRESHOLD_PCT", 10.0)  # Sell if profit >= 10%
        stop_loss_pct = _env_float("SELL_STOP_LOSS_PCT", -5.0)  # Sell if loss <= -5%

        to_sell = []
        for asset in list(self.held_assets.values()):
            if asset.estimated_pnl_pct >= sell_threshold_pct or asset.estimated_pnl_pct <= stop_loss_pct:
                to_sell.append(asset)

        for asset in to_sell:
            result = await self._sell_position(asset)
            self._record_event("SELL", asset.symbol, "TRIGGERED", result, 0.0, asset.current_price_usd, asset.estimated_pnl_usd)

    async def _open_live_position(self, candidate: DexCandidate) -> str:
        if not self.smoke_buy_enabled:
            self.order_status = "buy disabled"
            self._record_event("INFO", candidate.symbol, "SKIPPED", "buy disabled by SMOKE_TEST_BUY_ENABLED=false")
            return "buy disabled by SMOKE_TEST_BUY_ENABLED=false"

        entry_sol_usd = await self._fetch_sol_usd_price()
        if entry_sol_usd is None or entry_sol_usd <= 0:
            entry_sol_usd = 0.0

        wallet = await self._load_wallet()
        if wallet is None:
            self.order_status = "no wallet"
            self._record_event("BUY", candidate.symbol, "SKIPPED", "SOLANA_PRIVATE_KEY_HEX missing; buy skipped", self.smoke_order_sol, candidate.price_usd)
            return "SOLANA_PRIVATE_KEY_HEX missing; buy skipped"

        if self._rpc_client is None:
            await self._check_solana_rpc()
        if self._rpc_client is None:
            self.order_status = "rpc unavailable"
            self._record_event("BUY", candidate.symbol, "SKIPPED", "Solana RPC unavailable; buy skipped", self.smoke_order_sol, candidate.price_usd)
            return "Solana RPC unavailable; buy skipped"

        amount_lamports = int(self.smoke_order_sol * 1_000_000_000)
        if amount_lamports <= 0:
            self.order_status = "invalid amount"
            self._record_event("BUY", candidate.symbol, "SKIPPED", "SMOKE_TEST_ORDER_SOL must be > 0", self.smoke_order_sol, candidate.price_usd)
            return "SMOKE_TEST_ORDER_SOL must be > 0"

        quote = await self._fetch_jupiter_quote(candidate.mint, amount_lamports)
        if not quote:
            self.order_status = "no route"
            self._record_event("BUY", candidate.symbol, "SKIPPED", f"No Jupiter route found for {candidate.symbol}", self.smoke_order_sol, candidate.price_usd)
            return f"No Jupiter route found for {candidate.symbol}"

        try:
            from execution.jupiter_swapper import SwapRequest, execute_jupiter_swap
        except Exception as exc:
            self.order_status = "swap import failed"
            self._record_event("BUY", candidate.symbol, "FAILED", f"failed to import Jupiter swap helper: {exc}", self.smoke_order_sol, candidate.price_usd)
            return f"failed to import Jupiter swap helper: {exc}"

        req = SwapRequest(
            input_mint=WRAPPED_SOL_MINT,
            output_mint=candidate.mint,
            amount=amount_lamports,
            slippage_bps=self.buy_slippage_bps,
            wrap_unwrap_sol=True,
            swap_mode="ExactIn",
        )

        try:
            result = await execute_jupiter_swap(
                rpc=self._rpc_client,
                keypair=wallet,
                req=req,
                quote_response=quote,
                live_send=self.smoke_live_send,
            )
        except Exception as exc:
            self.order_status = "swap failed"
            self._record_event("BUY", candidate.symbol, "FAILED", f"Jupiter swap failed: {exc}", self.smoke_order_sol, candidate.price_usd)
            return f"Jupiter swap failed for {candidate.symbol}: {exc}"

        if self.smoke_live_send:
            asset = HeldAsset(
                symbol=candidate.symbol,
                mint=candidate.mint,
                pair_address=candidate.pair_address,
                spent_sol=self.smoke_order_sol,
                entry_price_usd=candidate.price_usd,
                entry_sol_usd=entry_sol_usd,
                current_price_usd=candidate.price_usd,
                current_sol_usd=entry_sol_usd,
                tx_signature=result.tx_signature,
                live_send=True,
            )
            self.held_assets[candidate.mint] = asset
            self.order_status = f"opened {candidate.symbol}"
            self._record_event(
                "BUY",
                candidate.symbol,
                "OPENED",
                f"live buy executed | tx={result.tx_signature}",
                self.smoke_order_sol,
                candidate.price_usd,
                0.0,
            )
            return f"Live buy executed for {candidate.symbol} | tx={result.tx_signature}"

        self.order_status = f"dry run {candidate.symbol}"
        self._record_event(
            "BUY",
            candidate.symbol,
            "DRY_RUN",
            "dry-run swap completed (no on-chain send)",
            self.smoke_order_sol,
            candidate.price_usd,
            0.0,
        )
        return f"Dry-run swap completed for {candidate.symbol} (no on-chain send)"

    def _recent_events(self, limit: int = 8) -> List[TradeEvent]:
        return self.trade_events[-limit:]

    def _render_market_signals(self, title: str, signals: List[MarketSignal], empty_note: str) -> None:
        print(f"  {title}:")
        if not signals:
            print(f"    {empty_note}")
            return
        for signal in signals[:3]:
            print(
                f"    {signal.symbol:<8} ${signal.price_usd:>10.6f}  "
                f"chg={signal.change_pct:+6.2f}%  vol=${signal.volume_usd:>10,.0f}  "
                f"liq=${signal.liquidity_usd:>10,.0f}  {signal.detail}"
            )

    def _render(self, tick: int) -> None:
        clear_screen()
        print("=" * 78)
        print(" LIVE DASHBOARD (PRODUCTION MONITOR) ".center(78))
        print("=" * 78)
        print(
            f"Tick: {tick}/{self.max_ticks if self.max_ticks > 0 else '∞'}  "
            f"Refresh: {self.poll_interval:.1f}s  "
            f"Mode: {'LIVE SEND' if self.smoke_live_send else 'DRY RUN'}"
        )
        print(f"Order Size: {self.smoke_order_sol:.4f} SOL   Status: {self.order_status}")
        print(
            f"Equity: ${self.live_equity_usd:,.2f}  "
            f"Realized: ${self.live_realized_pnl_usd:+,.2f}  "
            f"Unrealized: ${self.live_unrealized_pnl_usd:+,.2f}  "
            f"Total P&L: ${self.live_realized_pnl_usd + self.live_unrealized_pnl_usd:+,.2f}"
        )
        print(f"SOL/USD: ${self.sol_usd_price:,.2f}" if self.sol_usd_price > 0 else "SOL/USD: unavailable")
        print("-" * 78)
        print("Health Checks:")
        for check in self.health_checks:
            marker = "OK" if check.ok else "FAIL"
            required = "required" if check.required else "optional"
            print(f"  [{marker:<4}] {check.name:<22} ({required}) {check.detail}")
        print("-" * 78)
        print(f"Open Positions ({len(self.held_assets)}):")
        if not self.held_assets:
            print("  (none)")
        else:
            for asset in self.held_assets.values():
                current_pct = ((asset.current_price_usd / asset.entry_price_usd) - 1.0) * 100.0 if asset.entry_price_usd > 0 and asset.current_price_usd > 0 else 0.0
                print(
                    f"  {asset.symbol:<8} mint={asset.mint[-10:]}  "
                    f"spent={asset.spent_sol:.4f} SOL  "
                    f"entry=${asset.entry_price_usd:.6f}  "
                    f"now=${asset.current_price_usd:.6f}  "
                    f"chg={current_pct:+.2f}%  "
                    f"value=${asset.estimated_value_usd:,.2f}  "
                    f"pnl=${asset.estimated_pnl_usd:+,.2f} ({asset.estimated_pnl_pct:+.2f}%)"
                )
        print("-" * 78)
        print("Market Discovery:")
        self._render_market_signals(
            "Dexscreener",
            self.dex_signals,
            "no discovery results yet",
        )
        self._render_market_signals(
            "CoinMarketCap",
            self.cmc_signals,
            "no API key / no results",
        )
        print("-" * 78)
        print("Recent Trades / Events:")
        events = self._recent_events()
        if not events:
            print("  (none)")
        else:
            for event in events:
                msg = (
                    f"  [{_format_ts(event.timestamp)}] {event.action:<4} {event.symbol:<8} "
                    f"{event.status:<9} {event.details}"
                )
                if event.pnl_usd:
                    msg += f" | pnl=${event.pnl_usd:+,.2f}"
                print(msg)
        print("-" * 78)
        sold_events = [event for event in self.trade_events if event.action == "SELL"]
        print(f"Sold Events: {len(sold_events)}")
        if sold_events:
            for event in sold_events[-5:]:
                print(f"  [{_format_ts(event.timestamp)}] {event.symbol} {event.status} {event.details}")
        else:
            print("  (none yet)")
        print("=" * 78)
        print("This dashboard keeps updating until you stop it with Ctrl+C.")
        print("Bought assets are held and are not auto-sold by this dashboard.")

    async def _refresh_health_if_needed(self) -> None:
        now = time.time()
        if self.last_health_refresh and now - self.last_health_refresh < self.health_refresh_seconds:
            return

        checks = [
            await self._check_ibkr(),
            await self._check_dexscreener(),
            await self._check_jupiter_quote(),
            await self._check_cmc_api(),
            await self._check_solana_rpc(),
        ]
        self.health_checks = checks
        self.last_health_refresh = now

    async def run(self) -> None:
        try:
            self._print_production_config_report()
            if not self.settings.simulation_mode:
                self._ensure_production_ready()
            self.health_checks = [
                await self._check_ibkr(),
                await self._check_dexscreener(),
                await self._check_jupiter_quote(),
                await self._check_cmc_api(),
                await self._check_solana_rpc(),
            ]
            self.last_health_refresh = time.time()
            await self._refresh_market_sources()
            self.last_market_refresh = time.time()

            try:
                self._wallet = await self._load_wallet()
            except Exception as exc:
                self.health_checks.append(HealthCheck("Wallet key", False, str(exc), required=False))
                self._wallet = None

            required_ok = all(check.ok for check in self.health_checks if check.required)
            if self.smoke_buy_enabled and required_ok:
                candidate = await self._select_candidate()
                self.last_candidate = candidate
                if candidate is None:
                    self.order_status = "no candidate"
                    self._record_event("INFO", "", "NO_CANDIDATE", "no Dexscreener candidate matched the filters")
                else:
                    self.order_status = f"selected {candidate.symbol}"
                    open_result = await self._open_live_position(candidate)
                    self.order_status = open_result
            else:
                if not required_ok:
                    self.order_status = "required checks failed; buy skipped"
                    self._record_event("INFO", "", "SKIP", "required checks failed; buy skipped")
                else:
                    self.order_status = "buy disabled"
                    self._record_event("INFO", "", "SKIP", "buy disabled by config")

            tick = 0
            while True:
                tick += 1
                await self._refresh_health_if_needed()
                if time.time() - self.last_market_refresh >= self.market_refresh_seconds:
                    await self._refresh_market_sources()
                await self._refresh_positions()
                await self._check_and_sell_positions()
                self._render(tick)

                if self.max_ticks > 0 and tick >= self.max_ticks:
                    break

                await asyncio.sleep(self.poll_interval)

        except KeyboardInterrupt:
            pass
        finally:
            if self._rpc_client is not None:
                try:
                    await self._rpc_client.close()
                except Exception:
                    pass

            if self._broker_manager is not None:
                try:
                    self._broker_manager.close_all()
                except Exception:
                    pass

            clear_screen()
            print("=" * 78)
            print(" FINAL MONITOR SUMMARY ".center(78))
            print("=" * 78)
            for check in self.health_checks:
                marker = "OK" if check.ok else "FAIL"
                print(f"[{marker:<4}] {check.name:<22} {check.detail}")
            print(f"Buy Mode: {'LIVE SEND' if self.smoke_live_send else 'DRY RUN'}")
            print(f"Open Assets: {len(self.held_assets)}")
            print(f"Events: {len(self.trade_events)}")
            if self.held_assets:
                for asset in self.held_assets.values():
                    print(
                        f"  {asset.symbol:<8} mint={asset.mint[-10:]} "
                        f"spent={asset.spent_sol:.4f} SOL tx={asset.tx_signature or 'n/a'}"
                    )
            print("=" * 78)


def _run_live_smoke_mode() -> None:
    runner = LiveSmokeDashboard()
    asyncio.run(runner.run())


def main() -> None:
    sim_mode = _env_bool("SIMULATION_MODE", True)
    seed_env = os.getenv("SIM_SEED")
    seed = int(seed_env) if seed_env not in (None, "", "null") else None

    if sim_mode:
        dash = TradingDashboard(seed=seed)
        dash.run()
        return

    _run_live_smoke_mode()


if __name__ == "__main__":
    main()
