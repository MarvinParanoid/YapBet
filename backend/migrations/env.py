"""Alembic environment: hand-written SQL migrations, run as ``yapbet_owner`` (database-design.md §10).

The connection comes from ``yapbet.db.migrate.alembic_config`` (``config.attributes["yapbet_target"]``), a login
role that is a member of ``yapbet_owner``. Every revision executes SQL files from ``migrations/sql`` through the
driver connection (no autogenerate, no ORM metadata). The version table lives in schema ``yapbet``.
"""

from __future__ import annotations

import psycopg
from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

config = context.config
target = config.attributes.get("yapbet_target")
if target is None:
    raise RuntimeError("run migrations through yapbet-migrate (no database target configured)")


def _connect() -> psycopg.Connection[tuple[object, ...]]:
    conn = psycopg.connect(target.conninfo(connect_timeout="5", application_name="yapbet-migrate"))
    with conn.cursor() as cur:
        cur.execute("SET ROLE yapbet_owner")
        cur.execute("SET search_path = yapbet")
    conn.commit()
    return conn


def run_migrations_online() -> None:
    engine = create_engine("postgresql+psycopg://", creator=_connect, poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema="yapbet",
            transactional_ddl=True,
            transaction_per_migration=False,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("offline (SQL script) mode is not supported")
run_migrations_online()
