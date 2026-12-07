"""Persistence for invoices, verified payments, quotes, proofs, audit log.

Every money-facing write here is a single BEGIN IMMEDIATE transaction, and the
credit paths are idempotent by construction:

  * ton_payments.tx_hash is UNIQUE, so one on-chain transfer can only ever be
    accepted once, no matter how many times a poller sees it;
  * the invoice state transition (pending -> credited) is guarded by
    "WHERE status = 'pending'", so a second caller affects zero rows and rolls
    back.

If anything in the transaction fails, nothing is credited.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable
from uuid import uuid4

import aiosqlite

from config import payments as payment_config
from database.db import DATABASE_PATH, get_current_time

PURPOSE_CODES = {
    "vault_upgrade": "UP",
    "dust_swap": "SW",
}


def _code_for(purpose: str) -> str:
    return PURPOSE_CODES.get(purpose, "GEN")


def _new_comment(purpose: str) -> str:
    return f"DF-{_code_for(purpose)}-{uuid4().hex[:10].upper()}"


async def _audit(
    db: aiosqlite.Connection,
    actor_type: str,
    actor_id: Any,
    action: str,
    subject_type: str,
    subject_id: Any,
    detail: dict | None = None,
) -> None:
    await db.execute(
        """
        INSERT INTO audit_log
            (actor_type, actor_id, action, subject_type, subject_id, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            actor_type,
            None if actor_id is None else str(actor_id),
            action,
            subject_type,
            None if subject_id is None else str(subject_id),
            json.dumps(detail or {}, sort_keys=True, default=str),
            get_current_time(),
        ),
    )


async def write_audit(
    actor_type: str,
    actor_id: Any,
    action: str,
    subject_type: str,
    subject_id: Any,
    detail: dict | None = None,
) -> None:
    """Standalone audit write (used by admin and wallet-proof paths)."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        await _audit(
            db, actor_type, actor_id, action, subject_type, subject_id, detail
        )
        await db.commit()


async def list_audit(limit: int = 100, action: str | None = None) -> list[dict]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        if action:
            query = (
                "SELECT * FROM audit_log WHERE action = ? "
                "ORDER BY id DESC LIMIT ?"
            )
            params: tuple = (action, limit)
        else:
            query = "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?"
            params = (limit,)
        async with db.execute(query, params) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


# ----------------------------------
# INVOICES
# ----------------------------------

async def create_invoice(
    user_id: int,
    purpose: str,
    amount_nanoton: int,
    destination: str,
    network: str,
    target_level: int | None = None,
    asset: str = "TON",
    ttl_seconds: int | None = None,
    then: float | None = None,
) -> dict:
    """Create one pending invoice with a unique payment comment."""

    ttl = ttl_seconds or payment_config.INVOICE_TTL_SECONDS
    now = get_current_time()
    created = then if then is not None else __import__("time").time()
    expires_at = __import__("datetime").datetime.fromtimestamp(
        created + ttl, __import__("datetime").timezone.utc
    ).isoformat()

    invoice_id = "INV-" + uuid4().hex[:14].upper()
    amount_ton = f"{amount_nanoton / 1_000_000_000:.9f}".rstrip("0").rstrip(".")

    async with aiosqlite.connect(DATABASE_PATH) as db:
        for _ in range(6):
            comment = _new_comment(purpose)
            try:
                await db.execute(
                    """
                    INSERT INTO upgrade_invoices
                        (invoice_id, user_id, purpose, asset, target_level,
                         amount_nanoton, amount_ton, destination, network,
                         comment, status, created_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        invoice_id,
                        user_id,
                        purpose,
                        asset,
                        target_level,
                        amount_nanoton,
                        amount_ton,
                        destination,
                        network,
                        comment,
                        now,
                        expires_at,
                    ),
                )
            except sqlite3.IntegrityError:
                continue
            else:
                await _audit(
                    db,
                    "server",
                    None,
                    "invoice_created",
                    "invoice",
                    invoice_id,
                    {
                        "user_id": user_id,
                        "purpose": purpose,
                        "amount_nanoton": amount_nanoton,
                        "network": network,
                        "target_level": target_level,
                    },
                )
                await db.commit()
                return await get_invoice(invoice_id, _db=db)

        raise RuntimeError("could not allocate a unique invoice comment")


async def get_invoice(invoice_id: str, _db: aiosqlite.Connection | None = None) -> dict | None:
    if _db is not None:
        _db.row_factory = aiosqlite.Row
        async with _db.execute(
            "SELECT * FROM upgrade_invoices WHERE invoice_id = ?", (invoice_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM upgrade_invoices WHERE invoice_id = ?", (invoice_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_pending_invoice(user_id: int, purpose: str) -> dict | None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT * FROM upgrade_invoices
            WHERE user_id = ? AND purpose = ? AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
            """,
            (user_id, purpose),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def list_user_invoices(user_id: int, limit: int = 20) -> list[dict]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT * FROM upgrade_invoices
            WHERE user_id = ? ORDER BY created_at DESC LIMIT ?
            """,
            (user_id, limit),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def expire_stale_invoices(now_iso: str | None = None) -> int:
    """Flip pending invoices past their deadline to 'expired'. Returns count."""

    now_iso = now_iso or get_current_time()
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            """
            UPDATE upgrade_invoices
            SET status = 'expired'
            WHERE status = 'pending' AND expires_at < ?
            """,
            (now_iso,),
        )
        await db.commit()
        return cursor.rowcount or 0


async def count_payments_for_invoice(invoice_id: str) -> int:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM ton_payments WHERE invoice_id = ?", (invoice_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return int(row[0]) if row else 0


async def known_tx_hashes(hashes: Iterable[str]) -> set[str]:
    hashes = [h for h in hashes]
    if not hashes:
        return set()
    placeholders = ",".join("?" for _ in hashes)
    async with aiosqlite.connect(DATABASE_PATH) as db:
        async with db.execute(
            f"SELECT tx_hash FROM ton_payments WHERE tx_hash IN ({placeholders})",
            tuple(hashes),
        ) as cursor:
            return {row[0] for row in await cursor.fetchall()}


# ----------------------------------
# CREDITING
# ----------------------------------

class CreditRefused(RuntimeError):
    """The credit could not be applied safely (already used, wrong state)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail or reason


async def _insert_payment(
    db: aiosqlite.Connection,
    invoice: dict,
    tx_hash: str,
    amount_nanoton: int,
    comment: str,
    lt: str,
    confirmations: int,
    network: str,
    raw: dict | None,
) -> None:
    try:
        await db.execute(
            """
            INSERT INTO ton_payments
                (tx_hash, invoice_id, user_id, destination, amount_nanoton,
                 comment, lt, network, confirmations, status, raw, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'credited', ?, ?)
            """,
            (
                tx_hash.lower(),
                invoice["invoice_id"],
                invoice["user_id"],
                invoice["destination"],
                amount_nanoton,
                comment,
                str(lt),
                network,
                int(confirmations),
                json.dumps(raw or {}, default=str)[:4000],
                get_current_time(),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise CreditRefused(
            "replay", f"transaction {tx_hash} was already credited"
        ) from exc


async def credit_upgrade_payment(
    invoice_id: str,
    tx_hash: str,
    amount_nanoton: int,
    comment: str,
    lt: str,
    confirmations: int,
    network: str,
    raw: dict | None = None,
) -> dict:
    """Mark the invoice paid and raise the user's level. All or nothing."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")

        async with db.execute(
            "SELECT * FROM upgrade_invoices WHERE invoice_id = ?", (invoice_id,)
        ) as cursor:
            row = await cursor.fetchone()

        if row is None:
            await db.rollback()
            raise CreditRefused("unknown_invoice", "invoice does not exist")

        invoice = dict(row)
        if invoice["status"] != "pending":
            await db.rollback()
            raise CreditRefused(
                "not_pending", f"invoice is {invoice['status']}"
            )

        async with db.execute(
            "SELECT level FROM users WHERE user_id = ?", (invoice["user_id"],)
        ) as cursor:
            user_row = await cursor.fetchone()

        if user_row is None:
            await db.rollback()
            raise CreditRefused("unknown_user", "user does not exist")

        current_level = int(user_row["level"])
        target_level = int(invoice["target_level"] or current_level)
        new_level = max(current_level, target_level)

        await _insert_payment(
            db,
            invoice,
            tx_hash,
            amount_nanoton,
            comment,
            lt,
            confirmations,
            network,
            raw,
        )

        cursor = await db.execute(
            """
            UPDATE upgrade_invoices
            SET status = 'credited', paid_at = ?, paid_tx_hash = ?, credited = 1
            WHERE invoice_id = ? AND status = 'pending'
            """,
            (get_current_time(), tx_hash.lower(), invoice_id),
        )
        if cursor.rowcount != 1:
            await db.rollback()
            raise CreditRefused("not_pending", "invoice changed during credit")

        await db.execute(
            "UPDATE users SET level = ? WHERE user_id = ?",
            (new_level, invoice["user_id"]),
        )

        await _audit(
            db,
            "chain",
            tx_hash.lower(),
            "upgrade_credited",
            "invoice",
            invoice_id,
            {
                "user_id": invoice["user_id"],
                "level_before": current_level,
                "level_after": new_level,
                "amount_nanoton": amount_nanoton,
            },
        )
        await db.commit()

        return {
            "invoice_id": invoice_id,
            "user_id": invoice["user_id"],
            "level_before": current_level,
            "level_after": new_level,
            "amount_nanoton": amount_nanoton,
            "tx_hash": tx_hash.lower(),
        }


async def credit_swap_payment(
    invoice_id: str,
    quote: dict,
    tx_hash: str,
    amount_nanoton: int,
    comment: str,
    lt: str,
    confirmations: int,
    network: str,
    raw: dict | None = None,
) -> dict:
    """Credit DUST for a verified TON swap payment.

    The DUST goes into the user's in-app balance. Unless
    DUSTFLOW_SWAP_CREDITS_WITHDRAWABLE is set, the same amount is also recorded
    in locked_balance so it cannot be paid out on-chain: the user's stated model
    is that purchased DUST stays in the app and joins the mining balance.
    """

    dust_out = float(quote["dust_out"])
    lock_it = not payment_config.SWAP_CREDITS_WITHDRAWABLE

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")

        async with db.execute(
            "SELECT * FROM upgrade_invoices WHERE invoice_id = ?", (invoice_id,)
        ) as cursor:
            row = await cursor.fetchone()

        if row is None:
            await db.rollback()
            raise CreditRefused("unknown_invoice", "invoice does not exist")

        invoice = dict(row)
        if invoice["status"] != "pending":
            await db.rollback()
            raise CreditRefused("not_pending", f"invoice is {invoice['status']}")

        if invoice["purpose"] != "dust_swap":
            await db.rollback()
            raise CreditRefused("wrong_purpose", "invoice is not a swap")

        async with db.execute(
            "SELECT status FROM swap_quotes WHERE quote_id = ?",
            (quote["quote_id"],),
        ) as cursor:
            quote_row = await cursor.fetchone()

        if quote_row is None or quote_row["status"] not in ("open", "invoiced"):
            await db.rollback()
            raise CreditRefused(
                "quote_not_open", "quote is missing or already used"
            )

        await _insert_payment(
            db,
            invoice,
            tx_hash,
            amount_nanoton,
            comment,
            lt,
            confirmations,
            network,
            raw,
        )

        cursor = await db.execute(
            """
            UPDATE upgrade_invoices
            SET status = 'credited', paid_at = ?, paid_tx_hash = ?, credited = 1
            WHERE invoice_id = ? AND status = 'pending'
            """,
            (get_current_time(), tx_hash.lower(), invoice_id),
        )
        if cursor.rowcount != 1:
            await db.rollback()
            raise CreditRefused("not_pending", "invoice changed during credit")

        cursor = await db.execute(
            "UPDATE swap_quotes SET status = 'consumed' "
            "WHERE quote_id = ? AND status IN ('open', 'invoiced')",
            (quote["quote_id"],),
        )
        if cursor.rowcount != 1:
            await db.rollback()
            raise CreditRefused("quote_not_open", "quote was consumed elsewhere")

        if lock_it:
            await db.execute(
                """
                UPDATE users
                SET balance = balance + ?,
                    locked_balance = COALESCE(locked_balance, 0) + ?
                WHERE user_id = ?
                """,
                (dust_out, dust_out, invoice["user_id"]),
            )
        else:
            await db.execute(
                "UPDATE users SET balance = balance + ? WHERE user_id = ?",
                (dust_out, invoice["user_id"]),
            )

        await db.execute(
            """
            INSERT INTO transactions
                (user_id, transaction_type, amount, description, created_at)
            VALUES (?, 'swap_credit', ?, ?, ?)
            """,
            (
                invoice["user_id"],
                dust_out,
                f"TON swap {quote['quote_id']} credited (tx {tx_hash[:12]})",
                get_current_time(),
            ),
        )

        await _audit(
            db,
            "chain",
            tx_hash.lower(),
            "swap_credited",
            "invoice",
            invoice_id,
            {
                "user_id": invoice["user_id"],
                "quote_id": quote["quote_id"],
                "dust_out": dust_out,
                "amount_nanoton": amount_nanoton,
                "locked": lock_it,
            },
        )
        await db.commit()

        return {
            "invoice_id": invoice_id,
            "user_id": invoice["user_id"],
            "quote_id": quote["quote_id"],
            "dust_out": dust_out,
            "locked": lock_it,
            "tx_hash": tx_hash.lower(),
        }


async def flag_invoice_for_review(invoice_id: str, reason: str, detail: dict | None = None) -> None:
    """Record a payment-shaped event that needs a human, without crediting."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "UPDATE upgrade_invoices SET status = 'review' "
            "WHERE invoice_id = ? AND status = 'pending'",
            (invoice_id,),
        )
        await _audit(
            db,
            "server",
            None,
            "invoice_review_flagged",
            "invoice",
            invoice_id,
            {"reason": reason, **(detail or {})},
        )
        await db.commit()


# ----------------------------------
# SWAP QUOTES
# ----------------------------------

async def save_quote(quote: dict) -> dict:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            """
            INSERT INTO swap_quotes
                (quote_id, user_id, amount_nanoton, amount_ton, rate_ton_per_dust,
                 dust_out, fee_bps, signature, status, invoice_id, created_at,
                 expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, ?, ?)
            """,
            (
                quote["quote_id"],
                quote["user_id"],
                quote["amount_nanoton"],
                quote["amount_ton"],
                quote["rate_ton_per_dust"],
                quote["dust_out"],
                quote["fee_bps"],
                quote["signature"],
                quote["created_at"],
                quote["expires_at"],
            ),
        )
        await _audit(
            db,
            "user",
            quote["user_id"],
            "swap_quote_created",
            "swap_quote",
            quote["quote_id"],
            {
                "amount_nanoton": quote["amount_nanoton"],
                "dust_out": quote["dust_out"],
            },
        )
        await db.commit()
    return await get_quote(quote["quote_id"])


async def get_quote(quote_id: str) -> dict | None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM swap_quotes WHERE quote_id = ?", (quote_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def attach_invoice_to_quote(quote_id: str, invoice_id: str) -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "UPDATE swap_quotes SET invoice_id = ?, status = 'invoiced' "
            "WHERE quote_id = ? AND status = 'open'",
            (invoice_id, quote_id),
        )
        await db.commit()


async def expire_quotes(now_iso: str | None = None) -> int:
    now_iso = now_iso or get_current_time()
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            "UPDATE swap_quotes SET status = 'expired' "
            "WHERE status IN ('open', 'invoiced') AND expires_at < ?",
            (now_iso,),
        )
        await db.commit()
        return cursor.rowcount or 0


# ----------------------------------
# WALLET PROOF
# ----------------------------------

async def save_challenge(
    payload: str, user_id: int, domain: str, created_at: str, expires_at: str
) -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            """
            INSERT INTO wallet_proof_challenges
                (payload, user_id, domain, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (payload, user_id, domain, created_at, expires_at),
        )
        await db.commit()


async def consume_challenge(payload: str) -> dict | None:
    """Single-use: returns the challenge row and marks it used, atomically."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM wallet_proof_challenges WHERE payload = ?", (payload,)
        ) as cursor:
            row = await cursor.fetchone()

        if row is None:
            await db.rollback()
            return None

        challenge = dict(row)
        if challenge["used_at"] is not None:
            await db.rollback()
            return None

        await db.execute(
            "UPDATE wallet_proof_challenges SET used_at = ? WHERE payload = ?",
            (get_current_time(), payload),
        )
        await db.commit()
        return challenge


async def record_wallet_proof(
    user_id: int,
    address: str,
    address_normalized: str,
    public_key: str,
    domain: str,
    proof_timestamp: int,
    payload: str,
    status: str,
    reason: str | None = None,
) -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            """
            INSERT INTO wallet_proofs
                (user_id, address, address_normalized, public_key, domain,
                 proof_timestamp, payload, status, reason, verified_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                address,
                address_normalized,
                public_key,
                domain,
                proof_timestamp,
                payload,
                status,
                reason,
                get_current_time(),
            ),
        )
        await _audit(
            db,
            "user",
            user_id,
            "wallet_proof_attempt",
            "wallet",
            address_normalized,
            {"status": status, "reason": reason},
        )
        await db.commit()


# ----------------------------------
# ADMIN BROADCASTS
# ----------------------------------

async def record_broadcast(
    admin_id: int,
    message: str,
    audience: str,
    dry_run: bool,
    status: str,
    recipient_count: int,
) -> int:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute(
            """
            INSERT INTO admin_broadcasts
                (admin_id, message, audience, dry_run, status, recipient_count,
                 created_at, sent_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                admin_id,
                message[:4000],
                audience,
                1 if dry_run else 0,
                status,
                recipient_count,
                get_current_time(),
                None if dry_run else get_current_time(),
            ),
        )
        await _audit(
            db,
            "admin",
            admin_id,
            "broadcast_dry_run" if dry_run else "broadcast_send",
            "broadcast",
            cursor.lastrowid,
            {"audience": audience, "recipients": recipient_count},
        )
        await db.commit()
        return int(cursor.lastrowid or 0)


async def list_broadcasts(limit: int = 20) -> list[dict]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM admin_broadcasts ORDER BY id DESC LIMIT ?", (limit,)
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def list_user_quotes(user_id: int, limit: int = 20) -> list[dict]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM swap_quotes WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def list_wallet_proofs(user_id: int, limit: int = 20) -> list[dict]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT address, address_normalized, domain, status, reason,
                      proof_timestamp, verified_at
               FROM wallet_proofs WHERE user_id = ?
               ORDER BY id DESC LIMIT ?""",
            (user_id, limit),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]
