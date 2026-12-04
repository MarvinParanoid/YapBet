"""Cluster roles and the schema, created once per cluster/database by an administrator (database-design.md §10).

This is section 0 of ddl.sql (the five ``NOLOGIN`` group roles, schema ``yapbet`` owned by ``yapbet_owner``, schema
usage) plus the login roles the processes use. The DDL says the group roles are used "via a login role that is a
member"; the login roles are:

=============================  ======================  ==============================================
login role                     member of               used by
=============================  ======================  ==============================================
``yapbet_migrator``            ``yapbet_owner``        ``yapbet-migrate`` (deployment only, SEC-DB1)
``yapbet_app_login``           ``yapbet_app``          ``yapbet-api``, ``yapbet-worker``
``yapbet_maintenance_login``   ``yapbet_maintenance``  worker retention steps
``yapbet_gateway_login``       ``yapbet_gateway``      the chain gateway (separate process, M1.2)
``yapbet_readonly_login``      ``yapbet_readonly``     support queries, restore drill
=============================  ======================  ==============================================

Memberships are ``INHERIT FALSE, SET TRUE``: a login role has no privileges of its own and must ``SET ROLE`` to its
group role (each login role's default ``role`` setting does that), so ``current_user`` is always the group role the
DDL's triggers check. Everything here is idempotent: running it again changes nothing except passwords that are
supplied again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from psycopg import Connection, sql

GROUP_ROLES = ("yapbet_owner", "yapbet_app", "yapbet_gateway", "yapbet_maintenance", "yapbet_readonly")

LOGIN_ROLES: dict[str, str] = {
    "yapbet_migrator": "yapbet_owner",
    "yapbet_app_login": "yapbet_app",
    "yapbet_maintenance_login": "yapbet_maintenance",
    "yapbet_gateway_login": "yapbet_gateway",
    "yapbet_readonly_login": "yapbet_readonly",
}

# ddl.sql §0, verbatim.
_GROUP_ROLES_SQL = """
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_owner')    THEN CREATE ROLE yapbet_owner    NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_app')      THEN CREATE ROLE yapbet_app      NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_gateway')  THEN CREATE ROLE yapbet_gateway  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_maintenance')  THEN CREATE ROLE yapbet_maintenance  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_readonly') THEN CREATE ROLE yapbet_readonly NOLOGIN; END IF;
END $$
"""

# ddl.sql §0 (schema) and the role settings at the end of §19, made idempotent.
_SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS yapbet AUTHORIZATION yapbet_owner;
REVOKE ALL ON SCHEMA yapbet FROM PUBLIC;
GRANT USAGE ON SCHEMA yapbet TO yapbet_app, yapbet_gateway, yapbet_maintenance, yapbet_readonly;
ALTER ROLE yapbet_app      SET search_path = yapbet;
ALTER ROLE yapbet_gateway  SET search_path = yapbet;
ALTER ROLE yapbet_maintenance  SET search_path = yapbet;
ALTER ROLE yapbet_readonly SET search_path = yapbet;
ALTER ROLE yapbet_app SET default_transaction_isolation = 'read committed';
ALTER ROLE yapbet_gateway SET default_transaction_isolation = 'read committed';
"""


def bootstrap(conn: Connection[Any], *, passwords: dict[str, str] | None = None, mode: str | None = None) -> None:
    """Create roles, login roles and the schema in the connected database (autocommit connection).

    ``mode`` (docs/spec/standalone-contract.md §4): ``STANDALONE`` skips the gateway **login** role (a STANDALONE
    deployment has no gateway process); the ``yapbet_gateway`` **group** role is always created because the schema grants
    to it. ``None`` or ``YAPCHAIN_BACKED`` creates every login role, as before."""
    passwords = passwords or {}
    conn.execute(_GROUP_ROLES_SQL)
    for login, group in LOGIN_ROLES.items():
        if mode == "STANDALONE" and group == "yapbet_gateway":
            continue
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login,)).fetchone()
        ident = sql.Identifier(login)
        if not exists:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(ident))
        conn.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(sql.Identifier(group), ident))
        conn.execute(sql.SQL("ALTER ROLE {} SET role = {}").format(ident, sql.Literal(group)))
        conn.execute(sql.SQL("ALTER ROLE {} SET search_path = yapbet").format(ident))
        if login in passwords:
            # libpq computes the SCRAM-SHA-256 verifier client-side: the plaintext never reaches the server (or its
            # statement log).
            verifier = conn.pgconn.encrypt_password(passwords[login].encode(), login.encode(), b"scram-sha-256")
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(ident, sql.Literal(verifier.decode())))
    conn.execute(_SCHEMA_SQL)
    # The owner creates objects in the schema only; the migrator connects and needs no database-level CREATE.


def read_password_dir(directory: Path) -> dict[str, str]:
    """Passwords of the login roles from ``<directory>/<login role>.password`` (missing files are skipped)."""
    result: dict[str, str] = {}
    for login in LOGIN_ROLES:
        path = directory / f"{login}.password"
        if path.exists():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                result[login] = value
    return result
