#!/usr/bin/env python3
"""
Jupiter swap execution helper (Solana).

Pipeline:
1) Fetch a quote from Jupiter REST API
2) Request a swap transaction
3) Deserialize into a VersionedTransaction
4) Sign locally using the provided solders Keypair
5) Verify signatures locally
6) Optionally send+confirm (live mode only)

Safety:
- This module does NOT decide paper vs live; callers must enforce.
"""

from __future__ import annotations

import base64
import logging
import os
import asyncio
from dataclasses import dataclass
from typing import Optional

import aiohttp
from solana.rpc.async_api import AsyncClient
from solana.rpc.commitment import Processed
from solana.rpc.types import TxOpts
from solders.keypair import Keypair
from solders.message import to_bytes_versioned
from solders.signature import Signature
from solders.transaction import VersionedTransaction
from solders import message as solders_message

logger = logging.getLogger("jupiter_swapper")

WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"
JUPITER_API_KEY = os.getenv("JUPITER_API_KEY", "").strip()
JUPITER_HEADERS = {"x-api-key": JUPITER_API_KEY} if JUPITER_API_KEY else {}


@dataclass(frozen=True)
class SwapRequest:
    input_mint: str
    output_mint: str
    amount: int  # raw integer amount in input mint decimals
    slippage_bps: int
    wrap_unwrap_sol: bool = True
    swap_mode: str = "ExactIn"


@dataclass(frozen=True)
class SwapResult:
    tx_signature: Optional[str] = None
    used_paper_mode: bool = False


def _sign_message_with_keypair(keypair: Keypair, message_bytes: bytes):
    return keypair.sign_message(message_bytes)


def _try_sign_and_verify(
    unsigned_tx: VersionedTransaction,
    keypair: Keypair,
) -> VersionedTransaction:
    """
    Try signing the deserialized transaction using a couple of message-byte
    encodings, then validate with verify_with_results.

    Raises if both signing attempts fail.
    """
    msg = unsigned_tx.message

    sig1 = _sign_message_with_keypair(keypair, bytes(msg))
    signed1 = VersionedTransaction.populate(msg, [sig1])
    results1 = signed1.verify_with_results()
    if results1 and all(results1):
        return signed1

    try:
        msg_bytes_2 = solders_message.to_bytes_versioned(msg)  # type: ignore[arg-type]
    except Exception:
        msg_bytes_2 = to_bytes_versioned(msg)  # type: ignore[call-arg]

    sig2 = _sign_message_with_keypair(keypair, msg_bytes_2)
    signed2 = VersionedTransaction.populate(msg, [sig2])
    results2 = signed2.verify_with_results()
    if results2 and all(results2):
        return signed2

    raise RuntimeError(f"Failed to sign/verify VersionedTransaction. results1={results1}, results2={results2}")


async def build_unsigned_swap_transaction(
    rpc: AsyncClient,
    keypair: Keypair,
    req: SwapRequest,
    *,
    quote_response: Optional[dict] = None,
    quote_api_url: str = "https://api.jup.ag/swap/v1/quote",
    swap_api_url: str = "https://api.jup.ag/swap/v1/swap",
    max_retries: int = 3,
    retry_delay: float = 2.0,
) -> VersionedTransaction:
    """
    Build an unsigned Jupiter swap transaction using the public REST API.
    Includes retry logic with exponential backoff for network errors and 429s.
    """
    quote_params = {
        "inputMint": req.input_mint,
        "outputMint": req.output_mint,
        "amount": req.amount,
        "slippageBps": req.slippage_bps,
        "swapMode": req.swap_mode,
    }

    timeout = aiohttp.ClientTimeout(total=30)
    last_error = None

    for attempt in range(max_retries):
        try:
            async with aiohttp.ClientSession(timeout=timeout, headers=JUPITER_HEADERS) as session:
                if quote_response is None:
                    async with session.get(quote_api_url, params=quote_params) as quote_resp:
                        if quote_resp.status == 429:
                            retry_after = quote_resp.headers.get("Retry-After")
                            sleep_for = float(retry_after) if retry_after and retry_after.isdigit() else retry_delay * (2 ** attempt)
                            last_error = RuntimeError(f"Jupiter quote rate-limited for {req.output_mint}")
                            logger.warning(
                                "Jupiter quote attempt %d/%d rate-limited for %s. Retrying in %.1fs...",
                                attempt + 1,
                                max_retries,
                                req.output_mint,
                                sleep_for,
                            )
                            if attempt < max_retries - 1:
                                await asyncio.sleep(sleep_for)
                            continue
                        quote_resp.raise_for_status()
                        quote_json = await quote_resp.json()
                else:
                    quote_json = quote_response

                swap_payload = {
                    "quoteResponse": quote_json,
                    "userPublicKey": str(keypair.pubkey()),
                    "wrapAndUnwrapSol": req.wrap_unwrap_sol,
                    "asLegacyTransaction": False,
                    "dynamicComputeUnitLimit": True,
                }

                async with session.post(swap_api_url, json=swap_payload) as swap_resp:
                    if swap_resp.status == 429:
                        retry_after = swap_resp.headers.get("Retry-After")
                        sleep_for = float(retry_after) if retry_after and retry_after.isdigit() else retry_delay * (2 ** attempt)
                        last_error = RuntimeError(f"Jupiter swap rate-limited for {req.output_mint}")
                        logger.warning(
                            "Jupiter swap attempt %d/%d rate-limited for %s. Retrying in %.1fs...",
                            attempt + 1,
                            max_retries,
                            req.output_mint,
                            sleep_for,
                        )
                        if attempt < max_retries - 1:
                            await asyncio.sleep(sleep_for)
                        continue
                    swap_resp.raise_for_status()
                    swap_json = await swap_resp.json()

            swap_tx_b64 = swap_json.get("swapTransaction")
            if not swap_tx_b64:
                raise RuntimeError(f"Jupiter swap response did not include swapTransaction: {swap_json}")

            raw_tx = base64.b64decode(swap_tx_b64)
            return VersionedTransaction.from_bytes(raw_tx)

        except aiohttp.ClientResponseError as e:
            if e.status == 429:
                last_error = e
                retry_after = None
                try:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                except Exception:
                    retry_after = None
                sleep_for = float(retry_after) if retry_after and retry_after.isdigit() else retry_delay * (2 ** attempt)
                logger.warning(
                    "Jupiter API attempt %d/%d rate-limited for %s. Retrying in %.1fs...",
                    attempt + 1,
                    max_retries,
                    req.output_mint,
                    sleep_for,
                )
                if attempt < max_retries - 1:
                    await asyncio.sleep(sleep_for)
                continue
            raise
        except (aiohttp.ClientConnectorError, aiohttp.ServerDisconnectedError, OSError) as e:
            last_error = e
            logger.warning(
                "Jupiter API attempt %d/%d failed: %s. Retrying in %.1fs...",
                attempt + 1,
                max_retries,
                e,
                retry_delay * (2 ** attempt),
            )
            if attempt < max_retries - 1:
                await asyncio.sleep(retry_delay * (2 ** attempt))
        except Exception:
            raise  # Non-retryable errors - raise immediately

    # All retries exhausted
    raise RuntimeError(
        f"Failed to connect to Jupiter API after {max_retries} attempts. "
        f"Last error: {last_error}"
    )


async def sign_swap_transaction(
    unsigned_tx: VersionedTransaction,
    keypair: Keypair,
) -> VersionedTransaction:
    return _try_sign_and_verify(unsigned_tx, keypair)


async def send_and_confirm(
    rpc: AsyncClient,
    signed_tx: VersionedTransaction,
    *,
    skip_preflight: bool = True,
    last_valid_block_height: Optional[int] = None,
) -> str:
    opts = TxOpts(skip_preflight=skip_preflight, preflight_commitment=Processed)

    send_resp = await rpc.send_raw_transaction(bytes(signed_tx), opts=opts)
    tx_sig_str = str(send_resp.value)

    try:
        sig_obj = Signature.from_string(tx_sig_str)
        await rpc.confirm_transaction(
            sig_obj,
            commitment=Processed,
            last_valid_block_height=last_valid_block_height,
        )
    except Exception as e:
        logger.warning("confirm_transaction failed (still returning signature): %s", e)

    return tx_sig_str


async def execute_jupiter_swap(
    rpc: AsyncClient,
    keypair: Keypair,
    req: SwapRequest,
    *,
    jupiter: Optional[object] = None,
    quote_response: Optional[dict] = None,
    quote_api_url: str = "https://api.jup.ag/swap/v1/quote",
    swap_api_url: str = "https://api.jup.ag/swap/v1/swap",
    live_send: bool = False,
) -> SwapResult:
    """
    If live_send=False, signs+verifies but does not send.
    If live_send=True, sends and confirms.

    Returns the tx signature if live_send=True; otherwise signature is None.
    """
    unsigned_tx = await build_unsigned_swap_transaction(
        rpc=rpc,
        keypair=keypair,
        req=req,
        quote_response=quote_response,
        quote_api_url=quote_api_url,
        swap_api_url=swap_api_url,
    )
    signed_tx = await sign_swap_transaction(unsigned_tx, keypair)

    if not live_send:
        return SwapResult(tx_signature=None, used_paper_mode=True)

    tx_sig = await send_and_confirm(rpc, signed_tx)
    return SwapResult(tx_signature=tx_sig, used_paper_mode=False)
