"""Database-authoritative clock and the test-only clock (TIME-1, test-strategy.md §2.1)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.support.testdb import TEST_CLOCK_SQL, Cluster, TestDatabase
from yapbet.db.clock import inspect_clock, read_now

pytestmark = pytest.mark.db


def test_test_clock_shifts_yb_now(db: TestDatabase) -> None:
    with db.app() as conn:
        before = read_now(conn)
        db.set_clock_offset(3 * 86400)
        after = read_now(conn)
        assert after - before >= timedelta(days=3)
        assert after - before < timedelta(days=3, seconds=30)
        real = conn.execute("SELECT clock_timestamp()").fetchone()
        assert real is not None and after - real[0] >= timedelta(days=2, hours=23)


def test_test_database_is_detected(db: TestDatabase) -> None:
    with db.app() as conn:
        state = inspect_clock(conn)
    assert state.test_clock_present
    assert not state.production_definition
    assert "a test_clock relation exists" in state.problems


def test_production_database_passes(cluster: Cluster, empty_db: TestDatabase) -> None:
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.app() as conn:
        state = inspect_clock(conn)
    assert state.problems == ()
    assert state.production_definition and not state.test_clock_present


def test_altered_definition_is_detected_without_test_table(cluster: Cluster, empty_db: TestDatabase) -> None:
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.owner() as conn:
        conn.execute(
            "CREATE OR REPLACE FUNCTION yapbet.yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS $$ SELECT now() $$"
        )
    with empty_db.app() as conn:
        state = inspect_clock(conn)
    assert not state.production_definition
    assert not state.test_clock_present
    assert state.problems == ("yb_now body differs",)


def test_only_the_owner_can_install_the_test_clock(cluster: Cluster, empty_db: TestDatabase) -> None:
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    for login in (
        "yapbet_app_login",
        "yapbet_maintenance_login",
        "yapbet_gateway_login",
        "yapbet_readonly_login",
    ):
        with empty_db.connect(login, autocommit=True) as conn, pytest.raises(Exception) as info:
            conn.execute(TEST_CLOCK_SQL)
        assert getattr(info.value, "sqlstate", None) == "42501", login
    with empty_db.owner() as conn:
        conn.execute(TEST_CLOCK_SQL)
    with empty_db.app() as conn:
        assert inspect_clock(conn).test_clock_present
