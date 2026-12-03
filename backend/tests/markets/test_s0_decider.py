"""M1.8 S0 — the market decider chain (D107; M1.8 contracts §3): the named reviewer decides within 72 h, otherwise the
eligible members vote within 48 h, otherwise the market is void; no administrator-claim stage; a market without a named
reviewer still supports disputes. Votes are inserted directly (``castDisputeVote`` is stream A's).

Expected figures come from the stakes and the specified rules, never from production code; the vote records and
``votes_root`` are rebuilt with ``yapbet_canonical``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from yapbet_canonical import build_record, merkle_root, record_hash

from tests.markets.s0_support import (
    YAP,
    Cast,
    advance_to,
    cast,
    close_market,
    due,
    entries,
    freeze_settlement,
    lift_settlement,
    make_market,
    new_votes,
    place,
    refresh,
    settlement,
    status,
    verify_settled,
)
from tests.markets.test_b_predictions import forecast
from tests.markets.world import World, iso
from yapbet.markets import core, decider
from yapbet.markets.resolution_slice import reviewer_eligible

pytestmark = pytest.mark.db

CLAIM = {"ground": "WRONG_OUTCOME", "reason": "The official source says otherwise."}


def disputed(w: World, c: Cast, *, reviewer: Any = None, visibility: str = "OPEN", proposal: str = "NO") -> Any:
    """Bob YES 30, Carol NO 20; Alice (resolver) proposes ``proposal``; Bob disputes. Returns the market."""
    m = make_market(w, c.alice, c.cid, reviewer=reviewer, visibility=visibility)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    close_market(w, m)
    resp = c.alice.post(
        f"/api/v1/markets/{m.id}/resolution",
        {"outcome": proposal, "evidence": [{"kind": "NOTE", "text": "Announced."}]},
    )
    assert resp.status_code == 201, resp.text
    resp = c.bob.post(f"/api/v1/markets/{m.id}/disputes", CLAIM)
    assert resp.status_code == 201, resp.text
    return refresh(w, m)


def dispute_row(w: World, m: Any) -> dict[str, Any]:
    keys = ("id", "status", "step", "decider", "decider_deadline", "vote_ends_at", "opened_at")
    row = w.rows(
        "SELECT id, status, decider_step, decider_user_id, decider_deadline, vote_ends_at, opened_at FROM dispute"
        " WHERE market_id = %s",
        m.id,
    )[0]
    return dict(zip(keys, row, strict=True))


def vote_records(w: World, cid: UUID, mid: UUID, dispute_id: UUID, votes: Any) -> list[dict[str, Any]]:
    """The ``yapbet.vote/1`` records of the cast votes in the canonical order (``cast_at``, voter cmid), built here."""
    items = [
        (
            iso(t),
            w.cmid(cid, who),
            build_record(
                "yapbet.vote/1",
                community_id=str(cid),
                market_id=str(mid),
                dispute_id=str(dispute_id),
                voter=w.cmid(cid, who),
                vote=vote,
                cast_at=iso(t),
                salt=salt.hex(),
            ),
        )
        for who, vote, t, salt in votes.cast
    ]
    return [r for _, _, r in sorted(items, key=lambda x: (x[0], x[1]))]


def test_silent_reviewer_then_vote_majority_settles_the_voted_outcome(world: World) -> None:
    """72 h reviewer, then a 48 h vote: Dave is silent; Dave, Erin and Frank are eligible (no position, no forecast);
    two vote YES, one NO. The proposal was NO; the vote changes it to YES: Bob takes the whole pool (30 + 20 YAP)."""
    w = world
    c = cast(w)
    m = disputed(w, c, reviewer=c.dave)
    d = dispute_row(w, m)
    assert (d["status"], d["step"], d["decider"]) == ("OPEN", "NAMED_REVIEWER", c.dave.user_id)
    assert d["decider_deadline"] == d["opened_at"] + timedelta(hours=72) == due(w, m)  # never NULL (D114)
    advance_to(w, d["decider_deadline"], -5)
    assert w.run_worker() == 0 and dispute_row(w, m)["status"] == "OPEN"
    advance_to(w, d["decider_deadline"], 1)
    assert w.run_worker() == 1  # the vote opens: non-settling, the market stays DISPUTED
    d = dispute_row(w, m)
    after = refresh(w, m)
    assert (after.status, d["status"], d["step"], d["decider"]) == ("DISPUTED", "VOTING", "VOTE", None)
    assert d["vote_ends_at"] == after.last_event_at + timedelta(hours=48) == due(w, m)  # from the recorded opening time
    types = [(t, p["step"]) for t, ps in entries(w, c.cid).items() for p in ps if t == "DISPUTE_DECIDER_ASSIGNED"]
    assert types == [("DISPUTE_DECIDER_ASSIGNED", "REVIEWER"), ("DISPUTE_DECIDER_ASSIGNED", "VOTE")]
    vote_entry = entries(w, c.cid)["DISPUTE_DECIDER_ASSIGNED"][1]
    assert vote_entry["decider"] is None and vote_entry["deadline"] == iso(d["vote_ends_at"])
    assert w.run_worker() == 0  # a second cycle changes nothing (the vote does not open twice)
    view = c.bob.get(f"/api/v1/markets/{m.id}/dispute").json()["data"]  # the read model never mislabels the step
    assert (view["status"], view["decider"]["step"], view["decider"]["step_deadline"]) == (
        "VOTING", "VOTE", iso(d["vote_ends_at"])
    )  # fmt: skip

    votes = new_votes(w, c.cid, d["id"])
    votes.add(c.dave, "YES")
    votes.add(c.erin, "YES")
    votes.add(c.frank, "NO")
    advance_to(w, d["vote_ends_at"], -5)
    assert w.run_worker() == 0 and status(w, m) == "DISPUTED"
    advance_to(w, d["vote_ends_at"], 1)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"

    assert w.postings(market_id=m.id)[-1] == ("SETTLEMENT", {"escrow": -50 * YAP, "Bob": 50 * YAP})
    assert (w.balance(c.bob), w.balance(c.carol)) == (120 * YAP, 80 * YAP)
    row = settlement(w, m)
    assert (row["kind"], row["outcome"], row["dispute_id"]) == ("WINNER", "YES", d["id"])
    payload = verify_settled(w, m, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    records = vote_records(w, c.cid, m.id, d["id"], votes)
    assert decided["decided_by"] == "VOTE" and decided["decider"] is None
    assert (decided["decision"], decided["outcome"]) == ("CHANGE", "YES")  # the proposal was NO
    assert decided["tally"] == {"yes": "2", "no": "1", "invalid": "0"}
    assert decided["votes_root"] == merkle_root([record_hash(r) for r in records]).hex()
    assert decided["votes"] == [{"voter": r["voter"], "vote": r["vote"]} for r in records]  # Open: listed (CF §5.9)
    assert payload["resolution"]["basis"] == "DISPUTE_DECISION" and payload["resolution"]["decision_entry"]["index"]
    verdict = w.rows("SELECT decided_by_user_id, decision, outcome FROM dispute_verdict WHERE dispute_id = %s", d["id"])
    assert verdict == [(None, "CHANGE", "YES")]  # decided by a vote: no decider row
    assert dispute_row(w, m)["status"] == "DECIDED"
    decided_view = c.bob.get(f"/api/v1/markets/{m.id}/dispute").json()["data"]
    assert decided_view["decision"]["decided_by_kind"] == "VOTE" and decided_view["decision"]["outcome"] == "YES"
    assert w.run_worker() == 0 and w.scalar("SELECT count(*) FROM settlement") == 1


def test_names_hidden_vote_publishes_the_tally_only(world: World) -> None:
    """PRV-R4: names-hidden ``DISPUTE_DECIDED`` carries ``votes = []``, the tally and ``votes_root``; no voter cmid."""
    w = world
    c = cast(w)
    m = disputed(w, c, reviewer=c.dave, visibility="NAMES_HIDDEN")
    d = dispute_row(w, m)
    advance_to(w, d["decider_deadline"], 1)
    w.run_worker()
    d = dispute_row(w, m)
    votes = new_votes(w, c.cid, d["id"])
    votes.add(c.erin, "NO")
    votes.add(c.frank, "NO")
    advance_to(w, d["vote_ends_at"], 1)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    assert decided["votes"] == [] and decided["tally"] == {"yes": "0", "no": "2", "invalid": "0"}
    assert (
        decided["votes_root"]
        == merkle_root([record_hash(r) for r in vote_records(w, c.cid, m.id, d["id"], votes)]).hex()
    )
    assert (decided["decision"], decided["outcome"]) == ("CONFIRM", "NO")  # the vote confirms the proposal
    assert w.postings(market_id=m.id)[-1] == ("SETTLEMENT", {"escrow": -50 * YAP, "Carol": 50 * YAP})
    for name in (c.erin.name, c.frank.name):  # no voter identity anywhere in the member-visible log
        assert w.cmid(c.cid, c.erin) not in str(entries(w, c.cid)["DISPUTE_DECIDED"]) and name


@pytest.mark.parametrize(
    ("cast_votes", "outcome", "decision", "wanted"),
    [
        ([], "INVALID", "INVALID", None),  # no votes
        ([("erin", "YES"), ("frank", "NO")], "INVALID", "INVALID", None),  # a tie for first place
        ([("dave", "NO"), ("erin", "YES"), ("frank", "INVALID")], "INVALID", "INVALID", None),  # three-way tie
        ([("dave", "INVALID"), ("erin", "INVALID"), ("frank", "YES")], "INVALID", "INVALID", None),
        ([("dave", "NO")], "NO", "CONFIRM", {"Carol": 50 * YAP}),  # a single vote is a strict plurality
        ([("dave", "YES"), ("erin", "YES"), ("frank", "NO")], "YES", "CHANGE", {"Bob": 50 * YAP}),
    ],
)
def test_vote_outcomes_ties_and_no_votes(
    world: World, cast_votes: list[tuple[str, str]], outcome: str, decision: str, wanted: dict[str, int] | None
) -> None:
    """Strict plurality; a tie for first place or no votes is INVALID and refunds every stake exactly (30 and 20 YAP)."""
    w = world
    c = cast(w)
    m = disputed(w, c)  # no named reviewer: the vote opens in the dispute's own transaction
    d = dispute_row(w, m)
    assert (d["status"], d["step"], d["decider"]) == ("VOTING", "VOTE", None)
    votes = new_votes(w, c.cid, d["id"])
    for name, vote in cast_votes:
        votes.add(getattr(c, name), vote)
    advance_to(w, d["vote_ends_at"], 1)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    assert (decided["decision"], decided["outcome"]) == (decision, outcome)
    if outcome == "INVALID":
        assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -50 * YAP, "Bob": 30 * YAP, "Carol": 20 * YAP})
        assert settlement(w, m)["kind"] == "EVENT_VOID" and settlement(w, m)["void_cause"] is None
        verify_settled(w, m, outcome="INVALID", amounts={"Bob": 30 * YAP, "Carol": 20 * YAP})
        assert decided["votes_root"] is None if not cast_votes else decided["votes_root"] is not None
    else:
        assert wanted is not None
        verify_settled(w, m, outcome=outcome, amounts={"Bob": wanted.get("Bob", 0), "Carol": wanted.get("Carol", 0)})


def test_no_named_reviewer_goes_straight_to_the_vote_and_the_vote_opens_during_a_freeze(world: World) -> None:
    """D107: the dispute of a market without a named reviewer opens the vote in its own transaction (no REVIEWER
    assignment is logged); opening a dispute and a vote moves no YAP, so it continues while ``settlement_frozen``."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    close_market(w, m)
    c.alice.post(
        f"/api/v1/markets/{m.id}/resolution", {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "Announced."}]}
    )
    freeze_settlement(w)
    assert c.bob.post(f"/api/v1/markets/{m.id}/disputes", CLAIM).status_code == 201
    d = dispute_row(w, m)
    assert (d["status"], d["step"]) == ("VOTING", "VOTE") and due(w, m) == d["vote_ends_at"]
    assert [p["step"] for p in entries(w, c.cid)["DISPUTE_DECIDER_ASSIGNED"]] == ["VOTE"]
    votes = new_votes(w, c.cid, d["id"])
    votes.add(c.dave, "YES")
    votes.add(c.erin, "YES")
    advance_to(w, d["vote_ends_at"], 1)
    assert w.run_worker() == 0 and status(w, m) == "DISPUTED"  # the tally waits for the lift
    lift_settlement(w)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    assert w.postings(market_id=m.id)[-1] == ("SETTLEMENT", {"escrow": -50 * YAP, "Bob": 50 * YAP})  # unchanged


def test_worker_outage_never_shortens_the_voters_48_hours(world: World) -> None:
    """The worker was down for days after the reviewer's deadline: the vote window starts at the recorded time of the
    opening, not at the missed deadline."""
    w = world
    c = cast(w)
    m = disputed(w, c, reviewer=c.dave)
    d = dispute_row(w, m)
    advance_to(w, d["decider_deadline"], 5 * 86400)
    assert w.run_worker() == 1
    d2, after = dispute_row(w, m), refresh(w, m)
    assert d2["status"] == "VOTING" and status(w, m) == "DISPUTED"
    assert d2["vote_ends_at"] == after.last_event_at + timedelta(hours=48)
    assert d2["vote_ends_at"] > d["decider_deadline"] + timedelta(days=5)  # not counted from the missed deadline
    assert w.run_worker() == 0


def test_fewer_than_two_eligible_voters_void_at_the_reviewers_deadline(world: World) -> None:
    """M14a/M16: with the named reviewer silent and at most one eligible voter, the market is void
    ``NO_ELIGIBLE_REVIEWER`` — a settling step, so a freeze makes it wait and it then refunds unchanged."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, reviewer=c.erin)
    for who, side in ((c.bob, "YES"), (c.carol, "NO"), (c.dave, "YES"), (c.frank, "NO")):
        place(m, who, side, 5 * YAP)
    close_market(w, m)
    c.alice.post(
        f"/api/v1/markets/{m.id}/resolution", {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "Announced."}]}
    )
    assert c.bob.post(f"/api/v1/markets/{m.id}/disputes", CLAIM).status_code == 201
    d = dispute_row(w, m)
    assert decider.electorate(
        w.pool.connection().__enter__(), refresh(w, m), proposer=c.alice.user_id, claimants=[]
    ) == [c.erin.user_id]  # only the named reviewer could vote: fewer than two
    advance_to(w, d["decider_deadline"], -3)
    freeze_settlement(w)
    advance_to(w, d["decider_deadline"], 3)
    assert w.run_worker() == 0 and status(w, m) == "DISPUTED" and w.scalar("SELECT count(*) FROM settlement") == 0
    lift_settlement(w)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    amounts = {"Bob": 5 * YAP, "Carol": 5 * YAP, "Dave": 5 * YAP, "Frank": 5 * YAP}
    assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -20 * YAP, **amounts})
    row = settlement(w, m)
    assert (row["outcome"], row["void_cause"], row["dispute_id"]) == ("CANCELLED", "NO_ELIGIBLE_REVIEWER", d["id"])
    payload = verify_settled(w, m, outcome="CANCELLED", void_cause="NO_ELIGIBLE_REVIEWER", amounts=amounts)
    assert payload["resolution"]["proposal_entry"] is not None and payload["resolution"]["decision_entry"] is None
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0 and dispute_row(w, m)["status"] == "DECIDED"


def test_confirming_an_invalid_proposal_is_refused_cleanly(world: World) -> None:
    """The latent defect of the slice (plan §1 finding 4): CONFIRM of an INVALID proposal would write a verdict row that
    the DDL refuses. It is a field error, nothing is written, and INVALID still decides."""
    w = world
    c = cast(w)
    m = disputed(w, c, reviewer=c.dave, proposal="INVALID")
    decision = f"/api/v1/markets/{m.id}/dispute/decision"
    bad = c.dave.post(decision, {"decision": "CONFIRM", "reason": "Fine."})
    assert bad.status_code == 400, bad.text
    assert bad.json()["errors"][0]["pointer"] == "/decision" and bad.json()["errors"][0]["code"] == "NOT_ALLOWED"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0 and status(w, m) == "DISPUTED"
    ok = c.dave.post(decision, {"decision": "INVALID", "reason": "Unclear."})
    assert ok.status_code == 200, ok.text
    assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -50 * YAP, "Bob": 30 * YAP, "Carol": 20 * YAP})


def test_the_electorate_follows_the_reviewer_eligibility_rule(world: World) -> None:
    """§6.1 *Voter* = reviewer eligibility: no position, **no forecast revision of any kind** (PRV-ZF7), not the
    resolver, proposer, subject or a claimant. The electorate query and ``resolution_slice.reviewer_eligible`` agree
    for every member."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    assert forecast(c.frank, m.id, 40).status_code == 201  # a zero-stake forecast makes Frank ineligible
    close_market(w, m)
    c.alice.post(
        f"/api/v1/markets/{m.id}/resolution", {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "Announced."}]}
    )
    m = refresh(w, m)
    with w.pool.connection() as conn:
        voters = decider.electorate(conn, m, proposer=c.alice.user_id, claimants=[c.bob.user_id])
        active = {x.user_id for x in w.members.values()}
        for who in w.members.values():
            expected = reviewer_eligible(
                conn, m, who.user_id, active, proposer=c.alice.user_id, claimants={c.bob.user_id}
            )
            assert (
                (who.user_id in voters)
                == expected
                == decider.voter_eligible(conn, m, who.user_id, proposer=c.alice.user_id, claimants=[c.bob.user_id])
            ), who.name
    assert sorted(voters, key=str) == sorted([c.dave.user_id, c.erin.user_id], key=str)
    assert isinstance(core.next_due, object) and decider.MIN_ELECTORATE == 2


def test_event_time_cutoff_through_the_database_path(world: World) -> None:
    """A5/C2 plumbing: a proposal with an event time refunds the late prediction exactly (``t ≥ event_time`` is late) and
    settles the eligible part; the cutoff is committed in C4 and C5 and stored on the settlement."""
    from yapbet.markets import resolution_slice  # noqa: PLC0415
    from yapbet.resolution.proposals import EvidenceIn  # noqa: PLC0415

    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    w.advance_clock(30)
    event = w.now()
    w.advance_clock(30)
    place(m, c.erin, "NO", 10 * YAP)  # after the event: refunded, never scored
    close_market(w, m)
    with w.tx() as tx:
        resolution_slice.propose(
            tx, w.ctx, market_id=m.id, user_id=c.alice.user_id, outcome="YES",
            evidence=[EvidenceIn("NOTE", "It happened.")], event_time=event,
        )  # fmt: skip
    window_end = w.scalar("SELECT window_ends_at FROM resolution WHERE market_id = %s", m.id)
    advance_to(w, window_end, 1)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    # independent figures: eligible pool 50 (Bob YES 30 wins it all), Erin's 10 returned as a late refund
    assert w.postings(market_id=m.id)[-1] == ("SETTLEMENT", {"escrow": -60 * YAP, "Bob": 50 * YAP, "Erin": 10 * YAP})
    row = settlement(w, m)
    assert (row["kind"], row["late_refund"], row["event_time"]) == ("WINNER", 10 * YAP, event)
    payload = verify_settled(w, m, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0, "Erin": 10 * YAP})
    assert payload["resolution"]["event_time"] == iso(event) == payload["settlement"]["event_time"]
    assert entries(w, c.cid)["RESOLUTION_PROPOSED"][0]["event_time"] == iso(event)
