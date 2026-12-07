"""Prove the fixed code preserves real data.

Copies database/DustFlow.db to a temp file, runs initialize_db() against the
COPY, and compares per-user balances before and after. The original file is
opened read-only and never written.
"""

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REAL_DB = ROOT / "database" / "DustFlow.db"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(db: Path):
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        users = conn.execute(
            "SELECT user_id, balance, level, referral_count FROM users ORDER BY user_id"
        ).fetchall()
        tx = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        tables = sorted(
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        )
    return users, tx, tables


def main() -> int:
    if not REAL_DB.exists():
        print("no shipped database to check")
        return 0

    before_digest = digest(REAL_DB)

    tmp = Path(tempfile.mkdtemp(prefix="dustflow-compat-"))
    copy = tmp / "copy.db"
    shutil.copy2(REAL_DB, copy)
    shutil.copy2(REAL_DB, copy.with_suffix(".pristine.db"))

    before = snapshot(copy)

    os.environ["DUSTFLOW_DATABASE_PATH"] = str(copy)
    sys.path.insert(0, str(ROOT))

    import asyncio

    from database.db import DATABASE_PATH, initialize_db

    assert str(DATABASE_PATH) == str(copy), f"wrong db: {DATABASE_PATH}"

    asyncio.run(initialize_db())
    asyncio.run(initialize_db())

    after = snapshot(copy)

    print(f"users before: {len(before[0])}  after: {len(after[0])}")
    print(f"transactions before: {before[1]}  after: {after[1]}")
    print(f"tables before: {len(before[2])}  after: {len(after[2])}")
    print(f"balances unchanged: {before[0] == after[0]}")
    print(f"source file untouched: {digest(REAL_DB) == before_digest}")
    print(f"total balance: {sum(u[1] or 0 for u in after[0]):.4f} DUST")

    ok = before == after or (
        len(after[0]) == len(before[0])
        and before[0] == after[0]
        and before[1] == after[1]
    )
    ok = ok and digest(REAL_DB) == before_digest
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
