"""Paper trade ledger — CSV based, honest stats.

Stats always show win rate WITH average win/loss, profit factor,
costs and drawdown. Win rate alone is not profit.
"""

import csv
import os

from engine.persistence import load_state, save_state

LEDGER_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "ledger.csv")
FIELDS = ["date", "time", "opened_time", "engine", "setup", "index",
          "contract", "strike", "option_type",
          "entry_premium", "exit_premium", "lots", "lot_size",
          "costs_inr", "pnl_inr", "result", "exit_reason"]


def log_trade(row):
    row = dict(row)
    gross = (row["exit_premium"] - row["entry_premium"]) * row["lots"] * row["lot_size"]
    row["pnl_inr"] = round(gross - row.get("costs_inr", 0), 2)
    row["result"] = "WIN" if row["pnl_inr"] > 0 else "LOSS" if row["pnl_inr"] < 0 else "FLAT"
    os.makedirs(os.path.dirname(LEDGER_PATH), exist_ok=True)
    new_file = not os.path.exists(LEDGER_PATH)
    with open(LEDGER_PATH, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in FIELDS})
    state = load_state()
    state["trades"] = state.get("trades", []) + [
        {k: row.get(k, "") for k in FIELDS}]
    save_state(state)
    return row


def load_trades():
    state = load_state()
    if state.get("trades"):
        return state["trades"]
    if not os.path.exists(LEDGER_PATH):
        return []
    with open(LEDGER_PATH) as f:
        return list(csv.DictReader(f))


def stats(trades):
    trades=sorted(trades,key=lambda t:str(t.get("exit_time") or t.get("time") or ""))
    pnls = [float(t["pnl_inr"]) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    equity, peak, max_dd = 0.0, 0.0, 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        "trades": len(pnls),
        "total_pnl_inr": round(sum(pnls), 2),
        "win_rate_pct": round(100 * len(wins) / len(pnls), 1) if pnls else None,
        "avg_win_inr": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss_inr": round(sum(losses) / len(losses), 2) if losses else None,
        "profit_factor": round(sum(wins) / abs(sum(losses)), 2) if losses else None,
        "max_drawdown_inr": round(max_dd, 2),
    }
