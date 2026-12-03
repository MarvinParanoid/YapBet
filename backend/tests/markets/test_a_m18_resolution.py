"""M1.8 stream A — market resolution: the fallback proposal (M9b), the event time end to end, opening and joining a
dispute (M11, M13), the named reviewer's decision (M14) and the proposal window against ``void_at`` (M10). Exact
instants use a pinned ``Tx.now`` (``D − 1 µs`` and ``D``); end-to-end steps keep a margin of seconds. Expected figures
come from the stakes of the scenario (Bob YES 30, Carol NO 20 …), never from production arithmetic; commitments are
recomputed with ``yapbet_canonical`` (``verify_settled``).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from tests.markets.a18_support import (
    EVIDENCE,
    claim_hash,
    closed_market,
    dispute,
    pinned,
    propose,
    vworld,
)
from tests.markets.a_support import problem
from tests.markets.s0_support import (
    YAP,
    advance_to,
    cast,
    close_market,
    entries,
    freeze_settlement,
    lift_settlement,
    make_market,
    place,
    refresh,
    settlement,
    status,
    verify_settled,
)
from tests.markets.world import World, iso
from yapbet.errors import InvalidState
from yapbet.markets import core, resolution_slice
from yapbet.resolution.errors import DisputeWindowClosed, NotEligible
from yapbet.resolution.proposals import EvidenceIn

pytestmark = pytest.mark.db
world = vworld  # the shared world plus the vote router, under the fixture name the tests use

ONE = timedelta(microseconds=1)
NOTE = [EvidenceIn("NOTE", "The official announcement.")]


def _make_admin(w: World, cid: UUID, *members: Any) -> None:
    for m in members:
        w.owner.execute(
            "UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s", (cid, m.user_id)
        )


def _propose_at(
    w: World, mp: pytest.MonkeyPatch, instant: Any, m: core.Market, who: Any, *, outcome: str = "NO"
) -> Any:
    pinned(mp, instant)
    with w.tx() as tx:
        return resolution_slice.propose(tx, w.ctx, market_id=m.id, user_id=who.user_id, outcome=outcome, evidence=NOTE)


# --- M9b: fallback proposal --------------------------------------------------------------------------------------------


def test_fallback_proposal_by_an_owner_from_72_hours_after_resolve_by(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The named resolver (Frank) stays silent: an eligible owner may propose from ``resolve_by + 72 h`` (not a
    microsecond earlier), as ``ADMIN`` in the log; the proposal then runs the ordinary window and settles."""
    w = world
    c = cast(w)
    m = closed_market(w, c, resolver=c.frank)
    fallback = m.resolve_by + timedelta(hours=72)
    assert m.fallback_at == fallback and m.void_at == m.resolve_by + timedelta(hours=144)
    problem(propose(c.alice, m), 409, "INVALID_STATE")  # real clock: the fallback period has not begun
    problem(propose(c.dave, m), 403, "NOT_ELIGIBLE")  # a plain member is never eligible
    with monkeypatch.context() as mp:
        with pytest.raises(InvalidState):
            _propose_at(w, mp, fallback - ONE, m, c.alice)
        assert status(w, m) == "CLOSED"  # nothing written
        done = _propose_at(w, mp, fallback, m, c.alice)
    assert done.status == "PROPOSED"
    entry = entries(w, c.cid)["RESOLUTION_PROPOSED"][0]
    assert (entry["proposer"], entry["proposer_role"]) == (w.cmid(c.cid, c.alice), "ADMIN")
    assert entry["window_ends_at"] == iso(fallback + timedelta(hours=24)) and len(entry["evidence_hashes"]) == 1
    view = c.bob.get(f"/api/v1/markets/{m.id}").json()["data"]
    assert view["resolution"]["proposer_role"] == "FALLBACK_ADMIN" and view["resolver"]["is_me"] is False
    assert view["resolution"]["proposed_by"]["cmid"] == w.cmid(c.cid, c.alice)
    advance_to(w, fallback + timedelta(hours=24), 5)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"  # nobody disputed: M12
    assert (w.balance(c.carol), w.balance(c.bob)) == (130 * YAP, 70 * YAP)  # NO proposed: Carol takes 30 + 20
    verify_settled(w, m, outcome="NO", amounts={"Bob": 0, "Carol": 50 * YAP})


def test_fallback_eligibility_depends_on_the_callers_own_facts_only(world: World) -> None:
    """Admins with a position, or who are the subject, are not eligible (PRV-R6); an owner without a position is. The
    named resolver keeps proposing through M9 after the fallback instant, and the first proposal wins."""
    w = world
    c = cast(w)
    _make_admin(w, c.cid, c.dave, c.erin)
    m = make_market(w, c.alice, c.cid, resolver=c.frank, subject=c.erin)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    place(m, c.dave, "YES", 5 * YAP)  # an admin with a position
    m = close_market(w, m)
    advance_to(w, m.fallback_at, 5)
    err = problem(propose(c.dave, m), 403, "NOT_ELIGIBLE")  # position
    other = problem(propose(c.erin, m), 403, "NOT_ELIGIBLE")  # the subject
    assert err["detail"] == other["detail"]  # one own-facts text, no reason that tells the two apart
    assert propose(c.alice, m, "YES").status_code == 201
    problem(propose(c.frank, m, "NO"), 409, "INVALID_STATE")  # the resolver lost the race: one proposal
    assert w.scalar("SELECT count(*) FROM resolution WHERE market_id = %s", m.id) == 1


def test_a_zero_stake_forecast_counts_as_a_position_for_the_fallback_proposer(world: World) -> None:
    """Integration decision (reputation §2.5, as for reviewers and voters): an admin who forecast without staking is not
    an eligible fallback proposer, with the same own-facts refusal as an admin with a position."""
    w = world
    c = cast(w)
    _make_admin(w, c.cid, c.dave, c.erin)
    m = make_market(w, c.alice, c.cid, resolver=c.frank)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    assert (
        c.dave.post(
            f"/api/v1/markets/{m.id}/forecast-revisions", {"probability": 70, "influence_declaration": "NO"}
        ).status_code
        == 201
    )
    m = close_market(w, m)
    advance_to(w, m.fallback_at, 5)
    with w.tx() as tx:
        assert resolution_slice.fallback_eligible(tx, m, c.dave.user_id) is False
        assert resolution_slice.fallback_eligible(tx, m, c.erin.user_id) is True
    problem(propose(c.dave, m), 403, "NOT_ELIGIBLE")
    assert propose(c.erin, m, "YES").status_code == 201


def test_fallback_and_resolver_proposals_end_at_void_at_and_the_market_is_void(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M9 and M9b accepted iff ``t < void_at``; at the instant M10 wins and every stake is refunded exactly."""
    w = world
    c = cast(w)
    for who, role in ((c.frank, "resolver"), (c.alice, "fallback")):
        m = closed_market(w, c, resolver=c.frank)
        with monkeypatch.context() as mp:
            assert _propose_at(w, mp, m.void_at - ONE, m, who).status == "PROPOSED", role
        m2 = closed_market(w, c, resolver=c.frank)
        with monkeypatch.context() as mp:
            with pytest.raises(InvalidState):
                _propose_at(w, mp, m2.void_at, m2, who)
            assert status(w, m2) == "CLOSED"  # the refused request's transaction rolled back, the void with it
            with w.tx() as tx:
                core.advance_by_id(tx, w.ctx, m2.id, frozen=core.Frozen.SKIP)  # the request's own advance commits M10
        assert status(w, m2) == "SETTLED"
        row = settlement(w, m2)
        assert (row["kind"], row["outcome"], row["void_cause"]) == ("EVENT_VOID", "CANCELLED", "RESOLVER_UNAVAILABLE")
        verify_settled(
            w, m2, outcome="CANCELLED", void_cause="RESOLVER_UNAVAILABLE", amounts={"Bob": 30 * YAP, "Carol": 20 * YAP}
        )
        assert w.postings(market_id=m2.id)[-1] == ("REFUND", {"escrow": -50 * YAP, "Bob": 30 * YAP, "Carol": 20 * YAP})


# --- event time ----------------------------------------------------------------------------------------------------------


def test_event_time_input_is_validated_before_anything_is_written(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c)
    url = f"/api/v1/markets/{m.id}/resolution"
    base = {"outcome": "YES", "evidence": EVIDENCE}

    def field(resp: Any, pointer: str, code: str) -> None:
        assert resp.status_code == 400, resp.text
        assert [(e["pointer"], e["code"]) for e in resp.json()["errors"]] == [(pointer, code)], resp.text

    field(c.alice.post(url, {**base, "outcome": "INVALID", "event_time": iso(m.close_at - timedelta(minutes=5))}),
          "/event_time", "NOT_ALLOWED")  # fmt: skip
    field(c.alice.post(url, {**base, "event_time": iso(m.close_at)}), "/event_time", "TOO_LATE")  # bound exclusive
    field(c.alice.post(url, {**base, "event_time": iso(m.close_at + timedelta(hours=1))}), "/event_time", "TOO_LATE")
    for bad in ("yesterday", "2026-12-03 10:00:00", "2026-12-03T10:00:00+01:00", 12):
        assert c.alice.post(url, {**base, "event_time": bad}).status_code == 400, bad
    field(c.alice.post(url, {**base, "note": "free text"}), "/note", "NOT_ALLOWED")  # no resolution note is stored
    assert w.scalar("SELECT count(*) FROM resolution WHERE market_id = %s", m.id) == 0 and status(w, m) == "CLOSED"
    ok = c.alice.post(url, {**base, "event_time": iso(m.close_at - ONE)})  # the last accepted microsecond
    assert ok.status_code == 201, ok.text
    assert ok.json()["data"]["resolution"]["event_time"] == iso(m.close_at - ONE)
    assert entries(w, c.cid)["RESOLUTION_PROPOSED"][0]["event_time"] == iso(m.close_at - ONE)


def _event_time_scenario(w: World, c: Any, **kw: Any) -> tuple[core.Market, Any]:
    """Bob YES 30 and Dave NO 10 before the event time ``E``; Carol NO 20 after it. Returns the closed market and E."""
    m = make_market(w, c.alice, c.cid, close_in=3600, **kw)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.dave, "NO", 10 * YAP)
    w.advance_clock(600)
    event = w.now()
    w.advance_clock(30)
    place(m, c.carol, "NO", 20 * YAP)
    return close_market(w, m), event


def test_event_time_cutoff_settles_late_stakes_as_refunds_through_the_engine(world: World) -> None:
    """Proposal YES with ``E``: only the stakes before ``E`` compete (YES 30 vs NO 10 → Bob 40), Carol's later 20 is
    refunded in full and not scored. Independent figures: 60 in escrow = 40 + 20."""
    w = world
    c = cast(w)
    m, event = _event_time_scenario(w, c)
    resp = propose(c.alice, m, "YES", event_time=iso(event))
    assert resp.status_code == 201, resp.text
    assert resp.json()["data"]["resolution"]["event_time"] == iso(event)
    advance_to(w, refresh(w, m).next_due_at, 5)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    assert (w.balance(c.bob), w.balance(c.carol), w.balance(c.dave)) == (110 * YAP, 100 * YAP, 90 * YAP)
    row = settlement(w, m)
    assert (row["kind"], row["outcome"], row["late_refund"], row["event_time"]) == ("WINNER", "YES", 20 * YAP, event)
    verify_settled(w, m, outcome="YES", amounts={"Bob": 40 * YAP, "Carol": 20 * YAP, "Dave": 0})
    summary = c.bob.get(f"/api/v1/markets/{m.id}").json()["data"]["settlement_summary"]
    assert summary["event_time"] == iso(event) and summary["scored"] is True


@pytest.mark.parametrize(("decision", "outcome"), [("CONFIRM", None), ("CHANGE", "YES")])
def test_event_time_is_kept_only_while_the_proposed_outcome_stands(
    world: World, decision: str, outcome: str | None
) -> None:
    """Proposal NO with ``E``, disputed, decided by the reviewer. CONFIRM keeps ``E`` (YES 30 vs NO 10 → Dave 40, Carol
    refunded 20); CHANGE to YES drops it, so Carol's stake counts again (YES 30 vs NO 30 → Bob 60, no refund)."""
    w = world
    c = cast(w)
    m, event = _event_time_scenario(w, c, reviewer=c.erin)
    assert propose(c.alice, m, "NO", event_time=iso(event)).status_code == 201
    assert dispute(c.bob, m).status_code == 201
    body = {"decision": decision, "reason": "Checked the sources.", **({"outcome": outcome} if outcome else {})}
    assert c.erin.post(f"/api/v1/markets/{m.id}/dispute/decision", body).status_code == 200
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    row = settlement(w, m)
    if decision == "CONFIRM":
        assert decided["event_time"] == iso(event) and row["event_time"] == event and row["late_refund"] == 20 * YAP
        amounts = {"Bob": 0, "Carol": 20 * YAP, "Dave": 40 * YAP}
    else:
        assert decided["event_time"] is None and row["event_time"] is None and row["late_refund"] == 0
        amounts = {"Bob": 60 * YAP, "Carol": 0, "Dave": 0}
    verify_settled(w, m, outcome="NO" if decision == "CONFIRM" else "YES", amounts=amounts)


# --- M11 / M13: open and join --------------------------------------------------------------------------------------------


def test_join_adds_a_claim_with_its_own_entry_and_keeps_the_deadlines(world: World) -> None:
    """Carol joins Bob's dispute: ``DISPUTE_JOINED`` (claim hash rebuilt independently), a second claim, the reviewer's
    deadline and the market's due time unchanged; the proposer, a non-participant and a repeat are refused."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    assert propose(c.alice, m, "YES").status_code == 201
    assert dispute(c.bob, m).status_code == 201
    opened = refresh(w, m)
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", m.id)
    problem(dispute(c.alice, m), 403, "NOT_ELIGIBLE")  # the proposer
    problem(dispute(c.dave, m), 403, "NOT_PARTICIPANT")
    problem(dispute(c.bob, m), 409, "ALREADY_CLAIMANT")
    joined = c.carol.post(
        f"/api/v1/markets/{m.id}/disputes",
        {"ground": "EVIDENCE_INSUFFICIENT", "reason": "The note is vague.", "evidence": [{"kind": "LINK", "url": "https://e.test/a"}]},
    )  # fmt: skip
    assert joined.status_code == 201, joined.text
    view = joined.json()["data"]
    assert [x["is_mine"] for x in view["claims"]] == [False, True] and view["claims"][1][
        "ground"
    ] == "EVIDENCE_INSUFFICIENT"
    assert view["claims"][1]["evidence"][0]["url"] == "https://e.test/a"
    assert view["claims"][1]["claimant"]["member"]["cmid"] == w.cmid(c.cid, c.carol)
    problem(dispute(c.carol, m), 409, "ALREADY_CLAIMANT")
    after = refresh(w, m)
    assert after.status == "DISPUTED" and after.next_due_at == opened.next_due_at == deadline
    assert after.last_event_at >= opened.last_event_at
    entry = entries(w, c.cid)["DISPUTE_JOINED"]
    assert len(entry) == 1
    assert entry[0]["claimant"] == w.cmid(c.cid, c.carol)
    assert entry[0]["claim_hash"] == claim_hash(w, c.cid, m.id, c.carol.user_id, added_by=w.cmid(c.cid, c.carol))
    assert entries(w, c.cid)["DISPUTE_OPENED"][0]["claim_hash"] == claim_hash(
        w, c.cid, m.id, c.bob.user_id, added_by=w.cmid(c.cid, c.bob)
    )
    assert w.scalar("SELECT count(*) FROM dispute WHERE market_id = %s", m.id) == 1
    assert [e["step"] for e in entries(w, c.cid)["DISPUTE_DECIDER_ASSIGNED"]] == ["REVIEWER"]  # a join assigns nobody


def test_two_disputes_at_once_the_second_is_a_join(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "YES")
    first, second = dispute(c.bob, m), dispute(c.carol, m)
    assert (first.status_code, second.status_code) == (201, 201)
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 2 and w.scalar("SELECT count(*) FROM dispute") == 1
    assert [e["claimant"] for e in entries(w, c.cid)["DISPUTE_JOINED"]] == [w.cmid(c.cid, c.carol)]


def test_names_hidden_join_names_the_claimant_by_pseudonym_only(world: World) -> None:
    """PRV-R4/D63: in a names-hidden market the joiner appears as ``pmid`` in the log and by pseudonym in the view of
    every other member; no cmid of a claimant is logged or served."""
    w = world
    c = cast(w)
    m = closed_market(w, c, visibility="NAMES_HIDDEN", reviewer=c.erin)
    propose(c.alice, m, "YES")
    assert dispute(c.bob, m).status_code == 201
    assert dispute(c.carol, m).status_code == 201
    joined = entries(w, c.cid)["DISPUTE_JOINED"][0]
    cmids = {w.cmid(c.cid, x) for x in w.members.values()}
    assert joined["claimant"] not in cmids
    pmid = w.rows("SELECT pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s", m.id, c.carol.user_id)[0][
        0
    ]
    assert joined["claimant"] == pmid
    assert joined["claim_hash"] == claim_hash(w, c.cid, m.id, c.carol.user_id, added_by=pmid)
    for viewer in (c.dave, c.erin, c.alice):
        text = viewer.get(f"/api/v1/markets/{m.id}/dispute").text
        assert not any(x in text for x in cmids - {w.cmid(c.cid, c.erin), w.cmid(c.cid, c.alice)})
        assert all(
            cl["claimant"]["author_kind"] == "PSEUDONYM"
            for cl in viewer.get(f"/api/v1/markets/{m.id}/dispute").json()["data"]["claims"]
        )


def test_join_and_dispute_window_boundaries(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dispute and join accepted iff ``t < window_ends_at``; at the instant the proposal settles (M12) or the request
    gets ``DISPUTE_WINDOW_CLOSED`` and changes nothing."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin, extra=[(c.dave, "YES", 5 * YAP)])
    propose(c.alice, m, "YES")
    end = w.scalar("SELECT window_ends_at FROM resolution WHERE market_id = %s", m.id)
    m2 = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m2, "YES")
    end2 = w.scalar("SELECT window_ends_at FROM resolution WHERE market_id = %s", m2.id)

    def open_(who: Any, market: core.Market) -> Any:
        with w.tx() as tx:
            return resolution_slice.open_dispute(
                tx, w.ctx, market_id=market.id, user_id=who.user_id, ground="OTHER", reason="r", evidence=[]
            )

    with monkeypatch.context() as mp:
        pinned(mp, end - ONE)
        assert open_(c.bob, m).status == "DISPUTED"  # the last microsecond
        assert open_(c.carol, m).status == "DISPUTED"  # a join at the same instant
        pinned(mp, end)
        with pytest.raises(DisputeWindowClosed):
            open_(c.dave, m)  # a participant who has not claimed yet: one microsecond too late
    assert (
        w.scalar(
            "SELECT count(*) FROM dispute_claim WHERE dispute_id = (SELECT id FROM dispute WHERE market_id = %s)", m.id
        )
        == 2
    )
    with monkeypatch.context() as mp:
        pinned(mp, end2)
        with pytest.raises(DisputeWindowClosed):
            open_(c.bob, m2)
        assert status(w, m2) == "PROPOSED"  # the refused request rolled back its own M12
        with w.tx() as tx:
            core.advance_by_id(tx, w.ctx, m2.id, frozen=core.Frozen.SKIP)
    assert status(w, m2) == "SETTLED"
    verify_settled(w, m2, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})


def test_join_after_the_window_while_the_dispute_is_still_open(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "YES")
    assert dispute(c.bob, m).status_code == 201
    end = w.scalar("SELECT window_ends_at FROM resolution WHERE market_id = %s", m.id)
    with monkeypatch.context() as mp:
        pinned(mp, end)
        with pytest.raises(DisputeWindowClosed), w.tx() as tx:
            resolution_slice.open_dispute(
                tx, w.ctx, market_id=m.id, user_id=c.carol.user_id, ground="OTHER", reason="r", evidence=[]
            )
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 1 and status(w, m) == "DISPUTED"


def test_join_continues_during_a_settlement_freeze_and_while_the_vote_is_open(world: World) -> None:
    """M13 moves no YAP: it works under ``settlement_frozen`` and also once the vote is open (no reviewer)."""
    w = world
    c = cast(w)
    m = closed_market(w, c)  # no named reviewer: the vote opens with the dispute
    propose(c.alice, m, "YES")
    assert dispute(c.bob, m).status_code == 201
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
    freeze_settlement(w)
    assert dispute(c.carol, m).status_code == 201
    lift_settlement(w)
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 2


def test_join_after_the_decision_is_refused(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "YES")
    dispute(c.bob, m)
    assert (
        c.erin.post(
            f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "CONFIRM", "reason": "Confirmed."}
        ).status_code
        == 200
    )
    problem(dispute(c.carol, m), 409, "DISPUTE_WINDOW_CLOSED")
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 1


# --- M14: the named reviewer --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "kind", "posting", "amounts"),
    [
        ({"decision": "CONFIRM"}, "SETTLEMENT", {"escrow": -50 * YAP, "Carol": 50 * YAP}, {"Bob": 0, "Carol": 50 * YAP}),
        ({"decision": "CHANGE", "outcome": "YES"}, "SETTLEMENT", {"escrow": -50 * YAP, "Bob": 50 * YAP}, {"Bob": 50 * YAP, "Carol": 0}),
        ({"decision": "INVALID"}, "REFUND", {"escrow": -50 * YAP, "Bob": 30 * YAP, "Carol": 20 * YAP}, {"Bob": 30 * YAP, "Carol": 20 * YAP}),
    ],
)  # fmt: skip
def test_reviewer_decision_settles_in_its_transaction_with_exact_amounts(
    world: World, body: dict[str, str], kind: str, posting: dict[str, int], amounts: dict[str, int]
) -> None:
    """Proposal NO, disputed by Bob. CONFIRM: Carol 50; CHANGE to YES: Bob 50; INVALID: 30 and 20 refunded."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "NO")
    dispute(c.bob, m)
    r = c.erin.post(f"/api/v1/markets/{m.id}/dispute/decision", {"reason": "Checked.", **body})
    assert r.status_code == 200 and r.json()["data"]["status"] == "SETTLED", r.text
    assert w.postings(market_id=m.id)[-1] == (kind, posting)
    outcome = body.get("outcome") or ("INVALID" if body["decision"] == "INVALID" else "NO")
    row = settlement(w, m)
    assert row["outcome"] == outcome  # an INVALID decision is an event void with outcome INVALID (not a CANCELLED void)
    verify_settled(w, m, outcome=outcome, amounts=amounts)
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    assert (decided["decided_by"], decided["decider"], decided["votes_root"]) == (
        "REVIEWER",
        w.cmid(c.cid, c.erin),
        None,
    )
    view = c.bob.get(f"/api/v1/markets/{m.id}/dispute").json()["data"]
    assert view["status"] == "DECIDED" and view["decision"]["decided_by_kind"] == "REVIEWER" and view["my_vote"] is None
    problem(
        c.erin.post(f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "CONFIRM", "reason": "Again."}),
        409,
        "INVALID_STATE",
    )


def test_reviewer_decision_refusals(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "NO")
    url = f"/api/v1/markets/{m.id}/dispute/decision"
    problem(c.erin.post(url, {"decision": "CONFIRM", "reason": "Too early."}), 409, "INVALID_STATE")  # nothing disputed
    dispute(c.bob, m)
    for who in (c.dave, c.bob, c.alice):  # anyone but the named reviewer
        problem(who.post(url, {"decision": "CONFIRM", "reason": "Me."}), 403, "NOT_ELIGIBLE")
    for body, pointer, code in (
        ({"decision": "CHANGE", "reason": "r"}, "/outcome", "REQUIRED"),
        ({"decision": "CHANGE", "outcome": "NO", "reason": "r"}, "/outcome", "MUST_DIFFER"),
        ({"decision": "CHANGE", "outcome": "INVALID", "reason": "r"}, "/outcome", "NOT_ALLOWED"),
        ({"decision": "CONFIRM", "outcome": "YES", "reason": "r"}, "/outcome", "NOT_ALLOWED"),
    ):
        r = c.erin.post(url, body)
        assert r.status_code == 400 and (r.json()["errors"][0]["pointer"], r.json()["errors"][0]["code"]) == (
            pointer,
            code,
        )
    freeze_settlement(w)
    problem(c.erin.post(url, {"decision": "CONFIRM", "reason": "Frozen."}), 503, "SETTLEMENT_FROZEN")
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0 and status(w, m) == "DISPUTED"
    lift_settlement(w)
    assert c.erin.post(url, {"decision": "CONFIRM", "reason": "Now."}).status_code == 200


def test_reviewer_decision_boundary_at_the_deadline(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accepted iff ``t < decider_deadline``; at the instant the vote opens (M14a) and the decision is refused with
    ``INVALID_STATE`` — the reviewer's step is over, not the reviewer's eligibility."""
    w = world
    c = cast(w)
    pair = []
    for _ in range(2):
        m = closed_market(w, c, reviewer=c.erin)
        propose(c.alice, m, "NO")
        dispute(c.bob, m)
        pair.append((m, w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", m.id)))

    def decide(m: core.Market) -> Any:
        with w.tx() as tx:
            return resolution_slice.decide(
                tx, w.ctx, market_id=m.id, user_id=c.erin.user_id, decision="CONFIRM", outcome=None, reason="ok"
            )

    (before, d1), (at, d2) = pair
    with monkeypatch.context() as mp:
        pinned(mp, d1 - ONE)
        assert decide(before).status == "SETTLED"
    with monkeypatch.context() as mp:
        pinned(mp, d2)
        with pytest.raises(InvalidState):
            decide(at)
        assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", at.id) == "OPEN"  # rolled back
        with w.tx() as tx:
            core.advance_by_id(tx, w.ctx, at.id, frozen=core.Frozen.SKIP)  # the request's own advance opens the vote
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", at.id) == "VOTING"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 1


def test_reviewer_eligibility_is_evaluated_from_the_callers_own_facts(world: World) -> None:
    """§6.1: a reviewer who is (or became) a claimant, or who is no longer an active member, is not eligible; anyone
    but the named reviewer is refused by the decision operation."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    propose(c.alice, m, "NO")
    dispute(c.bob, m)
    with w.pool.connection() as conn:
        active = {x.user_id for x in w.members.values()}
        wanted = {"proposer": c.alice.user_id}
        assert resolution_slice.reviewer_eligible(
            conn, refresh(w, m), c.erin.user_id, active, claimants={c.bob.user_id}, **wanted
        )
        assert not resolution_slice.reviewer_eligible(
            conn, refresh(w, m), c.erin.user_id, active, claimants={c.erin.user_id}, **wanted
        )
        assert not resolution_slice.reviewer_eligible(
            conn, refresh(w, m), c.erin.user_id, active - {c.erin.user_id}, claimants=set(), **wanted
        )
    with pytest.raises(NotEligible), w.tx() as tx:
        resolution_slice.decide(
            tx, w.ctx, market_id=m.id, user_id=c.dave.user_id, decision="CONFIRM", outcome=None, reason="x"
        )
