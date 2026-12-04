#!/usr/bin/env python3
"""Container health probes (no curl in the image).  Usage: healthcheck.py api | worker

api     GET http://127.0.0.1:$YAPBET_API_PORT/healthz must answer 200 (liveness; never touches the database).
worker  the newest worker_heartbeat row must be younger than HEARTBEAT_MAX_AGE seconds (default 150 = 5 beats of 30 s),
        read as the application login role with the password from the file named by the environment.
"""

from __future__ import annotations

import os
import sys
import urllib.request


def api() -> int:
    port = os.environ.get("YAPBET_API_PORT", "8000")
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as r:  # noqa: S310 - fixed loopback URL
        return 0 if r.status == 200 else 1


def worker() -> int:
    import psycopg  # noqa: PLC0415
    from psycopg.conninfo import make_conninfo  # noqa: PLC0415

    with open(os.environ["YAPBET_APP_DATABASE_PASSWORD_FILE"], encoding="utf-8") as fh:
        password = fh.read().strip()
    conninfo = make_conninfo(os.environ["YAPBET_APP_DATABASE_URL"], password=password, connect_timeout="3")
    limit = float(os.environ.get("HEARTBEAT_MAX_AGE", "150"))
    with psycopg.connect(conninfo) as conn:
        row = conn.execute("SELECT extract(epoch FROM clock_timestamp() - max(beat_at)) FROM worker_heartbeat").fetchone()
    age = None if row is None or row[0] is None else float(row[0])
    if age is None or age > limit:
        sys.stderr.write(f"worker heartbeat age {age} > {limit}\n")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit({"api": api, "worker": worker}[sys.argv[1]]())
    except Exception as exc:  # noqa: BLE001 - any failure is "unhealthy"
        sys.stderr.write(f"unhealthy: {type(exc).__name__}\n")
        sys.exit(1)
