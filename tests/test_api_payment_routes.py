"""Runs the HTTP payment-route scenarios in their own interpreter.

api_routes_scenarios_test.py drops config/app/database out of sys.modules so each
scenario re-reads its own env (fresh DB, own flags). Doing that in the main pytest
process would hand the other modules a stale DATABASE_PATH, so it runs here as a
subprocess in the same style as test_payments_guarded.py.
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENARIOS = os.path.join(ROOT, "api_routes_scenarios_test.py")


def test_api_payment_routes():
    env = dict(os.environ)
    env.pop("DUSTFLOW_DATABASE_PATH", None)
    for key in [k for k in env if k.startswith("DUSTFLOW_")]:
        if key != "DUSTFLOW_BROADCAST_ENABLED":
            env.pop(key, None)
    env.setdefault("BOT_TOKEN", "123456:TEST-TOKEN-NOT-REAL")
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", SCENARIOS, "-q", "-p", "no:warnings"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )

    tail = (proc.stdout + proc.stderr).strip().splitlines()[-25:]
    assert proc.returncode == 0, "api payment route scenarios failed:\n" + "\n".join(tail)
