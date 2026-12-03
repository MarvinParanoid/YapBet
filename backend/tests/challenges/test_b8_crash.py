# ruff: noqa: F811
"""M1.8 stream B: crash and restart of the new terminal paths (contracts §5.2, T-CRASH): a moderation removal and a
closure void are one database transaction each, so a crash at the failpoint between the settlement and the status/log
entry leaves **nothing** (no posting, no settlement row, no status change, no log entry, no hidden content, no audit
event, no receipt), and the restarted request or worker ends in exactly one terminal posting. In process (a raised
failpoint rolls the transaction back); the kill-and-restart variants are stream D's."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b8_support import (
    STATES,
    b8world,  # noqa: F401 - the fixture
    build_accepted,
    build_open,
    close_community,
    remove_challenge,
    remove_market,
    staff_member,
)
from tests.challenges.b_support import ledger, receipts_of
from tests.challenges.support import pair
from tests.markets.s0_support import YAP, cast, make_market, place
from tests.markets.world import World
from yapbet import failpoints
from yapbet.challenges import jobs as challenge_jobs
from yapbet.failpoints import FailpointError
from yapbet.moderation import removals

pytestmark = pytest.mark.db


@pytest.fixture
def failpoint() -> Iterator[Any]:
    def arm(spec: str) -> None:
        failpoints.configure(spec, enabled=True)

    yield arm
    failpoints.configure("", enabled=False)


def _snapshot(w: World, chid: str) -> dict[str, Any]:
    return {
        "status": w.scalar("SELECT status FROM challenge WHERE id = %s", chid),
        "postings": [k for k, _ in ledger(w, chid)],
        "settlements": w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)),
        "log": w.scalar("SELECT count(*) FROM log_entry"),
        "actions": w.scalar("SELECT count(*) FROM moderation_action"),
        "hidden": w.scalar("SELECT count(*) FROM hidden_content"),
        "audit": w.scalar("SELECT count(*) FROM audit_event"),
        "receipts": len(receipts_of(w, chid)),
    }


@pytest.mark.parametrize("state", ["OPEN", "ACCEPTED", "DISPUTED_ARBITER"])
def test_a_crash_in_a_challenge_removal_leaves_nothing_and_the_retry_settles_once(
    b8world: World, failpoint: Any, state: str
) -> None:
    w = b8world
    p = pair(w)
    chid = STATES[state][0](w, p)
    staff = staff_member(w)
    before = _snapshot(w, chid)
    failpoint("challenge.settle.after_settlement=raise")
    with pytest.raises(FailpointError), w.tx() as tx:  # the request's process would die here
        removals.remove_challenge(tx, w.ctx, challenge_id=UUID(chid), staff_user_id=staff.user_id, reason="Rules.")
    assert _snapshot(w, chid) == before
    assert w.balance(p.proposer) < 100 * YAP  # the stake is still locked: nothing was refunded
    failpoint("")
    assert remove_challenge(staff, chid).status_code == 200  # the restarted request
    after = _snapshot(w, chid)
    assert after["postings"].count("REFUND") == 1 and after["settlements"] == 1 and after["actions"] == 1
    assert remove_challenge(staff, chid).status_code == 409  # a second request changes nothing
    assert _snapshot(w, chid) == after
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


@pytest.mark.parametrize("builder", [build_open, build_accepted])
def test_a_crash_in_the_closure_cascade_leaves_nothing_and_the_restart_voids_once(
    b8world: World, failpoint: Any, builder: Any
) -> None:
    w = b8world
    p = pair(w)
    chid = builder(w, p)
    close_community(w, p.cid, p.owner)
    before = _snapshot(w, chid)
    failpoint("challenge.settle.after_settlement=raise")
    with pytest.raises(FailpointError):  # the worker process would die here
        challenge_jobs.run_once(w.pool, w.ctx, strict_lock_order=True)
    assert _snapshot(w, chid) == before
    failpoint("")
    assert w.run_worker() == 1 and w.run_worker() == 0  # the restarted worker, then a duplicate run
    after = _snapshot(w, chid)
    assert after["postings"].count("REFUND") == 1 and after["settlements"] == 1 and after["status"] == "SETTLED"
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_a_crash_in_a_market_removal_leaves_nothing_and_the_retry_settles_once(b8world: World, failpoint: Any) -> None:
    w = b8world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, close_in=30 * 86400)
    place(m, c.bob, "YES", 9 * YAP)
    place(m, c.carol, "NO", 4 * YAP)
    staff = staff_member(w)

    def snap() -> tuple[Any, ...]:
        return tuple(
            w.scalar(q)
            for q in (
                "SELECT count(*) FROM posting",
                "SELECT count(*) FROM log_entry",
                "SELECT count(*) FROM settlement",
                "SELECT count(*) FROM moderation_action",
                "SELECT count(*) FROM hidden_content",
                "SELECT count(*) FROM audit_event",
            )
        )

    before = snap()
    failpoint("market.settle.after_settlement=raise")
    with pytest.raises(FailpointError), w.tx() as tx:
        removals.remove_market(tx, w.ctx, market_id=m.id, staff_user_id=staff.user_id, reason="Rules.")
    assert snap() == before and w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "OPEN"
    failpoint("")
    assert remove_market(staff, str(m.id)).status_code == 200
    assert w.scalar("SELECT count(*) FROM settlement") == 1 and w.balance(c.bob) == 100 * YAP
    assert [k for k, _ in w.postings(market_id=m.id)].count("REFUND") == 1
