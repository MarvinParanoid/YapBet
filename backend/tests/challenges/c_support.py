"""Helpers of the M1.7 stream C tests (outcome, disagreement, arbiter decision; M1.7 integration contracts §10.1).

* the ``world`` fixture of stream C: the shared world with the outcome router mounted in front of the M1.3 routes (the
  integrator adds ``challenge_outcome`` to ``ROUTERS``; until then the fixture mounts it);
* a challenge that names an arbiter (``name_arbiter``): stream A's ``createChallenge`` does not take an arbiter in this
  worktree, and ``challenge.arbiter_user_id`` is immutable, so the test owner role lifts the immutability trigger for
  one statement of a still-unproposed challenge. Once A's creation accepts the arbiter this helper still works;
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
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from tests.challenges.support import Pair, Scenario, closed, pair, propose
from tests.markets.world import YAP, Member, World, make_world
from tests.support import factories as f
from tests.support.auth import login
from tests.support.testdb import TestDatabase
from yapbet.api.routes import challenge_outcome
from yapbet.challenges import core

__all__ = ["YAP", "c_world", "decide", "disagree", "disputed", "held_challenge", "name_arbiter", "outsider", "staff_member", "start", "wait_for_waiters"]  # fmt: skip

REASON = "The timetable record I checked says the bus was late."
DECISION_REASON = "I compared both sources and the record decides it."
DISAGREE_PATH = "/api/v1/challenges/{}/disagreement"
DECISION_PATH = "/api/v1/challenges/{}/decision"


def mount_outcome(app: FastAPI) -> None:
    """Mount ``challenge_outcome.router`` in front of every other route (its propose/confirm paths replace the M1.3
    ones of ``routes/challenges.py``, which stream A drops); a no-op once the integrator has wired it into ROUTERS."""
    paths = {getattr(r, "path", "") for r in app.router.routes}
    if "/api/v1/challenges/{challenge_id}/disagreement" in paths:
        return
    before = list(app.router.routes)
    app.include_router(challenge_outcome.router)
    added = [r for r in app.router.routes if r not in before]
    app.router.routes[:] = added + before


@pytest.fixture(name="world")
def c_world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    for w in make_world(db, app_pool):
        mount_outcome(w.app)
        yield w


def name_arbiter(w: World, chid: str, arbiter: Member, *, accepted: bool | None = True) -> None:
    """``challenge.arbiter_user_id`` and ``arbiter_accepted`` of a challenge that has no proposal yet (owner role, the
    immutability trigger lifted for this statement only)."""
    with w.db.owner() as conn:
        conn.execute("ALTER TABLE yapbet.challenge DISABLE TRIGGER challenge_immutable")
        try:
            conn.execute(
                "UPDATE yapbet.challenge SET arbiter_user_id = %s, arbiter_accepted = %s WHERE id = %s",
                (arbiter.user_id, accepted, chid),
            )
        finally:
            conn.execute("ALTER TABLE yapbet.challenge ENABLE TRIGGER challenge_immutable")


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
    accepted: bool | None = True,
) -> tuple[Pair, Scenario, UUID]:
    """A ``DISPUTED`` challenge through the real operations. Default: CH-E02 (``A = 416 666``), Bob proposes ``YES``,
    Carol disagrees, Dave is the accepted arbiter. With ``proposer_disputes`` Carol proposes and Bob disagrees."""
    p = pair(w)
    s = closed(p, a=a, c=c, f=f_)
    if arbiter:
        name_arbiter(w, s.chid, p.third, accepted=accepted)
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
