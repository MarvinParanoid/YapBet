"""Local backend stack for the web Playwright suite (never the real VPS).

Starts, against the throwaway PostgreSQL 18.1 container `yapbet-alphac-pg` (127.0.0.1:55442): a fresh database,
bootstrap + migrations, the TEST clock objects, `yapbet-api` and `yapbet-worker` with the development FILE mail sink.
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
BACKEND = ROOT / "backend"
DATA = Path(os.environ.get("E2E_DATA", ROOT / "web" / ".e2e-data"))
ADMIN_URL = os.environ.get("E2E_PG_URL", "postgresql://postgres:alphac-pg@127.0.0.1:55442/postgres")
APP_ORIGIN = os.environ.get("E2E_APP_ORIGIN", "http://127.0.0.1:4173")
API_PORT = int(os.environ.get("E2E_API_PORT", "8000"))

os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

from tests.support.procs import start_api, spawn, stop  # noqa: E402
from tests.support.testdb import TestDatabase, make_cluster  # noqa: E402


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
    db = TestDatabase(cluster, name)
    env = db.env(
        YAPBET_APP_ORIGIN=APP_ORIGIN,
        YAPBET_OUTBOX_SINK="file",
        YAPBET_OUTBOX_SINK_DIR=str(DATA / "outbox"),
        YAPBET_RATE_LIMITS=os.environ.get("E2E_RATE_LIMITS", ""),
    )
    if not env["YAPBET_RATE_LIMITS"]:
        del env["YAPBET_RATE_LIMITS"]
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
