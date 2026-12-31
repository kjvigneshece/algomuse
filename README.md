# AlgoMuse — Algo Trading Paper Dashboard

Vignesh-oda algo trading paper-trading dashboard. Video-la paatha 5-engine concept:
Legacy, Champion, Supreme, Expiry Blast, Fire Bolt.

## ⚠️ Paper trading only

Real orders are LOCKED. Indha code real money trade pannaadhu.
Paper-la system prove aana apram dhaan real capital pathi yosikkanum.
Win rate mattum profit illa — average win/loss, profit factor, costs, drawdown ellame paakanum.

## Structure

- `dashboard/index.html` — dark dashboard page (today paper P&L, 5 engine cards,
  trades table, scoreboard, risk controls). Browser-la open panna podhum.
- `engine/engines.py` — 5 engines-oda basic draft logic (paper only).
- `engine/config.json` — engine settings: entry, stop-loss %, target %,
  trailing stop-loss, max trades, 1-lot sizing.
- `engine/paper_ledger.py` — paper trades save panna ledger (CSV).
- `data/ledger.csv` — paper trade history.

## Data feed

Engines automatic-a paper trade fire panna live options data feed venum
(broker API: Angel One SmartAPI / Upstox / Zerodha Kite / Dhan).
Feed connect panra varaikkum engines "waiting for data feed" dhaan.
API keys-a code-la poda koodaadhu — environment variables use pannanum.

## Run

```bash
python3 engine/engines.py        # engine rules print pannum (paper only)
open dashboard/index.html        # dashboard paakalaam
```
