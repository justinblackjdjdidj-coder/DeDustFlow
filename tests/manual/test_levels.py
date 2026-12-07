import os
import sys

# These are manual, printing scripts that WRITE to the database.
# They must never touch database/DustFlow.db.
if not os.getenv("DUSTFLOW_DATABASE_PATH"):
    sys.exit(
        "Refusing to run: set DUSTFLOW_DATABASE_PATH to a throwaway copy first, e.g.\n"
        "  DUSTFLOW_DATABASE_PATH=/tmp/dustflow_scratch.db python tests/manual/test_database.py"
    )

from app.level_service import (
    get_upgrade_levels,
    get_next_level,
    get_upgrade_price,
    get_upgrade_quote,
)


def main():

    print("--- AVAILABLE LEVELS ---")
    print(get_upgrade_levels())

    print("\n--- LEVEL 1 UPGRADE ---")
    print(get_upgrade_quote(1))

    print("\n--- LEVEL 10 UPGRADE ---")
    print(get_upgrade_quote(10))

    print("\n--- LEVEL 30 UPGRADE ---")
    print(get_upgrade_quote(30))

    print("\n--- LEVEL 190 UPGRADE ---")
    print(get_upgrade_quote(190))

    print("\n--- MAX LEVEL ---")
    print(get_upgrade_quote(200))


if __name__ == "__main__":
    main()
