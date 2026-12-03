# ruff: noqa: F811
"""M1.8 stream B: moderation removal of challenges (D108, D115; contracts §3.9, §4.1, §7.2). Every test on real
PostgreSQL 18. Expected figures are independent: CH-E02 (a = 1 000 000, c = 600 000, F = 250 000 → A = 416 666) and the
funding of the members (100 YAP each), never production arithmetic. Staff never choose a winner: after every removal each
party holds exactly what they held before the challenge existed."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from yapbet_canonical import parse_canonical_value

from tests.challenges.b8_support import (
    b8world,  # noqa: F401 - the fixture
    disputed_no_arbiter,
    nominate,
    remove_challenge,
    staff_member,
    verify_challenge_commitments,
)
from tests.challenges.b_support import ledger, problem, receipt_source, receipts_of
from tests.challenges.c_support import decide, disputed
from tests.challenges.support import Pair, accepted, closed, create, freeze_settlement, lift_settlement, pair, propose
from tests.markets.world import YAP, World

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
A_M = (A * F) // C  # independent: floor(a·F/c)
assert A_M == 416_666


def _open(w: World, p: Pair) -> str:
    return str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])


def _accepted(w: World, p: Pair) -> str:
    return accepted(p, a=A, c=C, f=F).chid


def _closed(w: World, p: Pair) -> str:
    return closed(p, a=A, c=C, f=F).chid


def _proposed(w: World, p: Pair) -> str:
    chid = closed(p, a=A, c=C, f=F).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    return chid


def _disputed_arbiter(w: World, p: Pair) -> str:
    chid = closed(p, a=A, c=C, f=F, arbiter=p.third).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert p.opponent.post(f"/api/v1/challenges/{chid}/disagreement", {"reason": "No."}).status_code == 200
    return chid


def _disputed_open(w: World, p: Pair) -> str:
    chid = closed(p, a=A, c=C, f=F).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert p.opponent.post(f"/api/v1/challenges/{chid}/disagreement", {"reason": "No."}).status_code == 200
    return chid


def _disputed_nominee(w: World, p: Pair) -> str:
    chid = _disputed_open(w, p)
    target = w.member_id(p.cid, p.third)
    assert nominate(p.proposer, chid, target).status_code == 200
    assert nominate(p.opponent, chid, target).status_code == 200
    return chid


# state → (builder, escrow total, expected lines (proposer, opponent))
STATES: dict[str, tuple[Callable[[World, Pair], str], int, tuple[int, int]]] = {
    "OPEN": (_open, A, (A, 0)),
    "ACCEPTED": (_accepted, A_M + F, (A_M, F)),
    "CLOSED": (_closed, A_M + F, (A_M, F)),
    "PROPOSED": (_proposed, A_M + F, (A_M, F)),
    "DISPUTED_ARBITER": (_disputed_arbiter, A_M + F, (A_M, F)),
    "DISPUTED_NO_DECIDER": (_disputed_open, A_M + F, (A_M, F)),
    "DISPUTED_NOMINEE": (_disputed_nominee, A_M + F, (A_M, F)),
}


@pytest.mark.parametrize("state", list(STATES))
@pytest.mark.parametrize("role", ["MODERATOR", "OPERATOR"])
def test_removal_voids_every_non_terminal_state_with_exact_refunds(b8world: World, state: str, role: str) -> None:
    w = b8world
    p = pair(w)
    build, total, (pay_p, pay_o) = STATES[state]
    chid = build(w, p)
    staff = staff_member(w, role)
    resp = remove_challenge(staff, chid, "It breaks the house rules.")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["target"] == {"type": "CHALLENGE", "id": chid} and data["action"] == "REMOVED"
    assert set(data) == {"target", "action", "audit_event_id", "log_index", "at"}  # no participant, no line
    # settlement: an event void, never scored, never a winner; the figures are independent of production code
    row = w.rows(
        """SELECT settlement_kind, settlement_reason, outcome, void_cause, scored, total, eligible_total, residual,
                  late_refund_total FROM settlement WHERE challenge_id = %s""",
        chid,
    )
    assert row == [("EVENT_VOID", "CANCELLED", "CANCELLED", "MODERATION_REMOVED", False, total, total, 0, 0)]
    lines = w.rows(
        "SELECT user_id, stake_total, payout, amount FROM settlement_line WHERE settlement_id ="
        " (SELECT id FROM settlement WHERE challenge_id = %s)",
        chid,
    )
    expected = {p.proposer.user_id: pay_p, p.opponent.user_id: pay_o}
    assert {u: amt for (u, _s, _p, amt) in lines if amt} == {u: v for u, v in expected.items() if v}
    assert sum(r[3] for r in lines) == total
    posted = ledger(w, chid)[-1]
    assert posted == ("REFUND", {"escrow": -total, **({"Bob": pay_p} | ({"Carol": pay_o} if pay_o else {}))})
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP  # nobody gained, nobody lost
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "SETTLED"
    assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", chid) is None
    # hidden content, the moderation action and the MODERATION_ACTION entry (target CHALLENGE, action REMOVE)
    action = w.rows("SELECT id, action, target_type, target_id, reason FROM moderation_action")
    assert len(action) == 1 and action[0][1:] == ("REMOVE", "CHALLENGE", UUID(chid), "It breaks the house rules.")
    assert w.scalar("SELECT moderation_action_id FROM hidden_content WHERE target_id = %s", chid) == action[0][0]
    body = parse_canonical_value(bytes(w.scalar("SELECT payload FROM log_entry WHERE source_id = %s", action[0][0])))
    assert isinstance(body, dict)
    assert (body["target_type"], body["action"], body["target_id"], body["reason_code"]) == (
        "CHALLENGE", "REMOVE", chid, "STAFF_REMOVAL")  # fmt: skip
    assert set(body) == {"case_id", "target_type", "target_id", "action", "reason_code"}  # no actor, no reporter
    # D108: the commitments recomputed independently with the MODERATION_ACTION entry as the deciding entry
    settled = verify_challenge_commitments(w, p.cid, chid, "MODERATION_ACTION", action[0][0])
    assert (settled["outcome"], settled["decided_by"], settled["void_cause"], settled["decision"]) == (
        "CANCELLED", "NONE", "MODERATION_REMOVED", None)  # fmt: skip
    assert (settled["payout_proposer"], settled["payout_opponent"]) == (str(pay_p), str(pay_o))
    # both parties' refund receipts
    got = {(r["user_id"], r["source_id"]) for r in receipts_of(w, chid)}
    assert {
        (p.proposer.user_id, receipt_source(chid, "settled")),
        (p.opponent.user_id, receipt_source(chid, "settled")),
    } <= got
    # a dispute closes without a verdict; the audit event names the staff account, not a participant
    if state.startswith("DISPUTED"):
        assert w.rows("SELECT status FROM dispute WHERE challenge_id = %s", chid) == [("DECIDED",)]
        assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    audit = w.rows(
        "SELECT actor_kind, action, target_type, target_id, reason FROM audit_event ORDER BY seq DESC LIMIT 1"
    )
    assert audit == [("STAFF", "STAFF_CHALLENGE_REMOVED", "challenge", UUID(chid), "It breaks the house rules.")]


def test_removal_masks_the_content_in_every_view_and_a_second_removal_is_refused(b8world: World) -> None:
    w = b8world
    p, s, _dispute = disputed_no_arbiter(w)
    before = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert before["claim"] and before["dispute"]["reason"] and "removed" not in before
    staff = staff_member(w)
    assert remove_challenge(staff, s.chid).status_code == 200
    for m in (p.proposer, p.opponent, p.third, p.owner):
        v = m.get(f"/api/v1/challenges/{s.chid}").json()["data"]
        assert v["removed"] is True and v["claim"] == v["yes_criteria"] == v["source"] == ""
        assert v["dispute"]["reason"] == "" and v["dispute"]["evidence"] == [] and v["proposal"]["evidence"] == []
        assert v["status"] == "SETTLED" and v["settlement_summary"]["void_cause"] == "MODERATION_REMOVED"
        assert v["actions"] == []
    listed = p.owner.get(f"/api/v1/communities/{p.cid}/challenges", view="ENDED").json()["data"]
    assert [x["claim"] for x in listed] == [""]
    problem(remove_challenge(staff, s.chid), 409, "INVALID_STATE")  # already removed; nothing written twice
    assert w.scalar("SELECT count(*) FROM moderation_action") == 1
    settlement = p.proposer.get(f"/api/v1/challenges/{s.chid}/settlement").json()["data"]
    assert settlement["deciding_entry"]["entry_type"] == "MODERATION_ACTION"
    assert [line["payout"] for line in settlement["lines"]] == [str(A_M), str(F)]


@pytest.mark.parametrize("how", ["EXPIRED", "SETTLED"])
def test_an_ended_challenge_is_only_hidden(b8world: World, how: str) -> None:
    w = b8world
    p = pair(w)
    if how == "EXPIRED":
        chid = _open(w, p)
        w.advance_clock(3600 + 1)
        assert w.run_worker() == 1
        escrow_rows = 0
    else:
        chid = closed(p, a=A, c=C, f=F).chid
        assert propose(p.proposer, chid, "YES").status_code == 200
        w.advance_clock(86400 + 1)
        assert w.run_worker() == 1
        escrow_rows = 1
    postings = ledger(w, chid)
    staff = staff_member(w)
    resp = remove_challenge(staff, chid)
    assert resp.status_code == 200, resp.text
    assert ledger(w, chid) == postings  # no money moves
    assert w.rows("SELECT action FROM moderation_action") == [("HIDE",)]
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", chid) == escrow_rows
    assert p.proposer.get(f"/api/v1/challenges/{chid}").json()["data"]["removed"] is True
    problem(remove_challenge(staff, chid), 409, "INVALID_STATE")


def test_a_pending_time_transition_runs_before_the_removal_and_the_removal_then_only_hides(b8world: World) -> None:
    """The request's ``advance`` comes first (races §3.8): an OPEN challenge past its accept deadline is expired by the
    removal's own transaction, so the removal finds it ended and hides it without a second release."""
    w = b8world
    p = pair(w)
    chid = _open(w, p)
    w.advance_clock(3600 + 1)  # accept_deadline passed; the worker has not run
    resp = remove_challenge(staff_member(w), chid)
    assert resp.status_code == 200
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "EXPIRED"
    assert [k for k, _ in ledger(w, chid)].count("CHALLENGE_RELEASE") == 1
    assert w.rows("SELECT action FROM moderation_action") == [("HIDE",)]


def test_removal_is_refused_under_settlement_frozen_and_runs_after_the_lift(b8world: World) -> None:
    w = b8world
    p = pair(w)
    chid = _accepted(w, p)
    staff = staff_member(w)
    freeze_settlement(w)
    problem(remove_challenge(staff, chid), 503, "SETTLEMENT_FROZEN")
    assert (
        w.scalar("SELECT count(*) FROM moderation_action") == 0 and w.scalar("SELECT count(*) FROM hidden_content") == 0
    )
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "ACCEPTED"
    lift_settlement(w)
    assert remove_challenge(staff, chid).status_code == 200
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_an_open_challenge_removal_under_freeze_is_also_refused(b8world: World) -> None:
    w = b8world
    p = pair(w)
    chid = _open(w, p)
    freeze_settlement(w)
    problem(remove_challenge(staff_member(w), chid), 503, "SETTLEMENT_FROZEN")
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "OPEN"


def test_staff_rules_404_for_members_step_up_and_unknown_ids(b8world: World) -> None:
    w = b8world
    p = pair(w)
    chid = _accepted(w, p)
    for m in (p.proposer, p.owner):
        assert remove_challenge(m, chid).status_code == 404  # route hiding: members never see the staff route
    staff = staff_member(w)
    assert remove_challenge(staff, "00000000-0000-7000-8000-000000000009").status_code == 404
    assert staff.post(f"/api/v1/staff/challenges/{chid}/removal", {}).status_code == 400  # a reason is required
    assert staff.post(f"/api/v1/staff/challenges/{chid}/removal", {"reason": ""}).status_code == 400
    assert staff.post(f"/api/v1/staff/challenges/{chid}/removal", {"reason": "x", "winner": "p"}).status_code == 400
    w.advance_clock(6 * 60)  # the step-up (5 minutes) has lapsed
    problem(remove_challenge(staff, chid), 403, "STEP_UP_REQUIRED")
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "ACCEPTED"


def test_idempotent_replay_returns_the_same_answer_and_settles_once(b8world: World) -> None:
    w = b8world
    p = pair(w)
    chid = _accepted(w, p)
    staff = staff_member(w)
    key = "3f0a1d1c-8f0e-4a55-9a41-52f4a3b0a200"
    first = (
        remove_challenge(staff, chid, key=key)
        if False
        else staff.post(f"/api/v1/staff/challenges/{chid}/removal", {"reason": "Rules."}, key=key)
    )
    again = staff.post(f"/api/v1/staff/challenges/{chid}/removal", {"reason": "Rules."}, key=key)
    assert first.status_code == again.status_code == 200
    assert again.headers.get("Idempotent-Replayed") == "true" and again.json() == first.json()
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", chid) == 1
    assert [k for k, _ in ledger(w, chid)].count("REFUND") == 1
    assert w.scalar("SELECT count(*) FROM moderation_action") == 1


def test_a_report_id_must_name_a_report_of_this_challenge(b8world: World) -> None:
    w = b8world
    p = pair(w)
    chid = _accepted(w, p)
    resp = remove_challenge(staff_member(w), chid, report_id="00000000-0000-7000-8000-0000000000aa")
    assert resp.status_code == 400 and resp.json()["errors"][0]["pointer"] == "/report_id"
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "ACCEPTED"


def test_after_removal_nobody_can_act_on_the_challenge(b8world: World) -> None:
    w = b8world
    p, _s, _d = disputed(w)
    chid = str(w.scalar("SELECT id FROM challenge"))
    assert remove_challenge(staff_member(w), chid).status_code == 200
    problem(decide(p.third, chid, "CHANGE", outcome="NO"), 409, "INVALID_STATE")
    assert p.opponent.post(f"/api/v1/challenges/{chid}/confirmation").status_code == 409
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
