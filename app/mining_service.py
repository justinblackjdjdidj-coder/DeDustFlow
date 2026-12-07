import aiosqlite
from datetime import datetime, timezone

from database.db import DATABASE_PATH, get_current_time
from app.mining import (
    get_mining_rate,
    calculate_mined_dust,
    is_mining_cycle_complete,
)


def parse_time(value: str) -> datetime:
    """Convert a stored ISO timestamp into a datetime."""

    parsed = datetime.fromisoformat(value)

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed


async def start_mining(user_id: int) -> dict:
    """Start a mining cycle if the user has no active cycle."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row

        await db.execute("BEGIN IMMEDIATE")

        async with db.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            user = await cursor.fetchone()

        if user is None:
            await db.rollback()
            return {
                "success": False,
                "message": "User not found.",
            }

        if user["mining_started_at"] is not None:
            await db.rollback()
            return {
                "success": False,
                "message": "A mining cycle is already active.",
            }

        started_at = get_current_time()

        await db.execute(
            """
            UPDATE users
            SET mining_started_at = ?
            WHERE user_id = ?
            """,
            (started_at, user_id),
        )

        await db.commit()

        return {
            "success": True,
            "message": "Mining cycle started.",
            "started_at": started_at,
        }


async def get_mining_status(user_id: int) -> dict:
    """Return the user's current mining status."""

    user = await get_user_data(user_id)

    if user is None:
        return {
            "success": False,
            "message": "User not found.",
        }

    level = user["level"]
    mining_started_at = user["mining_started_at"]

    rate = get_mining_rate(level)

    if mining_started_at is None:
        return {
            "success": True,
            "active": False,
            "level": level,
            "mining_rate": rate,
            "mined_dust": 0.0,
            "cycle_complete": False,
        }

    started_at = parse_time(mining_started_at)

    mined_dust = calculate_mined_dust(
        level,
        started_at,
    )

    cycle_complete = is_mining_cycle_complete(
        started_at,
    )

    return {
        "success": True,
        "active": True,
        "level": level,
        "mining_rate": rate,
        "mined_dust": mined_dust,
        "cycle_complete": cycle_complete,
        "started_at": mining_started_at,
    }


async def get_user_data(user_id: int):
    """Get user data from the database."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row

        async with db.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            user = await cursor.fetchone()

            return dict(user) if user else None


async def claim_mining(user_id: int) -> dict:
    """Claim mining rewards and start a fresh cycle."""

    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row

        # Prevent simultaneous claims from processing
        # the same mining cycle.
        await db.execute("BEGIN IMMEDIATE")

        async with db.execute(
            "SELECT * FROM users WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            user = await cursor.fetchone()

        if user is None:
            await db.rollback()
            return {
                "success": False,
                "message": "User not found.",
            }

        if user["mining_started_at"] is None:
            await db.rollback()
            return {
                "success": False,
                "message": "No active mining cycle.",
            }

        level = user["level"]

        started_at = parse_time(
            user["mining_started_at"]
        )

        current_time = datetime.now(timezone.utc)

        mined_dust = calculate_mined_dust(
            level,
            started_at,
            current_time,
        )

        if mined_dust <= 0:
            await db.rollback()
            return {
                "success": False,
                "message": "No DUST has been mined yet.",
            }

        new_balance = round(
            user["balance"] + mined_dust,
            4,
        )

        # Close the old cycle and begin a new one.
        new_start_time = current_time.isoformat()

        await db.execute(
            """
            UPDATE users
            SET balance = ?,
                mining_started_at = ?
            WHERE user_id = ?
            """,
            (
                new_balance,
                new_start_time,
                user_id,
            ),
        )

        await db.execute(
            """
            INSERT INTO transactions (
                user_id,
                transaction_type,
                amount,
                description,
                created_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                "mining_claim",
                mined_dust,
                "DUST mining cycle reward",
                get_current_time(),
            ),
        )

        await db.commit()

        return {
            "success": True,
            "message": "Mining reward claimed.",
            "claimed_dust": round(mined_dust, 4),
            "new_balance": new_balance,
            "new_cycle_started": True,
        }