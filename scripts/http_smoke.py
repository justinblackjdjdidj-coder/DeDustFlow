"""Live HTTP smoke test against a running DustFlow server.

Usage: BOT_TOKEN=... python scripts/http_smoke.py http://127.0.0.1:8099

Signs Telegram initData with the same BOT_TOKEN the server uses, then walks the
mining and referral flow exactly the way the Mini App does.
"""

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8099").rstrip("/")
TOKEN = os.environ["BOT_TOKEN"]
USER_ID = int(os.getenv("SMOKE_USER_ID", "910001"))


def init_data(user_id: int) -> str:
    data = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHsmoke",
        "user": json.dumps(
            {"id": user_id, "first_name": "Smoke", "username": "smoke"},
            separators=(",", ":"),
        ),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def call(path: str, method: str = "GET", body=None):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("X-Telegram-Init-Data", init_data(USER_ID))
    payload = None
    if body is not None:
        payload = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, payload, timeout=15) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def main() -> int:
    failures = []

    status, body = call("/health")
    print("GET /health", status, body[:60])
    if status != 200:
        failures.append("/health")

    with urllib.request.urlopen(BASE + "/app/", timeout=15) as resp:
        html = resp.read()
    print("GET /app/", resp.status, len(html), b"DustFlow" in html)
    if resp.status != 200 or b"DustFlow" not in html:
        failures.append("/app/")

    status, body = call("/api/session", "POST")
    print("POST /api/session", status, body[:80])
    if status != 200:
        failures.append("/api/session")

    status, body = call("/api/mining/start", "POST")
    print("POST /api/mining/start", status, body[:80])
    if status != 200:
        failures.append("/api/mining/start")

    status, body = call("/api/mining/status")
    print("GET /api/mining/status", status, body[:80])
    if status != 200:
        failures.append("/api/mining/status")

    status, body = call("/api/referrals")
    print("GET /api/referrals", status, body[:120])
    if status != 200:
        failures.append("/api/referrals")

    status, body = call("/api/payments/test-intent", "POST", {"target_level": 2, "asset": "TON"})
    print("POST /api/payments/test-intent", status, body[:100])
    if status != 200:
        failures.append("/api/payments/test-intent")

    print("RESULT:", "PASS" if not failures else f"FAIL {failures}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
