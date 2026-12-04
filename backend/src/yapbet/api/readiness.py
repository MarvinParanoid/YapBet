"""``GET /readyz`` checks (deployment-and-operations.md §4, test-strategy.md §2.1).

Conditions (each reported by name; any failure → ``503``):

1. ``database``: reachable as the application role within 1 s (``SELECT 1``; ``current_user = yapbet_app``);
2. ``migrations``: ``alembic_version`` equals the head built into this image (``EXPECTED_HEAD``);
   ``mode`` (revision 0012): a deployment mode is recorded and equals ``YAPBET_DEPLOYMENT_MODE`` when that is set;
3. ``clock`` (production only): ``yb_now()`` has the production definition and no ``test_clock`` exists;
4. ``secrets`` (production only): every configured secret file is present, non-empty and not group/world-readable.

Not conditions in M1.1: the log-signing key and the last ``invariant_check`` (neither exists yet), chain state
(REQ-N12), and the worker heartbeat — the worker is a separate process with its own alert (``WorkerDown``); an API
that refused traffic while the worker restarts would turn a background delay into an outage. The heartbeat age is
reported under ``info`` for operators.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from yapbet.config import ConfigError, Settings, check_secret_file
from yapbet.db import deployment
from yapbet.db.clock import inspect_clock
from yapbet.db.schema_version import EXPECTED_HEAD, current_revision


def _check(ok: bool, detail: str) -> dict[str, Any]:
    return {"ok": ok, "detail": detail}


def check_readiness(settings: Settings, pool: ConnectionPool | None) -> tuple[bool, dict[str, Any]]:
    checks: dict[str, dict[str, Any]] = {}
    info: dict[str, Any] = {}
    if pool is None:
        checks["database"] = _check(False, "not configured")
    else:
        try:
            with pool.connection(timeout=1.0) as conn, conn.transaction():
                conn.execute("SET LOCAL statement_timeout = '1s'")
                row = conn.execute("SELECT 1, current_user").fetchone()
                role = None if row is None else row[1]
                checks["database"] = _check(role == "yapbet_app", f"connected as {role}")
                revision = current_revision(conn)
                checks["migrations"] = _check(
                    revision == EXPECTED_HEAD,
                    f"database at {revision or 'none'}, image expects {EXPECTED_HEAD}",
                )
                if revision == EXPECTED_HEAD:
                    # Stream B: the stored deployment mode must exist and equal the asserted one (fail closed)
                    record = deployment.read(conn)
                    asserted = settings.deployment_mode
                    ok = record is not None and (asserted is None or asserted == record.mode.value)
                    checks["mode"] = _check(
                        ok, "missing" if record is None else f"{record.mode.value} (asserted: {asserted or 'not set'})"
                    )
                    info["mode"] = "missing" if record is None else record.mode.value
                if settings.is_production:
                    state = inspect_clock(conn)
                    checks["clock"] = _check(not state.problems, "; ".join(state.problems) or "production yb_now()")
                if revision is not None:
                    hb = conn.execute(
                        "SELECT extract(epoch FROM yb_now() - max(beat_at))::bigint FROM worker_heartbeat"
                    ).fetchone()
                    info["worker_heartbeat_age_seconds"] = None if hb is None else hb[0]
        except (psycopg.Error, PoolTimeout) as exc:
            checks["database"] = _check(False, f"unavailable ({type(exc).__name__})")
    checks.setdefault("migrations", _check(False, "database unavailable"))
    if settings.is_production:
        checks.setdefault("clock", _check(False, "database unavailable"))
        problems: list[str] = []
        for path in settings.secret_files():
            try:
                check_secret_file(path)
            except ConfigError as exc:
                problems.append(str(exc))
        checks["secrets"] = _check(not problems, "; ".join(problems) or "present")
    else:
        checks["clock"] = _check(True, f"skipped (environment {settings.environment.value})")
    failed = sorted(name for name, c in checks.items() if not c["ok"])
    body = {"status": "not_ready" if failed else "ready", "failed": failed, "checks": checks, "info": info}
    return not failed, body
