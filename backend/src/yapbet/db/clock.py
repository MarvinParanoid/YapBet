"""The database-authoritative clock (TIME-1, test-strategy.md §2.1).

All deadline and time reads go through ``SELECT yb_now()``. In production ``yb_now()`` is exactly
``clock_timestamp()``; test databases replace it with ``clock_timestamp() + test_clock offset``. Readiness in
production verifies the production definition and that no ``test_clock`` table exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import Connection

PRODUCTION_BODY = " SELECT clock_timestamp() "


@dataclass(frozen=True)
class ClockState:
    production_definition: bool
    test_clock_present: bool
    problems: tuple[str, ...]


def read_now(conn: Connection[Any]) -> datetime:
    row = conn.execute("SELECT yb_now()").fetchone()
    assert row is not None
    value: datetime = row[0]
    return value


def inspect_clock(conn: Connection[Any]) -> ClockState:
    """Compare ``yapbet.yb_now()`` with the production definition of ddl.sql and look for ``test_clock``."""
    problems: list[str] = []
    rows = conn.execute(
        """
        SELECT p.prosrc, l.lanname, p.provolatile, p.prosecdef, pg_get_function_result(p.oid),
               pg_get_function_identity_arguments(p.oid), pg_get_userbyid(p.proowner), p.proconfig
          FROM pg_proc p
          JOIN pg_namespace n ON n.oid = p.pronamespace
          JOIN pg_language l ON l.oid = p.prolang
         WHERE n.nspname = 'yapbet' AND p.proname = 'yb_now'
        """
    ).fetchall()
    if len(rows) != 1:
        problems.append(f"expected exactly one yapbet.yb_now(), found {len(rows)}")
    else:
        src, lang, volatile, secdef, result, args, owner, config = rows[0]
        expected = {
            "body": (src, PRODUCTION_BODY),
            "language": (lang, "sql"),
            "volatility": (volatile, "v"),
            "security_definer": (secdef, False),
            "result": (result, "timestamp with time zone"),
            "arguments": (args, ""),
            "owner": (owner, "yapbet_owner"),
            "config": (config, None),
        }
        problems.extend(f"yb_now {name} differs" for name, (got, want) in expected.items() if got != want)
    present_row = conn.execute("SELECT EXISTS (SELECT 1 FROM pg_class c WHERE c.relname = 'test_clock')").fetchone()
    test_clock_present = bool(present_row and present_row[0])
    if test_clock_present:
        problems.append("a test_clock relation exists")
    return ClockState(
        production_definition=not any(p.startswith("yb_now") or p.startswith("expected") for p in problems),
        test_clock_present=test_clock_present,
        problems=tuple(problems),
    )
