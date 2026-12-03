# ruff: noqa: F811
"""M1.8 D118 (with D115, D22): ``declineChallengeArbitration`` — the named arbiter declines before deciding and before
its deadline. Recorded in the restricted audit log only (no community-log entry); the dispute continues as a
no-arbiter dispute (``agreement_deadline = t + 48 h``), H13 or the H15 void follow, the arbiter is not eligible as
nominee, no YAP moves. Real PostgreSQL 18; expected figures are independent (CH-E02: a = 1 000 000, c = 600 000,
F = 250 000 → A = 416 666); commitments recomputed with ``yapbet_canonical``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.b8_support import (
    b8world,  # noqa: F401 - the fixture
    nominate,
    verify_challenge_commitments,
)
from tests.challenges.b_support import at, ledger, problem, receipts_of
from tests.challenges.c_support import decide, held_challenge, outsider, start, wait_for_waiters
from tests.challenges.support import (
    Pair,
    Scenario,
    advance_to,
    closed,
    due,
    freeze_settlement,
    lift_settlement,
    pair,
    propose,
    status,
)
from tests.markets.world import YAP, World
from yapbet import failpoints
from yapbet.failpoints import FailpointError

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
A_M = (A * F) // C  # independent: floor(a·F/c)
assert A_M == 416_666
HOUR = timedelta(hours=1)


def refuse(m: Any, chid: str, *, key: Any = None) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/arbitration-refusal", key=key)


def disputed_arbiter(w: World, *, accept_arbiter: bool = True) -> tuple[Pair, Scenario, UUID]:
    """A ``DISPUTED`` challenge whose accepted arbiter is Dave (``decider_deadline = opened_at + 72 h``)."""
    p = pair(w)
    s = closed(p, a=A, c=C, f=F, arbiter=p.third, accept_arbiter=accept_arbiter)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    resp = p.opponent.post(f"/api/v1/challenges/{s.chid}/disagreement", {"reason": "The record says otherwise."})
    assert resp.status_code == 200, resp.text
    return p, s, UUID(str(w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", s.chid)))


def dispute_row(w: World, dispute: UUID) -> tuple[Any, ...]:
    return w.rows(
        "SELECT status, decider_step, decider_user_id, decider_deadline, agreement_deadline FROM dispute WHERE id = %s",
        dispute,
    )[0]


def log_state(w: World, cid: UUID) -> list[tuple[Any, ...]]:
    return w.rows("SELECT idx, entry_type, source_id FROM log_entry WHERE community_id = %s ORDER BY idx", cid)


def audit_declined(w: World) -> list[tuple[Any, ...]]:
    return w.rows(
        "SELECT actor_kind, actor_id, target_type, target_id, community_id, details FROM audit_event"
        " WHERE action = 'CHALLENGE_ARBITER_DECLINED' ORDER BY seq"
    )


@pytest.fixture
def failpoint() -> Iterator[Any]:
    def arm(spec: str) -> None:
        failpoints.configure(spec, enabled=True)

    yield arm
    failpoints.configure("", enabled=False)


# --- the refusal -----------------------------------------------------------------------------------------------------


def test_the_arbiter_declines_and_the_dispute_continues_without_an_arbiter(
    b8world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    opened, deadline = w.scalar("SELECT opened_at FROM dispute WHERE id = %s", dispute), dispute_row(w, dispute)[3]
    assert dispute_row(w, dispute)[1:3] == ("ARBITER", p.third.user_id) and deadline == opened + 72 * HOUR
    assert p.third.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == ["DECIDE", "DECLINE_ARBITRATION"]
    before_log, before_receipts = log_state(w, p.cid), len(receipts_of(w, s.chid))
    postings = w.rows("SELECT count(*) FROM posting")
    t = opened + 10 * HOUR
    at(t)(monkeypatch)
    resp = refuse(p.third, s.chid)
    assert resp.status_code == 200, resp.text
    monkeypatch.undo()
    view = resp.json()["data"]
    assert view["status"] == "DISPUTED" and view["actions"] == []  # the former arbiter has nothing left to do
    # the dispute is a no-arbiter dispute: bounded window t + 48 h, never the arbiter's 72 h
    assert dispute_row(w, dispute) == ("OPEN", None, None, None, t + 48 * HOUR)
    assert due(w, s.chid) == t + 48 * HOUR
    # nothing in the community log, no receipt, no YAP
    assert log_state(w, p.cid) == before_log and len(receipts_of(w, s.chid)) == before_receipts
    assert w.rows("SELECT count(*) FROM posting") == postings
    # the restricted audit log only
    rows = audit_declined(w)
    assert len(rows) == 1
    kind, actor, ttype, target, community, details = rows[0]
    assert (kind, actor, ttype, target, community) == ("USER", p.third.user_id, "challenge", UUID(s.chid), p.cid)
    assert details == {
        "dispute_id": str(dispute),
        "agreement_deadline": (t + 48 * HOUR).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    # the parties are told, in-app, without a reason; nobody else is
    declined = w.rows(
        "SELECT user_id, payload FROM notification WHERE kind = 'CHALLENGE_DISPUTED' AND dedupe_key LIKE '%%:declined'"
    )
    assert {u for u, _ in declined} == {p.proposer.user_id, p.opponent.user_id}  # nobody else, not the arbiter
    assert all(n["params"].get("needs_nomination") is True and "reason" not in json.dumps(n) for _, n in declined)
    # the read model: parties and the arbiter see the refusal, everyone else does not
    for who in (p.proposer, p.opponent, p.third):
        d = who.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
        assert d["arbiter_declined"] is True and d["decider_source"] == "NONE_YET" and d["decider"] is None, who.name
        assert d["decider_deadline"] is None and d["agreement_deadline"] is not None
    assert "arbiter_declined" not in p.owner.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
    for who in (p.proposer, p.opponent):
        assert "NOMINATE_DECIDER" in who.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"]
    w.assert_invariants()


def test_h13_after_a_refusal_excludes_the_arbiter_and_the_joint_decider_settles_with_the_assignment_entry(
    b8world: World,
) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    assert refuse(p.third, s.chid).status_code == 200
    dave, alice = w.member_id(p.cid, p.third), w.member_id(p.cid, p.owner)
    for party in (p.proposer, p.opponent):  # the arbiter who declined is not eligible (the parties never are)
        r = nominate(party, s.chid, dave)
        assert r.status_code == 400 and r.json()["code"] == "VALIDATION_FAILED", r.text
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination") == 0
    problem(decide(p.third, s.chid, "CONFIRM"), 403, "NOT_PARTICIPANT")  # and cannot decide any more
    assert nominate(p.proposer, s.chid, alice).status_code == 200
    second = nominate(p.opponent, s.chid, alice)
    assert second.status_code == 200, second.text
    step, decider, deadline = dispute_row(w, dispute)[1:4]
    assigned = w.scalar("SELECT max(t) FROM challenge_decider_nomination")
    assert (step, decider, deadline) == ("NOMINEE", p.owner.user_id, assigned + 72 * HOUR)
    d = second.json()["data"]["dispute"]
    assert d["decider_source"] == "JOINT_NOMINATION" and d["arbiter_declined"] is True
    done = decide(p.owner, s.chid, "CHANGE", outcome="NO")
    assert done.status_code == 200, done.text
    assert ledger(w, s.chid)[-1] == ("SETTLEMENT", {"escrow": -(A_M + F), "Carol": A_M + F})
    # D90 / §5.8a: the deciding entry is the joint-decider assignment, recomputed with the library
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DECIDER_ASSIGNED", dispute)
    assert payload["decided_by"] == "DECIDER" and payload["decision"] == "CHANGE" and payload["void_cause"] is None
    assert (payload["payout_proposer"], payload["payout_opponent"]) == ("0", str(A_M + F))
    assert w.balance(p.proposer) + w.balance(p.opponent) == 200 * YAP
    assert len(audit_declined(w)) == 1


def test_no_joint_decider_after_a_refusal_voids_at_the_new_deadline_with_the_dispute_entry(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    assert refuse(p.third, s.chid).status_code == 200
    agreement = dispute_row(w, dispute)[4]
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"  # before the new deadline: nothing is due
    advance_to(w, agreement, 5)
    assert w.run_worker() == 1
    assert ledger(w, s.chid)[-1] == ("REFUND", {"escrow": -(A_M + F), "Bob": A_M, "Carol": F})
    assert w.rows("SELECT void_cause, outcome, scored FROM settlement WHERE challenge_id = %s", s.chid) == [
        ("CHALLENGE_NO_AGREEMENT", "CANCELLED", False)
    ]
    payload = verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)  # D90: the dispute entry
    assert (payload["decided_by"], payload["decision"], payload["void_cause"]) == (
        "NONE",
        None,
        "CHALLENGE_NO_AGREEMENT",
    )
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
    # no stranded escrow, no unbounded lifecycle: at most 72 h + 48 h after the dispute opened
    settled_at = w.scalar("SELECT t FROM settlement WHERE challenge_id = %s", s.chid)
    assert settled_at <= w.scalar("SELECT opened_at FROM dispute WHERE id = %s", dispute) + 120 * HOUR
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'CHALLENGE_ARBITER_DECLINED'") == 0
    w.assert_invariants()


def test_a_refusal_during_a_settlement_freeze_continues_and_the_void_waits_for_the_lift(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    freeze_settlement(w)
    resp = refuse(p.third, s.chid)  # no YAP moves: allowed during every freeze
    assert resp.status_code == 200, resp.text
    agreement = dispute_row(w, dispute)[4]
    advance_to(w, agreement, 5)
    assert w.run_worker() == 0 and status(w, s.chid) == "DISPUTED"  # the void waits, stays due
    lift_settlement(w)
    assert w.run_worker() == 1
    verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
    # the deadline that passes during a freeze wins over a refusal: refused, never recorded
    p2, s2, d2 = disputed_arbiter(w)
    freeze_settlement(w)
    advance_to(w, dispute_row(w, d2)[3], 5)
    problem(refuse(p2.third, s2.chid), 409, "DISPUTE_WINDOW_CLOSED")
    assert dispute_row(w, d2)[1:3] == ("ARBITER", p2.third.user_id) and len(audit_declined(w)) == 1
    lift_settlement(w)
    assert w.run_worker() == 1
    verify_challenge_commitments(w, p2.cid, s2.chid, "CHALLENGE_DISPUTED", d2)


def test_refusals_who_when_and_how_often(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    before = (log_state(w, p.cid), len(audit_declined(w)), dispute_row(w, dispute))
    # not the arbiter: a party, the owner (a member, no role), a stranger
    for who in (p.proposer, p.opponent, p.owner):
        problem(refuse(who, s.chid), 403, "NOT_PARTICIPANT")
    assert refuse(outsider(w), s.chid).status_code == 404
    problem(refuse(p.third, str(uuid4())), 404, "NOT_FOUND")
    assert (log_state(w, p.cid), len(audit_declined(w)), dispute_row(w, dispute)) == before
    # the arbiter declines once; a second request (another key) is INVALID_STATE, nothing more is written
    assert refuse(p.third, s.chid).status_code == 200
    problem(refuse(p.third, s.chid), 409, "INVALID_STATE")
    assert len(audit_declined(w)) == 1
    # a nominee cannot refuse: assign the owner, who is then offered DECIDE only
    alice = w.member_id(p.cid, p.owner)
    assert (
        nominate(p.proposer, s.chid, alice).status_code == 200
        and nominate(p.opponent, s.chid, alice).status_code == 200
    )
    assert p.owner.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == ["DECIDE"]
    problem(refuse(p.owner, s.chid), 403, "NOT_PARTICIPANT")
    # after the decision
    assert decide(p.owner, s.chid, "INVALID").status_code == 200
    problem(refuse(p.third, s.chid), 409, "INVALID_STATE")
    assert len(audit_declined(w)) == 1


def test_refusal_is_refused_after_a_decision_without_a_dispute_and_for_an_arbiter_who_never_accepted(
    b8world: World,
) -> None:
    w = b8world
    p, s, _ = disputed_arbiter(w)
    assert decide(p.third, s.chid, "CONFIRM").status_code == 200
    problem(refuse(p.third, s.chid), 409, "INVALID_STATE")  # decided
    p2 = pair(w)  # no dispute yet: a proposal only
    s2 = closed(p2, a=A, c=C, f=F, arbiter=p2.third)
    assert propose(p2.proposer, s2.chid, "YES").status_code == 200
    problem(refuse(p2.third, s2.chid), 403, "NOT_PARTICIPANT")
    p3, s3, _ = disputed_arbiter(w, accept_arbiter=False)  # the opponent never accepted the arbiter: no arbiter
    problem(refuse(p3.third, s3.chid), 403, "NOT_PARTICIPANT")
    assert audit_declined(w) == []


def test_the_deadline_boundary_minus_a_microsecond_and_at_the_deadline(
    b8world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    deadline = dispute_row(w, dispute)[3]
    at(deadline - timedelta(microseconds=1))(monkeypatch)
    resp = refuse(p.third, s.chid)  # D − 1 µs: accepted, the new window is counted from this recorded time
    assert resp.status_code == 200, resp.text
    assert dispute_row(w, dispute)[4] == deadline - timedelta(microseconds=1) + 48 * HOUR
    monkeypatch.undo()
    # twin: at exactly D the refusal is refused and the void is applied by that very request (TIME-3)
    p2, s2, d2 = disputed_arbiter(w)
    deadline2 = dispute_row(w, d2)[3]
    at(deadline2)(monkeypatch)
    problem(refuse(p2.third, s2.chid), 409, "DISPUTE_WINDOW_CLOSED")
    assert status(w, s2.chid) == "SETTLED"
    assert w.rows("SELECT void_cause FROM settlement WHERE challenge_id = %s", s2.chid) == [("CHALLENGE_NO_AGREEMENT",)]
    assert len(audit_declined(w)) == 1


def test_refusal_against_a_decision_exactly_one_wins(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    a1, a2 = w.second_client(p.third), w.second_client(p.third)
    with held_challenge(w, s.chid):
        finish = start([lambda: refuse(a1, s.chid), lambda: decide(a2, s.chid, "CONFIRM")])
        wait_for_waiters(w.db, 2)  # both queued behind the challenge lock
    declined, decided = finish()
    assert sorted([declined.status_code, decided.status_code]) in ([200, 403], [200, 409]), (
        declined.text,
        decided.text,
    )
    if declined.status_code == 200:  # the refusal locked first: the decision finds no arbiter
        assert decided.status_code == 403 and status(w, s.chid) == "DISPUTED" and dispute_row(w, dispute)[2] is None
        assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    else:  # the decision locked first: settled, the refusal finds the dispute ended
        assert declined.status_code == 409 and status(w, s.chid) == "SETTLED"
        assert audit_declined(w) == []
    assert w.scalar("SELECT count(*) FROM settlement") == (0 if declined.status_code == 200 else 1)
    w.assert_invariants()


def test_refusal_against_the_deadline_and_the_worker_never_strands_or_doubles(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    advance_to(w, dispute_row(w, dispute)[3], 5)  # the deadline passed; nobody has applied the void yet
    a1 = w.second_client(p.third)
    with held_challenge(w, s.chid):
        import threading  # noqa: PLC0415

        results: list[int] = []
        worker = threading.Thread(target=lambda: results.append(w.run_worker()))
        worker.start()
        finish = start([lambda: refuse(a1, s.chid)])
        wait_for_waiters(w.db, 1)
    worker.join(20)
    (resp,) = finish()
    assert resp.status_code == 409 and resp.json()["code"] in ("DISPUTE_WINDOW_CLOSED", "INVALID_STATE"), resp.text
    assert status(w, s.chid) == "SETTLED" and w.scalar("SELECT count(*) FROM settlement") == 1
    assert w.rows("SELECT void_cause FROM settlement WHERE challenge_id = %s", s.chid) == [("CHALLENGE_NO_AGREEMENT",)]
    assert [k for k, _ in ledger(w, s.chid)].count("REFUND") == 1 and audit_declined(w) == []
    verify_challenge_commitments(w, p.cid, s.chid, "CHALLENGE_DISPUTED", dispute)
    w.assert_invariants()


def test_idempotent_replay_of_a_refusal(b8world: World) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    key = uuid4()
    first = refuse(p.third, s.chid, key=key)
    assert first.status_code == 200
    deadline = dispute_row(w, dispute)[4]
    replay = refuse(p.third, s.chid, key=key)
    assert replay.status_code == 200 and replay.content == first.content and replay.headers["Idempotent-Replayed"]
    assert len(audit_declined(w)) == 1 and dispute_row(w, dispute)[4] == deadline  # no second refusal, no new window


def test_a_crash_in_the_refusal_leaves_the_dispute_untouched(b8world: World, failpoint: Any) -> None:
    w = b8world
    p, s, dispute = disputed_arbiter(w)
    before = (dispute_row(w, dispute), due(w, s.chid), log_state(w, p.cid))
    failpoint("challenge.decline_arbitration.after_dispute=raise")
    with pytest.raises(FailpointError), w.tx() as tx:
        from yapbet.challenges import disputes  # noqa: PLC0415

        disputes.decline_arbitration(tx, w.ctx, challenge_id=UUID(s.chid), user_id=p.third.user_id)
    assert (dispute_row(w, dispute), due(w, s.chid), log_state(w, p.cid)) == before and audit_declined(w) == []
    failpoint("")
    assert refuse(p.third, s.chid).status_code == 200 and len(audit_declined(w)) == 1


def test_the_refusal_is_a_mounted_operation_that_names_no_winner(b8world: World) -> None:
    """D115: refusing moves no YAP and chooses nobody — the only paths out are a joint decider or the exact refund."""
    import inspect  # noqa: PLC0415

    from yapbet.challenges import disputes  # noqa: PLC0415

    assert not {"outcome", "decision", "winner", "payout"} & set(
        inspect.signature(disputes.decline_arbitration).parameters
    )
    w = b8world
    p, s, _ = disputed_arbiter(w)
    escrow = w.scalar(
        "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", s.chid
    )
    assert refuse(p.third, s.chid).status_code == 200
    assert (
        w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", s.chid)
        == escrow
        == A_M + F
    )
    assert w.scalar("SELECT count(*) FROM settlement") == 0 and w.scalar("SELECT count(*) FROM dispute_verdict") == 0
