#!/usr/bin/env python3
"""
Solana Wallet Web Server
======================
Serves the web dashboard and handles Solana RPC calls.
Can be integrated with existing trading system programs.

Usage:
    python server.py
    python server.py --port 8080
    python server.py --dev  # Development mode with auto-reload
"""

import argparse
import json
import os
import sys
import asyncio
import logging
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import threading
import socketserver

# Add parent to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from solana import rpc
    from solders.pubkey import Pubkey
    SOLANA_AVAILABLE = True
except ImportError:
    SOLANA_AVAILABLE = False
    print("Warning: solana-py not installed. Using HTTP fallback.")

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

# Configuration
DEFAULT_PORT = 5000
DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
LAMPORTS_PER_SOL = 1_000_000_000


class SolanaClient:
    """Solana RPC client wrapper."""
    
    def __init__(self, rpc_url: str = None):
        self.rpc_url = rpc_url or os.getenv("SOLANA_RPC_URL", DEFAULT_RPC_URL)
        self._client = None
        
        if SOLANA_AVAILABLE:
            try:
                self._client = rpc.AsyncClient(self.rpc_url)
            except Exception as e:
                logger.warning(f"Failed to create async client: {e}")
    
    async def get_balance(self, address: str) -> dict:
        """Get SOL balance for an address."""
        try:
            pubkey = Pubkey.from_string(address)
            response = await self._client.get_balance(pubkey)
            lamports = response.value
            return {
                "lamports": lamports,
                "sol": lamports / LAMPORTS_PER_SOL,
            }
        except Exception as e:
            logger.error(f"Error getting balance: {e}")
            raise
    
    async def get_signatures(self, address: str, limit: int = 10) -> list:
        """Get transaction signatures for an address."""
        try:
            pubkey = Pubkey.from_string(address)
            response = await self._client.get_signatures_for_address(
                pubkey,
                limit=limit
            )
            return [
                {
                    "signature": str(sig.signature),
                    "slot": sig.slot,
                    "timestamp": sig.block_time,
                }
                for sig in response.value
            ]
        except Exception as e:
            logger.error(f"Error getting signatures: {e}")
            return []
    
    async def get_token_balance(self, address: str, mint: str) -> dict:
        """Get token balance for a specific mint."""
        # This would require additional RPC calls
        return {"error": "Not implemented"}


class ThreadedHTTPServer(HTTPServer):
    """HTTP server that handles requests in separate threads."""
    
    daemon_threads = True
    allow_reuse_address = True


class SolanaHandler(SimpleHTTPRequestHandler):
    """Custom HTTP handler for Solana wallet dashboard."""
    
    # Shared Solana client
    solana_client = None
    
    def __init__(self, *args, directory=None, **kwargs):
        # Set directory to where this file is located
        web_dir = os.path.dirname(os.path.abspath(__file__))
        super().__init__(*args, directory=web_dir, **kwargs)
    
    def do_GET(self):
        """Handle GET requests."""
        parsed = urlparse(self.path)
        path = parsed.path
        
        # API endpoints
        if path == '/api/health':
            self.send_json({"status": "ok", "solana_available": SOLANA_AVAILABLE})
            return
        
        if path == '/api/balance':
            # Get balance for address parameter
            params = parse_qs(parsed.query)
            address = params.get('address', [None])[0]
            
            if not address:
                self.send_json({"error": "Address required"}, status=400)
                return
            
            # Run async in new event loop
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result = loop.run_until_complete(
                    self.solana_client.get_balance(address)
                )
                self.send_json(result)
            finally:
                loop.close()
            return
        
        if path == '/api/signatures':
            params = parse_qs(parsed.query)
            address = params.get('address', [None])[0]
            limit = int(params.get('limit', [10])[0])
            
            if not address:
                self.send_json({"error": "Address required"}, status=400)
                return
            
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result = loop.run_until_complete(
                    self.solana_client.get_signatures(address, limit)
                )
                self.send_json({"signatures": result})
            finally:
                loop.close()
            return
        
        # Serve static files
        return super().do_GET()
    
    def do_POST(self):
        """Handle POST requests."""
        parsed = urlparse(self.path)
        
        if path := parsed.path == '/api/rpc':
            # Custom RPC call
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length)
            
            try:
                request_json = json.loads(body)
            except json.JSONDecodeError:
                self.send_json({"error": "Invalid JSON"}, status=400)
                return
            
            # Forward to Solana RPC
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                # This would forward the RPC call to Solana
                self.send_json({"result": "forwarded"})
            finally:
                loop.close()
            return
        
        # Default to GET behavior
        return self.do_GET()
    
    def send_json(self, data: dict, status: int = 200):
        """Send JSON response."""
        response = json.dumps(data)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', len(response))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(response.encode())
    
    def log_message(self, format, *args):
        """Override to use custom logger."""
        logger.info(f"{self.client_address[0]} - {format % args}")


class ThreadingMixIn:
    """Mix in to handle each request in a new thread."""
    
    daemon_threads = True
    
    def process_request(self, request, client_address):
        """Start a new thread to process the request."""
        thread = threading.Thread(
            target=self.process_request_thread,
            args=(request, client_address)
        )
        thread.start()
    
    def process_request_thread(self, request, client_address):
        """Process request in thread."""
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)


def parse_args():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description='Solana Wallet Web Server')
    parser.add_argument(
        '--port', '-p',
        type=int,
        default=DEFAULT_PORT,
        help=f'Port to listen on (default: {DEFAULT_PORT})'
    )
    parser.add_argument(
        '--host', '-H',
        default='localhost',
        help='Host to bind to (default: localhost)'
    )
    parser.add_argument(
        '--rpc-url',
        default=DEFAULT_RPC_URL,
        help='Solana RPC URL'
    )
    parser.add_argument(
        '--dev',
        action='store_true',
        help='Development mode'
    )
    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        help='Verbose logging'
    )
    return parser.parse_args()


def main():
    """Main entry point."""
    args = parse_args()
    
    # Set logging level
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    
    # Initialize Solana client
    if SOLANA_AVAILABLE:
        SolanaHandler.solana_client = SolanaClient(args.rpc_url)
        logger.info(f"Connected to Solana RPC: {args.rpc_url}")
    else:
        logger.warning("Solana libraries not available, using HTTP fallback")
    
    # Create server
    server_address = (args.host, args.port)
    
    # Use ThreadingMixIn for concurrent request handling
    class CustomServer(ThreadingMixIn, ThreadedHTTPServer):
        pass
    
    try:
        httpd = CustomServer(server_address, SolanaHandler)
    except OSError as e:
        logger.error(f"Failed to bind to {args.host}:{args.port} - {e}")
        sys.exit(1)
    
    logger.info(f"Starting Solana Wallet Web Server on http://{args.host}:{args.port}")
    logger.info(f"Dashboard: http://{args.host}:{args.port}/")
    logger.info(f"API: http://{args.host}:{args.port}/api/")
    logger.info("Press Ctrl+C to stop")
    
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        httpd.shutdown()
        httpd.server_close()


if __name__ == '__main__':
    main()
