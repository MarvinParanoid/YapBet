# ruff: noqa: F811
"""M1.8 stream B: H13 — the jointly selected decider (D115; contracts §3.9, §3.3, §3.6, §3.8). Every test on real
PostgreSQL 18; expected figures are computed here (CH-E02: a = 1 000 000, c = 600 000, F = 250 000 → A = 416 666)."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b8_support import (
    b8world,  # noqa: F401 - the fixture
    disputed_no_arbiter,
    nominate,
    verify_challenge_commitments,
)
from tests.challenges.b_support import at, ledger, problem, receipts_of
from tests.challenges.c_support import decide, held_challenge, outsider, start, wait_for_waiters
from tests.challenges.support import advance_to, closed, due, freeze_settlement, lift_settlement, pair, propose, status
from tests.markets.world import YAP, World

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
A_M = (A * F) // C  # independent: floor(a·F/c)
assert A_M == 416_666


def _dispute_row(w: World, dispute: UUID) -> tuple[Any, ...]:
    return w.rows(
        "SELECT status, decider_step, decider_user_id, decider_deadline, agreement_deadline FROM dispute WHERE id = %s",
        dispute,
    )[0]


def _assigned(w: World, p: Any, s: Any, nominee: Any) -> datetime:
    """Both parties name ``nominee``; returns the recorded time of the second nomination."""
    target = w.member_id(p.cid, nominee)
    assert nominate(p.proposer, s.chid, target).status_code == 200
    assert nominate(p.opponent, s.chid, target).status_code == 200
    t = w.scalar("SELECT max(t) FROM challenge_decider_nomination WHERE nominee_user_id = %s", nominee.user_id)
    assert isinstance(t, datetime)
    return t


def test_matching_nominations_assign_the_decider_and_the_nominee_decides(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    opened = w.scalar("SELECT opened_at FROM dispute WHERE id = %s", dispute)
    assert _dispute_row(w, dispute)[4] == opened + timedelta(hours=48)
    dave = w.member_id(p.cid, p.third)
    receipts_before = len(receipts_of(w, s.chid))
    first = nominate(p.proposer, s.chid, dave)
    assert first.status_code == 200, first.text
    view = first.json()["data"]
    assert view["dispute"]["decider_source"] == "NONE_YET" and view["dispute"]["decider"] is None
    assert [n["nominee"]["member_id"] for n in view["dispute"]["nominations"]] == [dave]
    assert view["dispute"]["other_party_nominated"] is False
    assert "NOMINATE_DECIDER" in view["actions"]
    assert _dispute_row(w, dispute)[2] is None  # one nomination assigns nothing
    second = nominate(p.opponent, s.chid, dave)
    assert second.status_code == 200, second.text
    t = w.scalar("SELECT t FROM challenge_decider_nomination WHERE by_user_id = %s", p.opponent.user_id)
    step, decider, deadline = _dispute_row(w, dispute)[1:4]
    assert (step, decider, deadline) == ("NOMINEE", p.third.user_id, t + timedelta(hours=72))
    assert due(w, s.chid) == deadline  # next_due_at follows
    view = second.json()["data"]
    assert view["dispute"]["decider_source"] == "JOINT_NOMINATION" and view["dispute"]["decider"]["member_id"] == dave
    assert view["dispute"]["decider_deadline"] == deadline.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert "NOMINATE_DECIDER" not in view["actions"] and "nominations" not in view["dispute"]
    assigned = w.rows("SELECT source_id FROM log_entry WHERE entry_type = 'CHALLENGE_DECIDER_ASSIGNED'")
    assert [UUID(str(r[0])) for r in assigned] == [dispute]
    assert len(receipts_of(w, s.chid)) == receipts_before  # nomination and assignment move no YAP: no receipt
    # the nominee is offered DECIDE and decides CHANGE to NO: the opponent takes A + F
    assert "DECIDE" in p.third.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"]
    done = decide(p.third, s.chid, "CHANGE", outcome="NO")
    assert done.status_code == 200, done.text
    assert status(w, s.chid) == "SETTLED"
    assert ledger(w, s.chid)[-1] == ("SETTLEMENT", {"escrow": -(A_M + F), "Carol": A_M + F})
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DECIDER_ASSIGNED", dispute)
    assert payload["decided_by"] == "DECIDER" and payload["decision"] == "CHANGE" and payload["void_cause"] is None
    assert (payload["payout_proposer"], payload["payout_opponent"]) == ("0", str(A_M + F))
    problem(nominate(p.proposer, s.chid, dave), 409, "INVALID_STATE")
    assert w.balance(p.proposer) + w.balance(p.opponent) == 200 * YAP


def test_latest_nomination_per_party_counts_and_a_repeat_records_nothing(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave, alice = w.member_id(p.cid, p.third), w.member_id(p.cid, p.owner)
    assert nominate(p.proposer, s.chid, dave).status_code == 200
    assert nominate(p.proposer, s.chid, dave).status_code == 200  # identical repeat: nothing recorded
    assert nominate(p.opponent, s.chid, alice).status_code == 200  # no match: Carol names someone else
    assert _dispute_row(w, dispute)[2] is None
    seen = p.proposer.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
    assert seen["other_party_nominated"] is True and [n["nominee"]["member_id"] for n in seen["nominations"]] == [dave]
    assert nominate(p.proposer, s.chid, alice).status_code == 200  # Bob changes his mind: his latest counts
    assert _dispute_row(w, dispute)[2] == p.owner.user_id
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination WHERE dispute_id = %s", dispute) == 3
    problem(nominate(p.opponent, s.chid, dave), 409, "INVALID_STATE")  # the decider stays
    assert _dispute_row(w, dispute)[2] == p.owner.user_id


def test_an_earlier_pair_is_replaced_not_stacked(b8world: World) -> None:
    """Bob and Carol both named Dave, but Carol's nomination had already moved on: only the latest rows match."""
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave, alice = w.member_id(p.cid, p.third), w.member_id(p.cid, p.owner)
    assert nominate(p.opponent, s.chid, dave).status_code == 200
    assert nominate(p.opponent, s.chid, alice).status_code == 200  # Carol replaces Dave by Alice
    assert nominate(p.proposer, s.chid, dave).status_code == 200  # Bob names Dave: Carol's latest is Alice
    assert _dispute_row(w, dispute)[2] is None
    assert nominate(p.proposer, s.chid, alice).status_code == 200
    assert _dispute_row(w, dispute)[2] == p.owner.user_id


def test_refusals_and_nominee_eligibility(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    outsider_ = outsider(w)
    # not a member of the community: the hiding 404; a member who is no party: NOT_PARTICIPANT
    problem(nominate(outsider_, s.chid, dave), 404, "NOT_FOUND")
    problem(nominate(p.third, s.chid, dave), 403, "NOT_PARTICIPANT")
    problem(nominate(p.owner, s.chid, dave), 403, "NOT_PARTICIPANT")
    # nominees that cannot decide: a party, an unknown id, a member id of another community, a non-member
    other = pair(w)  # a second community: its member ids name nothing here (T-SEC-21)
    for bad in (
        w.member_id(p.cid, p.proposer),
        w.member_id(p.cid, p.opponent),
        "00000000-0000-7000-8000-000000000001",
        w.member_id(other.cid, other.third),
    ):
        resp = nominate(p.proposer, s.chid, bad)
        assert resp.status_code == 400 and resp.json()["code"] == "VALIDATION_FAILED", resp.text
        assert resp.json()["errors"] == [
            {
                "pointer": "/nominee_member_id",
                "code": "NOT_ALLOWED",
                "message": "this member cannot decide this challenge",
            }
        ]
    # a member who left is no longer eligible
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = yb_now() WHERE community_id = %s AND user_id = %s",
        (p.cid, p.third.user_id),
    )
    resp = nominate(p.proposer, s.chid, dave)
    assert resp.status_code == 400 and resp.json()["errors"][0]["code"] == "NOT_ALLOWED"
    # body validation
    for raw in ({}, {"nominee_member_id": dave, "x": 1}, {"nominee_member_id": 5}, {"nominee_member_id": "nope"}):
        assert nominate(p.proposer, s.chid, "", raw=raw).status_code == 400
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination WHERE dispute_id = %s", dispute) == 0
    assert _dispute_row(w, dispute)[2] is None and status(w, s.chid) == "DISPUTED"


def test_a_nominee_who_left_before_the_match_cannot_be_assigned(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    assert nominate(p.proposer, s.chid, dave).status_code == 200
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = yb_now() WHERE community_id = %s AND user_id = %s",
        (p.cid, p.third.user_id),
    )
    resp = nominate(p.opponent, s.chid, dave)  # the matching nomination names a member who is gone
    assert resp.status_code == 400 and resp.json()["errors"][0]["code"] == "NOT_ALLOWED"
    assert _dispute_row(w, dispute)[2] is None


def test_states_without_a_nomination_right(b8world: World) -> None:
    w = b8world
    p = pair(w)
    dave = w.member_id(p.cid, p.third)
    s = closed(p, a=A, c=C, f=F)  # CLOSED: no dispute yet
    problem(nominate(p.proposer, s.chid, dave), 403, "NOT_PARTICIPANT")
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    problem(nominate(p.proposer, s.chid, dave), 403, "NOT_PARTICIPANT")  # PROPOSED: no dispute
    # an accepted arbiter decides: no nomination
    arb = closed(p, a=A, c=C, f=F, arbiter=p.third)
    assert propose(p.proposer, arb.chid, "YES").status_code == 200
    assert p.opponent.post(f"/api/v1/challenges/{arb.chid}/disagreement", {"reason": "No."}).status_code == 200
    problem(nominate(p.proposer, arb.chid, w.member_id(p.cid, p.owner)), 409, "INVALID_STATE")
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination") == 0


def test_an_arbiter_who_was_not_accepted_is_an_eligible_nominee(b8world: World) -> None:
    """The opponent did not accept the named arbiter: the dispute has no arbiter, and the parties may still choose the
    same member jointly; the decision is then a nominee's (``DECIDER``)."""
    w = b8world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F, arbiter=p.third, accept_arbiter=False)
    assert propose(p.proposer, s.chid, "NO").status_code == 200
    assert p.opponent.post(f"/api/v1/challenges/{s.chid}/disagreement", {"reason": "No."}).status_code == 200
    dispute = UUID(str(w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", s.chid)))
    assert _dispute_row(w, dispute)[4] is not None and _dispute_row(w, dispute)[2] is None
    _assigned(w, p, s, p.third)
    assert decide(p.third, s.chid, "CONFIRM").status_code == 200
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DECIDER_ASSIGNED", dispute)
    assert payload["decided_by"] == "DECIDER" and payload["decision"] == "CONFIRM"
    # the read model labels the nominee's decision DECIDER (not ARBITER) and still names the joint nomination
    view = p.proposer.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
    assert view["decision"]["decided_by_kind"] == "DECIDER" and view["decider_source"] == "JOINT_NOMINATION"
    # proposer_side YES? the challenge default proposer_side is the helper's: the payout follows the confirmed NO
    pay = (int(payload["payout_proposer"]), int(payload["payout_opponent"]))
    assert sorted(pay) == [0, A_M + F]


def test_no_agreement_voids_with_exact_refunds_and_the_dispute_deciding_entry(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    assert nominate(p.proposer, s.chid, dave).status_code == 200  # only one side: no agreement
    deadline = _dispute_row(w, dispute)[4]
    advance_to(w, deadline, -5)
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"
    advance_to(w, deadline, 1)
    assert w.run_worker() == 1
    assert ledger(w, s.chid)[-1] == ("REFUND", {"escrow": -(A_M + F), "Bob": A_M, "Carol": F})
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert (payload["decided_by"], payload["void_cause"]) == ("NONE", "CHALLENGE_NO_AGREEMENT")
    assert _dispute_row(w, dispute)[0] == "DECIDED"
    assert w.scalar("SELECT count(*) FROM dispute_verdict WHERE dispute_id = %s", dispute) == 0
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
    # the window is closed: a late nomination is refused and changes nothing
    problem(nominate(p.opponent, s.chid, dave), 409, "INVALID_STATE")
    assert w.run_worker() == 0


def test_a_silent_nominee_voids_and_the_nomination_entry_is_the_deciding_entry(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    t = _assigned(w, p, s, p.third)
    deadline = t + timedelta(hours=72)
    advance_to(w, deadline, -5)
    assert w.run_worker() == 0
    advance_to(w, deadline, 1)
    assert w.run_worker() == 1
    assert ledger(w, s.chid)[-1] == ("REFUND", {"escrow": -(A_M + F), "Bob": A_M, "Carol": F})
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DECIDER_ASSIGNED", dispute)
    assert (payload["decided_by"], payload["void_cause"], payload["decision"]) == (
        "NONE",
        "CHALLENGE_NO_AGREEMENT",
        None,
    )
    problem(decide(p.third, s.chid, "CONFIRM"), 409, "DISPUTE_WINDOW_CLOSED")
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_nomination_at_the_agreement_deadline_minus_a_microsecond_and_at_the_deadline(
    b8world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    deadline = _dispute_row(w, dispute)[4]
    assert nominate(p.proposer, s.chid, dave).status_code == 200
    at(deadline - timedelta(microseconds=1))(monkeypatch)
    ok = nominate(p.opponent, s.chid, dave)  # D − 1 µs: the matching nomination still assigns
    assert ok.status_code == 200, ok.text
    t = _dispute_row(w, dispute)
    assert t[2] == p.third.user_id and t[3] == deadline - timedelta(microseconds=1) + timedelta(hours=72)
    monkeypatch.undo()
    # twin dispute: the same second nomination at exactly D finds the void instead of an assignment
    w2 = pair(w)
    s2 = closed(w2, a=A, c=C, f=F)
    assert propose(w2.proposer, s2.chid, "YES").status_code == 200
    assert w2.opponent.post(f"/api/v1/challenges/{s2.chid}/disagreement", {"reason": "No."}).status_code == 200
    d2 = UUID(str(w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", s2.chid)))
    deadline2 = _dispute_row(w, d2)[4]
    dave2 = w.member_id(w2.cid, w2.third)
    assert nominate(w2.proposer, s2.chid, dave2).status_code == 200
    at(deadline2)(monkeypatch)
    problem(nominate(w2.opponent, s2.chid, dave2), 409, "INVALID_STATE")  # TIME-3: the void wins at D
    assert status(w, s2.chid) == "SETTLED" and _dispute_row(w, d2)[2] is None


def test_decision_at_the_decider_deadline_minus_a_microsecond_and_at_the_deadline(
    b8world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = b8world
    p, s, _dispute = disputed_no_arbiter(w)
    deadline = _assigned(w, p, s, p.third) + timedelta(hours=72)
    at(deadline - timedelta(microseconds=1))(monkeypatch)
    assert decide(p.third, s.chid, "INVALID").status_code == 200  # D − 1 µs: accepted
    assert ledger(w, s.chid)[-1] == ("REFUND", {"escrow": -(A_M + F), "Bob": A_M, "Carol": F})
    monkeypatch.undo()
    # twin: at exactly D the decision is refused and the void is applied by that very request
    p2 = pair(w)
    s2 = closed(p2, a=A, c=C, f=F)
    assert propose(p2.proposer, s2.chid, "YES").status_code == 200
    assert p2.opponent.post(f"/api/v1/challenges/{s2.chid}/disagreement", {"reason": "No."}).status_code == 200
    d2 = _assigned(w, p2, s2, p2.third) + timedelta(hours=72)
    at(d2)(monkeypatch)
    problem(decide(p2.third, s2.chid, "CONFIRM"), 409, "DISPUTE_WINDOW_CLOSED")
    assert status(w, s2.chid) == "SETTLED"
    row = w.rows("SELECT void_cause, outcome FROM settlement WHERE challenge_id = %s", s2.chid)[0]
    assert row == ("CHALLENGE_NO_AGREEMENT", "CANCELLED")


def test_freeze_h13_continues_the_decision_is_refused_and_the_void_waits(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    freeze_settlement(w)
    assert nominate(p.proposer, s.chid, dave).status_code == 200  # no YAP moves: continues during the freeze
    assert nominate(p.opponent, s.chid, dave).status_code == 200
    assert _dispute_row(w, dispute)[2] == p.third.user_id
    problem(decide(p.third, s.chid, "CONFIRM"), 503, "SETTLEMENT_FROZEN")  # H14 refused, nothing recorded
    assert w.scalar("SELECT count(*) FROM dispute_verdict WHERE dispute_id = %s", dispute) == 0
    deadline = _dispute_row(w, dispute)[3]
    advance_to(w, deadline, 5)
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"  # the void waits (stays due)
    assert due(w, s.chid) < w.now()
    problem(decide(p.third, s.chid, "CONFIRM"), 409, "DISPUTE_WINDOW_CLOSED")  # never recorded after its deadline
    lift_settlement(w)
    assert w.run_worker() == 1
    assert ledger(w, s.chid)[-1] == ("REFUND", {"escrow": -(A_M + F), "Bob": A_M, "Carol": F})
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DECIDER_ASSIGNED", dispute)
    assert payload["void_cause"] == "CHALLENGE_NO_AGREEMENT"


def test_freeze_the_agreement_deadline_passes_while_frozen_then_the_void_runs(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    assert nominate(p.proposer, s.chid, dave).status_code == 200
    freeze_settlement(w)
    advance_to(w, _dispute_row(w, dispute)[4], 5)
    problem(nominate(p.opponent, s.chid, dave), 409, "INVALID_STATE")  # also while the void waits
    assert status(w, s.chid) == "DISPUTED" and _dispute_row(w, dispute)[2] is None
    lift_settlement(w)
    assert w.run_worker() == 1
    verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert w.balance(p.proposer) == 100 * YAP


def test_two_matching_nominations_at_once_assign_exactly_once(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    pb, pc = w.second_client(p.proposer), w.second_client(p.opponent)
    with held_challenge(w, s.chid):
        finish = start([lambda: nominate(pb, s.chid, dave), lambda: nominate(pc, s.chid, dave)])
        wait_for_waiters(w.db, 2)  # both queued behind the challenge lock
    first, second = finish()
    assert first.status_code == 200 and second.status_code == 200, (first.text, second.text)
    assert _dispute_row(w, dispute)[2] == p.third.user_id
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'CHALLENGE_DECIDER_ASSIGNED'") == 1
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination WHERE dispute_id = %s", dispute) == 2
    # whichever transaction ran second recorded the matching nomination and assigned: its view shows the nominee
    sources = sorted(r.json()["data"]["dispute"]["decider_source"] for r in (first, second))
    assert sources == ["JOINT_NOMINATION", "NONE_YET"]


def test_nomination_vs_the_deadline_race_the_first_lock_wins(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    assert nominate(p.proposer, s.chid, dave).status_code == 200
    advance_to(w, _dispute_row(w, dispute)[4], 5)  # the deadline has passed; nobody has applied the void yet
    pc = w.second_client(p.opponent)
    results: list[Any] = []
    t = threading.Thread(target=lambda: results.append(w.run_worker()))
    with held_challenge(w, s.chid):
        t.start()
        finish = start([lambda: nominate(pc, s.chid, dave)])
        wait_for_waiters(w.db, 1)
    t.join(20)
    (resp,) = finish()
    assert resp.status_code == 409, resp.text  # whoever locks first: advance runs first, the void wins
    assert status(w, s.chid) == "SETTLED" and _dispute_row(w, dispute)[2] is None
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", s.chid) == 1


def test_read_model_nominations_are_private_to_the_parties_and_reasons_follow_the_assignment(b8world: World) -> None:
    w = b8world
    p, s, _dispute = disputed_no_arbiter(w)
    dave, alice = w.member_id(p.cid, p.third), w.member_id(p.cid, p.owner)
    nominate(p.proposer, s.chid, dave)
    nominate(p.opponent, s.chid, alice)

    def seen(m: Any) -> dict[str, Any]:
        resp = m.get(f"/api/v1/challenges/{s.chid}")
        assert resp.status_code == 200, resp.text
        return dict(resp.json()["data"])

    for viewer in (p.third, p.owner):  # a non-party sees nothing of the nominations, neither a flag nor a name
        v = seen(viewer)
        assert "nominations" not in v["dispute"] and "other_party_nominated" not in v["dispute"]
        assert "NOMINATE_DECIDER" not in v["actions"]
        assert v["dispute"]["reason"] == ""  # reasons: the parties and the decider only
    bob, carol = seen(p.proposer), seen(p.opponent)
    assert [n["nominee"]["member_id"] for n in bob["dispute"]["nominations"]] == [dave]
    assert [n["nominee"]["member_id"] for n in carol["dispute"]["nominations"]] == [alice]
    assert bob["dispute"]["other_party_nominated"] and carol["dispute"]["other_party_nominated"]
    assert "NOMINATE_DECIDER" in bob["actions"] and "NOMINATE_DECIDER" in carol["actions"]
    nominate(p.opponent, s.chid, dave)  # agreement
    assert seen(p.third)["dispute"]["reason"] == "The record says otherwise."  # the nominee sees reasons after it
    assert seen(p.owner)["dispute"]["reason"] == ""
    assert seen(p.owner)["dispute"]["decider"]["member_id"] == dave  # the decider is public


def test_idempotent_replay_of_a_nomination(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_no_arbiter(w)
    dave = w.member_id(p.cid, p.third)
    first = nominate(p.proposer, s.chid, dave, key="3f0a1d1c-8f0e-4a55-9a41-52f4a3b0a100")
    again = nominate(p.proposer, s.chid, dave, key="3f0a1d1c-8f0e-4a55-9a41-52f4a3b0a100")
    assert first.status_code == again.status_code == 200
    assert again.headers.get("Idempotent-Replayed") == "true" and again.json() == first.json()
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination WHERE dispute_id = %s", dispute) == 1


def test_h13_is_mounted_in_the_standard_app_and_refuses_a_nomination_without_a_dispute(world: World) -> None:
    """The integration mounts the router: a closed challenge has no dispute, so a nomination is refused and nothing is
    recorded."""
    p = pair(world)
    s = closed(p, a=A, c=C, f=F)
    resp = p.proposer.post(
        f"/api/v1/challenges/{s.chid}/decider-nomination", {"nominee_member_id": world.member_id(p.cid, p.third)}
    )
    assert resp.status_code == 403 and resp.json()["code"] == "NOT_PARTICIPANT"  # PROPOSED/CLOSED: no dispute
    assert world.scalar("SELECT count(*) FROM challenge_decider_nomination") == 0
