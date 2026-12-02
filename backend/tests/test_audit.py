"""Audit chain (SEC-AL1, SEC-AL4): gap-free, hash-linked, verifiable, tamper-evident, append-only."""

from __future__ import annotations

import threading
from uuid import uuid4

import pytest
from psycopg_pool import ConnectionPool
from yapbet_canonical import canonicalize, tagged_hash

from tests.support.testdb import TestDatabase
from yapbet.audit import events
from yapbet.db.tx import transaction

pytestmark = pytest.mark.db


def test_append_and_verify(app_pool: ConnectionPool) -> None:
    rid = uuid4()
    with transaction(app_pool, strict_lock_order=True) as tx:
        assert events.append(tx, actor_kind="SYSTEM", action="WORKER_STARTED", request_id=rid) == 1
        assert (
            events.append(
                tx,
                actor_kind="USER",
                actor_id=uuid4(),
                action="LOGIN_SUCCEEDED",
                details={"method": "EMAIL_CODE", "mfa": False},
            )
            == 2
        )
    with app_pool.connection() as conn:
        assert events.verify(conn) is None
        first = conn.execute("SELECT prev_hash, entry_hash FROM audit_event WHERE seq = 1").fetchone()
        second = conn.execute("SELECT prev_hash FROM audit_event WHERE seq = 2").fetchone()
    assert first is not None and second is not None
    assert bytes(first[0]) == bytes(32)
    assert bytes(second[0]) == bytes(first[1])


def test_entry_hash_is_the_tagged_hash_of_the_jcs_record(app_pool: ConnectionPool) -> None:
    with transaction(app_pool, strict_lock_order=True) as tx:
        events.append(tx, actor_kind="SYSTEM", action="SECRET_ROTATED", details={"secret": "LOG_SIGNING"})
    with app_pool.connection() as conn:
        row = conn.execute("SELECT at, entry_hash FROM audit_event WHERE seq = 1").fetchone()
    assert row is not None
    record = {
        "schema": "yapbet.audit-entry/1",
        "seq": "1",
        "at": row[0].strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "actor_kind": "SYSTEM",
        "actor_id": None,
        "action": "SECRET_ROTATED",
        "target_type": None,
        "target_id": None,
        "community_id": None,
        "request_id": None,
        "ip_hash": None,
        "user_agent_summary": None,
        "reason": None,
        "case_id": None,
        "details": {"secret": "LOG_SIGNING"},
        "prev_hash": "0" * 64,
    }
    assert bytes(row[1]) == tagged_hash("YAPBET/v1/audit-entry", canonicalize(record))


def test_details_must_be_in_the_value_profile(app_pool: ConnectionPool) -> None:
    with pytest.raises(TypeError, match="only strings"), transaction(app_pool, strict_lock_order=True) as tx:
        events.append(tx, actor_kind="SYSTEM", action="SOMETHING_HAPPENED", details={"count": 3})


def test_concurrent_appends_stay_gap_free(app_pool: ConnectionPool) -> None:
    def work() -> None:
        for _ in range(5):
            with transaction(app_pool, strict_lock_order=True) as tx:
                events.append(tx, actor_kind="SYSTEM", action="TICK_EVENT")

    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count(*), min(seq), max(seq) FROM audit_event").fetchone() == (30, 1, 30)
        assert events.verify(conn) is None


def test_tampering_is_detected(db: TestDatabase, app_pool: ConnectionPool) -> None:
    with transaction(app_pool, strict_lock_order=True) as tx:
        for _ in range(3):
            events.append(tx, actor_kind="SYSTEM", action="TICK_EVENT")
    with db.admin() as conn:  # a superuser bypassing the trigger (outside the application's threat model)
        conn.execute("ALTER TABLE yapbet.audit_event DISABLE TRIGGER audit_event_append_only")
        conn.execute("UPDATE yapbet.audit_event SET reason = 'edited' WHERE seq = 2")
        conn.execute("ALTER TABLE yapbet.audit_event ENABLE TRIGGER audit_event_append_only")
    with app_pool.connection() as conn:
        assert events.verify(conn) == 2
