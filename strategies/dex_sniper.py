#!/usr/bin/env python3
"""
Dex Momentum Sniper Strategy
=============================
Buys coins from DEXes (Dexscreener/Birdeye) that are pumping fast,
sells when in profit, uses perpetual/futures for leverage.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Optional

import aiohttp

from config.settings import Settings
from risk.risk_manager import RiskManager

try:
    from solana.rpc.async_api import AsyncClient
    from solders.keypair import Keypair
except Exception:  # pragma: no cover - optional in paper-only mode
    AsyncClient = None  # type: ignore[assignment]
    Keypair = None  # type: ignore[assignment]

logger = logging.getLogger("strategy.dex_momentum")

WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"
JUPITER_API_KEY = os.getenv("JUPITER_API_KEY", "").strip()
JUPITER_HEADERS = {"x-api-key": JUPITER_API_KEY} if JUPITER_API_KEY else {}
LIVE_EXCLUDED_SYMBOLS = {"SOL", "USDC", "USDT", "USDS", "USDH", "WSOL"}


@dataclass
class MomentumCoin:
    """A coin with momentum metrics."""

    address: str
    symbol: str
    name: str
    pair_address: str
    dex: str
    liquidity_usd: float
    volume_5m: float
    volume_change_pct: float
    price_usd: float
    price_change_5m_pct: float
    txns_5m: int
    age_minutes: float
    trend_2m_pct: float = 0.0
    mint_authority: str = ""
    is_mutable: bool = True


@dataclass
class Position:
    """Active trading position."""

    address: str
    symbol: str
    entry_price: float
    amount_sol: float
    entry_time: float
    entry_block: int = 0
    take_profit_pct: float = 0.50
    stop_loss_pct: float = 0.15
    leverage: int = 1
    token_amount_raw: int = 0
    token_mint: str = ""
    last_price: float = 0.0

    def get_current_pnl(self, current_price: float) -> float:
        return (current_price / self.entry_price - 1.0) * self.leverage

    def should_take_profit(self, current_price: float) -> bool:
        return self.get_current_pnl(current_price) >= self.take_profit_pct

    def should_stop_loss(self, current_price: float) -> bool:
        return self.get_current_pnl(current_price) <= -self.stop_loss_pct


class DexMomentumStrategy:
    """Momentum-based DEX sniper with paper and live swap support."""

    def __init__(self, settings: Settings):
        self.name = "DexMomentum"
        self.settings = settings

        # === SCANNING CONFIG ===
        self.scan_interval = 10  # seconds
        self.max_candidates = 10
        if self.settings.jupiter_live_enabled:
            self.min_liquidity = 100.0
            self.min_volume_5m = 0.0
            self.min_price_change = -100.0
            self.max_age_min = 24 * 60
        else:
            self.min_liquidity = self.settings.dex_min_liquidity
            self.min_volume_5m = 3000
            self.min_price_change = self.settings.dex_min_price_change
            self.max_age_min = 30

        # === TRADING CONFIG ===
        self.position_size_pct = self.settings.dex_position_size_pct
        self.max_positions = self.settings.dex_max_positions
        self.leverage = self.settings.dex_leverage
        self.min_trend_window_sec = 120
        self.min_take_profit_pct = 0.15
        self.max_take_profit_pct = 1.0
        self.paper_take_profit_pct = max(
            self.min_take_profit_pct,
            min(float(self.settings.dex_take_profit_pct), self.max_take_profit_pct),
        )
        self.default_tp = 0.0 if self.settings.jupiter_live_enabled else self.paper_take_profit_pct
        self.default_sl = self.settings.dex_stop_loss_pct
        self.live_order_size_sol = float(getattr(self.settings, "dex_live_order_sol", 0.25))
        self.always_have_position = self.settings.dex_always_in_position
        self.rebalance_threshold = 0.30
        self.risk_manager = RiskManager(settings)
        self.risk_manager.set_stop_loss(self.settings.initial_capital, self.settings.stop_loss_pct)

        # === STATE ===
        self.positions: Dict[str, Position] = {}
        self.price_history: Dict[str, deque] = {}
        self.scan_price_history: Dict[str, deque] = {}
        self.blocked_tokens: set[str] = set()
        self.dex_api = "https://api.dexscreener.com/latest/dex/tokens"
        self.active = False
        self.last_scan = 0.0
        self.total_pnl = 0.0
        self.closed_positions = 0

        # === LIVE EXECUTION ===
        self.rpc_url = self.settings.solana_rpc_url
        if self.settings.solana_rpc_api_key:
            self.rpc_url = f"{self.settings.solana_rpc_url}?api-key={self.settings.solana_rpc_api_key}"

        self.wallet = None
        self.solana_client = None
        if self.settings.jupiter_live_enabled:
            private_key_hex = os.getenv("SOLANA_PRIVATE_KEY_HEX", "").strip()
            if not private_key_hex:
                raise RuntimeError("SOLANA_PRIVATE_KEY_HEX is required for live execution.")
            if AsyncClient is None or Keypair is None:
                raise RuntimeError("solana/solders dependencies are required for live execution.")

            try:
                private_key_bytes = bytes.fromhex(private_key_hex)
                self.wallet = Keypair.from_bytes(private_key_bytes)
            except Exception as exc:
                raise RuntimeError(f"Invalid SOLANA_PRIVATE_KEY_HEX: {exc}") from exc

            self.solana_client = AsyncClient(self.rpc_url)

    async def initialize(self):
        logger.info(
            "Dex Momentum initialized | min_liq=$%.0f min_change=%.0f%% leverage=%dx mode=%s",
            self.min_liquidity,
            self.min_price_change,
            self.leverage,
            "LIVE" if self.settings.jupiter_live_enabled else "PAPER",
        )
        if self.wallet is not None:
            logger.info("Wallet pubkey: %s", self.wallet.pubkey())
        self.active = True

    def is_active(self) -> bool:
        return self.active

    async def _liquidate_all_positions(self, reason: str) -> None:
        """Close every open position before rotating into a new candidate."""
        for position in list(self.positions.values()):
            current_price = await self.get_token_price(position.address)
            if current_price is None:
                current_price = position.last_price or position.entry_price
            await self.execute_sell(position, current_price, reason, rebalance_after=False)

    def _get_mock_candidates(self) -> List[MomentumCoin]:
        """Fallback mock candidates so the paper bot can always exercise its loop."""
        mock_symbols = ["SOL", "BONK", "WIF", "JUP", "PYTH"]
        candidates: List[MomentumCoin] = []
        for index, symbol in enumerate(mock_symbols[:3]):
            base_price = 0.1 + index * 0.25
            candidates.append(
                MomentumCoin(
                    address=f"MOCK_{symbol}_{index}",
                    symbol=symbol,
                    name=f"Mock {symbol}",
                    pair_address=f"MOCK_PAIR_{symbol}",
                    dex="mock",
                    liquidity_usd=25000 + index * 5000,
                    volume_5m=5000 + index * 1500,
                    volume_change_pct=15.0 + index * 5.0,
                    price_usd=base_price,
                    price_change_5m_pct=10.0 + index * 3.0,
                    txns_5m=50 + index * 10,
                    age_minutes=2.0 + index,
                    trend_2m_pct=10.0 + index * 2.0,
                )
            )
        logger.info("Using %d mock candidates for paper trading fallback.", len(candidates))
        return candidates

    def _get_current_account_value(self) -> float:
        """Estimate current account equity from realized and unrealized PnL."""
        summary = self.get_paper_pnl_summary()
        return float(summary["equity"])

    def _record_scan_price(self, address: str, price: float) -> None:
        observations = self.scan_price_history.setdefault(address, deque(maxlen=36))
        observations.append((time.time(), price))

    def _trend_over_window_pct(self, address: str) -> Optional[float]:
        observations = self.scan_price_history.get(address)
        if not observations or len(observations) < 2:
            return None

        cutoff = time.time() - self.min_trend_window_sec
        window = [item for item in observations if item[0] >= cutoff]
        if len(window) < 2:
            return None

        first_price = float(window[0][1])
        last_price = float(window[-1][1])
        if first_price <= 0 or last_price <= 0:
            return None

        trend_pct = ((last_price / first_price) - 1.0) * 100.0
        if trend_pct <= 0:
            return None
        return trend_pct

    async def scan_dexes(self) -> List[MomentumCoin]:
        """Scan Dexscreener for momentum coins."""
        candidates: List[MomentumCoin] = []

        async def _add_pairs_from_payload(payload: Dict, source: str) -> None:
            for pair in payload.get("pairs", [])[:50]:
                try:
                    liquidity = float(pair.get("liquidity", {}).get("usd", 0))
                    if liquidity < self.min_liquidity:
                        continue

                    volume = float(pair.get("volume", {}).get("h5m", 0))
                    if volume < self.min_volume_5m:
                        continue

                    price_change = float(pair.get("priceChange", {}).get("h5m", 0))
                    if price_change < self.min_price_change:
                        continue

                    age_raw = pair.get("pairAge")
                    age = float(age_raw) if age_raw is not None else 999999.0
                    if age_raw is not None and age > self.max_age_min * 60:
                        continue

                    base_token = pair.get("baseToken", {})
                    base_address = base_token.get("address", "")
                    base_symbol = str(base_token.get("symbol", "")).upper()
                    if not base_address or base_address in self.blocked_tokens:
                        continue
                    if self.settings.jupiter_live_enabled and (base_symbol in LIVE_EXCLUDED_SYMBOLS or base_address == WRAPPED_SOL_MINT):
                        continue

                    chain_id = str(pair.get("chainId", "")).lower()
                    if chain_id and chain_id not in ("solana", "ethereum", "bsc", "base", "arbitrum", "polygon"):
                        continue

                    price_usd = float(pair.get("priceUsd", 0))
                    self._record_scan_price(base_address, price_usd)
                    trend_2m_pct = self._trend_over_window_pct(base_address)
                    if trend_2m_pct is None:
                        continue

                    candidates.append(
                        MomentumCoin(
                            address=base_address,
                            symbol=pair.get("baseToken", {}).get("symbol", "?"),
                            name=pair.get("baseToken", {}).get("name", "?"),
                            pair_address=pair.get("pairAddress", ""),
                            dex=pair.get("dexId", source),
                            liquidity_usd=liquidity,
                            volume_5m=volume,
                            volume_change_pct=float(pair.get("volumeChange", {}).get("h5m", 0)),
                            price_usd=price_usd,
                            price_change_5m_pct=price_change,
                            txns_5m=int(pair.get("txns", {}).get("h5m", 0)),
                            age_minutes=age / 60 if age_raw is not None else 999999.0,
                            trend_2m_pct=trend_2m_pct,
                        )
                    )
                except (KeyError, ValueError, TypeError):
                    continue

        try:
            async with aiohttp.ClientSession() as session:
                profiles_url = "https://api.dexscreener.com/token-profiles/latest/v1"
                boosts_url = "https://api.dexscreener.com/token-boosts/top/v1"

                profile_tokens: List[Dict] = []
                boost_tokens: List[Dict] = []

                async with session.get(profiles_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status == 200:
                        profile_tokens = await resp.json()

                async with session.get(boosts_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status == 200:
                        boost_tokens = await resp.json()

                token_addresses: List[str] = []
                for token in profile_tokens + boost_tokens:
                    if str(token.get("chainId", "")).lower() == "solana":
                        token_address = str(token.get("tokenAddress", "")).strip()
                        if token_address and token_address not in token_addresses:
                            token_addresses.append(token_address)

                for token_address in token_addresses[:20]:
                    detail_url = f"https://api.dexscreener.com/tokens/v1/solana/{token_address}"
                    async with session.get(detail_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                        if resp.status != 200:
                            continue
                        payload = {"pairs": await resp.json()}
                        await _add_pairs_from_payload(payload, "top")
        except Exception as exc:
            logger.debug("Top-token scan failed: %s", exc)

        if len(candidates) < self.max_candidates:
            queries = ["solana", "raydium", "jupiter", "wif", "bonk", "pyth", "jup"]
            for query in queries:
                try:
                    url = "https://api.dexscreener.com/latest/dex/search"
                    async with aiohttp.ClientSession() as session:
                        async with session.get(url, params={"q": query}, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                            if resp.status != 200:
                                logger.debug("Dexscreener search %s returned %d", query, resp.status)
                                continue
                            data = await resp.json()
                    await _add_pairs_from_payload(data, query)
                except Exception as exc:
                    logger.debug("Search %s: %s", query, exc)

        if not candidates:
            logger.warning("No candidates passed the live-data filter; waiting for a stronger 2-minute trend.")
            return []

        candidates.sort(key=lambda x: (x.trend_2m_pct, x.price_change_5m_pct), reverse=True)
        return candidates[: self.max_candidates]

    async def get_token_price(self, address: str) -> Optional[float]:
        """Get current price from Dexscreener or mock fallback."""
        if address.startswith("MOCK_"):
            try:
                index = int(address.rsplit("_", 1)[-1])
            except Exception:
                index = 0
            base_price = 0.1 + (index * 0.25)
            bucket = int(time.time() // 5)
            seed = sum(ord(ch) for ch in address)
            variation = (((seed + bucket) % 11) - 5) / 100.0
            return max(0.0001, base_price * (1.0 + variation))

        try:
            url = f"{self.dex_api}/{address}"
            async with aiohttp.ClientSession() as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                    pairs = data.get("pairs", [])
                    if pairs:
                        return float(pairs[0].get("priceUsd", 0))
        except Exception as exc:
            logger.debug("Price fetch failed: %s", exc)
        return None

    async def _quote_swap(self, input_mint: str, output_mint: str, amount: int, slippage_bps: int) -> Optional[Dict]:
        """Fetch a Jupiter quote with retry/backoff for 429s."""
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": amount,
            "slippageBps": slippage_bps,
        }
        timeout = aiohttp.ClientTimeout(total=15)
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession(headers=JUPITER_HEADERS) as session:
                    async with session.get("https://api.jup.ag/swap/v1/quote", params=params, timeout=timeout) as resp:
                        if resp.status == 429:
                            retry_after = resp.headers.get("Retry-After")
                            sleep_for = float(retry_after) if retry_after and retry_after.isdigit() else 2.0 * (attempt + 1)
                            logger.warning("Jupiter quote rate-limited for %s; retrying in %.1fs", output_mint, sleep_for)
                            await asyncio.sleep(sleep_for)
                            continue
                        resp.raise_for_status()
                        return await resp.json()
            except aiohttp.ClientError as exc:
                logger.warning("Jupiter quote attempt %d failed for %s: %s", attempt + 1, output_mint, exc)
                if attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
        return None

    async def execute_buy(self, coin: MomentumCoin, capital_available: float) -> Optional[Position]:
        """Execute buy order via Jupiter/Orca."""
        position_size_sol = self.live_order_size_sol if self.settings.jupiter_live_enabled else capital_available * self.position_size_pct

        if position_size_sol < 0.1:
            logger.warning("Position too small: %.6f", position_size_sol)
            return None

        if not self.risk_manager.allow_trade(coin.symbol, "buy", position_size_sol, price=1.0):
            return None

        take_profit_pct = max(
            self.min_take_profit_pct,
            min(max(coin.trend_2m_pct / 100.0, self.min_take_profit_pct), self.max_take_profit_pct),
        )

        logger.info(
            "🟢 %s %s %s | %.3f SOL | trend_2m=+%.1f%% | tp=%.0f%% | change=+%.1f%% | liq=$%.0f | %s",
            "LIVE" if self.settings.jupiter_live_enabled else "PAPER",
            "BUY" if self.settings.jupiter_live_enabled else "ASSUMED FILL",
            coin.symbol,
            position_size_sol,
            coin.trend_2m_pct,
            take_profit_pct * 100.0,
            coin.price_change_5m_pct,
            coin.liquidity_usd,
            coin.dex,
        )

        if not self.settings.jupiter_live_enabled:
            position = Position(
                address=coin.address,
                symbol=coin.symbol,
                entry_price=coin.price_usd,
                amount_sol=position_size_sol,
                entry_time=time.time(),
                take_profit_pct=take_profit_pct,
                stop_loss_pct=self.default_sl,
                leverage=self.leverage,
                token_mint=coin.address,
                last_price=coin.price_usd,
            )
            self.positions[coin.address] = position
            self.price_history[coin.address] = deque(maxlen=100)
            self.risk_manager.record_fill("buy", position_size_sol, 1.0)
            return position

        try:
            if self.solana_client is None or self.wallet is None:
                raise RuntimeError("Live execution not initialized.")

            quote_amount = int(position_size_sol * 1_000_000_000)
            quote = await self._quote_swap(
                WRAPPED_SOL_MINT,
                coin.address,
                quote_amount,
                500,
            )
            if not quote:
                logger.warning("Skipping live buy for %s because Jupiter quote could not be retrieved.", coin.symbol)
                return None

            out_amount = int(quote.get("outAmount", 0))
            if out_amount <= 0:
                logger.warning("Jupiter quote missing outAmount; skipping live buy for %s.", coin.symbol)
                return None

            from execution.jupiter_swapper import SwapRequest, execute_jupiter_swap

            req = SwapRequest(
                input_mint=WRAPPED_SOL_MINT,
                output_mint=coin.address,
                amount=quote_amount,
                slippage_bps=500,
                wrap_unwrap_sol=True,
                swap_mode="ExactIn",
            )

            result = await execute_jupiter_swap(
                rpc=self.solana_client,
                keypair=self.wallet,
                req=req,
                quote_response=quote,
                live_send=True,
            )

            if not result.tx_signature:
                logger.warning("Jupiter swap did not return a signature; not opening position.")
                return None

            logger.info("✅ Jupiter swap sent | tx_sig=%s", result.tx_signature)

            position = Position(
                address=coin.address,
                symbol=coin.symbol,
                entry_price=coin.price_usd,
                amount_sol=position_size_sol,
                entry_time=time.time(),
                take_profit_pct=take_profit_pct,
                stop_loss_pct=self.default_sl,
                leverage=self.leverage,
                token_amount_raw=out_amount,
                token_mint=coin.address,
                last_price=coin.price_usd,
            )
            self.positions[coin.address] = position
            self.price_history[coin.address] = deque(maxlen=100)
            self.risk_manager.record_fill("buy", position_size_sol, 1.0)
            return position

        except Exception as exc:
            logger.error("LIVE buy failed for %s: %s", coin.symbol, exc)
            return None

    async def _execute_live_sell(self, position: Position, current_price: float, reason: str) -> None:
        """Sell the token back to SOL using Jupiter."""
        if self.solana_client is None or self.wallet is None:
            raise RuntimeError("Live execution not initialized.")
        if position.token_amount_raw <= 0:
            raise RuntimeError(f"No token amount recorded for live sell of {position.symbol}.")

        from execution.jupiter_swapper import SwapRequest, execute_jupiter_swap

        req = SwapRequest(
            input_mint=position.token_mint or position.address,
            output_mint=WRAPPED_SOL_MINT,
            amount=position.token_amount_raw,
            slippage_bps=500,
            wrap_unwrap_sol=True,
            swap_mode="ExactIn",
        )
        result = await execute_jupiter_swap(
            rpc=self.solana_client,
            keypair=self.wallet,
            req=req,
            live_send=True,
        )
        if not result.tx_signature:
            raise RuntimeError("Live sell did not return a transaction signature.")

        logger.info("✅ SELL %s sent | tx_sig=%s | reason=%s", position.symbol, result.tx_signature, reason)
        self.risk_manager.record_fill("sell", position.amount_sol, 1.0)

    async def execute_sell(self, position: Position, current_price: float, reason: str, rebalance_after: bool = True):
        """Execute sell order."""
        pnl_pct = (current_price / position.entry_price - 1.0) * 100.0
        pnl_sol = position.amount_sol * pnl_pct / 100.0 * self.leverage

        if self.settings.jupiter_live_enabled:
            await self._execute_live_sell(position, current_price, reason)
        else:
            self.paper_realized_pnl = getattr(self, "paper_realized_pnl", 0.0) + pnl_sol
            self.total_pnl += pnl_sol
            self.risk_manager.record_fill("sell", position.amount_sol, 1.0)

        logger.info(
            "🔴 SELL %s | PnL: %+.1f%% ($%+.4f SOL) | reason: %s",
            position.symbol,
            pnl_pct * self.leverage,
            pnl_sol,
            reason,
        )

        del self.positions[position.address]
        self.closed_positions += 1

        if reason == "STOP_LOSS":
            self.blocked_tokens.add(position.address)
            logger.info("🚫 Blocked %s (dumped)", position.symbol)

        if rebalance_after and self.always_have_position and len(self.positions) < self.max_positions:
            await self.rebalance()

    async def monitor_positions(self):
        """Monitor all positions for TP/SL."""
        to_close: List[tuple[Position, float, str]] = []

        for address, pos in list(self.positions.items()):
            try:
                current_price = await self.get_token_price(address)
                if current_price is None:
                    continue

                self.price_history[address].append(current_price)
                pos.last_price = current_price

                if pos.should_take_profit(current_price):
                    logger.info("🎯 TAKE PROFIT %s | +%.1f%%", pos.symbol, pos.get_current_pnl(current_price) * 100.0)
                    to_close.append((pos, current_price, "TAKE_PROFIT"))
                elif pos.should_stop_loss(current_price):
                    logger.info("🛑 STOP LOSS %s | %.1f%%", pos.symbol, pos.get_current_pnl(current_price) * 100.0)
                    to_close.append((pos, current_price, "STOP_LOSS"))
                elif pos.get_current_pnl(current_price) >= self.rebalance_threshold:
                    pos.stop_loss_pct = 0.02
            except Exception as exc:
                logger.error("Monitor %s failed: %s", pos.symbol, exc)

        for pos, price, reason in to_close:
            await self.execute_sell(pos, price, reason)

    async def rebalance(self):
        """Rotate into the strongest current candidate."""
        logger.info("🔄 Rebalancing - looking for a new position...")
        candidates = await self.scan_dexes()

        if not candidates:
            return

        coin = candidates[0]
        if coin.address in self.blocked_tokens:
            return

        if coin.address in self.positions:
            logger.info("↩️ Top candidate %s is already held; skipping rotation.", coin.symbol)
            return

        if self.positions:
            logger.info("🔁 Rotating out of %d existing position(s)...", len(self.positions))
            await self._liquidate_all_positions("ROTATE")

        capital_available = self._get_current_account_value()
        logger.info("💼 Current account equity: $%.4f", capital_available)
        await self.execute_buy(coin, capital_available)

    async def on_tick(self, tick: int):
        """Main strategy loop."""
        if not self.active:
            return

        now = time.time()

        # Monitor positions every tick so stop-loss / take-profit is responsive.
        await self.monitor_positions()

        if now - self.last_scan >= self.scan_interval:
            self.last_scan = now
            if self.always_have_position:
                await self.rebalance()
            elif len(self.positions) < self.max_positions:
                await self.rebalance()

        if tick % 10 == 0:
            total_value = 0.0
            for addr, pos in self.positions.items():
                current_price = await self.get_token_price(addr)
                if current_price is not None:
                    pos.last_price = current_price
                total_value += (current_price or pos.entry_price) * pos.amount_sol

            logger.info(
                "📊 Status | positions=%d/%d | portfolio_value=$%.4f | total_pnl=$%.4f | closed=%d",
                len(self.positions),
                self.max_positions,
                total_value,
                self.total_pnl,
                self.closed_positions,
            )

    def _paper_unrealized_pnl(self) -> float:
        """Compute unrealized paper PnL from current cached/last prices."""
        unrealized = 0.0
        for _, pos in self.positions.items():
            current_price = float(pos.last_price or pos.entry_price)
            unrealized += pos.amount_sol * (current_price / float(pos.entry_price) - 1.0) * self.leverage
        return unrealized

    def get_paper_pnl_summary(self) -> Dict[str, float]:
        """Return paper PnL summary for the runner/dashboard."""
        unrealized = self._paper_unrealized_pnl()
        total_pnl = float(self.total_pnl) + unrealized
        equity = float(self.settings.initial_capital) + total_pnl
        return {
            "starting_capital": float(self.settings.initial_capital),
            "realized_pnl": float(self.total_pnl),
            "unrealized_pnl": float(unrealized),
            "total_pnl": float(total_pnl),
            "equity": float(equity),
        }

    def shutdown(self):
        """Clean shutdown."""
        logger.info("Dex Momentum shutting down | total_pnl=$%.4f", self.total_pnl)
        self.active = False
