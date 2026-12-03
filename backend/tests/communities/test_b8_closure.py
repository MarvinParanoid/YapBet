# ruff: noqa: F811
"""M1.8 stream B: the community-closure cascade for challenges — core branch only (D108, D110; contracts §3.7, §3.6,
§3.8). The staff closure operation (``staffCloseCommunity``, owner question Q-B1) is on hold: these tests append the
``COMMUNITY_CLOSED`` entry and set ``closed_at`` themselves (``close_community``), which is exactly what that operation
will do in its one short transaction. Real PostgreSQL 18; expected figures are independent (CH-E02: A = 416 666)."""

from __future__ import annotations

import inspect
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest

from tests.challenges.b8_support import (
    A_M,
    STATES,
    A,
    F,
    b8world,  # noqa: F401 - the fixture
    build_accepted,
    build_disputed_arbiter,
    build_open,
    build_proposed,
    close_community,
    verify_challenge_commitments,
)
from tests.challenges.b_support import ledger, problem, receipt_source, receipts_of
from tests.challenges.c_support import decide
from tests.challenges.support import due, freeze_settlement, lift_settlement, pair, status
from tests.markets.world import YAP, World
from yapbet.challenges import core
from yapbet.challenges import jobs as challenge_jobs
from yapbet.challenges import moderation as challenge_moderation
from yapbet.moderation import removals

pytestmark = pytest.mark.db


@pytest.mark.parametrize("state", list(STATES))
def test_the_cascade_voids_every_challenge_state_with_exact_refunds(b8world: World, state: str) -> None:
    w = b8world
    p = pair(w)
    build, total, (pay_p, pay_o) = STATES[state]
    chid = build(w, p)
    close_community(w, p.cid, p.owner)
    assert status(w, chid) not in ("SETTLED", "EXPIRED")  # the closure itself touches no item
    assert w.run_worker() == 1
    assert status(w, chid) == "SETTLED"
    row = w.rows(
        "SELECT settlement_kind, settlement_reason, outcome, void_cause, scored, total FROM settlement"
        " WHERE challenge_id = %s",
        chid,
    )
    assert row == [("EVENT_VOID", "CANCELLED", "CANCELLED", "COMMUNITY_CLOSED", False, total)]
    assert ledger(w, chid)[-1] == (
        "REFUND",
        {"escrow": -total, **({"Bob": pay_p}) | ({"Carol": pay_o} if pay_o else {})},
    )
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
    # D108: the deciding entry is the COMMUNITY_CLOSED entry of the community (source id = the community)
    settled = verify_challenge_commitments(w, p.cid, chid, "COMMUNITY_CLOSED", p.cid)
    assert (settled["outcome"], settled["decided_by"], settled["void_cause"], settled["decision"]) == (
        "CANCELLED", "NONE", "COMMUNITY_CLOSED", None)  # fmt: skip
    assert (settled["payout_proposer"], settled["payout_opponent"]) == (str(pay_p), str(pay_o))
    got = {(r["user_id"], r["source_id"]) for r in receipts_of(w, chid)}
    assert (p.proposer.user_id, receipt_source(chid, "settled")) in got
    assert (p.opponent.user_id, receipt_source(chid, "settled")) in got
    if state.startswith("DISPUTED"):
        assert w.rows("SELECT status FROM dispute WHERE challenge_id = %s", chid) == [("DECIDED",)]
        assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    assert w.run_worker() == 0 and w.scalar("SELECT count(*) FROM settlement") == 1  # idempotent
    # the settlement view names the closure entry as the deciding entry
    view = p.proposer.get(f"/api/v1/challenges/{chid}/settlement").json()["data"]
    assert view["deciding_entry"]["entry_type"] == "COMMUNITY_CLOSED"


def _four_states(w: World) -> tuple[object, list[str]]:
    """Disputed (arbiter), proposed, accepted and open challenges of one pair, in an order that keeps each state."""
    p = pair(w)
    ids = [build_disputed_arbiter(w, p), build_proposed(w, p), build_accepted(w, p), build_open(w, p)]
    assert [status(w, i) for i in ids] == ["DISPUTED", "PROPOSED", "ACCEPTED", "OPEN"]
    return p, ids


def test_worker_down_then_partial_processing_retry_and_paging(b8world: World) -> None:
    w = b8world
    p, ids = _four_states(w)
    close_community(w, p.cid, p.owner)  # the worker is down: nothing runs, nothing changes
    assert [status(w, i) for i in ids] == ["DISPUTED", "PROPOSED", "ACCEPTED", "OPEN"]
    # a partial run: one item, in its own transaction (the cascade is one item per transaction)
    assert challenge_jobs._advance_one(w.pool, w.ctx, UUID(ids[2]), p.cid, True) == 1
    assert [status(w, i) for i in ids] == ["DISPUTED", "PROPOSED", "SETTLED", "OPEN"]
    # retry on the settled one is a no-op; the next run continues with the rest, in pages of one
    assert challenge_jobs._advance_one(w.pool, w.ctx, UUID(ids[2]), p.cid, True) == 0
    assert challenge_jobs.run_once(w.pool, w.ctx, strict_lock_order=True, limit=1) == 3
    assert {status(w, i) for i in ids} == {"SETTLED"}
    assert w.scalar("SELECT count(*) FROM settlement") == 4
    assert w.run_worker() == 0
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
    for chid in ids:
        assert [k for k, _ in ledger(w, chid)].count("REFUND") == 1
        assert (
            w.scalar(
                "SELECT ledger_account.balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                chid,
            )
            == 0
        )


def test_two_workers_at_once_settle_each_challenge_exactly_once(b8world: World) -> None:
    w = b8world
    p, ids = _four_states(w)
    close_community(w, p.cid, p.owner)
    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(lambda _: w.run_worker(), range(2)))
    assert sum(counts) == 4 and {status(w, i) for i in ids} == {"SETTLED"}
    assert w.scalar("SELECT count(*) FROM settlement") == 4
    assert [len([k for k, _ in ledger(w, i) if k == "REFUND"]) for i in ids] == [1] * 4
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_a_freeze_makes_the_cascade_wait_and_the_lift_settles_exactly_like_an_unfrozen_run(b8world: World) -> None:
    w = b8world
    p, ids = _four_states(w)
    close_community(w, p.cid, p.owner)
    freeze_settlement(w)
    assert w.run_worker() == 0  # every cascade void waits, the OPEN one too (it refunds through the engine)
    assert [status(w, i) for i in ids] == ["DISPUTED", "PROPOSED", "ACCEPTED", "OPEN"]
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'REFUND'") == 0
    # the clock passes the challenges' own deadlines: closure still wins, nothing but the freeze delays the voids
    w.advance_clock(30 * 86400)
    assert w.run_worker() == 0 and all(due(w, i) is not None for i in ids)
    lift_settlement(w)
    assert w.run_worker() == 4
    causes = w.rows("SELECT void_cause, total FROM settlement ORDER BY total")
    assert {c for c, _ in causes} == {"COMMUNITY_CLOSED"}
    assert sorted(t for _, t in causes) == sorted([A_M + F, A_M + F, A_M + F, A])
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_a_party_action_after_the_closure_finds_the_item_void_and_the_decider_cannot_decide(b8world: World) -> None:
    w = b8world
    p = pair(w)
    chid = build_disputed_arbiter(w, p)
    close_community(w, p.cid, p.owner)
    # the worker has not run: the request's own advance applies the cascade first (races §3.8), the action is refused
    problem(decide(p.third, chid, "CHANGE", outcome="NO"), 409, "INVALID_STATE")
    assert status(w, chid) == "SETTLED"
    assert w.scalar("SELECT void_cause FROM settlement WHERE challenge_id = %s", chid) == "COMMUNITY_CLOSED"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_closure_wins_over_a_due_silence_settlement(b8world: World) -> None:
    """An undisputed proposal whose window has ended would settle YES by silence; the closed community voids it
    instead (closure wins over every other due transition, contracts §11.2 10)."""
    w = b8world
    p = pair(w)
    chid = build_proposed(w, p)
    close_community(w, p.cid, p.owner)
    w.advance_clock(2 * 86400)  # past the dispute window
    assert w.run_worker() == 1
    assert w.scalar("SELECT void_cause FROM settlement WHERE challenge_id = %s", chid) == "COMMUNITY_CLOSED"
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_a_closed_community_without_its_entry_leaves_challenges_to_their_ordinary_time_exits(b8world: World) -> None:
    """No operation produces this state (the closing transaction appends the entry with ``closed_at``); the cascade
    needs the deciding entry of D108, so without it the challenge keeps its ordinary exits and nothing is invented."""
    w = b8world
    p = pair(w)
    chid = build_accepted(w, p)
    close_community(w, p.cid, p.owner, entry=False)
    w.advance_clock(7200 + 1)
    assert w.run_worker() == 1  # H7 (close) only
    assert status(w, chid) == "CLOSED" and w.scalar("SELECT count(*) FROM settlement") == 0


def test_no_removal_or_closure_path_can_name_an_outcome_or_a_winner() -> None:
    """D115: the only outcome these paths can produce is the ``CANCELLED`` void — none of them has an argument that could
    carry an outcome, a decision, a winner or a payout."""
    forbidden = {"outcome", "decision", "winner", "payout", "payouts", "decided_by", "side", "pay_p", "pay_o"}
    for fn in (
        core.void_active,
        core.settle_void_open,
        challenge_moderation.prepare,
        challenge_moderation.void,
        removals.remove_challenge,
        removals.remove_market,
    ):
        assert not forbidden & set(inspect.signature(fn).parameters), fn.__qualname__
