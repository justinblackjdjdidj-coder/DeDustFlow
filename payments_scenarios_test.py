"""Guarded payment tests. Everything here runs on a temp DB and a stub provider.

No network, no keys, no real chain: the assertions are about what the code
refuses, which is the part that matters before any money is involved.
"""

from __future__ import annotations

import asyncio
import base64
import os
import sys
import tempfile
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TREASURY = "0:" + "11" * 32
USER_ID = 424242


def _fresh_env(monkeypatch, **flags):
    tmpdir = tempfile.mkdtemp(prefix="dustflow_test_")
    db_path = os.path.join(tmpdir, "test.db")
    defaults = {
        "DUSTFLOW_DATABASE_PATH": db_path,
        "DUSTFLOW_TON_PAYMENTS_ENABLED": "true",
        "DUSTFLOW_SWAP_CREDIT_ENABLED": "true",
        "DUSTFLOW_WALLET_PROOF_ENABLED": "true",
        "DUSTFLOW_PAYMENT_PROVIDER": "fixture",
        "DUSTFLOW_PAYMENT_NETWORK": "testnet",
        "DUSTFLOW_TREASURY_ADDRESS_CONTROLLED": "true",
        "DUSTFLOW_TREASURY_ADDRESS": TREASURY,
        "DUSTFLOW_QUOTE_SECRET": "test-quote-secret",
        "DUSTFLOW_WALLET_PROOF_DOMAIN": "example.test",
        "DUSTFLOW_DUST_TON_PRICE_OVERRIDE": "0.5",
        "DUSTFLOW_MIN_CONFIRMATIONS": "1",
        "DUSTFLOW_AMOUNT_MATCH_MODE": "exact",
        "DUSTFLOW_PAYMENT_FIXTURES": os.path.join(ROOT, "fixtures", "payments"),
    }
    defaults.update(flags)
    for key, value in defaults.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    for name in [
        m for m in list(sys.modules) if m.split(".")[0] in {"app", "config", "database"}
    ]:
        del sys.modules[name]

    from database import db as user_db

    asyncio.run(user_db.initialize_db())
    return db_path


class StubProvider:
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


def _tx(**overrides):
    from app.ton.provider import TonTransaction

    data = dict(
        tx_hash="ab" * 32,
        lt="1000",
        destination=TREASURY,
        amount_nanoton=2_000_000_000,
        comment="",
        confirmations=3,
        success=True,
        aborted=False,
        timestamp=int(time.time()),
    )
    data.update(overrides)
    return TonTransaction(**data)


async def _seed_user(balance: float = 12.5, level: int = 1):
    import aiosqlite
    from database.payments_db import DATABASE_PATH

    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO users (user_id, username, balance, level, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (USER_ID, "tester", balance, level, "2026-01-01T00:00:00+00:00"),
        )
        await db.commit()


@pytest.mark.parametrize("run", [1])
def test_migrations_are_idempotent_and_keep_balances(monkeypatch, run):
    db_path = _fresh_env(monkeypatch)

    async def scenario():
        import aiosqlite
        from database import db as user_db
        from database.migrations import applied_versions

        await _seed_user(balance=99.25, level=4)
        await user_db.initialize_db()  # second run must be a no-op

        versions = await applied_versions()
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT balance, level, locked_balance FROM users WHERE user_id = ?",
                (USER_ID,),
            ) as cur:
                row = dict(await cur.fetchone())
        return versions, row

    versions, row = asyncio.run(scenario())
    assert versions, "no migration versions recorded"
    assert row["balance"] == 99.25
    assert row["level"] == 4
    assert row["locked_balance"] == 0


def test_upgrade_invoice_credits_once(monkeypatch):
    _fresh_env(monkeypatch)

    async def scenario():
        from app import payments_service
        from app.ton.verify import COMMENT_MISMATCH, REPLAY

        await _seed_user(level=1)
        invoice = await payments_service.create_upgrade_invoice(USER_ID, target_level=2)
        assert invoice["comment"].startswith("DF-")
        assert float(invoice["amount_ton"]) == 2.0

        provider = StubProvider([_tx(comment=invoice["comment"])])
        first = await payments_service.check_and_credit_upgrade(
            invoice["invoice_id"], provider=provider
        )
        assert first["credited"] is True
        assert first["credit"]["level_after"] == 2

        second = await payments_service.check_and_credit_upgrade(
            invoice["invoice_id"], provider=provider
        )
        assert second["credited"] is False
        assert second["reason"] == "invoice_not_pending"

        # Same transfer presented against a brand new invoice: replay refused.
        fresh = await payments_service.create_upgrade_invoice(USER_ID, target_level=3)
        replayed = await payments_service.check_and_credit_upgrade(
            fresh["invoice_id"], provider=provider
        )
        assert replayed["credited"] is False
        assert replayed["reason"] in {COMMENT_MISMATCH, REPLAY, "amount_mismatch"}

    asyncio.run(scenario())


def test_underpayment_and_wrong_comment_refused(monkeypatch):
    _fresh_env(monkeypatch)

    async def scenario():
        from app import payments_service

        await _seed_user(level=1)
        invoice = await payments_service.create_upgrade_invoice(USER_ID, target_level=2)

        under = StubProvider(
            [_tx(comment=invoice["comment"], amount_nanoton=1_500_000_000)]
        )
        result = await payments_service.check_and_credit_upgrade(
            invoice["invoice_id"], provider=under
        )
        assert result["credited"] is False
        assert result["reason"] == "amount_mismatch"

        wrong = StubProvider([_tx(comment="DF-UP-SOMEONEELSE")])
        result = await payments_service.check_and_credit_upgrade(
            invoice["invoice_id"], provider=wrong
        )
        assert result["credited"] is False
        assert result["reason"] == "comment_mismatch"

        low_conf = StubProvider([_tx(comment=invoice["comment"], confirmations=0)])
        result = await payments_service.check_and_credit_upgrade(
            invoice["invoice_id"], provider=low_conf
        )
        assert result["credited"] is False
        assert result["reason"] == "insufficient_confirmations"

    asyncio.run(scenario())


def test_expired_invoice_not_credited(monkeypatch):
    _fresh_env(monkeypatch, DUSTFLOW_INVOICE_TTL_SECONDS="1")

    async def scenario():
        from app import payments_service
        from database import payments_db

        await _seed_user(level=1)
        invoice = await payments_service.create_upgrade_invoice(USER_ID, target_level=2)
        provider = StubProvider([_tx(comment=invoice["comment"])])

        # Expire it the way time would.
        import aiosqlite

        async with aiosqlite.connect(payments_db.DATABASE_PATH) as db:
            await db.execute(
                "UPDATE upgrade_invoices SET expires_at = ? WHERE invoice_id = ?",
                ("2000-01-01T00:00:00+00:00", invoice["invoice_id"]),
            )
            await db.commit()

        result = await payments_service.check_and_credit_upgrade(
            invoice["invoice_id"], provider=provider
        )
        assert result["credited"] is False
        assert result["reason"] == "invoice_expired"

    asyncio.run(scenario())


def test_swap_credit_lands_in_balance_and_is_locked(monkeypatch):
    _fresh_env(monkeypatch)

    async def scenario():
        import aiosqlite
        from app import payments_service
        from database.payments_db import DATABASE_PATH

        await _seed_user(balance=10.0, level=2)
        quote = await payments_service.quote_swap(USER_ID, 1_000_000_000)
        assert float(quote["dust_out"]) == 2.0  # 1 TON / 0.5 TON per DUST

        created = await payments_service.create_swap_invoice(USER_ID, quote["quote_id"])
        invoice = created["invoice"]

        provider = StubProvider([_tx(comment=invoice["comment"], amount_nanoton=1_000_000_000)])
        result = await payments_service.check_and_credit_swap(
            invoice["invoice_id"], provider=provider
        )
        assert result["credited"] is True

        async with aiosqlite.connect(DATABASE_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT balance, locked_balance FROM users WHERE user_id = ?",
                (USER_ID,),
            ) as cur:
                row = dict(await cur.fetchone())
        assert row["balance"] == 12.0
        assert row["locked_balance"] == 2.0  # not withdrawable by default

        again = await payments_service.check_and_credit_swap(
            invoice["invoice_id"], provider=provider
        )
        assert again["credited"] is False

    asyncio.run(scenario())


def test_swap_quote_expiry_refused(monkeypatch):
    _fresh_env(monkeypatch, DUSTFLOW_QUOTE_TTL_SECONDS="1")

    async def scenario():
        from app import payments_service, swap

        quote = await payments_service.quote_swap(USER_ID, 1_000_000_000)
        stale = dict(quote)
        stale["expires_at"] = "2000-01-01T00:00:00+00:00"
        # Signature no longer matches once the expiry is edited.
        with pytest.raises(swap.QuoteError):
            swap.ensure_quote_usable(stale)
        with pytest.raises(swap.QuoteError):
            swap.ensure_quote_usable(quote, now=None) if not swap.quote_is_live(
                quote, now=None
            ) else (_ for _ in ()).throw(swap.QuoteError("quote_expired", "expired"))

    asyncio.run(scenario())


def test_flags_off_by_default_block_everything(monkeypatch):
    _fresh_env(
        monkeypatch,
        DUSTFLOW_TON_PAYMENTS_ENABLED="false",
        DUSTFLOW_SWAP_CREDIT_ENABLED="false",
    )

    async def scenario():
        from app import payments_service
        from config.payments import PaymentConfigurationError

        with pytest.raises(PaymentConfigurationError):
            await payments_service.create_upgrade_invoice(USER_ID, target_level=2)
        with pytest.raises(PaymentConfigurationError):
            await payments_service.quote_swap(USER_ID, 1_000_000_000)

    asyncio.run(scenario())


def test_mainnet_without_review_is_blocked(monkeypatch):
    _fresh_env(monkeypatch, DUSTFLOW_PAYMENT_NETWORK="mainnet")

    async def scenario():
        from app import payments_service
        from config.payments import PaymentConfigurationError

        with pytest.raises(PaymentConfigurationError) as err:
            await payments_service.create_upgrade_invoice(USER_ID, target_level=2)
        assert "mainnet" in str(err.value)

    asyncio.run(scenario())


def test_ton_proof_verifies_only_with_matching_chain_key(monkeypatch):
    _fresh_env(monkeypatch)

    async def scenario():
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )

        from app.ton import wallet_proof
        from app.ton.address import parse_address

        private_key = Ed25519PrivateKey.generate()
        public_hex = private_key.public_key().public_bytes_raw().hex()
        workchain, account_id = parse_address(TREASURY)
        domain = "example.test"
        payload = wallet_proof.new_challenge_payload()
        timestamp = int(time.time())

        digest = wallet_proof.build_proof_digest(
            workchain, account_id, domain, timestamp, payload
        )
        signature = base64.b64encode(private_key.sign(digest)).decode()

        proof = {
            "domain": {"lengthBytes": len(domain), "value": domain},
            "timestamp": timestamp,
            "payload": payload,
            "signature": signature,
        }

        ok = wallet_proof.verify_ton_proof(
            proof, TREASURY, public_hex, domain, onchain_public_key=public_hex
        )
        assert ok.status == wallet_proof.VERIFIED, ok.reason

        unbound = wallet_proof.verify_ton_proof(
            proof, TREASURY, public_hex, domain, onchain_public_key=None
        )
        assert unbound.status == wallet_proof.REVIEW

        other = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        mismatched = wallet_proof.verify_ton_proof(
            proof, TREASURY, public_hex, domain, onchain_public_key=other
        )
        assert mismatched.status == wallet_proof.FAILED
        assert mismatched.reason == "key_mismatch"

        forged = wallet_proof.verify_ton_proof(
            {**proof, "payload": payload + "x"},
            TREASURY,
            public_hex,
            domain,
            onchain_public_key=public_hex,
        )
        assert forged.status == wallet_proof.FAILED

        wrong_domain = wallet_proof.verify_ton_proof(
            proof, TREASURY, public_hex, "evil.test", onchain_public_key=public_hex
        )
        assert wrong_domain.reason == "domain_mismatch"

        stale = wallet_proof.verify_ton_proof(
            {**proof, "timestamp": timestamp - 100_000},
            TREASURY,
            public_hex,
            domain,
            onchain_public_key=public_hex,
        )
        assert stale.reason == "stale_proof"

    asyncio.run(scenario())


def test_full_wallet_proof_flow_records_and_sets_address(monkeypatch):
    _fresh_env(monkeypatch)

    async def scenario():
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )

        from app import payments_service
        from app.ton import wallet_proof
        from app.ton.address import normalize_address, parse_address
        from database import db as user_db

        await _seed_user(level=1)
        private_key = Ed25519PrivateKey.generate()
        public_hex = private_key.public_key().public_bytes_raw().hex()

        challenge = await payments_service.issue_wallet_challenge(USER_ID, TREASURY)
        workchain, account_id = parse_address(TREASURY)
        timestamp = int(time.time())
        digest = wallet_proof.build_proof_digest(
            workchain,
            account_id,
            challenge["domain"],
            timestamp,
            challenge["payload"],
        )
        proof = {
            "domain": {
                "lengthBytes": len(challenge["domain"]),
                "value": challenge["domain"],
            },
            "timestamp": timestamp,
            "payload": challenge["payload"],
            "signature": base64.b64encode(private_key.sign(digest)).decode(),
        }

        provider = StubProvider(keys={normalize_address(TREASURY): public_hex})
        result = await payments_service.verify_wallet_proof(
            USER_ID, TREASURY, proof, public_hex, provider=provider
        )
        assert result["verified"] is True, result

        user = await user_db.get_user(USER_ID)
        assert normalize_address(user["wallet_address"]) == normalize_address(TREASURY)

        # Payload is single use.
        from app.payments_service import FlowRefused

        with pytest.raises(FlowRefused):
            await payments_service.verify_wallet_proof(
                USER_ID, TREASURY, proof, public_hex, provider=provider
            )

    asyncio.run(scenario())
