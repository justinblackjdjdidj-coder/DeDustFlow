import base64
import importlib
import os
import sys
import tempfile
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture()
def env(monkeypatch):
    """Fresh temp database + every payment flag on, on testnet, fixtures only."""

    tmpdir = tempfile.mkdtemp(prefix="dustflow_test_")
    db_path = os.path.join(tmpdir, "test.db")
    monkeypatch.setenv("DUSTFLOW_DATABASE_PATH", db_path)
    monkeypatch.setenv("DUSTFLOW_TON_PAYMENTS_ENABLED", "true")
    monkeypatch.setenv("DUSTFLOW_SWAP_CREDIT_ENABLED", "true")
    monkeypatch.setenv("DUSTFLOW_WALLET_PROOF_ENABLED", "true")
    monkeypatch.setenv("DUSTFLOW_PAYMENT_PROVIDER", "fixture")
    monkeypatch.setenv("DUSTFLOW_PAYMENT_NETWORK", "testnet")
    monkeypatch.setenv("DUSTFLOW_TREASURY_ADDRESS_CONTROLLED", "true")
    monkeypatch.setenv(
        "DUSTFLOW_TREASURY_ADDRESS",
        "0:" + "11" * 32,
    )
    monkeypatch.setenv("DUSTFLOW_QUOTE_SECRET", "test-quote-secret")
    monkeypatch.setenv("DUSTFLOW_WALLET_PROOF_DOMAIN", "example.test")
    monkeypatch.setenv("DUSTFLOW_MIN_TON_PER_INVOICE", "0.05")
    monkeypatch.setenv("DUSTFLOW_MIN_TON_PER_SWAP", "0.1")
    monkeypatch.setenv("DUSTFLOW_DUST_TON_PRICE_OVERRIDE", "0.5")
    monkeypatch.setenv("DUSTFLOW_MIN_CONFIRMATIONS", "1")
    monkeypatch.setenv("DUSTFLOW_AMOUNT_MATCH_MODE", "exact")

    # Re-import the config/db modules so they pick up this test's env.
    for name in [m for m in list(sys.modules) if m.startswith(("config", "database", "app"))]:
        del sys.modules[name]

    from database import db as user_db
    import asyncio

    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        user_db.initialize_db()
    )
    return db_path


class StubProvider:
    """Read-only provider that reports transactions we hand it."""

    name = "stub"

    def __init__(self, transactions=None, keys=None):
        self.transactions = transactions or []
        self.keys = keys or {}

    async def list_incoming(self, destination, limit=50):
        return list(self.transactions)[:limit]

    async def get_by_hash(self, tx_hash):
        for tx in self.transactions:
            if tx.tx_hash.lower() == tx_hash.lower():
                return tx
        return None

    async def get_wallet_public_key(self, address):
        from app.ton.address import normalize_address

        return self.keys.get(normalize_address(address))

    async def aclose(self):
        return None


def make_tx(**overrides):
    from app.ton.provider import TonTransaction

    data = dict(
        tx_hash="ab" * 32,
        lt="1000",
        destination="0:" + "11" * 32,
        amount_nanoton=2_000_000_000,
        comment="",
        confirmations=3,
        success=True,
        aborted=False,
        timestamp=int(time.time()),
    )
    data.update(overrides)
    return TonTransaction(**data)
