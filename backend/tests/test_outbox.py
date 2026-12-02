"""Transactional outbox: enqueue with the effect, at-least-once dispatch, backoff, dead letters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from tests.support.factories import create_user
from tests.support.testdb import TestDatabase
from yapbet.db.tx import transaction
from yapbet.notifications import outbox
from yapbet.notifications.sinks import FileSink, SinkPermanentError

pytestmark = pytest.mark.db


class FlakySink:
    name = "flaky"

    def __init__(self, failures: int, *, permanent: bool = False) -> None:
        self.failures = failures
        self.permanent = permanent
        self.sent: list[str] = []

    def send(self, dedupe_key: str, channel: str, template: str, payload: dict[str, Any]) -> None:
        if self.failures > 0:
            self.failures -= 1
            raise SinkPermanentError("rejected") if self.permanent else ConnectionError("provider down")
        self.sent.append(dedupe_key)


def _enqueue(pool: ConnectionPool, key: str) -> None:
    with transaction(pool, strict_lock_order=True) as tx:
        outbox.enqueue(
            tx, channel="EMAIL", user_id=create_user(tx), template="welcome", payload={"x": "y"}, dedupe_key=key
        )


def _row(pool: ConnectionPool, key: str) -> tuple[Any, ...]:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT attempts, sent_at IS NOT NULL, dead_at IS NOT NULL, last_error FROM outbox_message WHERE dedupe_key = %s",
            (key,),
        ).fetchone()
    assert row is not None
    return tuple(row)


def test_enqueue_is_part_of_the_callers_transaction(app_pool: ConnectionPool) -> None:
    with pytest.raises(RuntimeError), transaction(app_pool, strict_lock_order=True) as tx:
        outbox.enqueue(tx, channel="EMAIL", user_id=create_user(tx), template="t", payload={}, dedupe_key="rolled-back")
        raise RuntimeError
    _enqueue(app_pool, "k1")
    _enqueue(app_pool, "k1")  # same dedupe key: ignored
    with app_pool.connection() as conn:
        assert conn.execute("SELECT dedupe_key FROM outbox_message").fetchall() == [("k1",)]


def test_dispatch_marks_sent_and_writes_the_file_sink(app_pool: ConnectionPool, tmp_path: Path) -> None:
    _enqueue(app_pool, "k1")
    sink = FileSink(tmp_path)
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=60) == 1
    assert _row(app_pool, "k1") == (1, True, False, None)
    lines = [json.loads(line) for line in (tmp_path / "outbox.jsonl").read_text().splitlines()]
    assert [line["dedupe_key"] for line in lines] == ["k1"]
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=60) == 0


def test_transient_failure_backs_off_then_succeeds(db: TestDatabase, app_pool: ConnectionPool) -> None:
    _enqueue(app_pool, "k1")
    sink = FlakySink(failures=2)
    outbox.dispatch_once(app_pool, sink, lease_seconds=60)
    assert _row(app_pool, "k1") == (1, False, False, "ConnectionError")
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=60) == 0  # backing off 30 s
    db.set_clock_offset(31)
    outbox.dispatch_once(app_pool, sink, lease_seconds=60)
    assert _row(app_pool, "k1")[:3] == (2, False, False)
    db.set_clock_offset(31 + 61)
    outbox.dispatch_once(app_pool, sink, lease_seconds=60)
    assert _row(app_pool, "k1")[:3] == (3, True, False)
    assert sink.sent == ["k1"]


def test_permanent_failure_is_dead(app_pool: ConnectionPool) -> None:
    _enqueue(app_pool, "k1")
    outbox.dispatch_once(app_pool, FlakySink(failures=1, permanent=True), lease_seconds=60)
    assert _row(app_pool, "k1") == (1, False, True, "SinkPermanentError")


def test_ten_attempts_make_a_message_dead(db: TestDatabase, app_pool: ConnectionPool) -> None:
    _enqueue(app_pool, "k1")
    sink = FlakySink(failures=100)
    offset = 0
    for _ in range(10):
        outbox.dispatch_once(app_pool, sink, lease_seconds=60)
        offset += 3601
        db.set_clock_offset(offset)
    assert _row(app_pool, "k1")[:3] == (10, False, True)


def test_claimed_but_unsent_message_is_resent_after_the_lease(db: TestDatabase, app_pool: ConnectionPool) -> None:
    """A dispatcher that dies after claiming leaves the lease; the message is sent after it expires."""
    _enqueue(app_pool, "k1")
    assert len(outbox.claim(app_pool, lease_seconds=300)) == 1  # the claimer "crashes" here
    sink = FlakySink(failures=0)
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=300) == 0
    db.set_clock_offset(301)
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=300) == 1
    assert sink.sent == ["k1"]
    assert _row(app_pool, "k1")[:2] == (2, True)
