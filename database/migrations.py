"""Versioned, transactional schema migrations.

Rules:
- one row per applied version in schema_migrations, never re-run;
- each migration runs inside BEGIN IMMEDIATE and rolls back on failure, so a
  half-applied schema is impossible;
- additive only. No migration drops or rewrites an existing table, because the
  shipped database holds real user balances;
- safe to call on every boot (initialize_db calls it).

The base tables (users, transactions, withdrawal_requests, payment_intents,
admin_audit) are created by database/db.py exactly as before, so existing data
keeps working. Everything below only adds.
"""

from __future__ import annotations

import aiosqlite

from database.db import DATABASE_PATH, get_current_time


# ----------------------------------
# MIGRATION 1: payment + swap schema
# ----------------------------------

async def _m1_payment_schema(db: aiosqlite.Connection) -> None:
    await db.execute("""
        CREATE TABLE IF NOT EXISTS upgrade_invoices (
            invoice_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            purpose TEXT NOT NULL DEFAULT 'vault_upgrade',
            asset TEXT NOT NULL,
            target_level INTEGER,
            amount_nanoton INTEGER NOT NULL,
            amount_ton TEXT NOT NULL,
            destination TEXT NOT NULL,
            network TEXT NOT NULL,
            comment TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            paid_at TEXT,
            paid_tx_hash TEXT,
            credited INTEGER NOT NULL DEFAULT 0
        )
    """)
    await db.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_upgrade_invoice_comment
        ON upgrade_invoices(comment)
    """)
    await db.execute("""
        CREATE INDEX IF NOT EXISTS idx_upgrade_invoice_user
        ON upgrade_invoices(user_id, created_at)
    """)

    # One row per on-chain transfer we accepted. tx_hash is UNIQUE: that is the
    # replay guard. A second attempt to spend the same hash fails on insert.
    await db.execute("""
        CREATE TABLE IF NOT EXISTS ton_payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tx_hash TEXT NOT NULL UNIQUE,
            invoice_id TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            destination TEXT NOT NULL,
            amount_nanoton INTEGER NOT NULL,
            comment TEXT,
            lt TEXT,
            network TEXT NOT NULL,
            confirmations INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'credited',
            raw TEXT,
            verified_at TEXT NOT NULL
        )
    """)
    await db.execute("""
        CREATE INDEX IF NOT EXISTS idx_ton_payments_invoice
        ON ton_payments(invoice_id)
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS swap_quotes (
            quote_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            amount_nanoton INTEGER NOT NULL,
            amount_ton TEXT NOT NULL,
            rate_ton_per_dust TEXT NOT NULL,
            dust_out TEXT NOT NULL,
            fee_bps INTEGER NOT NULL DEFAULT 0,
            signature TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            invoice_id TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    await db.execute("""
        CREATE INDEX IF NOT EXISTS idx_swap_quotes_user
        ON swap_quotes(user_id, created_at)
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS wallet_proof_challenges (
            payload TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            domain TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        )
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS wallet_proofs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            address TEXT NOT NULL,
            address_normalized TEXT NOT NULL,
            public_key TEXT NOT NULL,
            domain TEXT NOT NULL,
            proof_timestamp INTEGER NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL,
            reason TEXT,
            verified_at TEXT NOT NULL
        )
    """)
    await db.execute("""
        CREATE INDEX IF NOT EXISTS idx_wallet_proofs_user
        ON wallet_proofs(user_id, verified_at)
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_type TEXT NOT NULL,
            actor_id TEXT,
            action TEXT NOT NULL,
            subject_type TEXT NOT NULL,
            subject_id TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )
    """)
    await db.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_subject
        ON audit_log(subject_type, subject_id, created_at)
    """)
    await db.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_action
        ON audit_log(action, created_at)
    """)

    await db.execute("""
        CREATE TABLE IF NOT EXISTS admin_broadcasts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            message TEXT NOT NULL,
            audience TEXT NOT NULL DEFAULT 'all',
            dry_run INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            recipient_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            sent_at TEXT
        )
    """)


# ----------------------------------
# MIGRATION 2: not-withdrawable balance
# ----------------------------------

async def _m2_locked_balance(db: aiosqlite.Connection) -> None:
    async with db.execute("PRAGMA table_info(users)") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}

    if "locked_balance" not in columns:
        await db.execute(
            "ALTER TABLE users ADD COLUMN locked_balance REAL NOT NULL DEFAULT 0"
        )

    # Optional operator note on a user, used when a credit is held back.
    if "balance_note" not in columns:
        await db.execute("ALTER TABLE users ADD COLUMN balance_note TEXT")


MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "payment_swap_audit_schema", _m1_payment_schema),
    (2, "users_locked_balance", _m2_locked_balance),
]


async def apply_migrations(db_path=None) -> list[int]:
    """Apply every pending migration. Returns the versions applied this call."""

    path = db_path or DATABASE_PATH
    applied: list[int] = []

    async with aiosqlite.connect(path) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
        """)
        await db.commit()

        async with db.execute(
            "SELECT version FROM schema_migrations"
        ) as cursor:
            done = {row[0] for row in await cursor.fetchall()}

        for version, name, migrate in MIGRATIONS:
            if version in done:
                continue

            await db.execute("BEGIN IMMEDIATE")
            try:
                await migrate(db)
                await db.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) "
                    "VALUES (?, ?, ?)",
                    (version, name, get_current_time()),
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise

            applied.append(version)

    return applied


async def applied_versions(db_path=None) -> list[dict]:
    path = db_path or DATABASE_PATH
    async with aiosqlite.connect(path) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )
        """)
        async with db.execute(
            "SELECT * FROM schema_migrations ORDER BY version"
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]
