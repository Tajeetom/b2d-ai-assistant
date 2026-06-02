ig# Solana Wallet Web Dashboard

A modern web-based dashboard for connecting to and monitoring Solana wallets with start/stop functionality and balance override capabilities.

## Features

- **Wallet Connection**: Input any Solana wallet address or generate a new wallet
- **Live Balance Monitoring**: Real-time balance updates via Solana RPC
- **Balance Override**: Override the blockchain balance with a custom value (uses complete balance, not restricted to initial)
- **Start/Stop Controls**: Start and stop monitoring with a single click
- **Transaction History**: View recent transactions
- **Activity Logging**: Full activity log with timestamps

## Files

```
solana_wallet_web/
├── index.html          # Main web dashboard
├── styles.css       # Terminal-style modern UI
├── app.js           # Frontend application logic
├── server.py       # Python server with Solana RPC integration
├── integration.py  # Integration with trading system
└── README.md      # This file
```

## Quick Start

### Option 1: Open Directly in Browser

Simply open `index.html` in your web browser:

```bash
# macOS
open solana_wallet_web/index.html

# Linux
xdg-open solana_wallet_web/index.html

# Windows
start solana_wallet_web/index.html
```

### Option 2: Run Python Server

```bash
cd solana_wallet_web
python server.py
# Server runs on http://localhost:5000
```

### Option 3: Run Integrated Server (with trading system)

```bash
cd solana_wallet_web
python integration.py
# Server runs on http://localhost:5001
```

## Usage

### Connecting a Wallet

1. Enter a Solana address (base58, 32-44 characters)
   - Example: `Fq9tKBb7eJVJ59sCL6RdafvfHtefGwB4T6roQFd4Cvqm`
2. Click **Connect** or press Enter

### Starting Monitoring

1. Click **Start Monitoring** button
2. Balance updates automatically every 10 seconds (configurable)
3. View activity in the log section

### Stopping Monitoring

1. Click **Stop Monitoring** button
2. Monitoring stops, but connection remains

### Balance Override

1. Click on the balance field in "Complete Balance" section
2. Enter any value (in SOL or lamports)
3. Press Enter to apply override

**Note**: The override allows you to use any balance value for trading decisions, not restricted to the initial on-chain balance.

## API Endpoints

When running the Python server:

| Endpoint | Description |
|----------|-------------|
| `/api/health` | Health check |
| `/api/balance?address=XXX` | Get wallet balance |
| `/api/balance/override?address=XXX&value=X` | Set balance override |
| `/api/monitor/state` | Get monitoring state |
| `/api/monitor/start?address=XXX` | Start monitoring |
| `/api/monitor/stop` | Stop monitoring |
| `/api/trading/balance?address=XXX` | Get tradeable balance |

## Integration with Trading System

The `integration.py` module provides a bridge between the web dashboard and your existing trading system:

```python
from solana_wallet_web.integration import WalletMonitor, TradingSystemBridge

# Initialize bridge
bridge = TradingSystemBridge()
await bridge.initialize()

# Connect wallet
bridge.connect_wallet("FQ9...")

# Get complete balance (not restricted to initial)
balance = bridge.get_wallet_balance("FQ9...")

# Get tradeable balance (balance minus reserve)
tradeable = await bridge.get_tradeable_balance("FQ9...")
```

## Configuration

Environment variables:

| Variable | Description | Default |
|----------|-------------|---------|
| `SOLANA_RPC_URL` | Solana RPC endpoint | `https://api.mainnet-beta.solana.com` |
| `SOLANA_RPC_API_KEY` | API key for premium RPC | (none) |

## Requirements

- **Python 3.8+**
- **solana-py** (optional, for async RPC)
- **aiohttp** (optional, for async operations)

Install:

```bash
pip install aiohttp
pip install solana
```

## Notes

- Uses complete balance - not restricted to initial balance
- Balance override affects trading decisions but not on-chain data
- For production use, replace the public RPC with a dedicated endpoint (Helius, QuickNode, Alchemy)
