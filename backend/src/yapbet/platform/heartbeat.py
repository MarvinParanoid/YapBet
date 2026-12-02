"""Worker heartbeat (``worker_heartbeat``; deployment-and-operations.md §4: younger than 2 min = alive)."""

from __future__ import annotations

from psycopg_pool import ConnectionPool


def start(pool: ConnectionPool, worker_id: str) -> None:
    with pool.connection() as conn, conn.transaction():
        conn.execute(
            """
            INSERT INTO worker_heartbeat (worker_id, started_at, beat_at) VALUES (%s, yb_now(), yb_now())
            ON CONFLICT (worker_id) DO UPDATE SET started_at = EXCLUDED.started_at, beat_at = EXCLUDED.beat_at
            """,
            (worker_id,),
        )


def beat(pool: ConnectionPool, worker_id: str) -> None:
    with pool.connection() as conn, conn.transaction():
        cur = conn.execute("UPDATE worker_heartbeat SET beat_at = yb_now() WHERE worker_id = %s", (worker_id,))
        if cur.rowcount == 0:
            conn.execute(
                "INSERT INTO worker_heartbeat (worker_id, started_at, beat_at) VALUES (%s, yb_now(), yb_now())",
                (worker_id,),
            )
