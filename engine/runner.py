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
from engine.persistence import (load_state, persistence_status, save_insight,
                                save_state)

IST = timezone(timedelta(hours=5, minutes=30))
INDEX_TOKENS = {"NIFTY": ("NSE", "99926000"), "BANKNIFTY": ("NSE", "99926009"),
                "SENSEX": ("BSE", "99919000")}
TRADE_INDICES = ("NIFTY", "SENSEX")  # engines trade these; BankNifty is display-only for now
COSTS_PER_TRADE = 50.0
SETUPS = {"Legacy": "TREND_15MIN", "Champion": "MOMENTUM_5MIN",
          "Supreme": "RANGE_REJECTION", "Expiry Blast": "EXPIRY_BREAKOUT",
          "Fire Bolt": "SPIKE_1MIN", "AI Manual": "AI_ANALYSIS"}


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
        self.engines["AI Manual"] = PaperEngine({
            "name": "AI Manual", "enabled": False,
            "role": "Manual trades from AI Analysis tab",
            "entry_trigger": "User presses BUY", "index": ["NIFTY", "SENSEX"],
            "stop_loss_pct": 25,
            "target_pct": 50, "trailing_stop_loss_pct": 15,
            "max_trades_per_day": 99})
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
        self._candle_cache = {}
        self._last_insight_at = 0
        self.latest_insight = None
        self.log("Runner initialised — paper only, real orders locked")
        self.running = False
        self._instruments = None
        self._restore()

    def _restore(self):
        try:
            state = load_state()
            today = str(ist_now().date())
            if state.get("day") == today:
                self.day_pnl = float(state.get("day_pnl") or 0)
                for name, count in (state.get("trades_today") or {}).items():
                    if name in self.engines:
                        self.engines[name].trades_today = int(count)
                for name, pos in (state.get("positions") or {}).items():
                    if name not in self.engines:
                        self.engines[name] = PaperEngine({
                            "name": name, "enabled": False,
                            "role": "Manual trades from AI Analysis tab",
                            "entry_trigger": "User presses BUY",
                            "index": [pos.get("index", "NIFTY")],
                            "stop_loss_pct": pos.get("sl_pct", 25),
                            "target_pct": pos.get("target_pct", 50),
                            "trailing_stop_loss_pct": 15,
                            "max_trades_per_day": 99})
                    self.positions[name] = pos
                if self.positions:
                    self.log(f"[TELEMETRY] Restored {len(self.positions)} "
                             "open paper position(s) after restart")
        except Exception:
            pass

    def _persist(self):
        try:
            state = load_state()
            state["day"] = str(ist_now().date())
            state["day_pnl"] = self.day_pnl
            state["trades_today"] = {n: e.trades_today
                                     for n, e in self.engines.items()}
            state["positions"] = {
                name: {**pos,
                       "sl_pct": self.engines[name].stop_loss_pct,
                       "target_pct": self.engines[name].target_pct}
                for name, pos in self.positions.items()}
            save_state(state)
        except Exception:
            pass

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
            return "CE" if change > 0.12 else "PE" if change < -0.12 else None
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
        self._persist()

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
            "engine": engine.name,
            "setup": SETUPS.get(engine.name, "AI_ANALYSIS"
                                if engine.name.startswith("AI Manual") else ""),
            "index": pos["index"], "contract": contract["symbol"],
            "strike": contract["strike"], "option_type": pos["option_type"],
            "entry_premium": pos["entry"], "exit_premium": exit_premium,
            "lots": pos.get("lots", self.cfg["lot_size"]),
            "lot_size": contract["lot_size"],
            "costs_inr": COSTS_PER_TRADE, "exit_reason": reason,
        })
        self.day_pnl += saved["pnl_inr"]
        self.log(f"[EXECUTION] {engine.name} EXIT {pos['index']} {pos['option_type']} "
                 f"@ {exit_premium} ({reason}) PnL {saved['pnl_inr']}")
        self._persist()
        return saved

    def tick(self):
        now = ist_now()
        if self.day is None:
            self.day = now.date()  # first tick after restore: keep counts
        elif self.day != now.date():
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
        # Kill switch ON = loss cap active: square off + stop ONLY
        # when day loss reaches the cap. OFF = no cap at all.
        self.auto_stop_active = bool(
            self.cfg.get("kill_switch") and
            self.day_pnl <= -abs(self.cfg["max_daily_loss_inr"]))
        kill = self.auto_stop_active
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
                    if reason is None:
                        opened = datetime.fromisoformat(pos["opened"])
                        age_min = (now.replace(tzinfo=None) -
                                   opened.replace(tzinfo=None)).total_seconds() / 60
                        if age_min >= 45 and pos["peak"] < pos["entry"] * 1.10:
                            reason = "TIME_STOP"
                    if reason or square_off or kill:
                        self._close(engine, reason or
                                    ("SQUARE_OFF" if square_off else "KILL_SWITCH"))
                continue
            if kill or square_off or (now.hour, now.minute) >= (14, 45) \
                    or not engine.can_trade():
                continue
            for index in TRADE_INDICES:
                option_type = self.signal(engine.name, index)
                if option_type:
                    score = self.analysis()["indices"][index]["score"]
                    if (option_type == "CE" and score < 3) or \
                       (option_type == "PE" and score > -3):
                        self.log(f"[RISK] {engine.name} {index} "
                                 f"{option_type} blocked: analysis "
                                 f"score {score} not confirming")
                        continue
                    self._open(engine, index, option_type)
                    break

    def _indicators(self, index):
        """RSI, EMA trend, session VWAP proxy, support/resistance."""
        samples = self.samples[index]
        if len(samples) < 10:
            return {}
        # 1-minute closes
        closes = []
        bucket = None
        for ts, price in samples:
            minute = int(ts // 60)
            if bucket is None or minute != bucket[0]:
                if bucket:
                    closes.append(bucket[1])
                bucket = [minute, price]
            else:
                bucket[1] = price
        if bucket:
            closes.append(bucket[1])
        out = {"candles": len(closes)}
        if len(closes) >= 15:
            gains, losses = [], []
            for a, b in zip(closes[-15:-1], closes[-14:]):
                diff = b - a
                gains.append(max(diff, 0))
                losses.append(max(-diff, 0))
            avg_loss = sum(losses) / len(losses)
            out["rsi"] = round(100.0 if avg_loss == 0 else
                               100 - 100 / (1 + (sum(gains) / len(gains)) / avg_loss), 1)
        def ema(values, period):
            k = 2 / (period + 1)
            value = values[0]
            for v in values[1:]:
                value = v * k + value * (1 - k)
            return value
        if len(closes) >= 21:
            out["ema9"] = round(ema(closes, 9), 2)
            out["ema21"] = round(ema(closes, 21), 2)
            out["ema_trend"] = "UP" if out["ema9"] > out["ema21"] else "DOWN"
        prices = [price for _, price in samples]
        out["vwap_proxy"] = round(sum(prices) / len(prices), 2)
        spot = prices[-1]
        out["vs_vwap_pct"] = round(100 * (spot - out["vwap_proxy"]) / out["vwap_proxy"], 3)
        high, low = self.session[index]["high"], self.session[index]["low"]
        if high and low:
            pivot = (high + low + spot) / 3
            out["pivot"] = round(pivot, 2)
            out["resistance"] = round(2 * pivot - low, 2)
            out["support"] = round(2 * pivot - high, 2)
            out["range_pct"] = round(100 * (high - low) / spot, 3)
        return out

    def analysis(self):
        """Rule-based market read from live samples. Honest, not a promise."""
        out = {"market_open": market_open(), "indices": {}}
        for index in TRADE_INDICES:
            spot = self.last_quotes.get(index)
            if spot is None:
                out["indices"][index] = {"spot": None, "bias": "NO DATA",
                                         "suggestion": "WAIT", "score": 0,
                                         "reasons": ["Waiting for live feed"]}
                continue
            c1 = self._change_pct(index, 1) or 0.0
            c5 = self._change_pct(index, 5) or 0.0
            c15 = self._change_pct(index, 15) or 0.0
            high, low = self.session[index]["high"], self.session[index]["low"]
            range_pos = None
            if high and low and high > low:
                range_pos = round(100 * (spot - low) / (high - low))
            score = 0
            reasons = []
            for label, change, weight in (("15-min trend", c15, 3),
                                          ("5-min momentum", c5, 2),
                                          ("1-min move", c1, 1)):
                if change > 0.05:
                    score += weight
                    reasons.append(f"{label} up {change:+.2f}%")
                elif change < -0.05:
                    score -= weight
                    reasons.append(f"{label} down {change:+.2f}%")
                else:
                    reasons.append(f"{label} flat {change:+.2f}%")
            ind = self._indicators(index)
            if ind.get("ema_trend") == "UP":
                score += 2
                reasons.append(f"EMA9 above EMA21 (uptrend {ind['ema9']} > {ind['ema21']})")
            elif ind.get("ema_trend") == "DOWN":
                score -= 2
                reasons.append(f"EMA9 below EMA21 (downtrend {ind['ema9']} < {ind['ema21']})")
            rsi = ind.get("rsi")
            if rsi is not None:
                if rsi >= 70:
                    score -= 1
                    reasons.append(f"RSI {rsi} overbought, CE risky")
                elif rsi <= 30:
                    score += 1
                    reasons.append(f"RSI {rsi} oversold, PE risky")
                elif rsi > 55:
                    score += 1
                    reasons.append(f"RSI {rsi} bullish momentum")
                elif rsi < 45:
                    score -= 1
                    reasons.append(f"RSI {rsi} bearish momentum")
                else:
                    reasons.append(f"RSI {rsi} neutral")
            if ind.get("vs_vwap_pct") is not None:
                if ind["vs_vwap_pct"] > 0.05:
                    score += 1
                    reasons.append(f"Above session VWAP {ind['vwap_proxy']} ({ind['vs_vwap_pct']:+.2f}%)")
                elif ind["vs_vwap_pct"] < -0.05:
                    score -= 1
                    reasons.append(f"Below session VWAP {ind['vwap_proxy']} ({ind['vs_vwap_pct']:+.2f}%)")
            if range_pos is not None:
                if range_pos >= 80:
                    score += 1
                    reasons.append(f"Near session high ({range_pos}% of range)")
                elif range_pos <= 20:
                    score -= 1
                    reasons.append(f"Near session low ({range_pos}% of range)")
                else:
                    reasons.append(f"Mid-range ({range_pos}% of session range)")
            if score >= 3:
                bias, suggestion = "BULLISH", "BUY CE"
            elif score <= -3:
                bias, suggestion = "BEARISH", "BUY PE"
            else:
                bias, suggestion = "NEUTRAL", "WAIT"
            contract = None
            if suggestion != "WAIT":
                try:
                    c = self.atm_option(index, spot, suggestion.split()[1])
                    if c:
                        contract = {"symbol": c["symbol"], "strike": c["strike"],
                                    "expiry": c["expiry"], "lot_size": c["lot_size"]}
                except Exception:
                    contract = None
            spark = [round(price, 2) for _, price in
                     self.samples[index][-120:]]
            out["indices"][index] = {
                "spot": spot, "sparkline": spark,
                "trend_strength": min(100, abs(score) * 12), "change_1m_pct": round(c1, 3),
                "change_5m_pct": round(c5, 3), "change_15m_pct": round(c15, 3),
                "session_high": high, "session_low": low,
                "range_position_pct": range_pos, "score": score,
                "bias": bias, "suggestion": suggestion,
                "confidence": "HIGH" if abs(score) >= 5 else
                              "MEDIUM" if abs(score) >= 3 else "LOW",
                "reasons": reasons, "suggested_contract": contract,
                "indicators": ind}
        return out

    def manual_buy(self, index, option_type, lots=1,
                   stop_loss_pct=25, target_pct=50):
        """Open a PAPER position from the AI Analysis tab. Live stays locked."""
        key = f"AI Manual {index}"
        if key in self.positions:
            return {"ok": False,
                    "error": f"AI Manual {index} position already open"}
        spot = self.last_quotes.get(index)
        if spot is None:
            return {"ok": False, "error": "no live quote yet"}
        if key not in self.engines:
            self.engines[key] = PaperEngine({
                "name": key, "enabled": False,
                "role": "Manual trades from AI Analysis tab",
                "entry_trigger": "User presses BUY",
                "index": [index], "stop_loss_pct": 25, "target_pct": 50,
                "trailing_stop_loss_pct": 15, "max_trades_per_day": 99})
        engine = self.engines[key]
        engine.stop_loss_pct = float(stop_loss_pct)
        engine.target_pct = float(target_pct)
        before = len(self.positions)
        self._open(engine, index, option_type)
        if len(self.positions) == before:
            return {"ok": False, "error": "could not open (no contract/premium)"}
        pos = self.positions[key]
        pos["lots"] = int(lots)
        self.log(f"[EXECUTION] {key} PAPER BUY {index} {option_type} "
                 f"{pos['contract']['symbol']} @ {pos['entry']} x{lots} lot(s), "
                 f"SL {stop_loss_pct}% target {target_pct}%")
        return {"ok": True, "position": self.status()["open_positions"][-1]}

    def manual_sell(self, index=None):
        keys = [k for k in self.positions if k.startswith("AI Manual")
                and (index is None or k == f"AI Manual {index}")]
        if not keys:
            return {"ok": False,
                    "error": f"no AI Manual {index or ''} position open".strip()}
        saved = [self._close(self.engines[k], "MANUAL_SELL") for k in keys]
        return {"ok": True, "trade": saved[-1], "trades": saved}

    def reset_day(self):
        """Fresh start: clear today's trades/positions/counts/PnL.
        Today's trades are archived in state, not destroyed."""
        today = str(ist_now().date())
        state = load_state()
        todays = [t for t in state.get("trades", [])
                  if t.get("date") == today]
        state["archive"] = state.get("archive", []) + todays
        state["trades"] = [t for t in state.get("trades", [])
                           if t.get("date") != today]
        save_state(state)
        self.positions = {}
        self.day_pnl = 0.0
        self.cfg["kill_switch"] = False
        for engine in self.engines.values():
            engine.trades_today = 0
        self._persist()
        self.log(f"[RISK] FRESH START by user: {len(todays)} trade(s) "
                 "archived, counts/PnL/positions cleared")
        return {"ok": True, "archived": len(todays)}

    def set_engine_enabled(self, name, enabled):
        engine = self.engines.get(name)
        if engine is None:
            return False
        engine.enabled = bool(enabled)
        self.log(f"{name} {'ENABLED' if enabled else 'DISABLED'} by user")
        return True

    def set_kill_switch(self, on):
        self.cfg["kill_switch"] = bool(on)
        self.log(f"KILL SWITCH {'ON - cap active, square off at cap' if on else 'OFF - no cap, engines free'} by user")

    def flatten(self):
        """Emergency: close every open paper position now."""
        closed = [self._close(self.engines[k], "EMERGENCY_FLATTEN")
                  for k in list(self.positions)]
        self.log("[RISK] EMERGENCY FLATTEN by user")
        return {"ok": True, "closed": len(closed)}

    def set_risk(self, max_daily_loss=None, auto_stop=None):
        if max_daily_loss is not None:
            self.cfg["max_daily_loss_inr"] = max(0, float(max_daily_loss))
        if auto_stop is not None:
            self.cfg["auto_stop"] = bool(auto_stop)
        self.log(f"Risk updated: daily loss cap "
                 f"{self.cfg['max_daily_loss_inr']}, auto-stop "
                 f"{'ON' if self.cfg.get('auto_stop', True) else 'OFF'}")

    def symbol_search(self, q):
        if not hasattr(self, "_scrips"):
            from feed.angel_one import AngelOneFeed
            self._scrips = AngelOneFeed.scrip_master()
        parts = q.upper().split()
        indices = [
            {"symbol": "Nifty 50", "name": "NIFTY", "token": "99926000",
             "exchange": "NSE", "expiry": "", "strike": ""},
            {"symbol": "Sensex", "name": "SENSEX", "token": "99919000",
             "exchange": "BSE", "expiry": "", "strike": ""},
            {"symbol": "Nifty Bank", "name": "BANKNIFTY", "token": "99926009",
             "exchange": "NSE", "expiry": "", "strike": ""}]
        pre = [x for x in indices
               if all(part in x["symbol"].upper() or part in x["name"]
                      for part in parts)]
        out = []
        for r in self._scrips:
            sym = str(r.get("symbol", ""))
            if all(part in sym.upper() or part in str(r.get("name","")).upper() for part in parts):
                out.append({"symbol": sym, "name": r.get("name"),
                            "token": str(r.get("token")),
                            "exchange": r.get("exch_seg"),
                            "expiry": r.get("expiry"), "strike": r.get("strike")})
                if len(out) >= 300:
                    break
        from datetime import datetime as _dt
        def _exp(x):
            try:
                return _dt.strptime(x["expiry"] or "", "%d%b%Y")
            except Exception:
                return _dt.max
        out.sort(key=lambda x: (0 if not x["expiry"] else 1, _exp(x)))
        return (pre + out)[:30]

    def candles_token(self, exchange, token, interval="ONE_MINUTE", days=1):
        now = datetime.now(IST)
        start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        if now < start:
            start = start - timedelta(days=1)
        rows = self.feed.candles(exchange, token, interval, start, now)
        return [{"time": r[0][5:16].replace("T", " "), "open": r[1],
                 "high": r[2], "low": r[3], "close": r[4]} for r in rows]

    def candles(self, index, interval="ONE_MINUTE", days=1):
        """Today's OHLC candles for the Graph tab, cached 60s."""
        import time as _time
        key = (index, interval, days)
        cached = self._candle_cache.get(key)
        if cached and _time.time() - cached[0] < 3600:
            return cached[1]
        exchange, token = INDEX_TOKENS[index]
        now = datetime.now(IST)
        start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        if now < start:
            start = start - timedelta(days=1)
        start = start - timedelta(days=max(0, days - 1) + (2 if days > 1 else 0))
        try:
            rows = []
            chunk_start = start
            while chunk_start < now:
                chunk_end = min(now, chunk_start + timedelta(days=7))
                rows += self.feed.candles(exchange, token, interval,
                                          chunk_start, chunk_end)
                chunk_start = chunk_end
            out = [{"time": r[0][5:16].replace("T", " "), "open": r[1], "high": r[2],
                    "low": r[3], "close": r[4]} for r in rows]
        except Exception:
            # Historical API blocked: build candles from live samples.
            minutes = {"ONE_MINUTE": 1, "FIVE_MINUTE": 5,
                       "FIFTEEN_MINUTE": 15}.get(interval, 1)
            buckets = {}
            for ts, price in self.samples[index]:
                key = int(ts // (minutes * 60))
                b = buckets.setdefault(key, {"time": datetime.fromtimestamp(
                    key * minutes * 60, IST).strftime("%H:%M"),
                    "open": price, "high": price, "low": price,
                    "close": price})
                b["high"] = max(b["high"], price)
                b["low"] = min(b["low"], price)
                b["close"] = price
            out = [buckets[k] for k in sorted(buckets)]
            if cached:
                return cached[1]  # last good data beats blank graph
            return out
        if len(out) > 10:
            self._candle_cache[key] = (_time.time(), out)
        return out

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
            "auto_stop": bool(self.cfg.get("auto_stop", True)),
            "auto_stop_active": bool(getattr(self, "auto_stop_active", False)),
            "durable": persistence_status()["durable"],
            "max_daily_loss_inr": self.cfg.get("max_daily_loss_inr"),
            "session": {k: {"high": v["high"], "low": v["low"]}
                        for k, v in self.session.items()},
            "tick_count": self.tick_count,
            "open_positions": [
                {"engine": p["engine"],
                 "setup": SETUPS.get(p["engine"], "AI_ANALYSIS"
                                     if p["engine"].startswith("AI Manual") else ""),
                 "index": p["index"], "symbol": p["contract"]["symbol"],
                 "strike": p["contract"]["strike"],
                 "expiry": p["contract"]["expiry"],
                 "option_type": p["option_type"], "entry": p["entry"],
                 "current": p.get("current"), "opened": p["opened"],
                 "qty": p["contract"]["lot_size"] * p.get("lots", self.cfg["lot_size"]),
                 "sl_premium": round(p["entry"] * (1 - self.engines[p["engine"]].stop_loss_pct / 100), 2),
                 "target_premium": round(p["entry"] * (1 + self.engines[p["engine"]].target_pct / 100), 2),
                 "trade_value_inr": round(p["entry"] * p["contract"]["lot_size"] * p.get("lots", self.cfg["lot_size"]), 2),
                 "current_value_inr": (round(p["current"] * p["contract"]["lot_size"] * p.get("lots", self.cfg["lot_size"]), 2)
                                       if p.get("current") else None),
                 "floating_pnl": (round((p["current"] - p["entry"]) * p["contract"]["lot_size"] * p.get("lots", self.cfg["lot_size"]), 2)
                                  if p.get("current") else None)}
                for p in self.positions.values()],
            "engines": {name: {"enabled": e.enabled,
                               "trades_today": e.trades_today,
                               "max_trades_per_day": e.max_trades_per_day}
                        for name, e in self.engines.items()},
            "last_error": self.last_error,
            "events": list(self.events)[-80:],
        }

    def _maybe_publish_insight(self):
        """Auto insight every 15 min in market hours, English, dots."""
        now = ist_now()
        if not market_open(now) or time.time() - self._last_insight_at < 900:
            return
        self._last_insight_at = time.time()
        analysis = self.analysis()["indices"]
        lines, suggestion = [], "WAIT"
        for index in TRADE_INDICES:
            a = analysis[index]
            if a.get("spot") is None:
                continue
            score = a["score"]
            dot, trend = (("🟢", "TRENDING UP") if score >= 2 else
                          ("🔴", "TRENDING DOWN") if score <= -2 else
                          ("🟡", "SIDEWAYS"))
            ind = a.get("indicators") or {}
            bits = [f"{dot} {index} {a['spot']:,.0f} · {trend}"]
            if ind.get("rsi") is not None:
                bits.append(f"RSI {ind['rsi']:.0f}")
            if ind.get("vs_vwap_pct") is not None:
                bits.append("Above VWAP" if ind["vs_vwap_pct"] >= 0
                            else "Below VWAP")
            lines.append(" · ".join(bits))
            if a["suggestion"] in ("BUY CE", "BUY PE"):
                suggestion = a["suggestion"] + f" ({index})"
        if not lines:
            return
        lines.append(f"▸ {suggestion}")
        self.latest_insight = {
            "insight": "\n".join(lines),
            "suggestion": suggestion.split(" ")[0] if suggestion != "WAIT"
                          else "WAIT",
            "published_at": now.strftime("%Y-%m-%d %H:%M IST")}
        save_insight(self.latest_insight)

    def run_forever(self, poll_seconds=2):
        self.running = True
        while True:
            try:
                if market_open():
                    if not self.feed.jwt:
                        self.feed.login()
                        self.log("Angel One login OK - market data connected")
                    self.tick()
                    self._maybe_publish_insight()
                    self.last_error = None
            except Exception as exc:  # keep the runner alive, report honestly
                self.last_error = str(exc)[:300]
                self.log(f"[RISK] ERROR: {self.last_error}")
                if any(k in self.last_error.lower() for k in
                       ("auth", "token", "login", "401", "403")):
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
