"""AlgoMuse Python web app — paper trading dashboard.

Standard library only, no dependencies to install:

    python3 app.py            # http://localhost:8000

Serves the dashboard page and a small JSON API:
    GET  /              dashboard page
    GET  /api/config    engine settings (engine/config.json)
    GET  /api/trades    paper trades from the ledger
    GET  /api/stats     honest scoreboard (win rate + avg win/loss,
                        profit factor, drawdown)
    POST /api/trades    log a paper trade (JSON body)

Paper trading only. Real orders are locked; engines need a live
options data feed (broker API) before they can fire automatically.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

from engine.engines import load_config
from engine.paper_ledger import load_trades, log_trade, stats

ROOT = os.path.dirname(os.path.abspath(__file__))

RUNNER = None
if os.environ.get("ANGEL_API_KEY"):
    try:
        from feed.angel_one import AngelOneFeed
        from engine.runner import start_in_background
        RUNNER = start_in_background(AngelOneFeed())
    except Exception as exc:  # dashboard must still serve
        print(f"Runner not started: {exc}")
DASHBOARD = os.path.join(ROOT, "dashboard", "index.html")


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj))

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            with open(DASHBOARD, "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/api/config":
            self._json(200, load_config())
        elif path == "/api/trades":
            self._json(200, load_trades())
        elif path == "/api/stats":
            self._json(200, stats(load_trades()))
        elif path == "/api/feed/test":
            # Login + index quote check. Never returns credentials/tokens.
            try:
                from feed.angel_one import AngelOneFeed
                feed = AngelOneFeed()
                feed.login()
                quote = feed.quote({"NSE": ["99926000", "99926009"], "BSE": ["99919000"]})
                self._json(200, {"ok": True, "feed": "connected",
                                 "paper_only": True, "quote": quote})
            except KeyError as exc:
                self._json(503, {"ok": False, "feed": "waiting",
                                 "error": f"missing env var {exc}"})
            except Exception as exc:
                self._json(502, {"ok": False, "feed": "error",
                                 "error": str(exc)[:300]})
        elif path == "/api/runner":
            if RUNNER is None:
                self._json(503, {"running": False,
                                 "error": "runner not started (no credentials)"})
            else:
                self._json(200, RUNNER.status())
        elif path == "/api/analysis":
            if RUNNER is None:
                self._json(503, {"error": "runner not started"})
            else:
                self._json(200, RUNNER.analysis())
        elif path == "/api/candles":
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            index = (q.get("index") or ["NIFTY"])[0].upper()
            interval = (q.get("interval") or ["ONE_MINUTE"])[0]
            days = int((q.get("days") or ["1"])[0])
            if RUNNER is None or index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
                self._json(503, {"error": "runner not started or bad index"})
            else:
                try:
                    self._json(200, {"index": index, "interval": interval,
                                     "candles": RUNNER.candles(index, interval, days)})
                except Exception as exc:
                    self._json(502, {"error": str(exc)[:200]})
        elif path == "/api/symbols":
            from urllib.parse import parse_qs
            q = (parse_qs(urlparse(self.path).query).get("q") or [""])[0]
            try:
                self._json(200, {"symbols": RUNNER.symbol_search(q) if RUNNER and len(q) >= 2 else []})
            except Exception as exc:
                self._json(502, {"error": str(exc)[:200]})
        elif path == "/api/candles-token":
            from urllib.parse import parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                self._json(200, {"candles": RUNNER.candles_token(
                    (q.get("exchange") or ["NFO"])[0],
                    (q.get("token") or [""])[0])})
            except Exception as exc:
                self._json(502, {"error": str(exc)[:200]})
        elif path == "/api/news":
            import urllib.request, xml.etree.ElementTree as ET
            items = []
            for url, src in [
                ("https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "Economic Times"),
                ("https://www.livemint.com/rss/markets", "Mint"),
                ("https://www.moneycontrol.com/rss/marketsindia.xml", "Moneycontrol"),
                ("https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml", "CNBC-TV18")]:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    root = ET.fromstring(urllib.request.urlopen(req, timeout=15).read())
                    for it in root.iter("item"):
                        items.append({"title": it.findtext("title"), "link": it.findtext("link"),
                                      "time": it.findtext("pubDate"), "source": src})
                except Exception:
                    pass
            items.sort(key=lambda x: x.get("time") or "", reverse=True)
            self._json(200, {"news": items[:60]})
        elif path == "/api/ai-insight":
            if RUNNER is not None and RUNNER.latest_insight:
                return self._json(200, RUNNER.latest_insight)
            # thambi (the AI agent) publishes insight.json to the
            # algomuse-data branch; the dashboard reads it from GitHub.
            import urllib.request
            url = ("https://raw.githubusercontent.com/kjvigneshece/algomuse/"
                   "algomuse-data/data/insight.json")
            try:
                with urllib.request.urlopen(url, timeout=10) as resp:
                    self._send(200, resp.read())
            except Exception:
                self._json(200, {"insight": None,
                                 "note": "AI agent has not published yet"})
        elif path == "/api/telegram":
            self._json(200, {
                "connected": bool(os.environ.get("TELEGRAM_BOT_TOKEN")
                                  and os.environ.get("TELEGRAM_CHAT_ID")),
                "bot_token_set": bool(os.environ.get("TELEGRAM_BOT_TOKEN")),
                "chat_id_set": bool(os.environ.get("TELEGRAM_CHAT_ID"))})
        elif path == "/api/health":
            from engine.persistence import persistence_status
            self._json(200, {"ok": True, "paper_only": True,
                             "real_orders_locked": True,
                             "persistence": persistence_status()})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path in ("/api/engines", "/api/kill-switch",
                    "/api/manual-buy", "/api/manual-sell", "/api/risk", "/api/reset-day", "/api/flatten", "/api/insight-agent"):
            if RUNNER is None:
                return self._json(503, {"error": "runner not started"})
            length = int(self.headers.get("Content-Length", 0))
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad json"})
            if path == "/api/manual-buy":
                if body.get("mode") != "paper":
                    return self._json(403, {"ok": False,
                        "error": "LIVE is locked. Paper only until review passes."})
                result = RUNNER.manual_buy(
                    body.get("index", "NIFTY"), body.get("option_type", "CE"),
                    lots=body.get("lots", 1),
                    stop_loss_pct=body.get("stop_loss_pct", 25),
                    target_pct=body.get("target_pct", 50))
                return self._json(200 if result["ok"] else 400, result)
            if path == "/api/manual-sell":
                result = RUNNER.manual_sell(body.get("index"))
                return self._json(200 if result["ok"] else 400, result)
            if path == "/api/insight-agent":
                expected = os.environ.get("INSIGHT_SECRET", "")
                if not expected or self.headers.get("X-Insight-Secret") != expected:
                    return self._json(403, {"ok": False, "error": "bad secret"})
                from engine.persistence import save_insight
                RUNNER.latest_insight = {
                    "insight": str(body.get("insight", ""))[:500],
                    "suggestion": str(body.get("suggestion", "WAIT")),
                    "published_at": str(body.get("published_at", ""))}
                save_insight(RUNNER.latest_insight)
                return self._json(200, {"ok": True})
            if path == "/api/flatten":
                return self._json(200, RUNNER.flatten())
            if path == "/api/reset-day":
                return self._json(200, RUNNER.reset_day())
            if path == "/api/risk":
                RUNNER.set_risk(body.get("max_daily_loss_inr"),
                                body.get("auto_stop"))
                return self._json(200, {"ok": True})
            if path == "/api/kill-switch":
                RUNNER.set_kill_switch(bool(body.get("on")))
                return self._json(200, {"kill_switch": bool(body.get("on"))})
            ok = RUNNER.set_engine_enabled(body.get("name"),
                                           bool(body.get("enabled")))
            return self._json(200 if ok else 404,
                              {"ok": ok, "name": body.get("name"),
                               "enabled": bool(body.get("enabled"))})
        if path != "/api/trades":
            return self._json(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", 0))
        try:
            row = json.loads(self.rfile.read(length) or b"{}")
            for field in ("date", "engine", "index", "entry_premium",
                          "exit_premium", "lots", "lot_size"):
                if field not in row:
                    return self._json(400, {"error": f"missing {field}"})
            saved = log_trade(row)
            self._json(201, saved)
        except (ValueError, KeyError) as exc:
            self._json(400, {"error": str(exc)})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"AlgoMuse paper dashboard: http://localhost:{port}")
    print("PAPER TESTING ONLY — real orders locked, waiting for data feed")
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()
