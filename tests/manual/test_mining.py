import os
import sys

# These are manual, printing scripts that WRITE to the database.
# They must never touch database/DustFlow.db.
if not os.getenv("DUSTFLOW_DATABASE_PATH"):
    sys.exit(
        "Refusing to run: set DUSTFLOW_DATABASE_PATH to a throwaway copy first, e.g.\n"
        "  DUSTFLOW_DATABASE_PATH=/tmp/dustflow_scratch.db python tests/manual/test_database.py"
    )

import asyncio
import aiosqlite
from datetime import datetime, timedelta, timezone

from database.db import (
    initialize_db,
    register_user,
    get_user,
)

from app.mining_service import (
    start_mining,
    get_mining_status,
    claim_mining,
)

from database.db import DATABASE_PATH


TEST_USER_ID = 987654321


async def main():

    await initialize_db()

    # Register a separate test user.
    await register_user(
        user_id=TEST_USER_ID,
        username="mining_test_user",
    )

    print("\n--- START MINING ---")

    start_result = await start_mining(TEST_USER_ID)
    print(start_result)

    print("\n--- CURRENT STATUS ---")

    status = await get_mining_status(TEST_USER_ID)
    print(status)

    # Simulate a cycle that started 24 hours ago.
    old_start = (
        datetime.now(timezone.utc)
        - timedelta(hours=24)
    ).isoformat()

    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            """
            UPDATE users
            SET mining_started_at = ?
            WHERE user_id = ?
            """,
            (old_start, TEST_USER_ID),
        )

        await db.commit()

    print("\n--- COMPLETED CYCLE STATUS ---")

    completed_status = await get_mining_status(
        TEST_USER_ID
    )

    print(completed_status)

    print("\n--- CLAIM REWARD ---")

    claim_result = await claim_mining(TEST_USER_ID)
    print(claim_result)

    print("\n--- FINAL USER DATA ---")

    final_user = await get_user(TEST_USER_ID)
    print(final_user)


asyncio.run(main())
