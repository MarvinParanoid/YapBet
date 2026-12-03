"""Stream C: H8 proposal, H10 confirmation and H11 silence on the stream's own module (M1.7 integration contracts §3.2,
§3.3, §3.6, §7.2, §7.4; the M1.3 tests of ``test_f_challenges.py`` stay unchanged). Expected figures are computed in the
test: CH-E02 (a = 1 000 000, c = 600 000, F = 250 000 → A = 416 666, pot 666 666)."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4, uuid5

import pytest

from tests.challenges.c_support import c_world, outsider, staff_member  # noqa: F401 - the fixture ``world``
from tests.challenges.support import (
    H9_DAYS,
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

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
A_MATCHED = A * F // C  # independent reference
POT = A_MATCHED + F


def _confirm(m, chid, **kw):  # type: ignore[no-untyped-def]
    return m.post(f"/api/v1/challenges/{chid}/confirmation", **kw)


def test_h8_records_the_proposal_the_window_the_entry_and_the_receipt(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    resp = propose(p.opponent, s.chid, "NO")  # either party may propose
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "PROPOSED" and data["proposal"]["outcome"] == "NO"
    res = w.rows("SELECT id, proposer_user_id, t, window_ends_at FROM resolution WHERE challenge_id = %s", s.chid)[0]
    assert res[1] == p.opponent.user_id and res[3] - res[2] == timedelta(days=1)  # policy dispute window, fixed now
    assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", s.chid) == res[3]
    assert w.scalar("SELECT count(*) FROM evidence_item WHERE resolution_id = %s", res[0]) == 1
    entry = w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND source_id = %s", p.cid, res[0])
    assert entry == [("CHALLENGE_OUTCOME_PROPOSED",)]
    # §7.2: the proposing party's receipt, source = resolution.id
    assert w.rows("SELECT user_id FROM receipt WHERE source_id = %s", res[0]) == [(p.opponent.user_id,)]

    # actions by role: the other party may confirm or disagree, the proposer nothing, the rest nothing
    def actions(m):  # type: ignore[no-untyped-def]
        return m.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"]

    assert actions(p.proposer) == ["CONFIRM", "DISAGREE"]
    assert actions(p.opponent) == [] and actions(p.third) == [] and actions(p.owner) == []


def test_h8_refusals(world: World) -> None:
    w = world
    p = pair(w)
    s = accepted(p, a=A, c=C, f=F)
    assert code(propose(p.proposer, s.chid, "YES")) == "INVALID_STATE"  # not closed yet
    w.advance_clock(7200 + 1)
    assert w.run_worker() == 1
    assert code(propose(p.third, s.chid, "YES")) == "NOT_PARTICIPANT"
    assert propose(outsider(w), s.chid, "YES").status_code == 404
    assert propose(staff_member(w), s.chid, "YES").status_code == 404
    no_evidence = p.proposer.post(f"/api/v1/challenges/{s.chid}/outcome-proposal", {"outcome": "YES", "evidence": []})
    assert code(no_evidence) == "VALIDATION_FAILED"
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert code(propose(p.opponent, s.chid, "NO")) == "INVALID_STATE"  # a second proposal (propose vs propose)
    assert w.scalar("SELECT count(*) FROM resolution WHERE challenge_id = %s", s.chid) == 1


def test_h8_is_accepted_iff_t_is_before_the_h9_deadline(world: World) -> None:
    w = world
    p = pair(w)
    just_before, after = closed(p, a=A, c=C, f=F), closed(p, a=A, c=C, f=F)
    close_at = w.scalar("SELECT close_at FROM challenge WHERE id = %s", just_before.chid)
    advance_to(w, close_at + timedelta(days=H9_DAYS), -30)
    bob = w.second_client(p.proposer)  # the sessions of the earlier clock have expired
    assert propose(bob, just_before.chid, "YES").status_code == 200
    # the second challenge is past its deadline: the proposal gets INVALID_STATE and H9 voids it (or waits, frozen)
    advance_to(w, w.scalar("SELECT close_at + interval '14 days' FROM challenge WHERE id = %s", after.chid), 30)
    freeze_settlement(w)
    bob = w.second_client(p.proposer)
    late = propose(bob, after.chid, "YES")
    assert (late.status_code, code(late)) == (409, "INVALID_STATE")
    assert (
        status(w, after.chid) == "CLOSED"
        and w.scalar("SELECT count(*) FROM resolution WHERE challenge_id = %s", after.chid) == 0
    )
    assert bob.get(f"/api/v1/challenges/{after.chid}").json()["data"]["actions"] == []
    lift_settlement(w)
    assert w.run_worker() >= 1 and settled_row(w, after.chid)["void_cause"] == "RESOLVER_UNAVAILABLE"


@pytest.mark.parametrize(
    ("proposed", "posting"),
    [
        ("YES", ("SETTLEMENT", {"escrow": -POT, "Bob": POT})),
        ("NO", ("SETTLEMENT", {"escrow": -POT, "Carol": POT})),
        ("INVALID", ("REFUND", {"escrow": -POT, "Bob": A_MATCHED, "Carol": F})),
    ],
)
def test_h10_confirmation_settles_exactly_and_the_commitments_recompute(
    world: World, proposed: str, posting: tuple[str, dict[str, int]]
) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, proposed).status_code == 200
    resp = _confirm(p.opponent, s.chid)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "SETTLED" and resp.json()["data"]["proposal"]["response"] == "CONFIRMED"
    assert w.postings(challenge_id=UUID(s.chid))[-1] == posting
    row = settled_row(w, s.chid)
    assert (row["outcome"], row["dispute_id"], row["void_cause"]) == (proposed, None, None)
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", s.chid)
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_OUTCOME_PROPOSED", resolution)
    assert (settled["decided_by"], settled["decision"], settled["void_cause"]) == ("PARTIES", None, None)
    # receipts (§7.2): the confirming party and both parties' settlement
    pairs = {(r[0], r[1]) for r in w.rows("SELECT user_id, source_id FROM receipt WHERE community_id = %s", p.cid)}
    c = UUID(s.chid)
    assert (p.opponent.user_id, uuid5(c, "confirm")) in pairs
    assert (p.proposer.user_id, uuid5(c, "settled")) in pairs and (p.opponent.user_id, uuid5(c, "settled")) in pairs
    assert (p.proposer.user_id, resolution) in pairs


def test_h10_refusals_and_idempotent_replay(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert code(_confirm(p.opponent, s.chid)) == "INVALID_STATE"  # nothing proposed
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert code(_confirm(p.proposer, s.chid)) == "FORBIDDEN"  # the proposer cannot confirm
    assert code(_confirm(p.third, s.chid)) == "NOT_PARTICIPANT"
    assert _confirm(outsider(w), s.chid).status_code == 404
    assert _confirm(staff_member(w), s.chid).status_code == 404
    key = uuid4()
    first = p.opponent.post(f"/api/v1/challenges/{s.chid}/confirmation", key=key)
    again = p.opponent.post(f"/api/v1/challenges/{s.chid}/confirmation", key=key)
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true"
    assert again.json()["data"] == first.json()["data"]
    assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'SETTLEMENT'", s.chid) == 1
    assert w.scalar("SELECT count(*) FROM receipt WHERE source_id = %s", uuid5(UUID(s.chid), "confirm")) == 1
    assert code(_confirm(p.opponent, s.chid)) == "DISPUTE_WINDOW_CLOSED"  # already settled by the first confirmation


def test_h10_at_and_after_the_window_end_h11_applies_first(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    window_end = w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", s.chid)
    advance_to(w, window_end, 30)
    late = _confirm(p.opponent, s.chid)
    assert (late.status_code, code(late)) == (409, "DISPUTE_WINDOW_CLOSED")
    # silence confirmed it (H11): same amounts, the deciding entry is the proposal
    assert w.postings(challenge_id=UUID(s.chid))[-1] == ("SETTLEMENT", {"escrow": -POT, "Bob": POT})
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", s.chid)
    settled = verify_commitments(w, p.cid, s.chid, "CHALLENGE_OUTCOME_PROPOSED", resolution)
    assert settled["decided_by"] == "PARTIES"
    view = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["proposal"]["response"] == "CONFIRMED_BY_SILENCE"


def test_h10_while_settlement_is_frozen_commits_nothing_and_h11_waits_then_settles_unchanged(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "NO").status_code == 200
    freeze_settlement(w)
    r = _confirm(p.opponent, s.chid)
    assert (r.status_code, code(r)) == (503, "SETTLEMENT_FROZEN")
    assert status(w, s.chid) == "PROPOSED" and w.scalar("SELECT count(*) FROM settlement") == 0
    view = p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["actions"] == ["DISAGREE"]  # CONFIRM is omitted while frozen, DISAGREE continues (no YAP)
    advance_to(w, w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", s.chid), 30)
    assert w.run_worker() == 0 and status(w, s.chid) == "PROPOSED"  # H11 waits
    assert p.opponent.get(f"/api/v1/challenges/{s.chid}").json()["data"]["actions"] == []
    lift_settlement(w)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid))[-1] == ("SETTLEMENT", {"escrow": -POT, "Carol": POT})
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", s.chid)
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_OUTCOME_PROPOSED", resolution)
    assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'SETTLEMENT'", s.chid) == 1


def test_h11_silence_for_invalid_refunds_and_recomputes(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.opponent, s.chid, "INVALID").status_code == 200
    w.advance_clock(DAY + 30)
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(s.chid))[-1] == ("REFUND", {"escrow": -POT, "Bob": A_MATCHED, "Carol": F})
    row = settled_row(w, s.chid)
    assert (row["kind"], row["reason"], row["outcome"], row["void_cause"]) == ("EVENT_VOID", "INVALID", "INVALID", None)
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", s.chid)
    verify_commitments(w, p.cid, s.chid, "CHALLENGE_OUTCOME_PROPOSED", resolution)
