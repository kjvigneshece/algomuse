# AlgoMuse — Algo Trading Paper Dashboard

Algo trading paper-trading dashboard with five engines:
Legacy, Champion, Supreme, Expiry Blast, Fire Bolt.

## Paper trading only

Real orders are LOCKED. This code never trades real money.
Real capital is considered only after the system proves itself on paper.
Win rate alone is not profit — average win/loss, profit factor, costs
and drawdown are always shown alongside it.

## Structure

- `app.py` — Python web app (standard library only). Serves the
  dashboard and a JSON API: `/api/config`, `/api/trades`, `/api/stats`.
- `dashboard/index.html` — dark dashboard page served by `app.py`
  (today's paper P&L, five engine cards, trades table, scoreboard,
  risk controls).
- `engine/engines.py` — basic draft logic for the five engines (paper only).
- `engine/config.json` — engine settings: entry trigger, stop-loss %,
  target %, trailing stop-loss, max trades, 1-lot sizing.
- `engine/paper_ledger.py` — paper trade ledger (CSV) and honest stats.
- `data/ledger.csv` — paper trade history.

## Data feed

Engines need a live options data feed (broker API: Angel One SmartAPI,
Upstox, Zerodha Kite or Dhan) to fire paper trades automatically.
Until a feed is connected, engines show "waiting for data feed".
Never put API keys in code — use environment variables.

## Run

```bash
python3 app.py                # dashboard at http://localhost:8000
python3 engine/engines.py     # print engine rules (paper only)
```

## Workflow

All changes go through a pull request. Never push directly to `main`.

<!-- auto-deploy test 2026-12-31 -->
