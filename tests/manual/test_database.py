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

from database.db import (
    initialize_db,
    register_user,
    get_user,
    add_balance,
    get_transactions,
)


async def main():

    await initialize_db()

    # Test user registration
    user = await register_user(
        user_id=123456789,
        username="test_user",
    )

    print("\nRegistered user:")
    print(user)

    # Test adding AET
    await add_balance(
        user_id=123456789,
        amount=100,
        transaction_type="test_reward",
        description="Database test",
    )

    # Retrieve updated user
    updated_user = await get_user(123456789)

    print("\nUpdated balance:")
    print(updated_user["balance"])

    # Test transaction history
    transactions = await get_transactions(123456789)

    print("\nTransaction history:")
    print(transactions)


asyncio.run(main())
