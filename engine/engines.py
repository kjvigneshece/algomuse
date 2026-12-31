"""AlgoMuse paper engines — DRAFT basic logic, paper trading only.

Real orders are LOCKED. Engines fire paper trades only when a live
options data feed is connected (broker API). Until then this module
only loads rules and evaluates them against supplied market snapshots.
"""

import json
import os

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.json")


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


class PaperEngine:
    def __init__(self, cfg):
        self.name = cfg["name"]
        self.role = cfg["role"]
        self.enabled = cfg["enabled"]
        self.entry_trigger = cfg["entry_trigger"]
        self.stop_loss_pct = cfg["stop_loss_pct"]
        self.target_pct = cfg["target_pct"]
        self.trailing_stop_loss_pct = cfg["trailing_stop_loss_pct"]
        self.max_trades_per_day = cfg["max_trades_per_day"]
        self.trades_today = 0

    def can_trade(self, kill_switch=False):
        return self.enabled and not kill_switch and self.trades_today < self.max_trades_per_day

    def exit_levels(self, entry_premium):
        """Stop-loss and target premium levels for a paper trade."""
        return {
            "stop_loss": round(entry_premium * (1 - self.stop_loss_pct / 100), 2),
            "target": round(entry_premium * (1 + self.target_pct / 100), 2),
        }

    def check_exit(self, entry_premium, current_premium, peak_premium):
        levels = self.exit_levels(entry_premium)
        if current_premium <= levels["stop_loss"]:
            return "STOP_LOSS"
        if current_premium >= levels["target"]:
            return "TARGET"
        # Breakeven lock: once +15%, never give it all back.
        if peak_premium >= entry_premium * 1.15 and \
                current_premium <= entry_premium * 1.01:
            return "BREAKEVEN_LOCK"
        trail_floor = peak_premium * (1 - self.trailing_stop_loss_pct / 100)
        if peak_premium > entry_premium and current_premium <= trail_floor:
            return "TRAILING_STOP"
        return None


def main():
    cfg = load_config()
    assert cfg["paper_only"] and cfg["real_orders_locked"], "Paper lock must stay on"
    print("AlgoMuse — PAPER TESTING ONLY, real orders locked")
    print(f"Lot size: {cfg['lot_size']} | Max daily loss: Rs {cfg['max_daily_loss_inr']}")
    for engine_cfg in cfg["engines"]:
        e = PaperEngine(engine_cfg)
        print(f"\n{e.name} — {e.role}")
        print(f"  Entry : {e.entry_trigger}")
        print(f"  SL {e.stop_loss_pct}% | Target {e.target_pct}% | "
              f"Trail {e.trailing_stop_loss_pct}% | Max {e.max_trades_per_day} trades/day")
    print("\nStatus: waiting for data feed (broker API) — engines cannot fire yet.")


if __name__ == "__main__":
    main()
