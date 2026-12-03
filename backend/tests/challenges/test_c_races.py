"""Stream C races with proof of waiting (M1.7 integration contracts §3.4; T-CONC): another transaction holds the
challenge row, the competing requests are shown to be queued behind it (``pg_stat_activity``, ``wait_event_type =
'Lock'``), the test clock moves or a freeze is raised *while they wait*, and the lock is released. The outcome is
decided by the order the lock is granted and by the time read **after** the lock (TIME-1), never by arrival order."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.c_support import (
    c_world,  # noqa: F401 - the fixture ``world`` of stream C
    decide,
    disagree,
    disputed,
    held_challenge,
    start,
    wait_for_waiters,
)
from tests.challenges.support import (
    H9_DAYS,
    closed,
    freeze_settlement,
    pair,
    propose,
    settled_row,
    status,
    verify_commitments,
)
from tests.markets.world import DAY, World, code

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000  # CH-E02: A = 416 666, pot 666 666
POT = A * F // C + F


def _confirm(m: Any, chid: str) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/confirmation")


def _outcomes(results: list[Any]) -> list[tuple[int, str | None]]:
    return [(r.status_code, None if r.status_code == 200 else code(r)) for r in results]


def test_confirm_vs_disagree_first_lock_wins_the_other_gets_invalid_state(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    tab1, tab2 = w.second_client(p.opponent), w.second_client(p.opponent)
    with held_challenge(w, s.chid):
        finish = start([lambda: _confirm(tab1, s.chid), lambda: disagree(tab2, s.chid)])
        wait_for_waiters(w.db, 2)  # both are queued behind the holder
    confirmed, disagreed = finish()
    assert sorted(_outcomes([confirmed, disagreed]), key=str) == sorted(
        [(200, None), (409, "INVALID_STATE")], key=str
    ), _outcomes([confirmed, disagreed])
    if confirmed.status_code == 200:
        assert status(w, s.chid) == "SETTLED" and w.scalar("SELECT count(*) FROM dispute") == 0
    else:
        assert status(w, s.chid) == "DISPUTED" and w.scalar("SELECT count(*) FROM settlement") == 0
    assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'SETTLEMENT'", s.chid) <= 1


def test_confirm_and_disagree_queued_while_the_window_ends_both_get_dispute_window_closed(world: World) -> None:
    """The window ends while both wait: ``advance`` after the lock applies H11 (silence confirms), then each request
    is refused — the deadline wins at ``t ≥ window_ends_at`` whoever arrived first."""
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    tab1, tab2 = w.second_client(p.opponent), w.second_client(p.opponent)
    with held_challenge(w, s.chid):
        finish = start([lambda: _confirm(tab1, s.chid), lambda: disagree(tab2, s.chid)])
        wait_for_waiters(w.db, 2)
        w.advance_clock(DAY + 30)
    results = finish()
    assert _outcomes(results) == [(409, "DISPUTE_WINDOW_CLOSED")] * 2
    assert w.postings(challenge_id=UUID(s.chid))[-1] == ("SETTLEMENT", {"escrow": -POT, "Bob": POT})
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", s.chid)
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_OUTCOME_PROPOSED", resolution)
    assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'SETTLEMENT'", s.chid) == 1


def test_decide_queued_while_the_decider_deadline_passes_is_refused_and_the_void_applies(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    arbiter = w.second_client(p.third)
    with held_challenge(w, s.chid):
        finish = start([lambda: decide(arbiter, s.chid, "CONFIRM")])
        wait_for_waiters(w.db, 1)
        w.advance_clock(72 * 3600 + 30)
    (late,) = finish()
    assert _outcomes([late]) == [(409, "DISPUTE_WINDOW_CLOSED")]
    row = settled_row(w, s.chid)
    assert (row["outcome"], row["void_cause"]) == ("CANCELLED", "CHALLENGE_NO_AGREEMENT")
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0


def test_decide_queued_while_settlement_freezes_is_refused_and_commits_nothing(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    arbiter = w.second_client(p.third)
    with held_challenge(w, s.chid):
        finish = start([lambda: decide(arbiter, s.chid, "CONFIRM")])
        wait_for_waiters(w.db, 1)
        freeze_settlement(w)
    (frozen,) = finish()
    assert _outcomes([frozen]) == [(503, "SETTLEMENT_FROZEN")]
    assert status(w, s.chid) == "DISPUTED" and w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    assert w.scalar("SELECT status FROM dispute WHERE id = %s", dispute) == "OPEN"


def test_two_decisions_at_once_settle_once(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    tab1, tab2 = w.second_client(p.third), w.second_client(p.third)
    with held_challenge(w, s.chid):
        finish = start([lambda: decide(tab1, s.chid, "CONFIRM"), lambda: decide(tab2, s.chid, "INVALID")])
        wait_for_waiters(w.db, 2)
    results = finish()
    assert sorted(_outcomes(results), key=str) == sorted([(200, None), (409, "INVALID_STATE")], key=str)
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid) == 1
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 1
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)


def test_two_disagreements_at_once_open_one_dispute(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "NO").status_code == 200
    tab1, tab2 = w.second_client(p.opponent), w.second_client(p.opponent)
    with held_challenge(w, s.chid):
        finish = start([lambda: disagree(tab1, s.chid), lambda: disagree(tab2, s.chid, "a second reason")])
        wait_for_waiters(w.db, 2)
    results = finish()
    assert sorted(_outcomes(results), key=str) == sorted([(200, None), (409, "INVALID_STATE")], key=str)
    assert w.scalar("SELECT count(*) FROM dispute") == 1 and w.scalar("SELECT count(*) FROM dispute_claim") == 1


def test_propose_vs_propose_one_proposal(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    bob, carol = w.second_client(p.proposer), w.second_client(p.opponent)
    with held_challenge(w, s.chid):
        finish = start([lambda: propose(bob, s.chid, "YES"), lambda: propose(carol, s.chid, "NO")])
        wait_for_waiters(w.db, 2)
    results = finish()
    assert sorted(_outcomes(results), key=str) == sorted([(200, None), (409, "INVALID_STATE")], key=str)
    assert w.scalar("SELECT count(*) FROM resolution WHERE challenge_id = %s", s.chid) == 1


def test_propose_queued_while_the_h9_deadline_passes_is_refused_and_h9_voids(world: World) -> None:
    """Propose vs H9: the proposal is accepted iff ``t < close_at + 14 d``; queued across the deadline it loses."""
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    bob = w.second_client(p.proposer)
    deadline = w.scalar("SELECT close_at + interval '14 days' FROM challenge WHERE id = %s", s.chid)
    with held_challenge(w, s.chid):
        finish = start([lambda: propose(bob, s.chid, "YES")])
        wait_for_waiters(w.db, 1)
        w.advance_clock((deadline - w.now()).total_seconds() + 30)
    (late,) = finish()
    assert _outcomes([late]) == [(409, "INVALID_STATE")]
    assert settled_row(w, s.chid)["void_cause"] == "RESOLVER_UNAVAILABLE"
    assert w.scalar("SELECT count(*) FROM resolution WHERE challenge_id = %s", s.chid) == 0
    assert deadline - timedelta(days=H9_DAYS) == w.scalar("SELECT close_at FROM challenge WHERE id = %s", s.chid)
