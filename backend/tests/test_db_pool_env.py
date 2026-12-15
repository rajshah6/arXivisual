"""The DB pool ceiling is configurable per app.

The worker scales out to 5 replicas against one Postgres with
max_connections = 100 (infra/database.tf). At the default ceiling of 15 per
process that is 75 for the worker alone; the worker sets DB_POOL_SIZE=4 and
DB_MAX_OVERFLOW=4 (infra/container_apps.tf). The engine is built at import,
so each case imports db.connection in a fresh interpreter.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
PROBE = (
    "import json, db.connection as c;"
    "print(json.dumps([c.engine.pool.size(), c.engine.pool._max_overflow]))"
)


def _pool(**env) -> list[int]:
    full = {k: v for k, v in os.environ.items() if not k.startswith("DB_")}
    # Never connects: creating the engine is lazy.
    full["DATABASE_URL"] = "postgresql://u:p@127.0.0.1:1/none"
    full.update(env)
    out = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=BACKEND, env=full,
        capture_output=True, text=True, check=True,
    ).stdout.strip().splitlines()[-1]
    return json.loads(out)


def test_defaults_are_unchanged_for_the_api():
    assert _pool() == [5, 10]


def test_worker_settings_apply():
    assert _pool(DB_POOL_SIZE="4", DB_MAX_OVERFLOW="4") == [4, 4]


def test_bad_values_fall_back_instead_of_crashing_startup():
    assert _pool(DB_POOL_SIZE="lots", DB_MAX_OVERFLOW="-3") == [5, 0]
