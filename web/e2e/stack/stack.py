"""Local backend stack for the web Playwright suite (never the real VPS).

Starts, against the throwaway PostgreSQL 18.1 container (default `yapbet-alphac-pg`, 127.0.0.1:55442; override the URL with
E2E_PG_URL): a fresh database, bootstrap + migrations, the TEST clock objects, the STANDALONE mode record
(`init-mode`, issuance cap), an issuance of internal currency into the grant budget (so welcome grants work), a generous
grant policy, `yapbet-api` and `yapbet-worker` with the development FILE mail sink. E2E_BACKEND selects the backend tree
(default `<repo>/backend`).
Run from the repository root with the backend environment:

    docker run -d --rm --name yapbet-alphac-pg -e POSTGRES_PASSWORD=alphac-pg -p 127.0.0.1:55442:5432 \
        --tmpfs /var/lib/postgresql:rw postgres:18.1@sha256:1090bc3a8ccfb0b55f78a494d76f8d603434f7e4553543d6e807bc7bd6bbd17f
    uv run --project backend python web/e2e/stack/stack.py

Login codes are read by the tests from <data>/outbox/outbox.jsonl; the clock is advanced through
`UPDATE yapbet.test_clock` (test-only table), never through the UI.
"""

from __future__ import annotations

import os
import shutil
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BACKEND = Path(os.environ.get("E2E_BACKEND", ROOT / "backend"))
DATA = Path(os.environ.get("E2E_DATA", ROOT / "web" / ".e2e-data"))
ADMIN_URL = os.environ.get("E2E_PG_URL", "postgresql://postgres:alphac-pg@127.0.0.1:55442/postgres")
APP_ORIGIN = os.environ.get("E2E_APP_ORIGIN", "http://localhost:4173")
API_PORT = int(os.environ.get("E2E_API_PORT", "8000"))

os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

from tests.support.procs import start_api, spawn, stop  # noqa: E402
from tests.support import factories as f  # noqa: E402
from tests.support.testdb import TestDatabase, make_cluster  # noqa: E402
from yapbet.config import load_settings  # noqa: E402
from yapbet.db.pool import open_pool  # noqa: E402
from yapbet.db.tx import transaction  # noqa: E402
from yapbet.ledger import grants, issuance  # noqa: E402


CAP_YIP = 100_000 * 1_000_000  # lifetime issuance cap: 100 000 YAP
BUDGET_YIP = 50_000 * 1_000_000  # issued into the grant budget at start: 50 000 YAP
PIDFILE = ROOT / "web" / ".e2e-pids"


def reap_previous() -> None:
    """A previous run killed with SIGKILL leaves api/worker behind (they run in their own sessions): stop ours only."""
    if not PIDFILE.exists():
        return
    for line in PIDFILE.read_text().split():
        try:
            os.kill(int(line), signal.SIGTERM)
        except (ProcessLookupError, ValueError):
            pass
    PIDFILE.unlink(missing_ok=True)
    time.sleep(1.5)


def main() -> int:
    reap_previous()
    shutil.rmtree(DATA, ignore_errors=True)
    (DATA / "outbox").mkdir(parents=True)
    cluster = make_cluster(ADMIN_URL, DATA / "secrets")
    name = "yb_web_e2e"
    cluster.drop_database(name)
    cluster.create_database(name)
    cluster.bootstrap(name)
    cluster.migrate(name)
    cluster.install_test_objects(name)
    cluster.init_mode(name, "STANDALONE", cap=CAP_YIP)
    db = TestDatabase(cluster, name)
    env = db.env(
        standalone=True,
        YAPBET_APP_ORIGIN=APP_ORIGIN,
        YAPBET_OUTBOX_SINK="file",
        YAPBET_WORKER_POLL_SECONDS="1",  # due transitions (vote deadlines) are applied by the worker's scan
        YAPBET_OUTBOX_SINK_DIR=str(DATA / "outbox"),
        YAPBET_RATE_LIMITS=os.environ.get("E2E_RATE_LIMITS", ""),
    )
    if not env["YAPBET_RATE_LIMITS"]:
        del env["YAPBET_RATE_LIMITS"]
    import json

    (DATA / "env.json").write_text(json.dumps(env))
    # Standalone economy: the singleton accounts came with init-mode; an OPERATOR exists to issue internal currency into the
    # grant budget (the real path, ledger.issuance) and to publish a grant policy that does not throttle the suite.
    settings = load_settings(env)
    assert settings.app_db is not None
    pool = open_pool(settings.app_db, max_size=2, statement_timeout="60s", wait=True)
    with transaction(pool, strict_lock_order=True) as tx:
        operator = f.create_staff(tx)
        issuance.issue_internal_currency(tx, amount=BUDGET_YIP, actor_user_id=operator, reason="end-to-end suite: grant budget")
        grants.publish_grant_policy(tx, created_by_user_id=operator, daily_cap=1000, per_inviter_cap=1000)
    pool.close()
    api = start_api(env, DATA / "api.log", API_PORT)
    worker = spawn("yapbet-worker", env, DATA / "worker.log")
    PIDFILE.write_text(f"{api.popen.pid} {worker.popen.pid}")
    (DATA / "ready").write_text(str(API_PORT))
    print(f"stack ready: api :{API_PORT}, outbox {DATA / 'outbox'}", flush=True)
    stopping = False

    def term(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, term)
    signal.signal(signal.SIGINT, term)
    try:
        while not stopping and api.popen.poll() is None:
            time.sleep(0.3)
    finally:
        stop(worker)
        stop(api)
        PIDFILE.unlink(missing_ok=True)
        cluster.drop_database(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
