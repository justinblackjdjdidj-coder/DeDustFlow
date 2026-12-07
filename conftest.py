"""Pytest bootstrap.

Everything that touches the "database" must run against a throwaway copy.
DUSTFLOW_DATABASE_PATH is set here, before database.db is ever imported,
because DATABASE_PATH is resolved at import time.
"""

import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent

_TMP_DIR = pathlib.Path(tempfile.mkdtemp(prefix="dustflow-test-"))
_TEST_DB = _TMP_DIR / "test.db"

os.environ["DUSTFLOW_DATABASE_PATH"] = str(_TEST_DB)
os.environ.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-NOT-REAL")
os.environ.setdefault("BOT_USERNAME", "dustflow_test_bot")
os.environ["CHANNEL_GATE_ENABLED"] = "false"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Legacy manual scripts live in tests/manual and run on import; never collect them.
collect_ignore_glob = ["tests/manual/*"]
