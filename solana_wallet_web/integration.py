#!/usr/bin/env python3
"""
Solana Wallet Web Integration
=============================
Integrates the web wallet dashboard with existing trading system.
Provides a bridge between the web UI and the trading system strategies.

Usage:
    # Run integrated with trading system
    python integration.py
    
    # Or import and use in your own code
    from solana_wallet_web.integration import WalletMonitor, TradingSystemBridge

"""

import os
import sys
import json
import asyncio
import logging
import threading
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field
from datetime import datetime

# Add trading_system to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

# Try to import trading system components
TRADING_SYSTEM_AVAILABLE = False
try:
    from config.settings import Settings
    from strategies.solana_sniper import SolanaSniperStrategy
    from execution.order_manager import OrderManager
    from risk.risk_manager import RiskManager
    TRADING_SYSTEM_AVAILABLE = True
except ImportError as e:
    logger.warning(f"Trading system not available: {e}")

# Try to import Solana libraries
SOLANA_AVAILABLE = False
try:
    import aiohttp
    from solana.rpc.async_api import AsyncClient
    from solders.pubkey import Pubkey
    SOLANA_AVAILABLE = True
except ImportError:
    logger.warning("Solana libraries not available")

LAMPORTS_PER_SOL = 1_000_000_000
DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"


@dataclass
class WalletState:
    """Represents the state of a monitored wallet."""
    address: str
    balance_lamports: int = 0
    balance_override: Optional[float] = None  # User override in SOL
    usd_value: float = 0.0
    last_update: Optional[datetime] = None
    transactions: List[Dict] = field(default_factory=list)
    is_monitoring: bool = False


class WalletMonitor:
    """
    Wallet monitor that can be used standalone or integrated.
    Supports start/stop monitoring and balance overrides.
    """
    
    def __init__(
        self,
        rpc_url: str = None,
        settings: Settings = None,
    ):
        self.rpc_url = rpc_url or os.getenv("SOLANA_RPC_URL", DEFAULT_RPC_URL)
        self.settings = settings
        self.client = None
        
        if SOLANA_AVAILABLE:
            self.client = AsyncClient(self.rpc_url)
        
        self.wallets: Dict[str, WalletState] = {}
        self.monitoring = False
        self.poll_interval = 10  # seconds
        self._monitor_task = None
    
    async def get_balance(self, address: str) -> Dict[str, Any]:
        """Get SOL balance for an address."""
        if not self.client:
            return {"error": "No Solana client", "lamports": 0, "sol": 0}
        
        try:
            pubkey = Pubkey.from_string(address)
            response = await self.client.get_balance(pubkey)
            lamports = response.value
            return {
                "lamports": lamports,
                "sol": lamports / LAMPORTS_PER_SOL,
            }
        except Exception as e:
            logger.error(f"Error getting balance for {address}: {e}")
            return {"error": str(e), "lamports": 0, "sol": 0}
    
    async def get_signatures(self, address: str, limit: int = 10) -> List[Dict]:
        """Get recent transaction signatures."""
        if not self.client:
            return []
        
        try:
            pubkey = Pubkey.from_string(address)
            response = await self.client.get_signatures_for_address(
                pubkey,
                limit=limit
            )
            return [
                {
                    "signature": str(r.signature),
                    "slot": r.slot,
                    "timestamp": r.block_time,
                }
                for r in response.value
            ]
        except Exception as e:
            logger.error(f"Error getting signatures: {e}")
            return []
    
    def add_wallet(self, address: str) -> bool:
        """Add a wallet to monitor."""
        if address in self.wallets:
            return False
        
        self.wallets[address] = WalletState(address=address)
        logger.info(f"Added wallet: {address}")
        return True
    
    def remove_wallet(self, address: str) -> bool:
        """Remove a wallet from monitoring."""
        if address in self.wallets:
            del self.wallets[address]
            logger.info(f"Removed wallet: {address}")
            return True
        return False
    
    def set_balance_override(self, address: str, override_sol: float) -> bool:
        """Set a manual balance override for a wallet."""
        if address not in self.wallets:
            return False
        
        self.wallets[address].balance_override = override_sol
        logger.info(f"Balance override for {address}: {override_sol} SOL")
        return True
    
    async def update_wallet(self, address: str) -> Dict[str, Any]:
        """Update wallet state with latest blockchain data."""
        if address not in self.wallets:
            return {"error": "Wallet not found"}
        
        # Get current balance
        balance_data = await self.get_balance(address)
        
        if "error" in balance_data:
            return balance_data
        
        wallet = self.wallets[address]
        
        # Check if user has overridden balance
        if wallet.balance_override is not None:
            wallet.balance_lamports = int(wallet.balance_override * LAMPORTS_PER_SOL)
        else:
            wallet.balance_lamports = balance_data["lamports"]
        
        wallet.last_update = datetime.now()
        
        # Get transaction count
        signatures = await self.get_signatures(address, 1)
        wallet.transactions = signatures
        
        return {
            "address": address,
            "lamports": wallet.balance_lamports,
            "sol": wallet.balance_lamports / LAMPORTS_PER_SOL,
            "usd_value": wallet.usd_value,
            "last_update": wallet.last_update.isoformat() if wallet.last_update else None,
            "tx_count": len(wallet.transactions),
        }
    
    async def start_monitoring(self, poll_interval: int = None):
        """Start monitoring all wallets."""
        if self.monitoring:
            return
        
        if poll_interval:
            self.poll_interval = poll_interval
        
        self.monitoring = True
        logger.info(f"Started monitoring {len(self.wallets)} wallet(s)")
        
        while self.monitoring:
            for address in list(self.wallets.keys()):
                await self.update_wallet(address)
            
            await asyncio.sleep(self.poll_interval)
    
    def stop_monitoring(self):
        """Stop monitoring wallets."""
        self.monitoring = False
        logger.info("Stopped monitoring")
    
    def get_state(self) -> Dict[str, Any]:
        """Get current monitoring state."""
        return {
            "monitoring": self.monitoring,
            "wallets": {
                addr: {
                    "balance_sol": w.balance_lamports / LAMPORTS_PER_SOL,
                    "balance_override": w.balance_override,
                    "last_update": w.last_update.isoformat() if w.last_update else None,
                }
                for addr, w in self.wallets.items()
            },
        }


class TradingSystemBridge:
    """
    Bridge between web wallet monitor and existing trading system.
    Integrates with Solana sniper strategy.
    """
    
    def __init__(self, settings: Settings = None):
        self.settings = settings or Settings()
        self.wallet_monitor = None
        self.trading_system = None
    
    async def initialize(self):
        """Initialize the bridge and trading system."""
        if not TRADING_SYSTEM_AVAILABLE:
            logger.warning("Trading system not available")
            return False
        
        # Initialize wallet monitor
        self.wallet_monitor = WalletMonitor(
            rpc_url=self.settings.solana_rpc_url,
            settings=self.settings,
        )
        
        logger.info("Trading system bridge initialized")
        return True
    
    def connect_wallet(self, address: str) -> bool:
        """Connect a wallet for trading."""
        if not self.wallet_monitor:
            return False
        
        return self.wallet_monitor.add_wallet(address)
    
    def get_wallet_balance(self, address: str) -> Optional[float]:
        """Get wallet balance for trading decisions."""
        if not self.wallet_monitor or address not in self.wallet_monitor.wallets:
            return None
        
        wallet = self.wallet_monitor.wallets[address]
        
        # Return overridden balance if set, otherwise actual balance
        if wallet.balance_override is not None:
            return wallet.balance_override
        
        return wallet.balance_lamports / LAMPORTS_PER_SOL
    
    async def get_tradeable_balance(self, address: str, min_reserve: float = 0.5) -> float:
        """
        Get tradeable balance (total minus reserve).
        Uses complete balance - not restricted to initial.
        """
        balance = self.get_wallet_balance(address)
        
        if balance is None:
            return 0.0
        
        # Allow trading with full balance minus small reserve
        return max(0, balance - min_reserve)
    
    def get_state(self) -> Dict[str, Any]:
        """Get bridge state."""
        if not self.wallet_monitor:
            return {"error": "Not initialized"}
        
        return {
            "wallet_monitor": self.wallet_monitor.get_state(),
            "trading_system": "running" if self.trading_system else "stopped",
        }


class WebServerHandler(SimpleHTTPRequestHandler):
    """HTTP handler for integrated web server."""
    
    wallet_monitor: Optional[WalletMonitor] = None
    bridge: Optional[TradingSystemBridge] = None
    
    def __init__(self, *args, directory=None, **kwargs):
        web_dir = os.path.dirname(
            os.path.abspath(__file__)
        )
        if directory:
            web_dir = directory
        super().__init__(*args, directory=web_dir, **kwargs)
    
    def do_GET(self):
        """Handle GET requests."""
        parsed = urlparse(self.path)
        path = parsed.path
        
        # API endpoints
        if path == '/api/health':
            self._send_json({
                "status": "ok",
                "trading_system": TRADING_SYSTEM_AVAILABLE,
                "solana": SOLANA_AVAILABLE,
            })
            return
        
        if path == '/api/monitor/state':
            if self.wallet_monitor:
                state = self.wallet_monitor.get_state()
                self._send_json(state)
            else:
                self._send_json({"error": "Not initialized"})
            return
        
        if path == '/api/monitor/start':
            params = parse_qs(parsed.query)
            address = params.get('address', [None])[0]
            interval = int(params.get('interval', [10])[0])
            
            if not address:
                self._send_json({"error": "Address required"}, status=400)
                return
            
            if self.wallet_monitor:
                self.wallet_monitor.add_wallet(address)
                self._send_json({"status": "started", "address": address})
            else:
                self._send_json({"error": "Monitor not initialized"})
            return
        
        if path == '/api/monitor/stop':
            if self.wallet_monitor:
                self.wallet_monitor.stop_monitoring()
                self._send_json({"status": "stopped"})
            else:
                self._send_json({"error": "Monitor not initialized"})
            return
        
        if path == '/api/balance':
            params = parse_qs(parsed.query)
            address = params.get('address', [None])[0]
            
            if not address:
                self._send_json({"error": "Address required"}, status=400)
                return
            
            if self.wallet_monitor:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    result = loop.run_until_complete(
                        self.wallet_monitor.update_wallet(address)
                    )
                    self._send_json(result)
                finally:
                    loop.close()
            else:
                self._send_json({"error": "Monitor not initialized"})
            return
        
        if path == '/api/balance/override':
            params = parse_qs(parsed.query)
            address = params.get('address', [None])[0]
            override = params.get('value', [None])[0]
            
            if not address or override is None:
                self._send_json({"error": "Address and value required"}, status=400)
                return
            
            try:
                override_sol = float(override)
            except ValueError:
                self._send_json({"error": "Invalid value"}, status=400)
                return
            
            if self.wallet_monitor:
                success = self.wallet_monitor.set_balance_override(
                    address, override_sol
                )
                self._send_json({
                    "status": "ok" if success else "failed",
                    "address": address,
                    "override": override_sol,
                })
            else:
                self._send_json({"error": "Monitor not initialized"})
            return
        
        if path == '/api/trading/balance':
            """Get tradeable balance for trading system."""
            params = parse_qs(parsed.query)
            address = params.get('address', [None])[0]
            min_reserve = float(params.get('reserve', ['0.5'])[0])
            
            if not address:
                self._send_json({"error": "Address required"}, status=400)
                return
            
            if self.bridge:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    result = loop.run_until_complete(
                        self.bridge.get_tradeable_balance(address, min_reserve)
                    )
                    self._send_json({
                        "address": address,
                        "tradeable_balance": result,
                    })
                finally:
                    loop.close()
            else:
                self._send_json({"error": "Bridge not initialized"})
            return
        
        # Serve static files
        return super().do_GET()
    
    def _send_json(self, data: dict, status: int = 200):
        """Send JSON response."""
        response = json.dumps(data)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Content-Length', len(response))
        self.end_headers()
        self.wfile.write(response.encode())
    
    def log_message(self, format, *args):
        """Log messages."""
        logger.info(f"{self.client_address[0]} - {format % args}")


def run_server(port: int = 5001, host: str = 'localhost'):
    """Run the integrated web server."""
    # Initialize components
    monitor = WalletMonitor()
    bridge = TradingSystemBridge()
    
    WebServerHandler.wallet_monitor = monitor
    WebServerHandler.bridge = bridge
    
    # Get web directory
    web_dir = os.path.dirname(os.path.abspath(__file__))
    
    class CustomHandler(WebServerHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=web_dir, **kwargs)
    
    server_address = (host, port)
    
    try:
        httpd = HTTPServer(server_address, CustomHandler)
    except OSError as e:
        logger.error(f"Failed to bind to {host}:{port} - {e}")
        sys.exit(1)
    
    logger.info(f"Integrated server started on http://{host}:{port}")
    logger.info(f"Web dashboard: http://{host}:{port}/")
    logger.info(f"API endpoints:")
    logger.info(f"  /api/monitor/state   - Get monitor state")
    logger.info(f"  /api/monitor/start?address=XXX  - Start monitoring")
    logger.info(f"  /api/monitor/stop   - Stop monitoring")
    logger.info(f"  /api/balance?address=XXX  - Get balance")
    logger.info(f"  /api/balance/override?address=XXX&value=X  - Set override")
    logger.info(f"  /api/trading/balance?address=XXX  - Get tradeable balance")
    
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        httpd.shutdown()


async def async_main():
    """Async main for programmatic usage."""
    bridge = TradingSystemBridge()
    await bridge.initialize()
    
    # Example: Connect a wallet
    bridge.connect_wallet("Fq9tKBb7eJVJ59sCL6RdafvfHtefGwB4T6roQFd4Cvqm")
    
    # Get tradeable balance
    balance = await bridge.get_tradeable_balance(
        "Fq9tKBb7eJVJ59sCL6RdafvfHtefGwB4T6roQFd4Cvqm"
    )
    print(f"Tradeable balance: {balance} SOL")
    
    # Get state
    print(bridge.get_state())


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description='Solana Wallet Web Integration'
    )
    parser.add_argument('--port', '-p', type=int, default=5001)
    parser.add_argument('--host', '-H', default='localhost')
    args = parser.parse_args()
    
    run_server(args.port, args.host)


if __name__ == '__main__':
    main()
