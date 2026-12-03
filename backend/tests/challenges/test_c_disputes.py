"""Stream C: H12 disagreement and H14 arbiter decision through the real operations (M1.7 integration contracts §3.2,
§3.3, §7, §8; test catalogue T-DB H12/H14/H15). Expected figures are computed in the test, never with production
arithmetic: the reference case is CH-E02 (a = 1 000 000, c = 600 000, F = 250 000 → A = 416 666, pot 666 666)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest
from yapbet_canonical import build_record, parse_canonical_value, record_hash

from tests.challenges.c_support import (
    DECISION_REASON,
    REASON,
    c_world,  # noqa: F401 - the fixture ``world`` of stream C
    decide,
    disagree,
    disputed,
    name_arbiter,
    outsider,
    staff_member,
)
from tests.challenges.support import (
    accepted,
    advance_to,
    closed,
    freeze_settlement,
    lift_settlement,
    pair,
    propose,
    settled_row,
    status,
    verify_commitments,
)
from tests.markets.world import DAY, World, code
from yapbet.failpoints import configure
from yapbet.resolution.common import fmt

pytestmark = pytest.mark.db

HOUR = 3600
A_MATCHED = 1_000_000 * 250_000 // 600_000  # independent reference: floor(a·F/c)
POT = A_MATCHED + 250_000


def _payload(w: World, cid: UUID, entry_type: str, source: Any) -> tuple[dict[str, Any], int]:
    rows = w.rows(
        "SELECT payload, idx FROM log_entry WHERE community_id = %s AND entry_type = %s AND source_id = %s",
        cid,
        entry_type,
        source,
    )
    assert len(rows) == 1
    value = parse_canonical_value(bytes(rows[0][0]))
    assert isinstance(value, dict)
    return value, int(rows[0][1])


def test_reference_figures_are_the_independent_ones() -> None:
    assert (A_MATCHED, POT) == (416_666, 666_666)


# --- H12 --------------------------------------------------------------------------------------------------------------


def test_h12_without_an_arbiter_opens_a_48_hour_agreement_window_and_keeps_the_reason_out_of_the_log(
    world: World,
) -> None:
    w = world
    p, s, dispute = disputed(w, arbiter=False)
    assert status(w, s.chid) == "DISPUTED"
    row = w.rows(
        """SELECT status, decider_step, decider_user_id, decider_deadline, agreement_deadline, opened_at - %s,
                  agreement_deadline - opened_at FROM dispute WHERE id = %s""",
        w.scalar("SELECT t FROM resolution WHERE challenge_id = %s", s.chid),
        dispute,
    )[0]
    assert row[:5] == (
        "OPEN",
        None,
        None,
        None,
        w.scalar("SELECT agreement_deadline FROM dispute WHERE id = %s", dispute),
    )
    assert row[6] == timedelta(hours=48)
    assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", s.chid) == row[4]
    payload, idx = _payload(w, p.cid, "CHALLENGE_DISPUTED", dispute)
    assert payload == {
        "challenge_id": s.chid,
        "disputed_by": w.cmid(p.cid, p.opponent),
        "claim_hash": payload["claim_hash"],
        "decider": None,
        "agreement_deadline": fmt(row[4]),
    }
    # the claim hash is the record hash of the salted CLAIM descriptor; the text is not in the log
    claim = w.rows("SELECT claim_salt, t, reason, criterion FROM dispute_claim WHERE dispute_id = %s", dispute)[0]
    descriptor = build_record(
        "yapbet.evidence/1",
        community_id=str(p.cid),
        item_type="CHALLENGE",
        item_id=s.chid,
        kind="CLAIM",
        content_sha256=hashlib.sha256(REASON.encode()).hexdigest(),
        media_type=None,
        added_by=w.cmid(p.cid, p.opponent),
        added_at=fmt(claim[1]),
        salt=bytes(claim[0]).hex(),
    )
    assert payload["claim_hash"] == record_hash(descriptor).hex()
    assert claim[2] == REASON and claim[3] == "OUTCOME_DISAGREEMENT"
    raw = w.scalar("SELECT payload FROM log_entry WHERE community_id = %s AND idx = %s", p.cid, idx)
    assert REASON.encode() not in bytes(raw)
    # nothing moved: the escrow still holds A + F and no settlement exists
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid) == 0
    assert w.postings(challenge_id=UUID(s.chid))[-1][0] == "CHALLENGE_RELEASE"


def test_h12_with_an_accepted_arbiter_names_the_arbiter_and_a_72_hour_deadline(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    row = w.rows(
        """SELECT status, decider_step, decider_user_id, decider_deadline - opened_at, agreement_deadline
             FROM dispute WHERE id = %s""",
        dispute,
    )[0]
    assert row == ("OPEN", "ARBITER", p.third.user_id, timedelta(hours=72), None)
    assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", s.chid) == w.scalar(
        "SELECT decider_deadline FROM dispute WHERE id = %s", dispute
    )
    payload, _ = _payload(w, p.cid, "CHALLENGE_DISPUTED", dispute)
    assert payload["decider"] == w.cmid(p.cid, p.third) and payload["agreement_deadline"] is None


@pytest.mark.parametrize("accepted_flag", [False, None])
def test_h12_an_arbiter_who_was_not_accepted_does_not_decide(world: World, accepted_flag: bool | None) -> None:
    """``accept_arbiter = false`` (or an arbiter never asked) means no arbiter: the 48 h agreement window applies."""
    w = world
    p, s, dispute = disputed(w, accepted=accepted_flag)
    assert w.scalar("SELECT decider_user_id FROM dispute WHERE id = %s", dispute) is None
    assert w.scalar("SELECT agreement_deadline - opened_at FROM dispute WHERE id = %s", dispute) == timedelta(hours=48)
    assert code(decide(p.third, s.chid)) == "NOT_PARTICIPANT"


def test_h12_receipt_view_and_actions(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    receipt = w.rows("SELECT user_id, convert_from(body, 'UTF8') FROM receipt WHERE source_id = %s", dispute)
    assert [r[0] for r in receipt] == [p.opponent.user_id]  # §7.2: the disagreeing party, source = dispute.id
    assert REASON not in receipt[0][1]
    view = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["status"] == "DISPUTED" and view["proposal"]["response"] == "DISAGREED"
    assert view["actions"] == []  # the disagreeing party has nothing left to do
    assert p.proposer.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == []
    assert p.third.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == ["DECIDE"]
    assert p.owner.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == []


def test_h12_refusals(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=1_000_000, c=600_000, f=250_000)
    name_arbiter(w, s.chid, p.third)
    assert code(disagree(p.opponent, s.chid)) == "INVALID_STATE"  # nothing proposed yet
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert code(disagree(p.proposer, s.chid)) == "FORBIDDEN"  # the proposer cannot disagree with their own proposal
    assert code(disagree(p.third, s.chid)) == "NOT_PARTICIPANT"  # the arbiter is not a party
    assert code(disagree(p.owner, s.chid)) == "NOT_PARTICIPANT"  # a member who is not a party
    assert disagree(outsider(w), s.chid).status_code == 404
    assert disagree(staff_member(w), s.chid).status_code == 404
    assert disagree(p.opponent, str(uuid4())).status_code == 404
    assert status(w, s.chid) == "PROPOSED" and w.scalar("SELECT count(*) FROM dispute") == 0
    ok = disagree(p.opponent, s.chid)
    assert ok.status_code == 200 and ok.json()["data"]["status"] == "DISPUTED"
    # a second disagreement (new key) and a confirmation after it: the first lock won
    assert code(disagree(p.opponent, s.chid)) == "INVALID_STATE"
    assert code(p.opponent.post(f"/api/v1/challenges/{s.chid}/confirmation")) == "INVALID_STATE"
    assert w.scalar("SELECT count(*) FROM dispute") == 1


def test_h12_validation(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "NO").status_code == 200

    def bad(body: Any, expected: str = "VALIDATION_FAILED", status_code: int = 400) -> None:
        r = p.opponent.post(f"/api/v1/challenges/{s.chid}/disagreement", body)
        assert (r.status_code, code(r)) == (status_code, expected), r.text

    bad({})
    bad({"reason": ""})
    bad({"reason": "x" * 2001})
    bad({"reason": "ok", "unknown": 1})
    bad({"reason": "ok", "evidence": [{"kind": "LINK", "url": "https://x.example"}] * 11})
    bad({"reason": "ok", "evidence": [{"kind": "IMAGE"}]})
    bad({"reason": "ok", "evidence": [{"kind": "LINK", "url": "ftp://x"}]})
    bad({"reason": "write to me: someone@example.com"}, "PROHIBITED_TOPIC", 422)
    bad(
        {"reason": "ok", "evidence": [{"kind": "NOTE", "text": "call me at +7 912 345-67-89"}]}, "PROHIBITED_TOPIC", 422
    )
    assert status(w, s.chid) == "PROPOSED" and w.scalar("SELECT count(*) FROM dispute_claim") == 0
    ok = disagree(
        p.opponent,
        s.chid,
        "x" * 2000,
        evidence=[{"kind": "LINK", "url": "https://src.example/a"}, {"kind": "NOTE", "text": "see the log"}],
    )
    assert ok.status_code == 200
    ev = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]["evidence"]
    assert [(e["kind"], e["attached_to"]) for e in ev] == [
        ("LINK", "CHALLENGE_DISAGREEMENT"),
        ("NOTE", "CHALLENGE_DISAGREEMENT"),
    ]


def test_h12_window_boundary_and_the_late_disagreement(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    window_end = w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", s.chid)
    advance_to(w, window_end, -30)
    assert disagree(p.opponent, s.chid).status_code == 200  # t < window_ends_at


def test_h12_after_the_window_is_refused_and_h11_applies_first(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    w.advance_clock(DAY + 30)
    late = disagree(p.opponent, s.chid)
    assert (late.status_code, code(late)) == (409, "DISPUTE_WINDOW_CLOSED")
    assert status(w, s.chid) == "SETTLED" and settled_row(w, s.chid)["reason"] == "WINNER"
    assert w.scalar("SELECT count(*) FROM dispute") == 0


def test_h12_after_the_window_while_settlement_is_frozen_is_still_refused(world: World) -> None:
    """The deadline passed: only the settling step waits for the lift, the disagreement stays refused (§3.3)."""
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    freeze_settlement(w)
    w.advance_clock(DAY + 30)
    late = disagree(p.opponent, s.chid)
    assert (late.status_code, code(late)) == (409, "DISPUTE_WINDOW_CLOSED")
    assert status(w, s.chid) == "PROPOSED" and w.scalar("SELECT count(*) FROM dispute") == 0
    view = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["actions"] == []  # a frozen wait: "waiting for the settlement to be processed"
    lift_settlement(w)
    assert w.run_worker() == 1 and status(w, s.chid) == "SETTLED"


def test_h12_continues_while_settlement_is_frozen_and_moves_no_yap(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    freeze_settlement(w)
    before = w.postings(challenge_id=UUID(s.chid))
    assert disagree(p.opponent, s.chid).status_code == 200
    assert w.postings(challenge_id=UUID(s.chid)) == before


def test_h12_is_idempotent_per_key(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    key = uuid4()
    first = disagree(p.opponent, s.chid, key=key)
    again = disagree(p.opponent, s.chid, key=key)
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true"
    assert again.json()["data"] == first.json()["data"]
    assert w.scalar("SELECT count(*) FROM dispute") == 1
    reused = disagree(p.opponent, s.chid, "another reason", key=key)
    assert (reused.status_code, code(reused)) == (422, "IDEMPOTENCY_KEY_REUSED")


# --- H14 --------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("proposed", "decision", "outcome", "final", "posting"),
    [
        ("YES", "CONFIRM", None, "YES", ("SETTLEMENT", {"escrow": -POT, "Bob": POT})),
        ("YES", "CHANGE", "NO", "NO", ("SETTLEMENT", {"escrow": -POT, "Carol": POT})),
        ("NO", "CHANGE", "YES", "YES", ("SETTLEMENT", {"escrow": -POT, "Bob": POT})),
        ("NO", "CONFIRM", None, "NO", ("SETTLEMENT", {"escrow": -POT, "Carol": POT})),
        ("YES", "INVALID", None, "INVALID", ("REFUND", {"escrow": -POT, "Bob": A_MATCHED, "Carol": 250_000})),
        ("NO", "INVALID", None, "INVALID", ("REFUND", {"escrow": -POT, "Bob": A_MATCHED, "Carol": 250_000})),
    ],
)
def test_h14_the_arbiter_settles_with_exact_payouts_and_recomputable_commitments(  # noqa: PLR0917
    world: World, proposed: str, decision: str, outcome: str | None, final: str, posting: tuple[str, dict[str, int]]
) -> None:
    w = world
    p, s, dispute = disputed(w, proposed=proposed, proposer_disputes=proposed == "NO")
    # Bob is the proposer's side YES; with proposed NO the opponent (Carol) proposed and Bob disagreed
    bob_before, carol_before = w.balance(p.proposer), w.balance(p.opponent)
    resp = decide(p.third, s.chid, decision, outcome=outcome)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "SETTLED"
    assert w.postings(challenge_id=UUID(s.chid))[-1] == posting
    pot_to = posting[1]
    assert w.balance(p.proposer) - bob_before == pot_to.get("Bob", 0)
    assert w.balance(p.opponent) - carol_before == pot_to.get("Carol", 0)
    row = settled_row(w, s.chid)
    assert (row["outcome"], row["dispute_id"], row["scored"]) == (final, dispute, False)
    assert (row["kind"], row["reason"], row["void_cause"]) == (
        ("EVENT_VOID", "INVALID", None) if final == "INVALID" else ("WINNER", "WINNER", None)
    )
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert settled["decided_by"] == "ARBITER" and settled["decision"] == decision and settled["outcome"] == final
    assert settled["void_cause"] is None
    assert (settled["payout_proposer"], settled["payout_opponent"]) == (
        str(pot_to.get("Bob", A_MATCHED if final == "INVALID" else 0)),
        str(pot_to.get("Carol", 250_000 if final == "INVALID" else 0)),
    )
    verdict = w.rows(
        "SELECT decided_by_user_id, decision, outcome, reason FROM dispute_verdict WHERE dispute_id = %s", dispute
    )
    assert verdict == [(p.third.user_id, decision, final, DECISION_REASON)]
    assert w.scalar("SELECT status FROM dispute WHERE id = %s", dispute) == "DECIDED"
    assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", s.chid) is None
    assert w.run_worker() == 0
    # receipts of §7.2: the arbiter's decision and both parties' settlement, none with a reason
    receipts = w.rows("SELECT user_id FROM receipt WHERE community_id = %s AND body IS NOT NULL", p.cid)
    users = [r[0] for r in receipts]
    assert users.count(p.third.user_id) == 1
    for party in (p.proposer, p.opponent):
        view = party.get(f"/api/v1/challenges/{s.chid}").json()["data"]
        assert view["dispute"]["decision"] == {
            "decision": decision,
            "outcome": final,
            "decided_at": view["dispute"]["decision"]["decided_at"],
            "decided_by_kind": "ARBITER",
            "decided_by": view["dispute"]["decider"],
            "reason": DECISION_REASON,
        }
        assert view["actions"] == []
    summary = p.proposer.get(f"/api/v1/challenges/{s.chid}/settlement").json()["data"]
    assert summary["state"] == "SETTLED"


def test_h14_decision_receipts_follow_section_7_2(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    assert decide(p.third, s.chid, "CONFIRM").status_code == 200
    by_user = {(r[0], r[1]) for r in w.rows("SELECT user_id, source_id FROM receipt WHERE community_id = %s", p.cid)}
    assert (p.third.user_id, uuid5(UUID(s.chid), "decide")) in by_user
    assert (p.proposer.user_id, uuid5(UUID(s.chid), "settled")) in by_user
    assert (p.opponent.user_id, uuid5(UUID(s.chid), "settled")) in by_user
    assert (p.opponent.user_id, dispute) in by_user  # the disagreement's receipt (H12)
    bodies = w.rows("SELECT convert_from(body, 'UTF8') FROM receipt WHERE community_id = %s", p.cid)
    assert not any(REASON in b[0] or DECISION_REASON in b[0] for b in bodies)


def test_h14_proposed_invalid_can_be_changed_or_invalidated_but_not_confirmed(world: World) -> None:
    w = world
    p, s, dispute = disputed(w, proposed="INVALID")
    r = decide(p.third, s.chid, "CONFIRM")
    assert (r.status_code, code(r)) == (400, "VALIDATION_FAILED") and r.json()["errors"][0]["pointer"] == "/decision"
    assert status(w, s.chid) == "DISPUTED"
    assert decide(p.third, s.chid, "CHANGE", outcome="NO").status_code == 200
    assert settled_row(w, s.chid)["outcome"] == "NO"
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)


def test_h14_validation(world: World) -> None:
    w = world
    p, s, _ = disputed(w)

    def bad(body: Any, pointer: str | None = None) -> None:
        r = p.third.post(f"/api/v1/challenges/{s.chid}/decision", body)
        assert (r.status_code, code(r)) == (400, "VALIDATION_FAILED"), r.text
        if pointer:
            assert r.json()["errors"][0]["pointer"] == pointer

    bad({"decision": "CHANGE", "reason": "r"}, "/outcome")  # CHANGE needs an outcome
    bad({"decision": "CHANGE", "outcome": "YES", "reason": "r"}, "/outcome")  # the proposed outcome is YES
    bad({"decision": "CHANGE", "outcome": "INVALID", "reason": "r"}, "/outcome")  # use decision INVALID
    bad({"decision": "CONFIRM", "outcome": "NO", "reason": "r"}, "/outcome")
    bad({"decision": "INVALID", "outcome": "INVALID", "reason": "r"}, "/outcome")
    bad({"decision": "MAYBE", "reason": "r"})
    bad({"decision": "CONFIRM", "reason": ""})
    bad({"decision": "CONFIRM", "reason": "x" * 2001})
    bad({"decision": "CONFIRM"})
    bad({"decision": "CONFIRM", "reason": "r", "extra": 1})
    pii = p.third.post(
        f"/api/v1/challenges/{s.chid}/decision", {"decision": "CONFIRM", "reason": "mail someone@example.com"}
    )
    assert (pii.status_code, code(pii)) == (422, "PROHIBITED_TOPIC")
    assert status(w, s.chid) == "DISPUTED" and w.scalar("SELECT count(*) FROM dispute_verdict") == 0


def test_h14_only_the_accepted_arbiter_decides(world: World) -> None:
    w = world
    p, s, _ = disputed(w)
    assert code(decide(p.proposer, s.chid)) == "NOT_PARTICIPANT"
    assert code(decide(p.opponent, s.chid)) == "NOT_PARTICIPANT"
    assert code(decide(p.owner, s.chid)) == "NOT_PARTICIPANT"
    assert decide(outsider(w), s.chid).status_code == 404
    assert decide(staff_member(w), s.chid).status_code == 404
    assert decide(p.third, str(uuid4())).status_code == 404
    assert status(w, s.chid) == "DISPUTED"
    assert decide(p.third, s.chid).status_code == 200


def test_h14_the_arbiter_of_another_challenge_cannot_decide(world: World) -> None:
    w = world
    p, s, _ = disputed(w)
    # owner is the arbiter of a second challenge of the same community
    s2 = closed(p, a=300_000, c=300_000, f=300_000)
    name_arbiter(w, s2.chid, p.owner)
    assert propose(p.proposer, s2.chid, "YES").status_code == 200
    assert disagree(p.opponent, s2.chid).status_code == 200
    assert code(decide(p.owner, s.chid)) == "NOT_PARTICIPANT"  # the arbiter of s2 on s
    assert code(decide(p.third, s2.chid)) == "NOT_PARTICIPANT"  # and the arbiter of s on s2
    assert decide(p.owner, s2.chid).status_code == 200


def test_h14_wrong_state(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    name_arbiter(w, s.chid, p.third)
    assert code(decide(p.third, s.chid)) == "NOT_PARTICIPANT"  # no dispute: nobody is the decider yet
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert code(decide(p.third, s.chid)) == "NOT_PARTICIPANT"
    assert disagree(p.opponent, s.chid).status_code == 200
    assert decide(p.third, s.chid).status_code == 200
    again = decide(p.third, s.chid)  # decided: a new request (new key) is a wrong state
    assert (again.status_code, code(again)) == (409, "INVALID_STATE")


def test_h14_is_idempotent_per_key(world: World) -> None:
    w = world
    p, s, _ = disputed(w)
    key = uuid4()
    first = decide(p.third, s.chid, "CHANGE", outcome="NO", key=key)
    again = decide(p.third, s.chid, "CHANGE", outcome="NO", key=key)
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true"
    assert again.json()["data"] == first.json()["data"]
    assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'SETTLEMENT'", s.chid) == 1
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 1
    different = decide(p.third, s.chid, "INVALID", key=key)
    assert (different.status_code, code(different)) == (422, "IDEMPOTENCY_KEY_REUSED")


def test_h14_deadline_boundary_and_the_h15_void_applied_by_the_request(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE id = %s", dispute)
    advance_to(w, deadline, -30)
    ok = decide(p.third, s.chid, "CONFIRM")  # t < decider_deadline: accepted
    assert ok.status_code == 200 and status(w, s.chid) == "SETTLED"
    # a second challenge, decided after the deadline: H15 applies first, the decision is DISPUTE_WINDOW_CLOSED
    p2, s2, dispute2 = disputed(w)
    deadline2 = w.scalar("SELECT decider_deadline FROM dispute WHERE id = %s", dispute2)
    advance_to(w, deadline2, 30)
    late = decide(p2.third, s2.chid, "CONFIRM")
    assert (late.status_code, code(late)) == (409, "DISPUTE_WINDOW_CLOSED")
    assert status(w, s2.chid) == "SETTLED"
    row = settled_row(w, s2.chid)
    assert (row["outcome"], row["void_cause"], row["kind"]) == ("CANCELLED", "CHALLENGE_NO_AGREEMENT", "EVENT_VOID")
    settled = verify_commitments(w, p2.cid, s2.chid, "CHALLENGE_DISPUTED", dispute2)
    assert (settled["decided_by"], settled["decision"]) == ("NONE", None)
    assert w.scalar("SELECT count(*) FROM dispute_verdict WHERE dispute_id = %s", dispute2) == 0
    assert w.postings(challenge_id=UUID(s2.chid))[-1] == (
        "REFUND",
        {"escrow": -POT, "Bob": A_MATCHED, "Carol": 250_000},
    )
    again = decide(p2.third, s2.chid, "CONFIRM")  # settled by H15: a later decision is DISPUTE_WINDOW_CLOSED too
    assert (again.status_code, code(again)) == (409, "DISPUTE_WINDOW_CLOSED")


def test_h14_while_settlement_is_frozen_is_refused_commits_nothing_and_succeeds_after_the_lift(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    freeze_settlement(w)
    key = uuid4()
    r = decide(p.third, s.chid, "CHANGE", outcome="NO", key=key)
    assert (r.status_code, code(r)) == (503, "SETTLEMENT_FROZEN")
    assert status(w, s.chid) == "DISPUTED"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0 and w.scalar("SELECT count(*) FROM settlement") == 0
    assert w.scalar("SELECT status FROM dispute WHERE id = %s", dispute) == "OPEN"
    view = p.third.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["actions"] == []  # DECIDE is omitted while settlement_frozen
    lift_settlement(w)
    ok = decide(p.third, s.chid, "CHANGE", outcome="NO", key=key)  # the same key may be retried: nothing was stored
    assert ok.status_code == 200 and settled_row(w, s.chid)["outcome"] == "NO"
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)


def test_a_freeze_that_outlasts_the_decider_deadline_ends_as_an_h15_void_after_the_lift(world: World) -> None:
    """Contracts §3.3, §11 O3: the late decision is DISPUTE_WINDOW_CLOSED also while frozen, the void waits and settles
    unchanged after the lift."""
    w = world
    p, s, dispute = disputed(w)
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE id = %s", dispute)
    freeze_settlement(w)
    advance_to(w, deadline, 30)
    late = decide(p.third, s.chid, "CONFIRM")
    assert (late.status_code, code(late)) == (409, "DISPUTE_WINDOW_CLOSED")
    assert status(w, s.chid) == "DISPUTED" and w.run_worker() == 0
    assert p.third.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == []
    lift_settlement(w)
    assert w.run_worker() == 1
    row = settled_row(w, s.chid)
    assert (row["outcome"], row["void_cause"]) == ("CANCELLED", "CHALLENGE_NO_AGREEMENT")
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)


def test_an_arbiter_who_left_the_community_cannot_decide_and_the_dispute_voids(world: World) -> None:
    w = world
    p, s, dispute = disputed(w)
    with w.db.owner() as conn:
        conn.execute(
            "UPDATE yapbet.membership SET status = 'LEFT', left_at = clock_timestamp() WHERE community_id = %s"
            " AND user_id = %s",
            (p.cid, p.third.user_id),
        )
    assert decide(p.third, s.chid).status_code == 404  # not an active member any more
    assert status(w, s.chid) == "DISPUTED"
    w.advance_clock(72 * HOUR + 30)
    assert w.run_worker() == 1
    assert settled_row(w, s.chid)["void_cause"] == "CHALLENGE_NO_AGREEMENT"
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)


def test_a_failure_inside_the_decision_commits_nothing(world: World) -> None:
    """The verdict row, the settlement and the log entry are one transaction (§5.3 failpoint in the decision)."""
    w = world
    p, s, dispute = disputed(w)
    configure("challenge.decide.before_settle=raise", enabled=True)
    try:
        r = decide(p.third, s.chid, "CONFIRM")
    finally:
        configure("", enabled=True)
    assert r.status_code == 500
    assert status(w, s.chid) == "DISPUTED"
    assert (
        w.scalar("SELECT count(*) FROM dispute_verdict") == 0
        and w.scalar("SELECT status FROM dispute WHERE id = %s", dispute) == "OPEN"
    )
    assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'SETTLEMENT'", s.chid) == 0
    assert decide(p.third, s.chid, "CONFIRM").status_code == 200


# --- H15 end to end through the real operations ----------------------------------------------------------------------


def test_h15_without_an_arbiter_end_to_end(world: World) -> None:
    """CH-E10: a = c = F = 300 000, no arbiter: the disagreement opens 48 h, then an event void with both stakes back."""
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.opponent, s.chid, "NO").status_code == 200
    assert disagree(p.proposer, s.chid).status_code == 200
    dispute = UUID(str(w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", s.chid)))
    agreement = w.scalar("SELECT agreement_deadline FROM dispute WHERE id = %s", dispute)
    advance_to(w, agreement, -30)
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"
    assert p.proposer.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]["decider_source"] == "NONE_YET"
    advance_to(w, agreement, 30)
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
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert settled["decided_by"] == "NONE" and settled["decision"] is None
    assert w.scalar("SELECT status FROM dispute WHERE id = %s", dispute) == "DECIDED"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    view = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["dispute"]["decision"] is None and view["settlement_summary"]["void_cause"] == "CHALLENGE_NO_AGREEMENT"
    # a decision by someone, now: the challenge is settled
    assert code(decide(p.third, s.chid)) == "NOT_PARTICIPANT"


def test_h15_with_an_arbiter_end_to_end(world: World) -> None:
    """CH-E11 amounts (a = 300 000, c = 200 000, F = 100 000 → A = 150 000): the silent arbiter's 72 h end as a void."""
    w = world
    p, s, dispute = disputed(w, a=300_000, c=200_000, f_=100_000, proposed="NO")
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE id = %s", dispute)
    advance_to(w, deadline, -30)
    assert w.run_worker() == 0
    advance_to(w, deadline, 30)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid))[-1] == (
        "REFUND",
        {"escrow": -250_000, "Bob": 150_000, "Carol": 100_000},
    )
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert (settled["decided_by"], settled["void_cause"], settled["outcome"]) == (
        "NONE",
        "CHALLENGE_NO_AGREEMENT",
        "CANCELLED",
    )
    assert w.run_worker() == 0


def test_accepted_challenge_and_proposal_state_guards_for_the_dispute_operations(world: World) -> None:
    w = world
    p = pair(w)
    s = accepted(p, a=300_000, c=300_000, f=300_000)
    assert code(disagree(p.opponent, s.chid)) == "INVALID_STATE"
    assert code(decide(p.third, s.chid)) == "NOT_PARTICIPANT"
