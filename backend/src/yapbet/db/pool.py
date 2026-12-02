"""Connection pools, one per database login role.

The API and the worker connect as the application login role (a member of ``yapbet_app``); the worker's
retention steps use the maintenance login role (database-design.md §5.1). Every connection switches to its group
role (``SET ROLE``) so that ``current_user`` is the role the DDL's triggers and grants are written for, sets
``search_path = yapbet`` and the API or worker timeouts (database-design.md §7).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from psycopg import Connection
from psycopg_pool import ConnectionPool

from yapbet.config import DatabaseTarget

# Group role each login role switches to on connect.
GROUP_ROLES = {"app": "yapbet_app", "maintenance": "yapbet_maintenance", "migrate": "yapbet_owner"}


def _configure(group_role: str, statement_timeout: str) -> Callable[[Connection[Any]], None]:
    def configure(conn: Connection[Any]) -> None:
        conn.autocommit = True
        conn.execute(f"SET ROLE {group_role}")
        conn.execute("SET search_path = yapbet")
        conn.execute("SET lock_timeout = '5s'")
        conn.execute(f"SET statement_timeout = '{statement_timeout}'")
        conn.execute("SET idle_in_transaction_session_timeout = '60s'")
        conn.autocommit = False

    return configure


def open_pool(
    target: DatabaseTarget,
    *,
    max_size: int,
    statement_timeout: str = "15s",
    min_size: int = 1,
    wait: bool = False,
    timeout: float = 5.0,
) -> ConnectionPool:
    """Open a pool for ``target``; ``statement_timeout`` is 15 s for the API and 60 s for the worker."""
    group = GROUP_ROLES[target.name]
    pool = ConnectionPool(
        conninfo=target.conninfo(connect_timeout="3", application_name=f"yapbet-{target.name}"),
        min_size=min(min_size, max_size),
        max_size=max_size,
        configure=_configure(group, statement_timeout),
        timeout=timeout,
        open=False,
        name=f"yapbet-{target.name}",
    )
    pool.open(wait=wait, timeout=timeout)
    return pool
