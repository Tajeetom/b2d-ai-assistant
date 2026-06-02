#!/usr/bin/env python3
"""
Configuration Settings
======================
Centralized settings loaded from environment variables and .env file.
"""

import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


class Settings:
    """Application-wide configuration."""

    # ── General ───────────────────────────────────────────────────────────────
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    poll_interval: float = float(os.getenv("POLL_INTERVAL", "1.0"))
    max_ticks: int = int(os.getenv("MAX_TICKS", "120"))
    simulation_mode: bool = os.getenv("SIMULATION_MODE", "false").lower() == "true"
    initial_capital: float = float(os.getenv("INITIAL_CAPITAL", "100.0"))

    # ── Interactive Brokers TWS / Gateway ─────────────────────────────────────
    ib_host: str = os.getenv("IB_HOST", "127.0.0.1")
    ib_port: int = int(os.getenv("IB_PORT", "7497"))
    ib_client_id: int = int(os.getenv("IB_CLIENT_ID", "1"))

    # ── Strategy: Pairs Trading ───────────────────────────────────────────────
    pairs_enabled: bool = os.getenv("PAIRS_ENABLED", "true").lower() == "true"
    pairs_symbols: tuple = tuple(os.getenv("PAIRS_SYMBOLS", "EUR.USD,GBP.USD").split(","))
    pairs_exchange: str = os.getenv("PAIRS_EXCHANGE", "IDEALPRO")
    pairs_currency: str = os.getenv("PAIRS_CURRENCY", "USD")
    pairs_qty: int = int(os.getenv("PAIRS_QTY", "10"))
    pairs_threshold: float = float(os.getenv("PAIRS_THRESHOLD", "0.8"))
    pairs_window: int = int(os.getenv("PAIRS_WINDOW", "20"))
    pairs_cooldown: float = float(os.getenv("PAIRS_COOLDOWN", "2.0"))

    # ── Strategy: Delta Neutral ───────────────────────────────────────────────
    delta_neutral_enabled: bool = os.getenv("DELTA_NEUTRAL_ENABLED", "false").lower() == "true"
    delta_symbol: str = os.getenv("DELTA_SYMBOL", "BTC")
    delta_sec_type: str = os.getenv("DELTA_SEC_TYPE", "CRYPTO")
    delta_exchange: str = os.getenv("DELTA_EXCHANGE", "PAXOS")
    delta_currency: str = os.getenv("DELTA_CURRENCY", "USD")
    delta_target: float = os.getenv("DELTA_TARGET", "100.0")
    delta_threshold: float = float(os.getenv("DELTA_THRESHOLD", "0.02"))
    delta_poll_interval: float = float(os.getenv("DELTA_POLL_INTERVAL", "5.0"))

    # ── Strategy: Volatility ──────────────────────────────────────────────────
    volatility_enabled: bool = os.getenv("VOLATILITY_ENABLED", "false").lower() == "true"
    vol_symbol: str = os.getenv("VOL_SYMBOL", "VIX")
    vol_exchange: str = os.getenv("VOL_EXCHANGE", "SMART")
    vol_currency: str = os.getenv("VOL_CURRENCY", "USD")
    vol_window: int = int(os.getenv("VOL_WINDOW", "20"))
    vol_threshold: float = float(os.getenv("VOL_THRESHOLD", "0.05"))

# ── Strategy: DEX Momentum Sniper ───────────────────────────────────────────
    dex_momentum_enabled: bool = os.getenv("DEX_MOMENTUM_ENABLED", "false").lower() == "true"
    dex_min_liquidity: float = float(os.getenv("DEX_MIN_LIQUIDITY", "5000.0"))
    dex_min_price_change: float = float(os.getenv("DEX_MIN_PRICE_CHANGE", "5.0"))
    dex_position_size_pct: float = float(os.getenv("DEX_POSITION_SIZE_PCT", "0.05"))
    dex_max_positions: int = int(os.getenv("DEX_MAX_POSITIONS", "5"))
    dex_leverage: int = int(os.getenv("DEX_LEVERAGE", "3"))
    dex_take_profit_pct: float = float(os.getenv("DEX_TAKE_PROFIT_PCT", "0.02"))
    dex_stop_loss_pct: float = float(os.getenv("DEX_STOP_LOSS_PCT", "0.15"))
    dex_always_in_position: bool = os.getenv("DEX_ALWAYS_IN_POSITION", "true").lower() == "true"

    # ── Solana Configuration ─────────────────────────────────────────────────────
    solana_rpc_url: str = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    solana_rpc_api_key: str = os.getenv("SOLANA_RPC_API_KEY", "")  # For Helius/QuickNode
    dex_api_key: str = os.getenv("DEX_API_KEY", "")  # Dexscreener API key
    jupiter_api_key: str = os.getenv("JUPITER_API_KEY", "")  # Jupiter API key

    # ── Jupiter Execution Safety (Solana) ──────────────────────────────────────
    # IMPORTANT: default is PAPER-only to prevent accidental mainnet trading.
    jupiter_live_enabled: bool = os.getenv("JUPITER_LIVE_ENABLED", "false").lower() == "true"
    jupiter_min_sol_for_swap: float = float(os.getenv("JUPITER_MIN_SOL_FOR_SWAP", "0.01"))

    # ── Risk Management ───────────────────────────────────────────────────────
    risk_level: str = os.getenv("RISK_LEVEL", "").lower()  # low, average, high
    max_daily_loss: float = float(os.getenv("MAX_DAILY_LOSS", "50.0"))
    max_position_size: float = float(os.getenv("MAX_POSITION_SIZE", "100.0"))
    max_open_orders: int = int(os.getenv("MAX_OPEN_ORDERS", "10"))

    # Risk-level to stop-loss percentage mapping
    RISK_THRESHOLDS = {
        "low": 0.10,      # 10% loss
        "average": 0.20,  # 20% loss
        "high": 0.30,     # 30% loss
    }

    @property
    def stop_loss_pct(self) -> float:
        return self.RISK_THRESHOLDS.get(self.risk_level, 0.20)

    def validate(self):
        if self.ib_port not in (7496, 7497):
            return "IB_PORT must be 7496 (live) or 7497 (paper)."
        if self.ib_client_id < 0 or self.ib_client_id > 999:
            return "IB_CLIENT_ID must be between 0 and 999."
        return None
