"""Helpers of the M1.7 stream C tests (outcome, disagreement, arbiter decision; M1.7 integration contracts §10.1).

* the ``world`` fixture of stream C: the shared world (``challenge_outcome`` is in ``ROUTERS``);
* challenges that name an arbiter are created through ``createChallenge`` (``tests.challenges.support.closed(arbiter=)``);
* HTTP helpers for the four operations, the independent reference arithmetic and a lock-holding race harness with proof
  of waiting (``pg_stat_activity``)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from tests.challenges.support import Pair, Scenario, closed, pair, propose
from tests.markets.world import YAP, Member, World, make_world
from tests.support import factories as f
from tests.support.auth import login
from tests.support.testdb import TestDatabase
from yapbet.challenges import core

__all__ = ["YAP", "c_world", "decide", "disagree", "disputed", "held_challenge", "outsider", "staff_member", "start", "wait_for_waiters"]  # fmt: skip

REASON = "The timetable record I checked says the bus was late."
DECISION_REASON = "I compared both sources and the record decides it."
DISAGREE_PATH = "/api/v1/challenges/{}/disagreement"
DECISION_PATH = "/api/v1/challenges/{}/decision"


@pytest.fixture(name="world")
def c_world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


def disagree(m: Member, chid: str, reason: str = REASON, *, evidence: list[Any] | None = None, key: Any = None) -> Any:
    body: dict[str, Any] = {"reason": reason}
    if evidence is not None:
        body["evidence"] = evidence
    return m.post(DISAGREE_PATH.format(chid), body, key=key)


def decide(
    m: Member,
    chid: str,
    decision: str = "CONFIRM",
    reason: str = DECISION_REASON,
    *,
    outcome: str | None = None,
    key: Any = None,
) -> Any:
    body: dict[str, Any] = {"decision": decision, "reason": reason}
    if outcome is not None:
        body["outcome"] = outcome
    return m.post(DECISION_PATH.format(chid), body, key=key)


def staff_member(w: World, role: str = "OPERATOR") -> Member:
    with w.tx() as tx:
        uid = f.create_staff(tx, role=role)
    client = TestClient(w.app, raise_server_exceptions=False)
    return Member(role, uid, client, login(client, w.pool, uid))


def outsider(w: World) -> Member:
    """An active user who is not a member of the test community."""
    return w.member("Outsider", fund=YAP)


def disputed(
    w: World,
    *,
    a: int = 1_000_000,
    c: int = 600_000,
    f_: int = 250_000,
    proposed: str = "YES",
    arbiter: bool = True,
    proposer_disputes: bool = False,
    accepted: bool = True,
) -> tuple[Pair, Scenario, UUID]:
    """A ``DISPUTED`` challenge through the real operations. Default: CH-E02 (``A = 416 666``), Bob proposes ``YES``,
    Carol disagrees, Dave is the accepted arbiter. With ``proposer_disputes`` Carol proposes and Bob disagrees."""
    p = pair(w)
    s = closed(p, a=a, c=c, f=f_, arbiter=p.third if arbiter else None, accept_arbiter=bool(accepted))
    proposer, other = (p.opponent, p.proposer) if proposer_disputes else (p.proposer, p.opponent)
    assert propose(proposer, s.chid, proposed).status_code == 200
    resp = disagree(other, s.chid)
    assert resp.status_code == 200, resp.text
    return p, s, UUID(str(w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", s.chid)))


# --- races with proof of waiting -----------------------------------------------------------------------------------


def lock_waiters(db: TestDatabase) -> int:
    with db.admin() as conn:
        conn.autocommit = True
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = %s", (db.name,)
        ).fetchone()
    return 0 if row is None else int(row[0])


def wait_for_waiters(db: TestDatabase, n: int, *, timeout: float = 4.0) -> None:
    """Block until ``n`` backends wait on a lock: proof that the actors of a race are queued behind the holder
    (``timeout`` stays below the pools' 5 s ``lock_timeout``)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lock_waiters(db) >= n:
            return
        time.sleep(0.02)
    raise AssertionError(f"fewer than {n} backends waited for the lock")


@contextmanager
def held_challenge(w: World, chid: str) -> Iterator[None]:
    """Another transaction holds the challenge row (``FOR NO KEY UPDATE``) until the block ends."""
    locked, release = threading.Event(), threading.Event()

    def hold() -> None:
        with w.tx() as tx:
            core.lock_challenge(tx, UUID(chid))
            locked.set()
            release.wait(15)

    thread = threading.Thread(target=hold)
    thread.start()
    assert locked.wait(10)
    try:
        yield
    finally:
        release.set()
        thread.join(15)


def start(jobs: list[Any]) -> Any:
    """Start each callable in its own thread (each against its own client); returns ``finish()``, which joins them and
    returns the responses in job order."""
    results: list[Any] = [None] * len(jobs)

    def run(i: int) -> None:
        results[i] = jobs[i]()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(jobs))]
    for t in threads:
        t.start()

    def finish() -> list[Any]:
        for t in threads:
            t.join(20)
        assert not any(t.is_alive() for t in threads)
        return results

    return finish
