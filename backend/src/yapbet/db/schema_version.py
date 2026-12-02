"""The Alembic head this build expects (readiness check 2, deployment-and-operations.md §4).

A test asserts that ``EXPECTED_HEAD`` equals the head of ``backend/migrations`` so the two cannot drift. This module
does not import Alembic, so readiness stays cheap.
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection

EXPECTED_HEAD = "0006"


def current_revision(conn: Connection[Any]) -> str | None:
    """The revision recorded in ``yapbet.alembic_version`` (``None`` if the table is missing or empty)."""
    exists = conn.execute("SELECT to_regclass('yapbet.alembic_version') IS NOT NULL").fetchone()
    if not exists or not exists[0]:
        return None
    row = conn.execute("SELECT version_num FROM yapbet.alembic_version").fetchone()
    return None if row is None else str(row[0])
