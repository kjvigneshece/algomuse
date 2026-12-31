"""Auto paper runner — engines watch live data and fire PAPER trades.

No order placement anywhere. Positions exist only in this process and
in data/ledger.csv. Rules are the basic draft logic from config.json;
they are unproven and exist to be measured honestly on paper.
"""

from collections import deque
import threading
import time
from datetime import datetime, timedelta, timezone

from engine.engines import PaperEngine, load_config
from engine.paper_ledger import log_trade

IST = timezone(timedelta(hours=5, minutes=30))
INDEX_TOKENS = {"NIFTY": ("NSE", "99926000"), "BANKNIFTY": ("NSE", "99926009"),
                "SENSEX": ("BSE", "99919000")}
TRADE_INDICES = ("NIFTY", "SENSEX")  # engines trade these; BankNifty is display-only for now
COSTS_PER_TRADE = 50.0
SETUPS = {"Legacy": "TREND_15MIN", "Champion": "MOMENTUM_5MIN",
          "Supreme": "RANGE_REJECTION", "Expiry Blast": "EXPIRY_BREAKOUT",
          "Fire Bolt": "SPIKE_1MIN"}


def ist_now():
    return datetime.now(IST)


def market_open(now=None):
    now = now or ist_now()
    return now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 30)


class Runner:
    def __init__(self, feed):
        self.feed = feed
        cfg = load_config()
        self.cfg = cfg
        self.engines = {e["name"]: PaperEngine(e) for e in cfg["engines"]}
        self.samples = {name: [] for name in INDEX_TOKENS}  # (ts, ltp)
        self.session = {name: {"high": None, "low": None} for name in INDEX_TOKENS}
        self.positions = {}  # engine name -> position dict
        self.day_pnl = 0.0
        self.day = None
        self.last_quotes = {}
        self.last_tick_at = None
        self.tick_count = 0
        self.last_error = None
        self.events = deque(maxlen=200)
        self.log("Runner initialised — paper only, real orders locked")
        self.running = False
        self._instruments = None

    def log(self, message):
        stamp = ist_now().strftime("%H:%M:%S")
        self.events.append(f"[{stamp}] {message}")

    # --- instruments -------------------------------------------------
    def atm_option(self, index, spot, option_type):
        """Nearest-expiry ATM option contract from the scrip master."""
        if self._instruments is None:
            self._instruments = self.feed.scrip_master()
        seg = "NFO" if index == "NIFTY" else "BFO"
        today = ist_now().date()
        best = None
        for row in self._instruments:
            if row.get("exch_seg") != seg or row.get("name") != index:
                continue
            symbol = row.get("symbol", "")
            if not symbol.endswith(option_type):
                continue
            try:
                expiry = datetime.strptime(row["expiry"], "%d%b%Y").date()
                strike = float(row["strike"]) / 100.0
            except (KeyError, ValueError):
                continue
            if expiry < today:
                continue
            score = (expiry, abs(strike - spot))
            if best is None or score < best[0]:
                best = (score, row, strike, expiry)
        if best is None:
            return None
        _, row, strike, expiry = best
        return {"token": row["token"], "symbol": row["symbol"],
                "strike": strike, "expiry": str(expiry),
                "lot_size": int(float(row.get("lotsize", 1))),
                "exchange": seg}

    # --- signals -----------------------------------------------------
    def _change_pct(self, index, minutes):
        samples = self.samples[index]
        if len(samples) < 2:
            return None
        now_ts, now_price = samples[-1]
        target = now_ts - minutes * 60
        past = None
        for ts, price in samples:
            if ts <= target:
                past = price
            else:
                break
        if past is None:
            return None
        return 100.0 * (now_price - past) / past

    def signal(self, engine_name, index):
        """Return 'CE', 'PE' or None from draft rules."""
        now = ist_now()
        spot = self.last_quotes.get(index)
        if spot is None:
            return None
        if engine_name == "Legacy":
            change = self._change_pct(index, 15)
            if change is None:
                return None
            return "CE" if change > 0.15 else "PE" if change < -0.15 else None
        if engine_name == "Champion":
            change = self._change_pct(index, 5)
            if change is None:
                return None
            return "CE" if change > 0.10 else "PE" if change < -0.10 else None
        if engine_name == "Fire Bolt":
            change = self._change_pct(index, 1)
            if change is None:
                return None
            return "CE" if change > 0.07 else "PE" if change < -0.07 else None
        if engine_name == "Supreme":
            high = self.session[index]["high"]
            low = self.session[index]["low"]
            change = self._change_pct(index, 5)
            if high is None or change is None:
                return None
            if spot < high * 0.9992 and change < -0.08:
                return "PE"
            if spot > low * 1.0008 and change > 0.08:
                return "CE"
            return None
        if engine_name == "Expiry Blast":
            # Only when today's nearest expiry is today; checked by caller
            # through contract expiry. Breakout of the session range so far
            # with 5-minute momentum.
            change = self._change_pct(index, 5)
            high = self.session[index]["high"]
            low = self.session[index]["low"]
            if change is None or high is None:
                return None
            if spot >= high and change > 0.05:
                return "CE"
            if spot <= low and change < -0.05:
                return "PE"
            return None
        return None

    # --- paper positions ---------------------------------------------
    def _open(self, engine, index, option_type):
        spot = self.last_quotes[index]
        contract = self.atm_option(index, spot, option_type)
        if contract is None:
            return
        if engine.name == "Expiry Blast" and contract["expiry"] != str(ist_now().date()):
            return
        quote = self.feed.quote({contract["exchange"]: [contract["token"]]})
        fetched = quote.get("fetched") or []
        if not fetched:
            return
        premium = float(fetched[0]["ltp"])
        if premium <= 0:
            return
        engine.trades_today += 1
        self.log(f"[EXECUTION] {engine.name} SIGNAL {index} {option_type} - paper entry "
                 f"{contract['symbol']} @ {premium}")
        self.positions[engine.name] = {
            "engine": engine.name, "index": index, "contract": contract,
            "option_type": option_type, "entry": premium, "peak": premium,
            "opened": ist_now().isoformat(timespec="seconds"),
        }

    def _close(self, engine, reason):
        pos = self.positions.pop(engine.name)
        contract = pos["contract"]
        quote = self.feed.quote({contract["exchange"]: [contract["token"]]})
        fetched = quote.get("fetched") or []
        exit_premium = float(fetched[0]["ltp"]) if fetched else pos["entry"]
        now = ist_now()
        saved = log_trade({
            "date": str(now.date()), "time": now.strftime("%H:%M:%S"),
            "opened_time": pos["opened"][11:19],
            "engine": engine.name, "setup": SETUPS.get(engine.name, ""),
            "index": pos["index"], "contract": contract["symbol"],
            "strike": contract["strike"], "option_type": pos["option_type"],
            "entry_premium": pos["entry"], "exit_premium": exit_premium,
            "lots": self.cfg["lot_size"], "lot_size": contract["lot_size"],
            "costs_inr": COSTS_PER_TRADE, "exit_reason": reason,
        })
        self.day_pnl += saved["pnl_inr"]
        self.log(f"[EXECUTION] {engine.name} EXIT {pos['index']} {pos['option_type']} "
                 f"@ {exit_premium} ({reason}) PnL {saved['pnl_inr']}")
        return saved

    def tick(self):
        now = ist_now()
        if self.day != now.date():
            self.day = now.date()
            self.day_pnl = 0.0
            for engine in self.engines.values():
                engine.trades_today = 0
            self.samples = {name: [] for name in INDEX_TOKENS}
            self.session = {name: {"high": None, "low": None} for name in INDEX_TOKENS}
        tokens = {}
        for seg, token in INDEX_TOKENS.values():
            tokens.setdefault(seg, []).append(token)
        quote = self.feed.quote(tokens)
        for row in quote.get("fetched", []):
            for name, (seg, token) in INDEX_TOKENS.items():
                if row.get("symbolToken") == token:
                    ltp = float(row["ltp"])
                    self.last_quotes[name] = ltp
                    self.last_tick_at = time.time()
                    self.tick_count += 1
                    self.samples[name].append((time.time(), ltp))
                    self.samples[name] = self.samples[name][-2000:]
                    s = self.session[name]
                    s["high"] = ltp if s["high"] is None else max(s["high"], ltp)
                    s["low"] = ltp if s["low"] is None else min(s["low"], ltp)
        kill = self.cfg.get("kill_switch") or \
            self.day_pnl <= -abs(self.cfg["max_daily_loss_inr"])
        square_off = (now.hour, now.minute) >= (15, 20)
        for engine in self.engines.values():
            if engine.name in self.positions:
                pos = self.positions[engine.name]
                contract = pos["contract"]
                q = self.feed.quote({contract["exchange"]: [contract["token"]]})
                fetched = q.get("fetched") or []
                if fetched:
                    premium = float(fetched[0]["ltp"])
                    pos["peak"] = max(pos["peak"], premium)
                    pos["current"] = premium
                    reason = engine.check_exit(pos["entry"], premium, pos["peak"])
                    if reason or square_off or kill:
                        self._close(engine, reason or
                                    ("SQUARE_OFF" if square_off else "KILL_SWITCH"))
                continue
            if kill or square_off or not engine.can_trade():
                continue
            for index in TRADE_INDICES:
                option_type = self.signal(engine.name, index)
                if option_type:
                    self._open(engine, index, option_type)
                    break

    def set_engine_enabled(self, name, enabled):
        engine = self.engines.get(name)
        if engine is None:
            return False
        engine.enabled = bool(enabled)
        self.log(f"{name} {'ENABLED' if enabled else 'DISABLED'} by user")
        return True

    def set_kill_switch(self, on):
        self.cfg["kill_switch"] = bool(on)
        self.log(f"KILL SWITCH {'ON - all engines stopped' if on else 'OFF'} by user")

    def status(self):
        return {
            "running": self.running,
            "market_open": market_open(),
            "paper_only": True,
            "real_orders_locked": True,
            "last_quotes": self.last_quotes,
            "tick_age_seconds": (round(time.time() - self.last_tick_at, 1)
                                 if self.last_tick_at else None),
            "day_pnl_inr": round(self.day_pnl, 2),
            "kill_switch": bool(self.cfg.get("kill_switch")),
            "max_daily_loss_inr": self.cfg.get("max_daily_loss_inr"),
            "session": {k: {"high": v["high"], "low": v["low"]}
                        for k, v in self.session.items()},
            "tick_count": self.tick_count,
            "open_positions": [
                {"engine": p["engine"], "setup": SETUPS.get(p["engine"], ""),
                 "index": p["index"], "symbol": p["contract"]["symbol"],
                 "strike": p["contract"]["strike"],
                 "expiry": p["contract"]["expiry"],
                 "option_type": p["option_type"], "entry": p["entry"],
                 "current": p.get("current"), "opened": p["opened"],
                 "qty": p["contract"]["lot_size"] * self.cfg["lot_size"],
                 "sl_premium": round(p["entry"] * (1 - self.engines[p["engine"]].stop_loss_pct / 100), 2),
                 "target_premium": round(p["entry"] * (1 + self.engines[p["engine"]].target_pct / 100), 2),
                 "floating_pnl": (round((p["current"] - p["entry"]) * p["contract"]["lot_size"] * self.cfg["lot_size"], 2)
                                  if p.get("current") else None)}
                for p in self.positions.values()],
            "engines": {name: {"enabled": e.enabled,
                               "trades_today": e.trades_today,
                               "max_trades_per_day": e.max_trades_per_day}
                        for name, e in self.engines.items()},
            "last_error": self.last_error,
            "events": list(self.events)[-80:],
        }

    def run_forever(self, poll_seconds=2):
        self.running = True
        while True:
            try:
                if market_open():
                    if not self.feed.jwt:
                        self.feed.login()
                        self.log("Angel One login OK - market data connected")
                    self.tick()
                    self.last_error = None
            except Exception as exc:  # keep the runner alive, report honestly
                self.last_error = str(exc)[:300]
                self.log(f"[RISK] ERROR: {self.last_error}")
                self.feed.jwt = None
                # Back off on rate limits instead of hammering the API.
                if "429" in self.last_error or "rate" in self.last_error.lower():
                    time.sleep(30)
                    continue
            time.sleep(poll_seconds)


def start_in_background(feed):
    runner = Runner(feed)
    thread = threading.Thread(target=runner.run_forever, daemon=True)
    thread.start()
    return runner
