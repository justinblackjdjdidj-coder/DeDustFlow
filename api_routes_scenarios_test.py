"""HTTP-level scenarios for the live payment routes.

Kept out of tests/ on purpose: each scenario drops config/app/database out of
sys.modules so they re-read their own environment (own DB, own flags). That
would hand other test modules a stale DATABASE_PATH, so tests/
test_api_payment_routes.py runs this file in its own interpreter.

What is asserted:
  * every money route refuses with 409 + a code while the flags are off;
  * nothing in a refusal leaks a secret or a treasury key;
  * with the flags on (fixture provider, testnet, confirmed treasury) the
    routes are actually reachable and return the invoice the user must pay;
  * a check on an unpaid invoice credits nothing.
"""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from urllib.parse import urlencode

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TREASURY = "0:" + "11" * 32
BOT_TOKEN = os.environ.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-NOT-REAL")


def _init_data(user_id: int) -> str:
    data = {
        "auth_date": str(int(time.time())),
        "query_id": "AAFtest",
        "user": json.dumps(
            {"id": user_id, "first_name": "Test", "username": f"u{user_id}"},
            separators=(",", ":"),
        ),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


def _fresh_app(flags: dict):
    """Drop every app module, apply flags, come back with a new app + client."""

    for name in [m for m in list(sys.modules) if m.startswith(("config", "database", "app"))]:
        del sys.modules[name]

    tmpdir = tempfile.mkdtemp(prefix="dustflow_routes_")
    os.environ["DUSTFLOW_DATABASE_PATH"] = os.path.join(tmpdir, "test.db")
    os.environ["CHANNEL_GATE_ENABLED"] = "false"
    for key, value in flags.items():
        os.environ[key] = value

    from fastapi.testclient import TestClient

    from app.api import app

    return TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def _no_ambient_flags():
    """Start from a clean slate: no inherited payment flags from the shell."""

    for key in list(os.environ):
        if key.startswith("DUSTFLOW_"):
            del os.environ[key]
    yield


PAYMENT_ON = {
    "DUSTFLOW_TON_PAYMENTS_ENABLED": "true",
    "DUSTFLOW_SWAP_CREDIT_ENABLED": "true",
    "DUSTFLOW_WALLET_PROOF_ENABLED": "true",
    "DUSTFLOW_PAYMENT_PROVIDER": "fixture",
    "DUSTFLOW_PAYMENT_NETWORK": "testnet",
    "DUSTFLOW_TREASURY_ADDRESS": TREASURY,
    "DUSTFLOW_TREASURY_ADDRESS_CONTROLLED": "true",
    "DUSTFLOW_QUOTE_SECRET": "test-quote-secret",
    "DUSTFLOW_WALLET_PROOF_DOMAIN": "example.test",
    "DUSTFLOW_DUST_TON_PRICE_OVERRIDE": "0.5",
    "DUSTFLOW_MIN_TON_PER_INVOICE": "0.05",
    "DUSTFLOW_MIN_TON_PER_SWAP": "0.1",
    "DUSTFLOW_MIN_CONFIRMATIONS": "1",
    "DUSTFLOW_AMOUNT_MATCH_MODE": "exact",
}


def test_default_build_refuses_every_money_route():
    """Shipping defaults: no flag set, so every route is a 409 with a code."""

    with _fresh_app({}) as client:
        headers = {"X-Telegram-Init-Data": _init_data(910001)}
        client.post("/api/session", headers=headers)

        state = client.get("/api/payments/network").json()
        assert state["payments_enabled"] is False
        assert state["mainnet_allowed"] is False
        assert state["blockers"]
        body = json.dumps(state).lower()
        for secret in ("secret", "token", "private", "quote_secret"):
            assert secret not in body

        for path, payload in (
            ("/api/payments/upgrade/invoice", {"target_level": 2}),
            ("/api/payments/upgrade/check", {"invoice_id": "nope"}),
            ("/api/payments/swap/quote", {"amount_ton": 1}),
            ("/api/payments/swap/invoice", {"quote_id": "nope"}),
            ("/api/payments/swap/check", {"invoice_id": "nope"}),
            ("/api/wallet/challenge", {"address": TREASURY}),
        ):
            response = client.post(path, headers=headers, json=payload)
            assert response.status_code == 409, (path, response.status_code, response.text)
            detail = response.json()["detail"]
            assert detail["code"], (path, detail)
            assert detail["message"]

        # The status read is informational, never a refusal.
        status = client.get("/api/payments/swap/status", headers=headers)
        assert status.status_code == 200
        assert status.json()["swaps_enabled"] is False


def test_flags_on_but_unconfirmed_treasury_still_refuses():
    """A flag is not enough: an unproven treasury keeps the path shut."""

    flags = dict(PAYMENT_ON)
    flags.pop("DUSTFLOW_TREASURY_ADDRESS_CONTROLLED")
    with _fresh_app(flags) as client:
        headers = {"X-Telegram-Init-Data": _init_data(910002)}
        client.post("/api/session", headers=headers)

        state = client.get("/api/payments/network").json()
        assert state["treasury_control_confirmed"] is False
        assert any("treasury" in b for b in state["blockers"])

        response = client.post(
            "/api/payments/upgrade/invoice", headers=headers, json={"target_level": 2}
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"]


def test_mainnet_is_gated_twice():
    flags = dict(PAYMENT_ON)
    flags["DUSTFLOW_PAYMENT_NETWORK"] = "mainnet"
    with _fresh_app(flags) as client:
        state = client.get("/api/payments/network").json()
        assert state["network"] == "mainnet"
        assert state["mainnet_allowed"] is False
        assert any("ALLOW_MAINNET" in b for b in state["blockers"])
        assert any("PRODUCTION_REVIEW_APPROVED" in b for b in state["blockers"])


def test_configured_build_serves_the_real_payment_flow():
    """Everything configured: invoice, quote, challenge come back usable."""

    with _fresh_app(dict(PAYMENT_ON)) as client:
        headers = {"X-Telegram-Init-Data": _init_data(910003)}
        client.post("/api/session", headers=headers)

        state = client.get("/api/payments/network").json()
        assert state["blockers"] == [], state["blockers"]
        assert state["payments_enabled"] is True

        invoice = client.post(
            "/api/payments/upgrade/invoice", headers=headers, json={"target_level": 2}
        )
        assert invoice.status_code == 200, invoice.text
        data = invoice.json()
        assert data["destination"] == TREASURY
        assert data["network"] == "testnet"
        assert data["status"] == "pending"
        assert int(data["amount_nanoton"]) > 0
        assert data["comment"]
        invoice_id = data["invoice_id"]

        # Second call returns the same open invoice, not a duplicate.
        again = client.post(
            "/api/payments/upgrade/invoice", headers=headers, json={"target_level": 2}
        )
        assert again.json()["invoice_id"] == invoice_id

        # Unpaid invoice: the check reads the chain and credits nothing.
        check = client.post(
            "/api/payments/upgrade/check", headers=headers, json={"invoice_id": invoice_id}
        )
        assert check.status_code == 200, check.text
        assert check.json()["credited"] is False

        quote = client.post(
            "/api/payments/swap/quote", headers=headers, json={"amount_ton": 2}
        )
        assert quote.status_code == 200, quote.text
        quote_body = quote.json()
        assert quote_body["quote_id"]
        assert float(quote_body["dust_out"]) > 0
        assert quote_body["amount_nanoton"] == 2_000_000_000

        swap_invoice = client.post(
            "/api/payments/swap/invoice",
            headers=headers,
            json={"quote_id": quote_body["quote_id"]},
        )
        assert swap_invoice.status_code == 200, swap_invoice.text
        assert swap_invoice.json()["invoice"]["purpose"] == "dust_swap"

        challenge = client.post(
            "/api/wallet/challenge", headers=headers, json={"address": TREASURY}
        )
        assert challenge.status_code == 200, challenge.text
        assert challenge.json()["payload"]
        assert challenge.json()["domain"] == "example.test"

        proof_status = client.get("/api/wallet/proof/status", headers=headers)
        assert proof_status.status_code == 200
        assert proof_status.json()["wallet_proof_enabled"] is True


def test_swap_below_the_minimum_is_refused():
    with _fresh_app(dict(PAYMENT_ON)) as client:
        headers = {"X-Telegram-Init-Data": _init_data(910004)}
        client.post("/api/session", headers=headers)
        response = client.post(
            "/api/payments/swap/quote", headers=headers, json={"amount_ton": 0.01}
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "amount_too_small"


def test_money_routes_need_telegram_auth():
    with _fresh_app(dict(PAYMENT_ON)) as client:
        for path, payload in (
            ("/api/payments/upgrade/invoice", {"target_level": 2}),
            ("/api/payments/swap/quote", {"amount_ton": 1}),
            ("/api/wallet/challenge", {"address": TREASURY}),
        ):
            response = client.post(path, json=payload)
            assert response.status_code == 401, (path, response.status_code)
