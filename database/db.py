
import aiosqlite
import os
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4


# ----------------------------------
# DATABASE CONFIGURATION
# ----------------------------------

_DB_DIR = Path(__file__).resolve().parent

# The shipped database is database/DustFlow.db. The old default pointed at
# database/aetheris.db, which meant a fresh run silently created an empty
# database next to the real one. Existing data lives in DustFlow.db, so that
# is the default now. DUSTFLOW_DATABASE_PATH still overrides it (Render,
# Railway, Docker volume etc).
DATABASE_PATH = Path(
    os.getenv("DUSTFLOW_DATABASE_PATH", str(_DB_DIR / "DustFlow.db"))
).expanduser().resolve()

MINIMUM_WITHDRAWAL = 10_000
MINIMUM_WITHDRAWAL_LEVEL = 20


def get_current_time():
    """Return the current UTC time as an ISO string."""
    return datetime.now(timezone.utc).isoformat()


# ----------------------------------
# DATABASE INITIALIZATION
# ----------------------------------

async def initialize_db():
    """Create tables and safely add new columns."""

    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

    async with aiosqlite.connect(DATABASE_PATH) as db:

        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                balance REAL NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1,
                mining_started_at TEXT,
                referrer_id INTEGER,
                referral_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                wallet_address TEXT
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                transaction_type TEXT NOT NULL,
                amount REAL NOT NULL,
                description TEXT,
                created_at TEXT NOT NULL
            )
        """)

        # Migration for existing databases.
        # This preserves users already stored in aetheris.db.
        async with db.execute(
            "PRAGMA table_info(users)"
        ) as cursor:
            columns = await cursor.fetchall()

        column_names = {
            column[1] for column in columns
        }

        if "wallet_address" not in column_names:
            await db.execute("""
                ALTER TABLE users
                ADD COLUMN wallet_address TEXT
            """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS withdrawal_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                wallet_address TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                transaction_hash TEXT,
                admin_note TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        await db.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_withdrawal_user_status
            ON withdrawal_requests(user_id, status)
        """)

        # Test-mode payment intents: records only; no blockchain payment.
        await db.execute("""
            CREATE TABLE IF NOT EXISTS payment_intents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                intent_id TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                purpose TEXT NOT NULL,
                asset TEXT NOT NULL,
                amount REAL NOT NULL,
                target_level INTEGER,
                status TEXT NOT NULL DEFAULT 'test_only',
                created_at TEXT NOT NULL
            )
        """)

        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_payment_user_created
            ON payment_intents(user_id, created_at)
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS admin_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                target_user_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                amount REAL NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_admin_audit_target
            ON admin_audit(target_user_id, created_at)
        """)
        await db.commit()

    # Versioned additive migrations (payments, swaps, audit, locked_balance).
    # Imported here to avoid a circular import: migrations imports this module.
    from database.migrations import apply_migrations
    await apply_migrations(DATABASE_PATH)

    print("DustFlow database initialized.")


# ----------------------------------
# USER REGISTRATION
# ----------------------------------

async def register_user(
    user_id: int,
    username: str | None = None,
    referrer_id: int | None = None,
):
    """Register a user; count a valid referral only on first registration."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,)) as cursor:
            existing = await cursor.fetchone()

        if existing is None:
            valid_referrer = None
            if referrer_id is not None and referrer_id != user_id:
                async with db.execute("SELECT user_id FROM users WHERE user_id = ?", (referrer_id,)) as cursor:
                    referrer = await cursor.fetchone()
                if referrer is not None:
                    valid_referrer = referrer_id

            await db.execute("""
                INSERT INTO users (user_id, username, balance, level, mining_started_at,
                    referrer_id, referral_count, created_at)
                VALUES (?, ?, 0, 1, NULL, ?, 0, ?)
            """, (user_id, username, valid_referrer, get_current_time()))

            if valid_referrer is not None:
                await db.execute(
                    "UPDATE users SET referral_count = referral_count + 1 WHERE user_id = ?",
                    (valid_referrer,),
                )
        else:
            await db.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))

        await db.commit()
    return await get_user(user_id)


# ----------------------------------
# USER INFORMATION
# ----------------------------------

async def get_user(user_id: int):
    """Retrieve a user's information."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        async with db.execute("""
            SELECT *
            FROM users
            WHERE user_id = ?
        """, (user_id,)) as cursor:

            row = await cursor.fetchone()

            if row is None:
                return None

            return dict(row)


async def update_username(
    user_id: int,
    username: str | None,
):
    """Update a user's Telegram username."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        await db.execute("""
            UPDATE users
            SET username = ?
            WHERE user_id = ?
        """, (
            username,
            user_id,
        ))

        await db.commit()


# ----------------------------------
# TON WALLET LINKING
# ----------------------------------

async def save_wallet_address(
    user_id: int,
    wallet_address: str,
):
    """
    Save the wallet address received from TON Connect.

    This stores the address but does not independently
    prove wallet ownership.
    """

    wallet_address = wallet_address.strip()

    if not wallet_address:
        raise ValueError("Wallet address cannot be empty.")

    if len(wallet_address) > 128:
        raise ValueError("Invalid wallet address length.")

    async with aiosqlite.connect(DATABASE_PATH) as db:

        cursor = await db.execute("""
            UPDATE users
            SET wallet_address = ?
            WHERE user_id = ?
        """, (
            wallet_address,
            user_id,
        ))

        if cursor.rowcount == 0:
            await db.rollback()
            raise ValueError("User does not exist.")

        await db.commit()


async def remove_wallet_address(user_id: int):
    """Remove a user's saved wallet address."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        await db.execute("""
            UPDATE users
            SET wallet_address = NULL
            WHERE user_id = ?
        """, (user_id,))

        await db.commit()


# ----------------------------------
# LEVEL MANAGEMENT
# ----------------------------------

async def update_user_level(
    user_id: int,
    new_level: int,
):
    """Update a user's level."""

    if new_level < 1:
        raise ValueError(
            "User level cannot be below 1."
        )

    async with aiosqlite.connect(DATABASE_PATH) as db:

        await db.execute("""
            UPDATE users
            SET level = ?
            WHERE user_id = ?
        """, (
            new_level,
            user_id,
        ))

        await db.commit()


# ----------------------------------
# MINING MANAGEMENT
# ----------------------------------

async def set_mining_start(user_id: int):
    """Record the start of a mining cycle."""

    mining_time = get_current_time()

    async with aiosqlite.connect(DATABASE_PATH) as db:

        await db.execute("""
            UPDATE users
            SET mining_started_at = ?
            WHERE user_id = ?
        """, (
            mining_time,
            user_id,
        ))

        await db.commit()

    return mining_time


# ----------------------------------
# BALANCE MANAGEMENT
# ----------------------------------

async def add_balance(
    user_id: int,
    amount: float,
    transaction_type: str = "reward",
    description: str = "",
):
    """Add DUST to a user's internal balance."""

    if amount <= 0:
        raise ValueError(
            "Amount must be greater than zero."
        )

    async with aiosqlite.connect(DATABASE_PATH) as db:

        await db.execute("BEGIN IMMEDIATE")

        cursor = await db.execute("""
            UPDATE users
            SET balance = balance + ?
            WHERE user_id = ?
        """, (
            amount,
            user_id,
        ))

        if cursor.rowcount == 0:
            await db.rollback()
            raise ValueError("User does not exist.")

        await db.execute("""
            INSERT INTO transactions (
                user_id,
                transaction_type,
                amount,
                description,
                created_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            user_id,
            transaction_type,
            amount,
            description,
            get_current_time(),
        ))

        await db.commit()


# ----------------------------------
# WITHDRAWAL REQUESTS
# ----------------------------------

async def request_withdrawal(
    user_id: int,
    amount: float,
):
    """
    Create a withdrawal request.

    The requested amount is reserved from the internal
    balance so it cannot be requested twice.

    Returns the created request as a dictionary.
    """

    if amount < MINIMUM_WITHDRAWAL:
        raise ValueError(
            f"Minimum withdrawal is "
            f"{MINIMUM_WITHDRAWAL:,} DUST."
        )

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        await db.execute("BEGIN IMMEDIATE")

        async with db.execute("""
            SELECT balance, level, wallet_address, locked_balance
            FROM users
            WHERE user_id = ?
        """, (user_id,)) as cursor:

            user = await cursor.fetchone()

        if user is None:
            await db.rollback()
            raise ValueError("User does not exist.")

        if user["level"] < MINIMUM_WITHDRAWAL_LEVEL:
            await db.rollback()
            raise ValueError(
                "Vault level 20 is required."
            )

        wallet_address = user["wallet_address"]

        if not wallet_address:
            await db.rollback()
            raise ValueError(
                "Connect a TON wallet first."
            )

        # locked_balance holds DUST credited by an in-app swap purchase. It is
        # real balance for level/mining maths but is not payable out until the
        # operator allows it (DUSTFLOW_SWAP_CREDITS_WITHDRAWABLE).
        withdrawable = (user["balance"] or 0) - (user["locked_balance"] or 0)

        if withdrawable < amount:
            await db.rollback()
            raise ValueError(
                "Insufficient DUST balance."
            )

        async with db.execute("""
            SELECT request_id
            FROM withdrawal_requests
            WHERE user_id = ?
              AND status IN ('pending', 'processing')
            LIMIT 1
        """, (user_id,)) as cursor:

            existing = await cursor.fetchone()

        if existing:
            await db.rollback()
            raise ValueError(
                "You already have a pending withdrawal."
            )

        request_id = "WD-" + uuid4().hex[:12].upper()
        now = get_current_time()

        # Reserve the requested balance.
        cursor = await db.execute("""
            UPDATE users
            SET balance = balance - ?
            WHERE user_id = ?
              AND (balance - COALESCE(locked_balance, 0)) >= ?
        """, (
            amount,
            user_id,
            amount,
        ))

        if cursor.rowcount == 0:
            await db.rollback()
            raise ValueError(
                "Balance changed. Please try again."
            )

        await db.execute("""
            INSERT INTO withdrawal_requests (
                request_id,
                user_id,
                amount,
                wallet_address,
                status,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, 'pending', ?, ?)
        """, (
            request_id,
            user_id,
            amount,
            wallet_address,
            now,
            now,
        ))

        await db.execute("""
            INSERT INTO transactions (
                user_id,
                transaction_type,
                amount,
                description,
                created_at
            )
            VALUES (?, 'withdrawal_pending', ?, ?, ?)
        """, (
            user_id,
            -amount,
            f"Withdrawal request {request_id}",
            now,
        ))

        await db.commit()

    return await get_withdrawal(request_id)


# ----------------------------------
# WITHDRAWAL INFORMATION
# ----------------------------------

async def get_withdrawal(request_id: str):
    """Retrieve one withdrawal request."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        async with db.execute("""
            SELECT *
            FROM withdrawal_requests
            WHERE request_id = ?
        """, (request_id,)) as cursor:

            row = await cursor.fetchone()

            return dict(row) if row else None


async def get_user_withdrawals(user_id: int):
    """Retrieve a user's withdrawal history."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        async with db.execute("""
            SELECT *
            FROM withdrawal_requests
            WHERE user_id = ?
            ORDER BY id DESC
        """, (user_id,)) as cursor:

            rows = await cursor.fetchall()

            return [dict(row) for row in rows]


async def get_pending_withdrawals():
    """Retrieve pending requests for admin review."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        async with db.execute("""
            SELECT *
            FROM withdrawal_requests
            WHERE status IN ('pending', 'processing')
            ORDER BY id ASC
        """) as cursor:

            rows = await cursor.fetchall()

            return [dict(row) for row in rows]


# ----------------------------------
# ADMIN WITHDRAWAL STATUS
# ----------------------------------

async def update_withdrawal_status(
    request_id: str,
    status: str,
    transaction_hash: str | None = None,
    admin_note: str | None = None,
):
    """
    Update a withdrawal request.

    Allowed statuses:
    processing, completed, rejected

    Rejected requests refund the reserved balance.
    Completed requests should include the transaction hash.
    """

    allowed_statuses = {
        "processing",
        "completed",
        "rejected",
    }

    if status not in allowed_statuses:
        raise ValueError("Invalid withdrawal status.")

    if status == "completed" and not transaction_hash:
        raise ValueError(
            "A transaction hash is required for completion."
        )

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        await db.execute("BEGIN IMMEDIATE")

        async with db.execute("""
            SELECT *
            FROM withdrawal_requests
            WHERE request_id = ?
        """, (request_id,)) as cursor:

            request = await cursor.fetchone()

        if request is None:
            await db.rollback()
            raise ValueError(
                "Withdrawal request not found."
            )

        if request["status"] in {
            "completed",
            "rejected",
        }:
            await db.rollback()
            raise ValueError(
                "This request has already been finalized."
            )

        now = get_current_time()

        if status == "rejected":

            amount = request["amount"]
            user_id = request["user_id"]

            await db.execute("""
                UPDATE users
                SET balance = balance + ?
                WHERE user_id = ?
            """, (
                amount,
                user_id,
            ))

            await db.execute("""
                INSERT INTO transactions (
                    user_id,
                    transaction_type,
                    amount,
                    description,
                    created_at
                )
                VALUES (?, 'withdrawal_refund', ?, ?, ?)
            """, (
                user_id,
                amount,
                f"Refund for {request_id}",
                now,
            ))

        await db.execute("""
            UPDATE withdrawal_requests
            SET status = ?,
                transaction_hash = ?,
                admin_note = ?,
                updated_at = ?
            WHERE request_id = ?
        """, (
            status,
            transaction_hash,
            admin_note,
            now,
            request_id,
        ))

        await db.commit()

    return await get_withdrawal(request_id)


# ----------------------------------
# TRANSACTION HISTORY
# ----------------------------------

async def get_transactions(user_id: int):
    """Retrieve a user's transaction history."""

    async with aiosqlite.connect(DATABASE_PATH) as db:

        db.row_factory = aiosqlite.Row

        async with db.execute("""
            SELECT *
            FROM transactions
            WHERE user_id = ?
            ORDER BY id DESC
        """, (user_id,)) as cursor:

            rows = await cursor.fetchall()

            return [
                dict(row)
                for row in rows
            ]


# ----------------------------------
# TEST-MODE PAYMENT INTENTS
# ----------------------------------

async def create_test_payment_intent(
    user_id: int, purpose: str, asset: str, amount: float,
    target_level: int | None = None,
):
    """Create a non-financial test record. Never sends or verifies funds."""
    intent_id = "TEST-" + uuid4().hex[:12].upper()
    created_at = get_current_time()
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "INSERT INTO payment_intents (intent_id,user_id,purpose,asset,amount,target_level,status,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (intent_id, user_id, purpose, asset, amount, target_level, "test_only", created_at),
        )
        await db.commit()
    return {
        "intent_id": intent_id, "user_id": user_id, "purpose": purpose,
        "asset": asset, "amount": amount, "target_level": target_level,
        "status": "test_only", "created_at": created_at,
        "financial_action": False,
    }

async def get_user_payment_intents(user_id: int):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT intent_id,purpose,asset,amount,target_level,status,created_at FROM payment_intents WHERE user_id=? ORDER BY id DESC",
            (user_id,),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


# ----------------------------------
# ADMIN USER MANAGEMENT
# ----------------------------------

async def get_user_counts():
    async with aiosqlite.connect(DATABASE_PATH) as db:
        async with db.execute("""
            SELECT COUNT(*), COALESCE(SUM(balance), 0),
                   COALESCE(AVG(level), 0)
            FROM users
        """) as cur:
            total, balance, avg_level = await cur.fetchone()
        async with db.execute("""
            SELECT COUNT(*) FROM users
            WHERE created_at >= datetime('now', '-7 days')
        """) as cur:
            recent = (await cur.fetchone())[0]
    return {
        "total_users": total,
        "total_internal_dust": float(balance),
        "average_level": round(float(avg_level), 2),
        "registered_last_7_days": recent,
    }


async def search_users(query: str, limit: int = 50):
    query = query.strip()
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        if query.isdigit():
            sql = """SELECT user_id, username, balance, level, referral_count,
                     created_at, wallet_address FROM users
                     WHERE user_id = ? OR username LIKE ?
                     ORDER BY created_at DESC LIMIT ?"""
            args = (int(query), f"%{query}%", limit)
        else:
            sql = """SELECT user_id, username, balance, level, referral_count,
                     created_at, wallet_address FROM users
                     WHERE username LIKE ?
                     ORDER BY created_at DESC LIMIT ?"""
            args = (f"%{query}%", limit)
        async with db.execute(sql, args) as cur:
            return [dict(row) for row in await cur.fetchall()]


async def admin_credit_user(admin_id: int, target_user_id: int,
                            amount: float, reason: str):
    if amount <= 0 or amount > 1_000_000_000:
        raise ValueError("Amount must be greater than zero and within the limit.")
    reason = reason.strip()
    if not reason or len(reason) > 300:
        raise ValueError("A reason of 1–300 characters is required.")
    now = get_current_time()
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "UPDATE users SET balance = balance + ? WHERE user_id = ?",
            (amount, target_user_id),
        )
        if cur.rowcount == 0:
            await db.rollback()
            raise ValueError("User not found.")
        await db.execute("""
            INSERT INTO transactions
                (user_id, transaction_type, amount, description, created_at)
            VALUES (?, 'admin_credit', ?, ?, ?)
        """, (target_user_id, amount, f"Admin credit by {admin_id}: {reason}", now))
        await db.execute("""
            INSERT INTO admin_audit
                (admin_id, target_user_id, action, amount, reason, created_at)
            VALUES (?, ?, 'balance_credit', ?, ?, ?)
        """, (admin_id, target_user_id, amount, reason, now))
        await db.commit()
    return await get_user(target_user_id)


async def get_admin_audit(limit: int = 100):
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?
        """, (limit,)) as cur:
            return [dict(row) for row in await cur.fetchall()]


async def get_all_user_ids(limit: int = 0) -> list[int]:
    """Every registered Telegram id. Admin broadcasts only."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        sql = "SELECT user_id FROM users ORDER BY user_id"
        if limit and limit > 0:
            sql += f" LIMIT {int(limit)}"
        async with db.execute(sql) as cur:
            return [row[0] for row in await cur.fetchall()]
