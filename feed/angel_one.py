"""Angel One SmartAPI data feed — market data only, paper trading.

Reads credentials from environment variables (never commit them):
    ANGEL_API_KEY      API key from your SmartAPI app
    ANGEL_CLIENT_CODE  Angel One client code
    ANGEL_PIN          Angel One PIN
    ANGEL_TOTP_SECRET  TOTP secret key (from Enable TOTP page)

This module only logs in and reads market data. It has no order
placement code at all — real orders stay locked by design.
"""

import base64
import hashlib
import hmac
import json
import os
import struct
import time
import urllib.request

BASE = "https://apiconnect.angelone.in/rest"
SCRIP_MASTER_URL = ("https://margincalculator.angelbroking.com/"
                    "OpenAPI_File/files/OpenAPIScripMaster.json")


def totp_now(secret, digits=6, period=30):
    """RFC 6238 TOTP, standard library only."""
    cleaned = secret.strip().strip('"').strip("'")
    if "secret=" in cleaned:  # full otpauth:// URL pasted by mistake
        cleaned = cleaned.split("secret=")[1].split("&")[0]
    cleaned = cleaned.replace(" ", "").replace("-", "").upper().rstrip("=")
    if not cleaned.isalnum() or len(cleaned) % 8 in (1, 3, 6):
        raise ValueError(
            f"TOTP secret looks incomplete (length {len(cleaned)}). "
            "Re-copy the full secret key from the Enable TOTP page.")
    cleaned += "=" * (-len(cleaned) % 8)  # restore stripped padding
    key = base64.b32decode(cleaned)
    counter = struct.pack(">Q", int(time.time()) // period)
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10 ** digits)).zfill(digits)


class AngelOneFeed:
    def __init__(self):
        self.api_key = os.environ["ANGEL_API_KEY"]
        self.client_code = os.environ["ANGEL_CLIENT_CODE"]
        self.pin = os.environ["ANGEL_PIN"]
        self.totp_secret = os.environ["ANGEL_TOTP_SECRET"]
        self.jwt = None
        self.feed_token = None

    def _headers(self, auth=False):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-UserType": "USER",
            "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1",
            "X-ClientPublicIP": os.environ.get("ANGEL_PUBLIC_IP", "127.0.0.1"),
            "X-MACAddress": "00:00:00:00:00:00",
            "X-PrivateKey": self.api_key,
        }
        if auth:
            headers["Authorization"] = f"Bearer {self.jwt}"
        return headers

    def _post(self, path, body, auth=False):
        request = urllib.request.Request(
            BASE + path,
            data=json.dumps(body).encode(),
            headers=self._headers(auth),
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())

    def login(self):
        result = self._post("/auth/angelbroking/user/v1/loginByPassword", {
            "clientcode": self.client_code,
            "password": self.pin,
            "totp": totp_now(self.totp_secret),
        })
        if not result.get("status"):
            raise RuntimeError(f"SmartAPI login failed: {result.get('message')}")
        data = result["data"]
        self.jwt = data["jwtToken"]
        self.feed_token = data["feedToken"]
        return True

    def quote(self, exchange_tokens, mode="LTP"):
        """exchange_tokens: {"NFO": ["token1", ...], "NSE": [...]}"""
        if not self.jwt:
            self.login()
        result = self._post(
            "/secure/angelbroking/market/v1/quote/",
            {"mode": mode, "exchangeTokens": exchange_tokens},
            auth=True,
        )
        if not result.get("status"):
            raise RuntimeError(f"Quote failed: {result.get('message')}")
        return result["data"]

    def candles(self, exchange, token, interval, from_dt, to_dt):
        """Historical OHLC candles from SmartAPI (read-only)."""
        if not self.jwt:
            self.login()
        result = self._post(
            "/secure/angelbroking/historical/v1/getCandleData",
            {"exchange": exchange, "symboltoken": token,
             "interval": interval,
             "fromdate": from_dt.strftime("%Y-%m-%d %H:%M"),
             "todate": to_dt.strftime("%Y-%m-%d %H:%M")},
            auth=True)
        if not result.get("status"):
            raise RuntimeError(f"Candle fetch failed: {result.get('message')}")
        return result.get("data") or []

    @staticmethod
    def scrip_master():
        """Full instrument list (symbol -> token). Large file, cache it."""
        with urllib.request.urlopen(SCRIP_MASTER_URL, timeout=60) as response:
            return json.loads(response.read())


if __name__ == "__main__":
    feed = AngelOneFeed()
    feed.login()
    print("SmartAPI login OK — data feed connected (paper only, no orders).")
    # Nifty 50 index token on NSE is 99926000, Sensex on BSE is 99919000.
    print(feed.quote({"NSE": ["99926000"], "BSE": ["99919000"]}))
