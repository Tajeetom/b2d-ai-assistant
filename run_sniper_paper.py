#!/usr/bin/env python3
"""
Solana Sniper - Paper Money Test
Run with: python3 run_sniper_paper.py
"""
import asyncio
import logging
import os
import sys

# Add parent to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config.settings import Settings
from execution.order_manager import OrderManager
from risk.risk_manager import RiskManager
from strategies.solana_sniper import SolanaSniperStrategy

logging.basicConfig(
    level=logging.INFO, 
    format='%(asctime)s %(levelname)s %(message)s'
)
logger = logging.getLogger("sniper")

WALLET_PRIVATE_KEY = os.environ.get('SOLANA_PRIVATE_KEY_HEX', 
    '85d44e7a8ec6cf5eda6afeea68024c0a0320c3afca41a73d1eedd62bd8eca4c6605ecd87fe61a8458e685e79dc49c9f7d9f49c894b8d21c4066f54186e10a236')

async def main():
    logger.info("=" * 60)
    logger.info("SOLANA SNIPER - PAPER MONEY TEST ($100)")
    logger.info("=" * 60)
    
    # Settings for paper money $100
    settings = Settings()
    settings.simulation_mode = True
    settings.initial_capital = 100.0
    
    logger.info(f"Mode: SIMULATION (paper money)")
    logger.info(f"Capital: ${settings.initial_capital:.2f}")
    
    # Initialize components (no broker = simulation only)
    order_manager = OrderManager(None)
    risk_manager = RiskManager(settings)
    sniper = SolanaSniperStrategy(settings, order_manager, risk_manager)
    
    await sniper.initialize()
    
    # Scan Dexscreener for new pools
    logger.info("\n🔍 Scanning Dexscreener for new pools...")
    candidates = await sniper.scan_new_pools()
    
    logger.info(f"\nFound {len(candidates)} pools (>$10k liq, <5m old)")
    for i, c in enumerate(candidates[:5], 1):
        logger.info(f"  {i}. {c.symbol}: ${c.liquidity_usd:,.0f} liq | {c.age_minutes:.1f}m age")
    
    # Position size
    max_pos = settings.initial_capital * 0.05
    logger.info(f"\n💰 Max position: ${max_pos:.2f} (5% of ${settings.initial_capital:.2f})")
    logger.info(f"   TP: 1000% | SL: 20%")
    
    # Monitor for a few ticks
    logger.info("\n📡 Monitoring positions (Ctrl+C to stop)...")
    for tick in range(5):
        await sniper.on_tick(tick)
        await asyncio.sleep(2)
    
    # Shutdown is sync
    sniper.shutdown()
    logger.info("\n✅ Paper money test complete!")

if __name__ == "__main__":
    asyncio.run(main())
