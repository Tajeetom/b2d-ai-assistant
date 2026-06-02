#!/usr/bin/env python3
"""
Solana Memecoin Sniper Strategy
===============================
Scans Dexscreener for new Raydium pools, snipes high-potential coins,
exits at 10x or -20% stop loss.
"""

import asyncio
import logging
import time
import json
import os
from typing import Dict, List, Optional
from dataclasses import dataclass

import aiohttp
import websockets
from solana.rpc.async_api import AsyncClient
from solders.pubkey import Pubkey
from solders.keypair import Keypair
from solders.system_program import transfer, TransferParams

from config.settings import Settings
from execution.order_manager import OrderManager
from risk.risk_manager import RiskManager

logger = logging.getLogger("strategy.solana_sniper")


@dataclass
class MemecoinCandidate:
    address: str
    symbol: str
    liquidity_usd: float
    volume_5m: float
    age_minutes: float
    price_usd: float


class SolanaSniperStrategy:
    """Solana memecoin sniper using Dexscreener + Jupiter swaps."""

    def __init__(self, settings: Settings, order_manager: OrderManager, risk_manager: RiskManager):
        self.name = "SolanaMemecoinSniper"
        self.settings = settings
        self.order_manager = order_manager
        self.risk_manager = risk_manager

        # Config
        self.min_liquidity = 10000  # $10k
        self.max_age_min = 5
        self.take_profit_pct = 1000.0  # 1000% (10x)
        self.stop_loss_pct = 0.20  # 20%
        self.max_position_pct = 0.05  # 5%

        # Solana setup - Use custom RPC if API key provided
        if settings.solana_rpc_api_key:
            self.rpc_url = f"{settings.solana_rpc_url}?api-key={settings.solana_rpc_api_key}"
        else:
            self.rpc_url = settings.solana_rpc_url
        
        # Load wallet from private key or generate new
        private_key_hex = os.environ.get('SOLANA_PRIVATE_KEY_HEX', '')
        if private_key_hex:
            try:
                private_key_bytes = bytes.fromhex(private_key_hex)
                self.wallet = Keypair.from_bytes(private_key_bytes)
                logger.info(f"Loaded wallet: {self.wallet.pubkey()}")
            except Exception:
                self.wallet = Keypair()
                logger.warning("Invalid key, generated new wallet")
        else:
            self.wallet = Keypair()
            logger.info(f"New wallet: {self.wallet.pubkey()}")
            logger.warning(f"SOLANA_PRIVATE_KEY_HEX={bytes(self.wallet).hex()}")
        
        self.solana_client = AsyncClient(self.rpc_url)

        # State
        self.positions: Dict[str, Dict] = {}
        self.dexscreener_ws = None
        self.active = False

        # Paper PnL accounting (when jupiter_live_enabled=False)
        self.paper_starting_capital: float = settings.initial_capital
        self.paper_realized_pnl: float = 0.0
        self.paper_realized_trades: int = 0

    async def initialize(self):
        logger.info("Solana Sniper initialized | liq>$10k age<%dm TP=1000%% SL=20%%", self.max_age_min)
        self.active = True

    async def scan_new_pools(self) -> List[MemecoinCandidate]:
        """Scan for new Raydium pools using multiple sources."""
        # Try Dexscreener first (if API key available)
        if self.settings.dex_api_key:
            candidates = await self._scan_via_dexscreener()
            if candidates:
                return candidates
        
        # Fallback: Scan via Solana RPC (get recent token accounts)
        candidates = await self._scan_via_rpc()
        if candidates:
            return candidates
        
        # Final fallback: Generate mock candidates for testing
        logger.info("Using mock data for testing")
        return self._get_mock_candidates()

    async def _scan_via_dexscreener(self) -> List[MemecoinCandidate]:
        """Scan Dexscreener API with API key."""
        async with aiohttp.ClientSession() as session:
            url = "https://api.dexscreener.com/v2/solana/pools"
            headers = {"X-Api-Key": self.settings.dex_api_key}
            try:
                async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        logger.warning(f"Dexscreener API returned {resp.status}")
                        return []
                    data = await resp.json()
            except Exception as e:
                logger.warning(f"Dexscreener API error: {e}")
                return []
            
            candidates = []
            for pool in data.get("results", [])[:50]:
                try:
                    pool_info = pool.get("pool", {})
                    liquidity = float(pool_info.get("liquidity", {}).get("usd", 0))
                    pair_age = float(pool_info.get("pairAge", 0))
                    
                    if (pool_info.get("dexId") == "raydium" and 
                        liquidity >= self.min_liquidity and
                        pair_age < self.max_age_min * 60):
                        
                        # Jupiter + dexscreener token lookups expect the *mint address* (baseToken.address),
                        # not the pool/pair address.
                        candidates.append(
                            MemecoinCandidate(
                                address=pool_info.get("baseToken", {}).get("address", ""),
                                symbol=pool_info.get("baseToken", {}).get("symbol", "?"),
                                liquidity_usd=liquidity,
                                volume_5m=float(pool_info.get("volume", {}).get("h5m", 0)),
                                age_minutes=pair_age / 60,
                                price_usd=float(pool_info.get("priceUsd", 0)),
                            )
                        )
                except (KeyError, ValueError):
                    continue
            return candidates

    async def _scan_via_rpc(self) -> List[MemecoinCandidate]:
        """Scan via Solana RPC for new token accounts."""
        try:
            # Get recent signatures from raydium program
            raydium_program = Pubkey.from_string("CamMCioy9iLe8rJ9AWrD1VLM8J2KhK3UqLv5YzN1YcGYq")
            
            # Get recent token accounts
            response = await self.solana_client.get_signatures_for_address(
                raydium_program,
                limit=10
            )
            
            if response.value:
                logger.info(f"Found {len(response.value)} recent Raydium transactions")
                
            return []
        except Exception as e:
            logger.warning(f"RPC scan error: {e}")
            return []

    def _get_mock_candidates(self) -> List[MemecoinCandidate]:
        """Return mock candidates for testing."""
        # Simulate finding new pools for testing
        mock_symbols = ["SOL", "WIF", "BONK", "POPCAT", "FWOG"]
        candidates = []
        for i, sym in enumerate(mock_symbols[:3]):
            candidates.append(MemecoinCandidate(
                address=f"Mock{i}Pool123456789",
                symbol=sym,
                liquidity_usd=15000 + i * 5000,
                volume_5m=1000 + i * 500,
                age_minutes=1.0 + i * 0.5,
                price_usd=0.0001 * (i + 1)
            ))
        logger.info(f"Mock: {len(candidates)} candidate pools")
        return candidates

    async def _get_wallet_sol_balance(self) -> float:
        """Return wallet SOL balance in SOL (live use only)."""
        try:
            resp = await self.solana_client.get_balance(self.wallet.pubkey())
            lamports = int(resp.value)
            return lamports / 1_000_000_000
        except Exception as exc:
            logger.warning("Failed to fetch wallet SOL balance: %s", exc)
            return 0.0

    async def _get_token_raw_balance(self, token_mint: str) -> int:
        """
        Fetch SPL token raw balance (smallest units) for the wallet + mint.
        Uses get_token_accounts_by_owner(..., encoding="jsonParsed") to read tokenAmount.amount.
        """
        try:
            from solana.rpc.types import TokenAccountOpts

            wallet_pubkey = self.wallet.pubkey()
            token_mint_pubkey = Pubkey.from_string(token_mint)

            resp = await self.solana_client.get_token_accounts_by_owner(
                owner=wallet_pubkey,
                opts=TokenAccountOpts(mint=token_mint_pubkey, encoding="jsonParsed"),
            )
            data = resp.to_json()
            token_accounts = data.get("value") or []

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
                    return raw_amount

            return 0
        except Exception as exc:
            logger.error("Failed to fetch token raw balance for %s: %s", token_mint, exc)
            return 0

    async def _execute_live_sell(self, token_mint: str, reason: str) -> Optional[str]:
        """Execute Jupiter swap: token -> WRAPPED_SOL_MINT for the full token balance."""
        try:
            from execution.jupiter_swapper import execute_jupiter_swap, SwapRequest, WRAPPED_SOL_MINT
        except Exception as exc:
            raise RuntimeError(f"Failed to import Jupiter swapper: {exc}") from exc

        raw_amount = await self._get_token_raw_balance(token_mint)
        if raw_amount <= 0:
            logger.warning("Live sell skipped (no token balance) | mint=%s | reason=%s", token_mint, reason)
            return None

        req = SwapRequest(
            input_mint=token_mint,
            output_mint=WRAPPED_SOL_MINT,
            amount=raw_amount,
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
            raise RuntimeError(f"Jupiter live sell did not return tx signature | mint={token_mint}")

        return result.tx_signature

    async def execute_snipe(self, candidate: MemecoinCandidate):
        """Buy new memecoin via Jupiter swap (live only when enabled)."""
        position_size_sol = self.settings.initial_capital * self.max_position_pct / 150

        if not self.risk_manager.allow_trade(candidate.symbol, "buy", position_size_sol):
            return

        # Always log candidate intent (safe).
        logger.info(
            "🦅 SNIPE %s | liq=$%.0f age=%.1fm | %.3f SOL",
            candidate.symbol,
            candidate.liquidity_usd,
            candidate.age_minutes,
            position_size_sol,
        )

        # PAPER mode: do NOT build/send Jupiter tx.
        if not self.settings.jupiter_live_enabled:
            # Paper mode: track positions only; no tx building/sending.
            self.positions[candidate.address] = {
                "symbol": candidate.symbol,
                "entry_price": candidate.price_usd,
                "amount": position_size_sol,  # treated as SOL notional for PnL calc
                "entry_time": time.time(),
                "last_price": candidate.price_usd,
            }
            return

        # LIVE mode: pre-flight SOL balance check so we don't submit doomed txs.
        sol_balance = await self._get_wallet_sol_balance()
        if sol_balance < self.settings.jupiter_min_sol_for_swap:
            logger.warning(
                "🚫 Jupiter live swap skipped — wallet SOL balance %.6f < min %.6f",
                sol_balance,
                self.settings.jupiter_min_sol_for_swap,
            )
            return

        # LIVE mode execution
        try:
            from execution.jupiter_swapper import execute_jupiter_swap, SwapRequest, WRAPPED_SOL_MINT

            # NOTE: candidate.address is baseToken mint address (fixed above).
            # input is wrapped SOL.
            req = SwapRequest(
                input_mint=WRAPPED_SOL_MINT,
                output_mint=candidate.address,
                amount=int(position_size_sol * 1_000_000_000),
                slippage_bps=500,  # 5% default for volatile snipes
                wrap_unwrap_sol=True,
                swap_mode="ExactIn",
            )

            # Attempt signed tx (live_send=True) — if this fails, we do not open a position.
            # This will still require external network access to Jupiter endpoints and Solana RPC.
            result = await execute_jupiter_swap(
                rpc=self.solana_client,
                keypair=self.wallet,
                req=req,
                live_send=True,
            )

            if not result.tx_signature:
                logger.warning("Jupiter swap did not return a signature; not opening position.")
                return

            logger.info("✅ Jupiter swap sent | tx_sig=%s", result.tx_signature)

            # Track position using candidate price estimate (you can later improve by reading actual fill).
            self.positions[candidate.address] = {
                "symbol": candidate.symbol,
                "entry_price": candidate.price_usd,
                "amount": position_size_sol,
                "entry_time": time.time(),
                "tx_sig": result.tx_signature,
            }
        except Exception as e:
            logger.error("LIVE snipe failed for %s: %s", candidate.symbol, e)
            # Do not open a position on failure.

    def _paper_unrealized_pnl(self) -> float:
        pnl = 0.0
        for _, pos in self.positions.items():
            entry = float(pos["entry_price"])
            last = float(pos.get("last_price", entry))
            amount = float(pos["amount"])
            pnl += amount * (last / entry - 1.0)
        return pnl

    def get_paper_pnl_summary(self) -> Dict[str, float]:
        """Return paper PnL based on last observed Dexscreener prices."""
        unrealized = self._paper_unrealized_pnl()
        total_realized = float(self.paper_realized_pnl)
        total_pnl = total_realized + unrealized
        equity = self.paper_starting_capital + total_pnl
        return {
            "starting_capital": float(self.paper_starting_capital),
            "realized_pnl": total_realized,
            "unrealized_pnl": float(unrealized),
            "total_pnl": float(total_pnl),
            "equity": float(equity),
        }

    async def monitor_positions(self):
        """Check TP/SL for open positions (paper tracks PnL)."""
        # store (token, current_price, reason)
        to_close: List[tuple[str, float, str]] = []

        for token, pos in list(self.positions.items()):
            symbol = pos.get("symbol", token)

            # Skip mock positions (they don't have real prices)
            if token.startswith("Mock"):
                logger.info("📊 Mock position held: %s", symbol)
                continue

            try:
                url = f"https://api.dexscreener.com/v2/tokens/{token}"
                async with aiohttp.ClientSession() as session:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            logger.warning(f"Token API returned {resp.status} for {token}")
                            continue
                        data = await resp.json()
                        current_price = float(data.get("pairs", [{}])[0].get("priceUsd", 0))

                # Track last price for unrealized PnL
                pos["last_price"] = current_price

                pnl_pct = (current_price / pos["entry_price"] - 1.0) * 100.0

                if pnl_pct >= self.take_profit_pct:
                    logger.info("🚀 TAKE PROFIT %s | P&L +%.0f%% → SELL", symbol, pnl_pct)
                    to_close.append((token, current_price, "TAKE_PROFIT"))
                elif pnl_pct <= -self.stop_loss_pct * 100.0:
                    logger.info("🛑 STOP LOSS %s | P&L %.0f%% → SELL", symbol, pnl_pct)
                    to_close.append((token, current_price, "STOP_LOSS"))

            except Exception as e:
                logger.warning("Monitor %s failed: %s", token, e)

        for token, current_price, reason in to_close:
            pos = self.positions.get(token)
            if not pos:
                continue

            entry_price = float(pos["entry_price"])
            amount = float(pos["amount"])

            # PnL in “SOL-notional” units: amount * (price/entry - 1)
            pnl_value = amount * (current_price / entry_price - 1.0)

            if self.settings.jupiter_live_enabled:
                try:
                    tx_sig = await self._execute_live_sell(token, reason=reason)
                    if not tx_sig:
                        # Sell skipped (likely no balance). Keep position.
                        continue

                    logger.info(
                        "🔴 Live sell executed | %s | reason=%s | tx_sig=%s | estimated_realized_pnl=%.6f",
                        pos.get("symbol", token),
                        reason,
                        tx_sig,
                        pnl_value,
                    )

                except Exception as exc:
                    logger.error("LIVE sell failed | %s | reason=%s | exc=%s", pos.get("symbol", token), reason, exc)
                    # Keep position if live sell fails.
                    continue

            # Paper accounting (used by runner summary)
            self.paper_realized_pnl += pnl_value
            self.paper_realized_trades += 1

            del self.positions[token]
            logger.info("💰 Closed %s (%s) | realized_pnl=%.6f", pos.get("symbol", token), reason, pnl_value)

    async def on_tick(self, tick: int):
        """Main strategy loop."""
        if not self.active:
            return

        if tick % 30 == 0:
            candidates = await self.scan_new_pools()
            logger.info("Found %d new Raydium pools", len(candidates))
            for candidate in candidates[:3]:
                await self.execute_snipe(candidate)

        await self.monitor_positions()

    def shutdown(self):
        logger.info("Solana Sniper shutting down.")
        self.active = False
