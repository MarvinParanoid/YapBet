"""Helper for revisions: execute a hand-written SQL file through the driver connection.

``op.execute`` would pass the text through SQLAlchemy's bind-parameter parsing; the SQL files contain ``%`` in
PL/pgSQL ``RAISE`` formats and ``:`` in casts, so they are sent unchanged with the driver's ``execute`` (simple query
protocol, several statements per call) on the migration's own connection and transaction.
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

SQL_DIR = Path(__file__).resolve().parent / "sql"


def run_sql_file(name: str) -> None:
    text = (SQL_DIR / name).read_text(encoding="utf-8")
    driver_conn = op.get_bind().connection.driver_connection
    assert driver_conn is not None
    driver_conn.execute(text.encode("utf-8"))
