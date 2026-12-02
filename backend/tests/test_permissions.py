"""Least privilege (database-design.md §5, SEC-DB1–DB3): every role can do exactly what the DDL grants."""

from __future__ import annotations

from uuid import uuid4

import psycopg
import pytest
from psycopg import errors

from tests.support.factories import create_user
from tests.support.testdb import TestDatabase

pytestmark = pytest.mark.db


def _fails(conn: psycopg.Connection[object], query: str, params: tuple[object, ...] = (), *, sqlstate: str) -> None:
    with pytest.raises(errors.Error) as info:
        conn.execute(query, params)  # type: ignore[arg-type]
    assert info.value.sqlstate == sqlstate, info.value


def _audit_row(conn: psycopg.Connection[object], seq: int) -> None:
    conn.execute(
        """INSERT INTO yapbet.audit_event (seq, actor_kind, action, prev_hash, entry_hash)
           VALUES (%s, 'SYSTEM', 'TEST_EVENT', %s, %s)""",
        (seq, bytes(32), seq.to_bytes(32, "big")),
    )


def test_login_roles_switch_to_group_roles(db: TestDatabase) -> None:
    expected = {
        "yapbet_app_login": "yapbet_app",
        "yapbet_maintenance_login": "yapbet_maintenance",
        "yapbet_gateway_login": "yapbet_gateway",
        "yapbet_readonly_login": "yapbet_readonly",
        "yapbet_migrator": "yapbet_owner",
    }
    for login, group in expected.items():
        with db.connect(login, autocommit=True) as conn:
            assert conn.execute("SELECT current_user, session_user").fetchone() == (group, login)


def test_login_role_without_set_role_has_no_privileges(db: TestDatabase) -> None:
    """Memberships are INHERIT FALSE: as itself (SET ROLE NONE) a login role has no table privilege."""
    with db.app() as conn:
        conn.execute("SET ROLE NONE")
        assert conn.execute("SELECT current_user").fetchone() == ("yapbet_app_login",)
        _fails(conn, "SELECT count(*) FROM yapbet.idempotency_record", sqlstate="42501")


def test_app_cannot_run_ddl(db: TestDatabase) -> None:
    with db.app() as conn:
        _fails(conn, "CREATE TABLE yapbet.evil (id int)", sqlstate="42501")
        _fails(conn, "ALTER TABLE yapbet.audit_event ADD COLUMN evil int", sqlstate="42501")
        _fails(conn, "DROP TABLE yapbet.outbox_message", sqlstate="42501")
        _fails(conn, "TRUNCATE yapbet.idempotency_record", sqlstate="42501")
        _fails(conn, "CREATE TABLE yapbet.test_clock_2 (id int)", sqlstate="42501")
        _fails(conn, "CREATE TABLE public.evil (id int)", sqlstate="42501")


def test_app_cannot_replace_or_alter_the_clock(db: TestDatabase) -> None:
    with db.app() as conn:
        _fails(
            conn,
            "CREATE OR REPLACE FUNCTION yapbet.yb_now() RETURNS timestamptz LANGUAGE sql AS $$ SELECT now() $$",
            sqlstate="42501",
        )
        _fails(conn, "ALTER FUNCTION yapbet.yb_now() OWNER TO yapbet_app", sqlstate="42501")
        _fails(conn, "UPDATE yapbet.test_clock SET \"offset\" = interval '1 day'", sqlstate="42501")
        _fails(conn, "DROP TABLE yapbet.test_clock", sqlstate="42501")
        # but it may read the clock
        assert conn.execute("SELECT yapbet.yb_now() IS NOT NULL").fetchone() == (True,)


def test_audit_event_is_append_only_for_every_role(db: TestDatabase) -> None:
    with db.app() as conn:
        _audit_row(conn, 1)
        _fails(conn, "UPDATE yapbet.audit_event SET reason = 'x'", sqlstate="42501")  # no grant
        _fails(conn, "DELETE FROM yapbet.audit_event", sqlstate="42501")
    with db.owner() as conn:  # the owner has every privilege; the trigger still refuses
        _fails(conn, "UPDATE yapbet.audit_event SET reason = 'x'", sqlstate="42501")
        _fails(conn, "DELETE FROM yapbet.audit_event", sqlstate="42501")
        _fails(conn, "TRUNCATE yapbet.audit_event", sqlstate="42501")
    with db.admin() as conn:  # even a superuser acting through SQL
        _fails(conn, "UPDATE yapbet.audit_event SET reason = 'x'", sqlstate="42501")
        _fails(conn, "TRUNCATE yapbet.audit_event", sqlstate="42501")
    with db.connect("yapbet_maintenance_login", autocommit=True) as conn:
        _fails(conn, "UPDATE yapbet.audit_event SET reason = 'x'", sqlstate="42501")  # no column grant
        assert conn.execute("DELETE FROM yapbet.audit_event WHERE seq = 1").rowcount == 1  # retention


def test_app_grants_match_classes(db: TestDatabase) -> None:
    with db.app() as conn:
        principal = create_user(conn)
        conn.execute(
            """INSERT INTO yapbet.idempotency_record (user_id, key, method, route, fingerprint, response_status,
                                                      response_body, expires_at)
               VALUES (%s, %s, 'POST', '/x', %s, 201, '{}', clock_timestamp() + interval '1 day')""",
            (principal, uuid4(), bytes(32)),
        )
        assert conn.execute("DELETE FROM yapbet.idempotency_record WHERE user_id = %s", (principal,)).rowcount == 1
        conn.execute("INSERT INTO yapbet.worker_heartbeat VALUES ('w1', clock_timestamp(), clock_timestamp())")
        conn.execute("UPDATE yapbet.worker_heartbeat SET beat_at = clock_timestamp() WHERE worker_id = 'w1'")
        _fails(conn, "DELETE FROM yapbet.worker_heartbeat", sqlstate="42501")
        _fails(conn, "DELETE FROM yapbet.outbox_message", sqlstate="42501")
        _fails(conn, "DELETE FROM yapbet.job", sqlstate="42501")


def test_readonly_cannot_write(db: TestDatabase) -> None:
    with db.connect("yapbet_readonly_login", autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM yapbet.outbox_message").fetchone() == (0,)
        _fails(conn, "INSERT INTO yapbet.worker_heartbeat VALUES ('r', now(), now())", sqlstate="42501")
        _fails(conn, "DELETE FROM yapbet.idempotency_record", sqlstate="42501")
        _fails(conn, "UPDATE yapbet.job SET attempts = 0", sqlstate="42501")
        _audit = "INSERT INTO yapbet.audit_event (seq, actor_kind, action, prev_hash, entry_hash) VALUES (1, 'SYSTEM', 'X_Y', %s, %s)"
        _fails(conn, _audit, (bytes(32), bytes(32)), sqlstate="42501")


def test_gateway_sees_only_its_heartbeat(db: TestDatabase) -> None:
    with db.connect("yapbet_gateway_login", autocommit=True) as conn:
        for table in ("idempotency_record", "outbox_message", "audit_event", "job_item_failure", "job"):
            _fails(conn, f"SELECT 1 FROM yapbet.{table} LIMIT 1", sqlstate="42501")
        conn.execute("INSERT INTO yapbet.worker_heartbeat VALUES ('gateway', clock_timestamp(), clock_timestamp())")
        conn.execute("UPDATE yapbet.worker_heartbeat SET beat_at = clock_timestamp() WHERE worker_id = 'gateway'")
        _fails(conn, "UPDATE yapbet.worker_heartbeat SET started_at = clock_timestamp()", sqlstate="42501")
        assert conn.execute("SELECT yapbet.yb_now() IS NOT NULL").fetchone() == (True,)


def test_public_has_no_access(db: TestDatabase, cluster: object) -> None:
    with db.admin() as conn:
        conn.execute("DROP ROLE IF EXISTS yb_nobody")
        conn.execute("CREATE ROLE yb_nobody")
        try:
            conn.execute("SET ROLE yb_nobody")
            _fails(conn, "SELECT 1 FROM yapbet.audit_event", sqlstate="42501")
            _fails(conn, "SELECT yapbet.yb_now()", sqlstate="42501")
        finally:
            conn.execute("RESET ROLE")
            conn.execute("DROP ROLE yb_nobody")
