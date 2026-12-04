"""The gateway's own database connection (M1.2 contract §5): login role ``yapbet_gateway_login`` → ``yapbet_gateway``.

The gateway is a separate process with its own credentials (database-design.md §2, §5.1). It never imports the
application (``yapbet``) and needs no schema code: the schema is the backend's migrations, and what the gateway may
write is fixed by the grants and triggers of ddl.sql §19 (chain observations, intents, attempts with set-once
proofs, the watcher cursor, nonce allocation, ``RESERVE`` runs, freeze raises). This module only connects safely:

* the URL comes from ``YAPBET_GATEWAY_DATABASE_URL`` (no password in it) and the password from the private file
  ``YAPBET_GATEWAY_DATABASE_PASSWORD_FILE`` (mode 0600/0400) — the same rule as the backend's processes;
* every connection is checked to run as ``yapbet_gateway`` (``current_user``) with ``search_path = yapbet`` and
  ``READ COMMITTED`` (the role defaults set by ``yapbet-migrate bootstrap``); anything else refuses to start;
* :func:`transaction` opens one ``READ COMMITTED`` transaction (commit on success, rollback on any exception).

Locks the gateway takes (contract §6): ``gateway_lock_obligation(id)`` (the obligation row, lock of record) and
``SELECT … FROM reserve_address … FOR UPDATE`` (nonce allocator), in that order.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow

from .errors import DatabaseConfigError, DatabaseRoleMismatch

GATEWAY_ROLE = "yapbet_gateway"
URL_ENV = "YAPBET_GATEWAY_DATABASE_URL"
PASSWORD_FILE_ENV = "YAPBET_GATEWAY_DATABASE_PASSWORD_FILE"  # noqa: S105 - a variable name

type Connection = psycopg.Connection[TupleRow]


@dataclass(frozen=True, slots=True)
class DatabaseConfig:
    url: str
    password_file: Path | None

    def conninfo(self, *, application_name: str = "yapbet-gateway", connect_timeout: int = 5) -> str:
        extra: dict[str, Any] = {"application_name": application_name, "connect_timeout": str(connect_timeout)}
        if self.password_file is not None:
            extra["password"] = read_password(self.password_file)
        return make_conninfo(self.url, **extra)


def read_password(path: Path) -> str:
    """The password from a private file (refused when group/other may read it, or empty)."""
    try:
        st = path.stat()
    except OSError as exc:
        raise DatabaseConfigError(f"password file {path} is not readable") from exc
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise DatabaseConfigError(f"password file {path} must not be accessible by group or others (chmod 600)")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise DatabaseConfigError(f"password file {path} is empty")
    return value


def load_database_config(env: Mapping[str, str] | None = None) -> DatabaseConfig:
    env = os.environ if env is None else env
    url = env.get(URL_ENV, "").strip()
    if not url:
        raise DatabaseConfigError(f"{URL_ENV} is not set")
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres"):
        raise DatabaseConfigError(f"{URL_ENV} must be a postgresql:// URL")
    if parts.password:
        raise DatabaseConfigError(f"{URL_ENV} must not contain a password (use {PASSWORD_FILE_ENV})")
    pw = env.get(PASSWORD_FILE_ENV, "").strip()
    return DatabaseConfig(url=url, password_file=Path(pw) if pw else None)


def verify_session(conn: Connection) -> None:
    """Refuse a session that is not the gateway role with the expected settings."""
    row = conn.execute(
        "SELECT current_user, current_setting('search_path'), current_setting('default_transaction_isolation')"
    ).fetchone()
    if row is None:  # pragma: no cover - a SELECT without FROM returns one row
        raise DatabaseRoleMismatch("no session information")
    user, search_path, isolation = row
    if user != GATEWAY_ROLE:
        raise DatabaseRoleMismatch(f"connected as {user!r}, expected {GATEWAY_ROLE!r} (yapbet_gateway_login)")
    if search_path.replace(" ", "") != "yapbet" or isolation != "read committed":
        raise DatabaseRoleMismatch(
            f"unexpected session defaults (search_path={search_path!r}, isolation={isolation!r}): run bootstrap"
        )


def verify_mode(conn: Connection) -> None:
    """Refuse to run unless the stored deployment mode is ``YAPCHAIN_BACKED`` (docs/spec/standalone-contract.md §4): a
    STANDALONE deployment has no chain, no gateway and no keys, and an uninitialised database has no mode yet."""
    row = conn.execute("SELECT mode FROM deployment_mode_event ORDER BY seq DESC LIMIT 1").fetchone()
    conn.rollback()
    if row is None:
        raise DatabaseRoleMismatch("the database records no deployment mode: run `yapbet-admin init-mode` first")
    if row[0] != "YAPCHAIN_BACKED":
        raise DatabaseRoleMismatch(
            f"the database records a {row[0]} deployment: the gateway runs only in YAPCHAIN_BACKED"
        )


def connect(config: DatabaseConfig, *, application_name: str = "yapbet-gateway") -> Connection:
    """A verified connection as ``yapbet_gateway`` (autocommit off; use :func:`transaction`)."""
    conn = psycopg.connect(config.conninfo(application_name=application_name))
    try:
        verify_session(conn)
        conn.rollback()
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: Connection) -> Iterator[Connection]:
    """One ``READ COMMITTED`` transaction on ``conn``: commits on normal exit, rolls back on any exception."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        yield conn
