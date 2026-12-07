"""Runs the guarded payment scenarios in their own interpreter.

The scenarios intentionally drop app/config/database out of sys.modules so each
one re-reads its env (fresh DB path, flags, network). Doing that inside the main
pytest process would hand other test modules a stale DATABASE_PATH, so the
scenarios live in payments_scenarios_test.py and run here as a subprocess.
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENARIOS = os.path.join(ROOT, "payments_scenarios_test.py")


def test_guarded_payment_scenarios():
    env = dict(os.environ)
    env.pop("DUSTFLOW_DATABASE_PATH", None)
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
    assert proc.returncode == 0, "guarded payment scenarios failed:\n" + "\n".join(tail)
