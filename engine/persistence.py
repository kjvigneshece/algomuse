"""Durable state so redeploys do not erase paper history.

Render's filesystem is ephemeral: every deploy starts a fresh container.
State (closed trades + open positions) is kept in data/state.json locally
and, when GITHUB_TOKEN is set in the server environment, mirrored to the
`algomuse-data` branch of the GitHub repo via the Contents API. On startup
the state is restored from GitHub, so history and open positions survive
redeploys and restarts.

The token needs only Contents read/write on this one repo. It lives in
server environment variables only, never in code.
"""

import base64
import json
import os
import threading
import urllib.request

STATE_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "state.json")
REPO = os.environ.get("GITHUB_REPO", "kjvigneshece/algomuse")
BRANCH = os.environ.get("GITHUB_DATA_BRANCH", "algomuse-data")
REMOTE_PATH = "data/state.json"

_lock = threading.Lock()
_cache = None
_remote_sha = None


def _token():
    return os.environ.get("GITHUB_TOKEN")


def _api(method, path, body=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}{path}",
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {_token()}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "User-Agent": "algomuse"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read() or b"{}")


def _load_remote():
    global _remote_sha
    try:
        data = _api("GET", f"/contents/{REMOTE_PATH}?ref={BRANCH}")
        _remote_sha = data.get("sha")
        return json.loads(base64.b64decode(data["content"]))
    except Exception:
        return None


def load_state():
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        state = None
        if _token():
            state = _load_remote()
        if state is None and os.path.exists(STATE_PATH):
            try:
                with open(STATE_PATH) as f:
                    state = json.load(f)
            except Exception:
                state = None
        _cache = state or {"trades": [], "positions": {}, "day": None,
                           "day_pnl": 0.0, "trades_today": {}}
        return _cache


def save_state(state):
    global _cache
    with _lock:
        _cache = state
        try:
            os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
            with open(STATE_PATH, "w") as f:
                json.dump(state, f)
        except Exception:
            pass
        if not _token():
            return False
        try:
            body = {"message": "AlgoMuse paper state",
                    "branch": BRANCH,
                    "content": base64.b64encode(
                        json.dumps(state).encode()).decode()}
            if _remote_sha:
                body["sha"] = _remote_sha
            result = _api("PUT", f"/contents/{REMOTE_PATH}", body)
            globals()["_remote_sha"] = result["content"]["sha"]
            return True
        except Exception:
            # Branch may not exist yet: create it from main, then retry once.
            try:
                main = _api("GET", "/git/ref/heads/main")
                _api("POST", "/git/refs",
                     {"ref": f"refs/heads/{BRANCH}",
                      "sha": main["object"]["sha"]})
                body = {"message": "AlgoMuse paper state", "branch": BRANCH,
                        "content": base64.b64encode(
                            json.dumps(state).encode()).decode()}
                result = _api("PUT", f"/contents/{REMOTE_PATH}", body)
                globals()["_remote_sha"] = result["content"]["sha"]
                return True
            except Exception:
                return False


def persistence_status():
    return {"github_token_set": bool(_token()), "repo": REPO,
            "branch": BRANCH,
            "durable": bool(_token())}


_insight_sha = None


def save_insight(insight):
    """Publish data/insight.json to the data branch (auto, no prompt)."""
    global _insight_sha
    if not _token():
        return False
    try:
        if _insight_sha is None:
            try:
                _insight_sha = _api(
                    "GET", f"/contents/data/insight.json?ref={BRANCH}").get("sha")
            except Exception:
                _insight_sha = None
        body = {"message": "AI agent insight", "branch": BRANCH,
                "content": base64.b64encode(
                    json.dumps(insight).encode()).decode()}
        if _insight_sha:
            body["sha"] = _insight_sha
        result = _api("PUT", "/contents/data/insight.json", body)
        _insight_sha = (result.get("content") or {}).get("sha")
        return True
    except Exception:
        _insight_sha = None
        return False
