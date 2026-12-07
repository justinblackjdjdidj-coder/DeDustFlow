"""End-to-end smoke tests for the mining / referral path.

Runs against the temp DB created by conftest.py, never the shipped
database/DustFlow.db.
"""

import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import pytest

from database.db import (
    DATABASE_PATH,
    add_balance,
    get_transactions,
    get_user,
    get_user_counts,
    initialize_db,
    register_user,
)
from app.mining_service import claim_mining, get_mining_status, start_mining


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="session", autouse=True)
def _init_db():
    run(initialize_db())


def _backdate(user_id: int, hours: float) -> None:
    started = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with sqlite3.connect(DATABASE_PATH) as conn:
        conn.execute(
            "UPDATE users SET mining_started_at = ? WHERE user_id = ?",
            (started, user_id),
        )


# ----------------------------------
# database plumbing
# ----------------------------------

def test_tests_use_isolated_database():
    assert "dustflow-test-" in str(DATABASE_PATH)
    assert not str(DATABASE_PATH).endswith("database/DustFlow.db")


def test_tables_exist_after_init():
    with sqlite3.connect(DATABASE_PATH) as conn:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert {"users", "transactions", "withdrawal_requests", "payment_intents",
            "admin_audit"} <= names


# ----------------------------------
# referrals
# ----------------------------------

def test_referral_attribution_and_count():
    run(register_user(900001, "referrer"))
    user = run(register_user(900002, "invitee", referrer_id=900001))

    assert user["referrer_id"] == 900001

    referrer = run(get_user(900001))
    assert referrer["referral_count"] == 1

    # A second /start must not double count.
    run(register_user(900002, "invitee", referrer_id=900001))
    referrer = run(get_user(900001))
    assert referrer["referral_count"] == 1


def test_referral_rejects_self_and_unknown_referrer():
    run(register_user(900010, "selfref", referrer_id=900010))
    assert run(get_user(900010))["referrer_id"] is None

    run(register_user(900011, "orphan", referrer_id=999999999))
    assert run(get_user(900011))["referrer_id"] is None


# ----------------------------------
# mining
# ----------------------------------

def test_mining_status_without_cycle():
    run(register_user(900020, "nocycle"))
    status = run(get_mining_status(900020))
    assert status["success"] is True
    assert status["active"] is False
    assert status["mining_rate"] == 5.0


def test_start_then_claim_after_one_hour():
    run(register_user(900030, "miner1"))

    started = run(start_mining(900030))
    assert started["success"] is True

    duplicate = run(start_mining(900030))
    assert duplicate["success"] is False

    _backdate(900030, 1.0)

    status = run(get_mining_status(900030))
    assert status["active"] is True
    assert status["mined_dust"] == pytest.approx(5.0, abs=0.05)

    claimed = run(claim_mining(900030))
    assert claimed["success"] is True
    assert claimed["claimed_dust"] == pytest.approx(5.0, abs=0.05)

    user = run(get_user(900030))
    assert user["balance"] == pytest.approx(5.0, abs=0.05)
    # A fresh cycle starts straight away after a claim.
    assert user["mining_started_at"] is not None

    types = [t["transaction_type"] for t in run(get_transactions(900030))]
    assert "mining_claim" in types


def test_claim_is_capped_at_the_24_hour_cycle():
    run(register_user(900040, "miner2"))
    run(start_mining(900040))
    _backdate(900040, 72.0)

    claimed = run(claim_mining(900040))
    assert claimed["success"] is True
    assert claimed["claimed_dust"] == pytest.approx(120.0, abs=0.5)


def test_claim_without_cycle_fails_cleanly():
    run(register_user(900050, "miner3"))
    result = run(claim_mining(900050))
    assert result["success"] is False
    assert "No active mining cycle" in result["message"]

def test_claiming_twice_does_not_double_pay():
    run(register_user(900060, "miner4"))
    run(start_mining(900060))
    _backdate(900060, 2.0)

    first = run(claim_mining(900060))
    assert first["success"] is True

    second = run(claim_mining(900060))

    # A tiny reward may accumulate in the fresh cycle.
    if second["success"]:
        assert second["claimed_dust"] < 0.01

    balance = run(get_user(900060))["balance"]
    assert balance == pytest.approx(
        first["claimed_dust"],
        abs=0.01,
    )

# ----------------------------------
# bot wiring
# ----------------------------------

def _registered_commands() -> set[str]:
    from aiogram.filters import Command

    from bot.handlers import router

    found: set[str] = set()
    for handler in router.message.handlers:
        for flt in getattr(handler, "filters", []):
            inner = getattr(flt, "callback", None) or flt
            if isinstance(inner, Command):
                found.update(inner.commands)
    return found


def test_bot_exposes_mining_and_referral_commands():
    commands = _registered_commands()
    assert {"start", "mining", "mine", "claim", "referral", "balance"} <= commands


def test_channel_gate_is_off_by_default():
    from bot.handlers import CHANNEL_GATE_ENABLED

    assert CHANNEL_GATE_ENABLED is False


# ----------------------------------
# API surface
# ----------------------------------

def _init_data(user_id: int, username: str = "apitester") -> str:
    token = os.environ["BOT_TOKEN"]
    data = {
        "auth_date": str(int(time.time())),
        "query_id": "AAFtest",
        "user": json.dumps(
            {"id": user_id, "first_name": "Test", "username": username},
            separators=(",", ":"),
        ),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from app.api import app

    with TestClient(app) as c:
        yield c


def test_api_health(client):
    body = client.get("/health").json()
    assert body["status"] == "online"


def test_api_mining_flow(client):
    headers = {"X-Telegram-Init-Data": _init_data(900100)}

    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200

    started = client.post("/api/mining/start", headers=headers)
    assert started.status_code == 200
    assert started.json()["started"] is True

    again = client.post("/api/mining/start", headers=headers)
    assert again.json()["started"] is False

    _backdate(900100, 1.0)

    status = client.get("/api/mining/status", headers=headers).json()
    assert status["active"] is True
    assert status["rate"] == 5.0
    assert status["mined"] == pytest.approx(5.0, abs=0.05)

    claimed = client.post("/api/mining/claim", headers=headers)
    assert claimed.status_code == 200
    assert claimed.json()["claimed"] is True
    assert claimed.json()["reward"] == pytest.approx(5.0, abs=0.05)


def test_api_reports_referrals_as_tracked(client):
    headers = {"X-Telegram-Init-Data": _init_data(900101)}
    body = client.get("/api/referrals", headers=headers).json()
    assert body["tracking_enabled"] is True
    assert body["referral_count"] == 0
    assert body["invite_link"].endswith("start=ref_900101")


def test_api_rejects_bad_init_data(client):
    r = client.get("/api/me", headers={"X-Telegram-Init-Data": "user=x&hash=deadbeef"})
    assert r.status_code == 401


def test_payments_remain_test_only(client):
    headers = {"X-Telegram-Init-Data": _init_data(900102)}
    r = client.post(
        "/api/payments/test-intent",
        headers=headers,
        json={"target_level": 2, "asset": "TON"},
    )
    assert r.status_code == 200
    intent = r.json()["intent"]
    assert intent["status"] == "test_only"
    assert intent["financial_action"] is False
    assert "TEST RECORD ONLY" in r.json()["message"]


def test_admin_endpoints_are_locked(client):
    headers = {"X-Telegram-Init-Data": _init_data(900103)}
    assert client.get("/api/admin/dashboard", headers=headers).status_code == 403


def test_balances_stay_internal(client):
    run(register_user(900110, "ledger"))
    run(add_balance(900110, 2.5, "test_credit", "unit test"))
    assert run(get_user(900110))["balance"] == pytest.approx(2.5)
    assert run(get_user_counts())["total_users"] >= 1


def test_init_is_idempotent():
    run(initialize_db())
    run(initialize_db())
    assert run(get_user_counts())["total_users"] >= 1


def test_miniapp_is_served_by_the_api(client):
    page = client.get("/app/")
    assert page.status_code == 200
    assert "DustFlow" in page.text
    assert client.get("/app/script.js").status_code == 200
    assert client.get("/app/config.js").status_code == 200

    root = client.get("/", follow_redirects=False)
    assert root.status_code in (302, 307, 308)


def test_every_frontend_read_endpoint_answers(client):
    headers = {"X-Telegram-Init-Data": _init_data(900120)}
    # /api/session is a POST (it opens the session); the rest are reads.
    assert client.post("/api/session", headers=headers).status_code == 200
    for path in (
        "/api/me",
        "/api/mining/status",
        "/api/referrals",
        "/api/transactions",
        "/api/vault/quote",
    ):
        response = client.get(path, headers=headers)
        assert response.status_code == 200, (path, response.status_code, response.text[:300])
