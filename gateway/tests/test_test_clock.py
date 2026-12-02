"""The test clock in the gateway's test databases (M1.3 integration contracts §10; tests/pgharness.py).

Installed by the owner role from the backend's own ``backend/tests/support/test_clock.sql`` into the migrated
template; only the owner moves it (forward). The gateway and application roles can read it but never write it, and a
database migrated for production has no test clock at all (the backend's readiness check ``yapbet.db.clock.
inspect_clock`` also refuses to report ready when one exists or ``yb_now()`` differs from ``clock_timestamp()``).
"""

from __future__ import annotations

import secrets

import psycopg
import pytest
from psycopg import errors

from tests.pgharness import TEST_CLOCK_SQL_FILE, GatewayTestDb, PgCluster

pytestmark = pytest.mark.db


def _skew(db: GatewayTestDb, login: str) -> float:
    with db.connect(login) as c:
        row = c.execute("SELECT extract(epoch FROM yapbet.yb_now() - clock_timestamp())").fetchone()
    assert row is not None
    return float(row[0])


def test_the_shared_sql_file_is_the_backend_one() -> None:
    text = TEST_CLOCK_SQL_FILE.read_text(encoding="utf-8")
    assert TEST_CLOCK_SQL_FILE.parts[-4:] == ("backend", "tests", "support", "test_clock.sql")
    assert "CREATE TABLE test_clock" in text and "FUNCTION yb_now()" in text


def test_the_test_clock_moves_yb_now_for_every_role_and_only_forward(gateway_db: GatewayTestDb) -> None:
    assert gateway_db.clock_offset() == 0
    assert abs(_skew(gateway_db, "yapbet_gateway_login")) < 5
    assert gateway_db.advance_clock(24 * 3600 + 1) == 24 * 3600 + 1
    for login in ("yapbet_gateway_login", "yapbet_app_login", "yapbet_migrator"):
        assert abs(_skew(gateway_db, login) - (24 * 3600 + 1)) < 5, login
    with pytest.raises(ValueError, match="only moves forward"):
        gateway_db.set_clock_offset(60)
    with pytest.raises(ValueError, match="positive"):
        gateway_db.advance_clock(0)
    assert gateway_db.clock_offset() == 24 * 3600 + 1


@pytest.mark.parametrize("login", ["yapbet_gateway_login", "yapbet_app_login", "yapbet_readonly_login",
                                   "yapbet_maintenance_login"])  # fmt: skip
def test_no_runtime_role_can_write_the_test_clock(gateway_db: GatewayTestDb, login: str) -> None:
    with gateway_db.connect(login) as c:
        assert c.execute('SELECT "offset" FROM yapbet.test_clock').fetchone() is not None  # readable (yb_now)
        for stmt in (
            "UPDATE yapbet.test_clock SET \"offset\" = interval '1 day'",
            "INSERT INTO yapbet.test_clock (id) VALUES (1)",
            "DELETE FROM yapbet.test_clock",
            "TRUNCATE yapbet.test_clock",
        ):
            with pytest.raises(errors.InsufficientPrivilege):
                c.execute(stmt)
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute(
                "CREATE OR REPLACE FUNCTION yapbet.yb_now() RETURNS timestamptz LANGUAGE sql AS $$ SELECT now() $$"
            )
    assert gateway_db.clock_offset() == 0


def test_a_production_migrated_database_has_no_test_clock(pg_cluster: PgCluster) -> None:
    """``yapbet-migrate bootstrap`` + ``upgrade`` without the test install: no ``test_clock`` and the production
    ``yb_now()`` (exactly ``clock_timestamp()``, the definition the backend's ``inspect_clock`` demands)."""
    name = f"yb_gwprod_{secrets.token_hex(6)}"
    pg_cluster.create_database(name)
    try:
        pg_cluster.migrate(name)
        with pg_cluster.admin(name) as c:
            assert c.execute("SELECT to_regclass('yapbet.test_clock')").fetchone() == (None,)
            assert c.execute("SELECT count(*) FROM pg_class WHERE relname = 'test_clock'").fetchone() == (0,)
            src = c.execute(
                """SELECT p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'yapbet' AND p.proname = 'yb_now'"""
            ).fetchall()
            assert src == [(" SELECT clock_timestamp() ",)]
        with pytest.raises(psycopg.errors.UndefinedTable):
            GatewayTestDb(pg_cluster, name).clock_offset()
    finally:
        pg_cluster.drop_database(name)
