# Trading System (GitHub Package)

This folder contains a GitHub-uploadable copy of the original project.

## Entry points

- **Terminal dashboards**
  - `python dashboard.py`
  - `python dashboard_live.py` (simulation mode by default; set `SIMULATION_MODE=false` for live monitoring)

- **Trading system**
  - `python main.py`  
    - simulation: `SIMULATION_MODE=true INITIAL_CAPITAL=1000 python main.py`
    - live (IBKR): run with a configured TWS/Gateway and `SIMULATION_MODE=false`

- **Bots**
  - `python run_crypto_bot.py` (toy crypto simulator)
  - `python run_dex_live.py` (DexScreener momentum strategy)
  - `python run_sniper_paper.py` (Solana sniper strategy in paper/simulation mode)

## Setup

```bash
python -m pip install -r requirements.txt
```

## Notes

The project expects environment variables for API keys / RPC URLs / private keys (Solana + optional CMC/Jupiter).
