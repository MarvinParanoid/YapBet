"""The challenge core (M1.7 integration contracts §2–§5, S0): H9 (no proposal 14 days after close → event void
``RESOLVER_UNAVAILABLE``, D89), H15 (arbitration timeouts), ``next_due_at`` for every funded state, freezes, restart
recovery, idempotency and the D90 input commitments. Amounts are the independent vectors CH-E11 (H9) and CH-E10 (H15);
every expectation is computed in the test, not with production arithmetic."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from tests.challenges.support import (
    H9_DAYS,
    Scenario,
    accept,
    accepted,
    advance_to,
    closed,
    create,
    disagree_stand_in,
    due,
    freeze_settlement,
    lift_settlement,
    pair,
    propose,
    settled_row,
    status,
    verify_commitments,
)
from tests.markets.world import DAY, YAP, World, code

pytestmark = pytest.mark.db

HOUR = 3600
# CH-E11: a = 300 000, c = 200 000, F = 100 000 -> A = 150 000, 150 000 released at acceptance
A, C, F = 300_000, 200_000, 100_000


def _void_postings(s: Scenario) -> list[tuple[str, dict[str, int]]]:
    return [
        ("CHALLENGE_LOCK", {"Bob": -A, "escrow": A}),
        ("CHALLENGE_ACCEPT", {"Carol": -F, "escrow": F}),
        ("CHALLENGE_RELEASE", {"escrow": -150_000, "Bob": 150_000}),
        ("REFUND", {"escrow": -(150_000 + F), "Bob": 150_000, "Carol": F}),
    ]


def test_every_funded_state_has_a_time_exit(world: World) -> None:
    """D89: ``next_due_at`` is set in OPEN, ACCEPTED, CLOSED, PROPOSED and DISPUTED, equal to the documented deadline,
    and NULL only when the challenge ended."""
    w = world
    p = pair(w)
    open_ = create(w, p.proposer, p.cid, p.opponent, a=A, c=C)
    chid = open_["challenge_id"]
    assert due(w, chid) == w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", chid)
    assert accept(p.opponent, chid, F, 150_000).status_code == 200
    assert due(w, chid) == w.scalar("SELECT close_at FROM challenge WHERE id = %s", chid)
    w.advance_clock(7200 + 1)
    assert w.run_worker() == 1
    assert status(w, chid) == "CLOSED"
    assert due(w, chid) == w.scalar("SELECT close_at + interval '14 days' FROM challenge WHERE id = %s", chid)
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert due(w, chid) == w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", chid)
    dispute = disagree_stand_in(p, chid, disputer=p.opponent, decider=None)
    assert status(w, chid) == "DISPUTED"
    assert due(w, chid) == w.scalar("SELECT agreement_deadline FROM dispute WHERE id = %s", dispute)
    assert w.scalar("SELECT agreement_deadline - opened_at FROM dispute WHERE id = %s", dispute) == timedelta(hours=48)
    w.advance_clock(48 * HOUR + 1)
    assert w.run_worker() == 1
    assert status(w, chid) == "SETTLED" and due(w, chid) is None
    assert (
        w.scalar(
            "SELECT count(*) FROM challenge WHERE ended_at IS NULL AND next_due_at IS NULL OR ended_at IS NOT NULL"
            " AND next_due_at IS NOT NULL"
        )
        == 0
    )


def test_h9_voids_a_closed_challenge_with_no_proposal_after_14_days(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    close_at = w.scalar("SELECT close_at FROM challenge WHERE id = %s", s.chid)
    deadline = close_at + timedelta(days=H9_DAYS)
    assert due(w, s.chid) == deadline
    advance_to(w, deadline, -60)  # one minute before the deadline
    assert w.run_worker() == 0
    assert status(w, s.chid) == "CLOSED" and w.now() < deadline
    advance_to(w, deadline, 60)  # past the deadline
    assert w.now() >= deadline
    assert w.run_worker() == 1
    assert status(w, s.chid) == "SETTLED" and due(w, s.chid) is None
    assert w.postings(challenge_id=UUID(s.chid)) == _void_postings(s)
    row = settled_row(w, s.chid)
    assert (row["kind"], row["reason"], row["outcome"], row["void_cause"], row["scored"], row["total"]) == (
        "EVENT_VOID",
        "CANCELLED",
        "CANCELLED",
        "RESOLVER_UNAVAILABLE",
        False,
        250_000,
    )
    assert row["resolution_id"] is None and row["dispute_id"] is None
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP  # nothing lost, nothing created
    # D90: the deciding entry of H9 is CHALLENGE_CLOSED
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_CLOSED", UUID(s.chid))
    assert settled == {
        "challenge_id": s.chid,
        "outcome": "CANCELLED",
        "decided_by": "NONE",
        "decision": None,
        "void_cause": "RESOLVER_UNAVAILABLE",
        "payout_proposer": "150000",
        "payout_opponent": "100000",
    }
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", p.cid)]
    assert types[-4:] == ["CHALLENGE_CREATED", "CHALLENGE_ACCEPTED", "CHALLENGE_CLOSED", "CHALLENGE_SETTLED"]
    view = w.second_client(p.proposer).get(f"/api/v1/challenges/{s.chid}/settlement").json()["data"]
    assert view["state"] == "SETTLED" and view["summary"]["void_cause"] == "RESOLVER_UNAVAILABLE"
    assert [ln["outcome"] for ln in view["lines"]] == ["REFUNDED", "REFUNDED"]


def test_h9_is_idempotent_and_a_second_worker_pass_changes_nothing(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    w.advance_clock(H9_DAYS * DAY)
    assert w.run_worker() == 1
    before = (
        w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s", s.chid),
        w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid),
        w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'CHALLENGE_SETTLED'"),
    )
    assert w.run_worker() == 0 and w.run_worker() == 0
    after = (
        w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s", s.chid),
        w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid),
        w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'CHALLENGE_SETTLED'"),
    )
    assert before == after == (4, 1, 1)


def test_worker_downtime_replays_close_and_h9_in_one_pass(world: World) -> None:
    """The worker was down from before ``close_at`` until 30 days later: one pass applies H7 and H9, with the times of
    application (not the due times), and the escrow is empty."""
    w = world
    p = pair(w)
    s = accepted(p, a=A, c=C, f=F)
    w.advance_clock(30 * DAY)
    assert w.run_worker() == 1
    assert status(w, s.chid) == "SETTLED"
    assert w.postings(challenge_id=UUID(s.chid)) == _void_postings(s)
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_CLOSED", UUID(s.chid))
    ended, closed_at = (
        w.scalar("SELECT ended_at FROM challenge WHERE id = %s", s.chid),
        w.scalar("SELECT close_at FROM challenge WHERE id = %s", s.chid),
    )
    assert ended >= closed_at + timedelta(days=H9_DAYS)


def test_a_request_after_the_deadline_applies_h9_first(world: World) -> None:
    """Race rule: ``advance`` applies the due void before validating the proposal; the proposal is refused and the
    void commits with the request's own ``advance`` transaction (state machines §8.2)."""
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    w.advance_clock(H9_DAYS * DAY)
    late = propose(w.second_client(p.proposer), s.chid, "YES")
    assert late.status_code == 409 and code(late) == "INVALID_STATE"
    assert status(w, s.chid) == "SETTLED"
    assert settled_row(w, s.chid)["void_cause"] == "RESOLVER_UNAVAILABLE"
    assert w.scalar("SELECT count(*) FROM resolution WHERE challenge_id = %s", s.chid) == 0


def test_a_proposal_just_before_the_deadline_wins_over_h9(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    advance_to(w, w.scalar("SELECT close_at + interval '14 days' FROM challenge WHERE id = %s", s.chid), -30)
    assert propose(w.second_client(p.opponent), s.chid, "NO").status_code == 200
    assert status(w, s.chid) == "PROPOSED"
    assert w.run_worker() == 0
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid) == 0


def test_h9_waits_during_a_settlement_freeze_refuses_late_proposals_and_settles_unchanged_after_the_lift(
    world: World,
) -> None:
    """D89/D92 + accounting §9.5: the due void waits (stays due), a proposal after the deadline is refused (the deadline
    passed even though the void cannot run), releasing transitions continue, and after the lift the settlement is the same
    refund of ``A`` and ``F`` with the same commitments."""
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    other = create(w, p.proposer, p.cid, p.opponent, a=YAP, c=YAP, accept_in=1000, close_in=2000)["challenge_id"]
    freeze_settlement(w)
    w.advance_clock(H9_DAYS * DAY)
    changed = w.run_worker()
    assert changed == 1  # only the OPEN challenge expired (H5 releases and continues during the freeze)
    assert status(w, other) == "EXPIRED" and status(w, s.chid) == "CLOSED"
    deadline = w.scalar("SELECT close_at + interval '14 days' FROM challenge WHERE id = %s", s.chid)
    assert due(w, s.chid) == deadline and deadline < w.scalar("SELECT yb_now()")  # still due, retried every cycle
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid) == 0
    assert w.scalar(
        "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", s.chid
    ) == (150_000 + F)
    late = propose(w.second_client(p.proposer), s.chid, "YES")
    assert late.status_code == 409 and code(late) == "INVALID_STATE"
    assert w.run_worker() == 0  # idempotent while frozen
    lift_settlement(w)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid)) == _void_postings(s)
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_CLOSED", UUID(s.chid))
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_due_pages_do_not_let_frozen_settlements_starve_releases(world: World) -> None:
    """With a page size of 1, a frozen due settlement at the head of the order does not hide the expiry behind it."""
    from yapbet.challenges import jobs  # noqa: PLC0415

    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    other = create(w, p.proposer, p.cid, p.opponent, a=YAP, c=YAP, accept_in=1000, close_in=2000)["challenge_id"]
    freeze_settlement(w)
    w.advance_clock(H9_DAYS * DAY)
    assert jobs.run_once(w.pool, w.ctx, strict_lock_order=True, limit=1) == 1
    assert status(w, other) == "EXPIRED" and status(w, s.chid) == "CLOSED"


def test_h15_without_an_arbiter_voids_48_hours_after_the_disagreement(world: World) -> None:
    """CH-E10: a = c = F = 300 000, the opponent disagrees, nobody is named: ``agreement_deadline = t + 48 h``;
    before it nothing happens, from it on the challenge is an event void ``CHALLENGE_NO_AGREEMENT`` and the deciding
    entry is ``CHALLENGE_DISPUTED``."""
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    dispute = disagree_stand_in(p, s.chid, disputer=p.opponent, decider=None)
    w.advance_clock(48 * HOUR - 60)
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"
    w.advance_clock(120)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid))[-1] == (
        "REFUND",
        {"escrow": -600_000, "Bob": 300_000, "Carol": 300_000},
    )
    row = settled_row(w, s.chid)
    assert (row["kind"], row["outcome"], row["void_cause"], row["dispute_id"]) == (
        "EVENT_VOID",
        "CANCELLED",
        "CHALLENGE_NO_AGREEMENT",
        dispute,
    )
    assert w.scalar("SELECT status FROM dispute WHERE id = %s", dispute) == "DECIDED"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0  # H15 voids have no decision row
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert settled["decided_by"] == "NONE" and settled["void_cause"] == "CHALLENGE_NO_AGREEMENT"
    assert w.run_worker() == 0


def test_h15_with_a_decider_voids_72_hours_after_the_disagreement_and_waits_during_a_freeze(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.opponent, s.chid, "NO").status_code == 200
    dispute = disagree_stand_in(p, s.chid, disputer=p.proposer, decider=p.third)
    assert w.scalar("SELECT decider_deadline - opened_at FROM dispute WHERE id = %s", dispute) == timedelta(hours=72)
    w.advance_clock(72 * HOUR - 60)
    assert w.run_worker() == 0  # the arbiter still has time (a decision would be accepted iff t < decider_deadline)
    freeze_settlement(w)
    w.advance_clock(120)
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid) == 0
    lift_settlement(w)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid))[-1] == ("REFUND", {"escrow": -250_000, "Bob": 150_000, "Carol": F})
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)


def test_h11_silence_still_settles_through_the_core(world: World) -> None:
    """The M1.3 path moved into the core unchanged: a proposal without a response settles at ``window_ends_at`` and the
    deciding entry stays ``CHALLENGE_OUTCOME_PROPOSED``."""
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    w.advance_clock(2 * DAY + 1)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid))[-1] == ("SETTLEMENT", {"escrow": -250_000, "Bob": 250_000})
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", s.chid)
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_OUTCOME_PROPOSED", resolution)
    assert settled["decided_by"] == "PARTIES" and settled["void_cause"] is None
