"""M1.8 stream A — the races of the contracts §3.8 on two real connections: the first transaction holds the market lock
open, the second is proven to be queued behind it (``wait_for_lock_waiter``) and then released; both orders where the
order decides: vote vs tally, reviewer decision vs M14a, join vs decision, proposal vs M10, admin cancel vs close,
two disputes at once. The loser always gets ``INVALID_STATE`` (or the documented code) and nothing is written twice."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.communities.b_support import wait_for_lock_waiter
from tests.markets.a18_support import closed_market, dispute, propose, vote, vworld
from tests.markets.a_support import hold_open, in_thread, problem
from tests.markets.s0_support import (
    YAP,
    advance_to,
    cast,
    close_market,
    make_market,
    place,
    refresh,
    settlement,
    status,
    verify_settled,
)
from tests.markets.world import World
from yapbet.markets import core, lifecycle, resolution_slice, votes

pytestmark = pytest.mark.db
world = vworld


def _advance(w: World, mid: UUID) -> Any:
    def run(tx: Any) -> Any:
        return core.advance_by_id(tx, w.ctx, mid, frozen=core.Frozen.SKIP)

    return run


def _run(w: World, fn: Any) -> Any:
    with w.tx() as tx:
        return fn(tx)


def _voting(w: World, c: Any) -> core.Market:
    m = closed_market(w, c)
    assert propose(c.alice, m, "NO").status_code == 201
    assert dispute(c.bob, m).status_code == 201
    return refresh(w, m)


def test_vote_vs_tally_the_tally_first_refuses_the_vote(world: World) -> None:
    w = world
    c = cast(w)
    m = _voting(w, c)
    advance_to(w, w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id), 3)
    release, holder, out = hold_open(w, _advance(w, m.id))  # the tally runs and holds the lock
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: vote(c.dave, m, "YES"))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE")
    assert w.scalar("SELECT count(*) FROM dispute_vote") == 0 and status(w, m) == "SETTLED"
    assert settlement(w, m)["outcome"] == "INVALID"  # nobody voted in time: strict plurality of nothing
    verify_settled(w, m, outcome="INVALID", amounts={"Bob": 30 * YAP, "Carol": 20 * YAP})


def test_vote_vs_tally_the_vote_first_is_counted(world: World) -> None:
    w = world
    c = cast(w)
    m = _voting(w, c)
    end = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
    release, holder, out = hold_open(
        w, lambda tx: votes.cast_vote(tx, w.ctx, market_id=m.id, user_id=c.dave.user_id, vote="YES")
    )
    assert not isinstance(out[0], Exception), out
    advance_to(w, end, 3)  # the deadline passes while the vote's transaction (recorded before it) is still open
    th, res = in_thread(lambda: _run(w, _advance(w, m.id)))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    assert not isinstance(res[0], Exception), res
    assert status(w, m) == "SETTLED"
    verify_settled(w, m, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})  # the vote cast before D decided it
    assert w.scalar("SELECT count(*) FROM settlement") == 1


def test_two_voters_at_once_both_are_recorded_once_each(world: World) -> None:
    w = world
    c = cast(w)
    m = _voting(w, c)
    release, holder, out = hold_open(
        w, lambda tx: votes.cast_vote(tx, w.ctx, market_id=m.id, user_id=c.dave.user_id, vote="YES")
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: vote(c.erin, m, "NO"))
    wait_for_lock_waiter(w.db)  # votes serialise on the market lock (they never touch the log head)
    release.set()
    holder.join()
    th.join()
    assert res[0].status_code == 201, res[0].text
    assert sorted(r[0] for r in w.rows("SELECT vote FROM dispute_vote")) == ["NO", "YES"]


def test_decision_vs_m14a_in_both_orders(world: World) -> None:
    w = world
    c = cast(w)
    # order 1: the reviewer's decision holds the lock first and commits → the timeout never opens a vote
    m1 = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m1, "NO")
    dispute(c.bob, m1)
    release, holder, out = hold_open(
        w,
        lambda tx: resolution_slice.decide(
            tx, w.ctx, market_id=m1.id, user_id=c.erin.user_id, decision="CONFIRM", outcome=None, reason="ok"
        ),
    )
    assert not isinstance(out[0], Exception), out
    advance_to(w, w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", m1.id), 3)
    th, res = in_thread(lambda: _run(w, _advance(w, m1.id)))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    assert status(w, m1) == "SETTLED" and w.scalar("SELECT count(*) FROM dispute_verdict") == 1
    assert w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m1.id) is None
    # order 2: M14a runs first and opens the vote → the late decision is INVALID_STATE
    m2 = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m2, "NO")
    dispute(c.bob, m2)
    advance_to(w, w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", m2.id), 3)
    release, holder, out = hold_open(w, _advance(w, m2.id))
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(
        lambda: c.erin.post(f"/api/v1/markets/{m2.id}/dispute/decision", {"decision": "CONFIRM", "reason": "too late"})
    )
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE")
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m2.id) == "VOTING"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 1  # only the first market's


def test_join_vs_decision_in_both_orders(world: World) -> None:
    w = world
    c = cast(w)
    # order 1: the decision commits first → the join finds a settled market
    m1 = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m1, "NO")
    dispute(c.bob, m1)
    release, holder, out = hold_open(
        w,
        lambda tx: resolution_slice.decide(
            tx, w.ctx, market_id=m1.id, user_id=c.erin.user_id, decision="CONFIRM", outcome=None, reason="ok"
        ),
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: dispute(c.carol, m1))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    problem(res[0], 409, "DISPUTE_WINDOW_CLOSED")
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 1
    # order 2: the join commits first → the decision still settles (a claimant is not the reviewer)
    m2 = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m2, "NO")
    dispute(c.bob, m2)
    release, holder, out = hold_open(
        w,
        lambda tx: resolution_slice.open_dispute(
            tx, w.ctx, market_id=m2.id, user_id=c.carol.user_id, ground="OTHER", reason="r", evidence=[]
        ),
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(
        lambda: c.erin.post(f"/api/v1/markets/{m2.id}/dispute/decision", {"decision": "CONFIRM", "reason": "ok"})
    )
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    assert res[0].status_code == 200, res[0].text
    assert status(w, m2) == "SETTLED" and w.scalar("SELECT count(*) FROM dispute_claim") == 3


def test_two_disputes_at_once_one_dispute_and_a_join(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "NO")
    release, holder, out = hold_open(
        w,
        lambda tx: resolution_slice.open_dispute(
            tx, w.ctx, market_id=m.id, user_id=c.bob.user_id, ground="OTHER", reason="r", evidence=[]
        ),
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: dispute(c.carol, m))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    assert res[0].status_code == 201, res[0].text
    assert w.scalar("SELECT count(*) FROM dispute") == 1 and w.scalar("SELECT count(*) FROM dispute_claim") == 2


def test_proposal_vs_void_at_in_both_orders(world: World) -> None:
    w = world
    c = cast(w)
    # order 1: M10 holds the lock first (the clock is past void_at) → the late proposal is INVALID_STATE
    m1 = closed_market(w, c)
    advance_to(w, m1.void_at, 3)
    release, holder, out = hold_open(w, _advance(w, m1.id))
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: propose(c.alice, m1, "NO"))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE")
    assert (
        settlement(w, m1)["void_cause"] == "RESOLVER_UNAVAILABLE" and w.scalar("SELECT count(*) FROM resolution") == 0
    )
    verify_settled(
        w, m1, outcome="CANCELLED", void_cause="RESOLVER_UNAVAILABLE", amounts={"Bob": 30 * YAP, "Carol": 20 * YAP}
    )
    # order 2: the proposal (recorded before the deadline) holds the lock; the deadline passes; the proposal stands
    m2 = make_market(w, c.alice, c.cid, close_in=3600)
    place(m2, c.bob, "YES", 30 * YAP)
    place(m2, c.carol, "NO", 20 * YAP)
    m2 = close_market(w, m2)
    release, holder, out = hold_open(
        w,
        lambda tx: resolution_slice.propose(
            tx, w.ctx, market_id=m2.id, user_id=c.alice.user_id, outcome="YES",
            evidence=[resolution_slice.proposals.EvidenceIn("NOTE", "x")],
        ),
    )  # fmt: skip
    assert not isinstance(out[0], Exception), out
    advance_to(w, m2.void_at, 3)
    th, res = in_thread(lambda: _run(w, _advance(w, m2.id)))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    # the proposal won: the 24 h window (not the void) ended the market, YES carries the pool
    assert w.scalar("SELECT count(*) FROM resolution WHERE market_id = %s", m2.id) == 1
    assert status(w, m2) == "SETTLED" and settlement(w, m2)["void_cause"] is None
    verify_settled(w, m2, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})


def test_admin_cancel_vs_close_in_both_orders(world: World) -> None:
    w = world
    c = cast(w)
    # order 1: the close holds the lock first → the cancel finds CLOSED and still voids (C3 from the logged close)
    m1 = make_market(w, c.bob, c.cid, close_in=3600)
    place(m1, c.carol, "YES", 30 * YAP)
    place(m1, c.dave, "NO", 20 * YAP)
    advance_to(w, m1.close_at, 3)
    release, holder, out = hold_open(w, _advance(w, m1.id))
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: c.alice.post(f"/api/v1/markets/{m1.id}/cancellation", {"reason": "r"}))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    assert res[0].status_code == 200, res[0].text
    verify_settled(
        w, m1, outcome="CANCELLED", void_cause="ADMIN_CANCELLED", amounts={"Carol": 30 * YAP, "Dave": 20 * YAP}
    )
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'MARKET_CLOSED'") == 1
    # order 2: the cancel holds the lock first (still OPEN) → the close never happens; the void embeds C3
    m2 = make_market(w, c.bob, c.cid, close_in=3600)
    place(m2, c.carol, "YES", 30 * YAP)
    place(m2, c.dave, "NO", 20 * YAP)
    release, holder, out = hold_open(
        w, lambda tx: lifecycle.cancel(tx, w.ctx, market_id=m2.id, user_id=c.alice.user_id, reason="r")
    )
    assert not isinstance(out[0], Exception), out
    advance_to(w, m2.close_at, 3)
    th, res = in_thread(lambda: _run(w, _advance(w, m2.id)))
    wait_for_lock_waiter(w.db)
    release.set()
    holder.join()
    th.join()
    assert status(w, m2) == "SETTLED" and w.scalar("SELECT count(*) FROM settlement") == 2
    verify_settled(
        w, m2, outcome="CANCELLED", void_cause="ADMIN_CANCELLED", amounts={"Carol": 30 * YAP, "Dave": 20 * YAP}
    )
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'MARKET_CLOSED'") == 1  # still only the first
