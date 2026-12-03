"""M1.8 stream A — ``castDisputeVote`` (V1): the secret, salted, final vote of an eligible member; its ``VOTE`` receipt
(no new receipt kind, D109); the tally by strict plurality through the engine; ``votes_root`` and every ``yapbet.vote/1``
record recomputed with ``yapbet_canonical``; names-hidden privacy (T-PRV-07: one refusal for every ineligibility, no
voter identity, no vote visible before the close); boundary instants and the freeze matrix row.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from yapbet_canonical import build_record, record_hash

from tests.challenges.b_support import verified
from tests.markets.a18_support import (
    claim_hash,
    closed_market,
    dispute,
    pinned,
    propose,
    vote,
    votes_root,
    vworld,
)
from tests.markets.a_support import problem, same_404
from tests.markets.s0_support import (
    YAP,
    Cast,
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
from tests.markets.test_b_predictions import forecast
from tests.markets.world import World, iso
from yapbet.errors import InvalidState
from yapbet.markets import core, votes
from yapbet.resolution.errors import NotEligible

pytestmark = pytest.mark.db
world = vworld  # the shared world plus the vote router, under the fixture name the tests use

ONE = timedelta(microseconds=1)


def voting(w: World, c: Cast, *, visibility: str = "OPEN", proposal: str = "NO") -> core.Market:
    """Bob YES 30, Carol NO 20, no named reviewer: the dispute opens the vote at once (D107). Electorate: Dave, Erin and
    Frank. Returns the market."""
    m = closed_market(w, c, visibility=visibility)
    assert propose(c.alice, m, proposal).status_code == 201
    assert dispute(c.bob, m).status_code == 201
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
    return refresh(w, m)


def dispute_id(w: World, m: core.Market) -> UUID:
    return UUID(str(w.scalar("SELECT id FROM dispute WHERE market_id = %s", m.id)))


def view(who: Any, m: core.Market) -> dict[str, Any]:
    r = who.get(f"/api/v1/markets/{m.id}/dispute")
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def test_a_vote_is_recorded_salted_secret_and_receipted(world: World) -> None:
    w = world
    c = cast(w)
    m = voting(w, c)
    d = dispute_id(w, m)
    before_log = w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid)
    row_before = w.rows("SELECT status, last_event_at, next_due_at FROM market WHERE id = %s", m.id)
    r = vote(c.dave, m, "YES")
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert set(data) == {"market_id", "my_vote", "recorded_at"} and data["my_vote"] == "YES"
    assert data["market_id"] == str(m.id)
    # secret: no log entry, the market row did not change at all
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid) == before_log
    assert w.rows("SELECT status, last_event_at, next_due_at FROM market WHERE id = %s", m.id) == row_before
    [(user, choice, t, salt)] = w.rows("SELECT user_id, vote, t, salt FROM dispute_vote WHERE dispute_id = %s", d)
    assert (user, choice, iso(t)) == (c.dave.user_id, "YES", data["recorded_at"]) and len(bytes(salt)) == 32
    # the VOTE receipt: leaf rebuilt independently, signature and context verified with libs/canonical only
    [(rid, rtype, source)] = w.rows(
        "SELECT id, receipt_type, source_id FROM receipt WHERE user_id = %s AND receipt_type = 'VOTE'", c.dave.user_id
    )
    assert (rtype, source) == ("VOTE", d)
    record = verified(w, c.dave, rid, c.cid, m.id)
    leaf = build_record(
        "yapbet.vote/1",
        community_id=str(c.cid),
        market_id=str(m.id),
        dispute_id=str(d),
        voter=w.cmid(c.cid, c.dave),
        vote="YES",
        cast_at=iso(t),
        salt=bytes(salt).hex(),
    )
    assert record["leaf"] == leaf and record["leaf_hash"] == record_hash(leaf).hex()
    assert (record["kind"], record["item_type"], record["item_id"]) == ("VOTE", "MARKET", str(m.id))
    assert (
        record["log_entry"] is None and record["issued_at"] == iso(t) and record["recipient"] == w.cmid(c.cid, c.dave)
    )
    # the read model: my own vote, nobody else's, no tally, no list
    mine, other = view(c.dave, m), view(c.erin, m)
    assert (mine["my_vote"], other["my_vote"]) == ("YES", None)
    assert all(k not in v for v in (mine, other) for k in ("votes", "vote_tally"))
    assert mine["decider"]["i_am_eligible"] is False and other["decider"]["i_am_eligible"] is True


def test_a_vote_changes_nothing_any_other_member_can_see(world: World) -> None:
    """PRV-R4/T-PRV-07: before the close, no member's dispute or market view differs because someone voted."""
    w = world
    c = cast(w)
    m = voting(w, c, visibility="NAMES_HIDDEN")
    watchers = (c.alice, c.bob, c.carol, c.erin, c.frank)
    market_before = [w_.get(f"/api/v1/markets/{m.id}").json()["data"] for w_ in watchers]
    dispute_before = [view(w_, m) for w_ in watchers]
    log_before = entries(w, c.cid)
    assert vote(c.dave, m, "INVALID").status_code == 201
    assert [view(w_, m) for w_ in watchers] == dispute_before
    after = [w_.get(f"/api/v1/markets/{m.id}").json()["data"] for w_ in watchers]
    assert [{k: v for k, v in x.items() if k != "pool"} for x in after] == [
        {k: v for k, v in x.items() if k != "pool"} for x in market_before
    ]
    assert entries(w, c.cid) == log_before


def test_every_ineligibility_gets_the_same_refusal(world: World) -> None:
    """Resolver/proposer, a participant, a claimant, the subject and a zero-stake forecaster (any forecast revision is a
    position for the electorate) all get the identical ``403 NOT_ELIGIBLE``; a non-member gets the byte-identical 404."""
    w = world
    c = cast(w)
    gina, hugo, zed = w.member("Gina", fund=100 * YAP), w.member("Hugo", fund=100 * YAP), w.member("Zed", fund=0)
    w.join(c.cid, gina)
    w.join(c.cid, hugo)
    m = make_market(w, c.alice, c.cid, subject=c.erin, close_in=3600)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    assert forecast(c.frank, m.id, 40).status_code == 201  # a zero-stake forecast: ineligible
    m = close_market(w, m)
    assert propose(c.alice, m, "NO").status_code == 201
    assert dispute(c.bob, m).status_code == 201
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"  # Dave, Gina, Hugo can vote
    bodies = []
    for who in (c.alice, c.bob, c.carol, c.erin, c.frank):
        r = vote(who, m, "YES")
        b = problem(r, 403, "NOT_ELIGIBLE")
        bodies.append({k: v for k, v in b.items() if k not in ("request_id", "instance", "server_time")})
    assert all(b == bodies[0] for b in bodies), bodies
    assert w.scalar("SELECT count(*) FROM dispute_vote") == 0
    same_404(vote(zed, m, "YES"), zed.post(f"/api/v1/markets/{UUID(int=7)}/dispute/votes", {"vote": "YES"}))
    for who in (c.dave, gina, hugo):
        assert vote(who, m, "NO").status_code == 201
    assert w.scalar("SELECT count(*) FROM dispute_vote") == 3


def test_vote_state_and_input_refusals(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    url = f"/api/v1/markets/{m.id}/dispute/votes"
    problem(vote(c.dave, m, "YES"), 409, "INVALID_STATE")  # closed, no proposal
    propose(c.alice, m, "NO")
    problem(vote(c.dave, m, "YES"), 409, "INVALID_STATE")  # proposed, no dispute
    dispute(c.bob, m)
    problem(vote(c.dave, m, "YES"), 409, "INVALID_STATE")  # the named reviewer's step: no vote yet
    for body in ({"vote": "MAYBE"}, {}, {"vote": "YES", "extra": 1}, {"vote": None}, {"vote": "yes"}):
        r = c.dave.post(url, body)
        assert r.status_code == 400 and r.json()["code"] == "VALIDATION_FAILED", (body, r.text)
    assert w.scalar("SELECT count(*) FROM dispute_vote") == 0


def test_a_vote_is_final_and_a_replay_returns_the_stored_response(world: World) -> None:
    w = world
    c = cast(w)
    m = voting(w, c)
    first = vote(c.dave, m, "YES", key="11111111-1111-4111-8111-111111111111")
    assert first.status_code == 201
    replay = vote(c.dave, m, "YES", key="11111111-1111-4111-8111-111111111111")
    assert replay.status_code == 201 and replay.json() == first.json()
    assert replay.headers.get("Idempotent-Replayed") == "true"
    problem(
        vote(c.dave, m, "NO", key="11111111-1111-4111-8111-111111111111"), 422, "IDEMPOTENCY_KEY_REUSED"
    )  # same key, other body
    problem(vote(c.dave, m, "NO"), 409, "ALREADY_VOTED")  # a new request cannot change it …
    problem(vote(c.dave, m, "YES"), 409, "ALREADY_VOTED")  # … or repeat it
    assert w.rows("SELECT vote FROM dispute_vote") == [("YES",)]
    assert w.scalar("SELECT count(*) FROM receipt WHERE receipt_type = 'VOTE'") == 1


def test_tally_by_strict_plurality_with_every_commitment_recomputed(world: World) -> None:
    """Proposal NO; Dave and Erin YES, Frank NO: YES wins (CHANGE) and Bob takes 30 + 20. ``votes_root`` and every vote
    record are rebuilt from the stored votes; each voter's receipt leaf hash is one of the root's leaves."""
    w = world
    c = cast(w)
    m = voting(w, c)
    d = dispute_id(w, m)
    for who, choice in ((c.dave, "YES"), (c.erin, "YES"), (c.frank, "NO")):
        assert vote(who, m, choice).status_code == 201
    end = w.scalar("SELECT vote_ends_at FROM dispute WHERE id = %s", d)
    advance_to(w, end, -5)
    assert w.run_worker() == 0 and status(w, m) == "DISPUTED"  # never early, although everyone voted
    advance_to(w, end, 2)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    assert (w.balance(c.bob), w.balance(c.carol)) == (120 * YAP, 80 * YAP)
    verify_settled(w, m, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    root, records = votes_root(w, c.cid, m.id, d)
    assert decided["votes_root"] == root and decided["tally"] == {"yes": "2", "no": "1", "invalid": "0"}
    assert decided["votes"] == [{"voter": r["voter"], "vote": r["vote"]} for r in records]
    assert (decided["decided_by"], decided["decision"], decided["outcome"]) == ("VOTE", "CHANGE", "YES")
    leaf_hashes = {record_hash(r).hex() for r in records}
    for who in (c.dave, c.erin, c.frank):
        [(rid,)] = w.rows("SELECT id FROM receipt WHERE user_id = %s AND receipt_type = 'VOTE'", who.user_id)
        assert verified(w, who, rid, c.cid, m.id)["leaf_hash"] in leaf_hashes
    after = view(c.carol, m)  # Open market: the closed vote is public, by name
    assert [(v["voter"]["cmid"], v["vote"]) for v in after["votes"]] == [(r["voter"], r["vote"]) for r in records]
    assert "vote_tally" not in after and after["decision"]["decided_by_kind"] == "VOTE" and after["my_vote"] is None
    assert view(c.dave, m)["my_vote"] == "YES" and after["status"] == "DECIDED" and after["vote_ends_at"] is None


def test_names_hidden_vote_publishes_the_tally_and_no_voter(world: World) -> None:
    w = world
    c = cast(w)
    m = voting(w, c, visibility="NAMES_HIDDEN")
    d = dispute_id(w, m)
    for who, choice in ((c.dave, "NO"), (c.erin, "NO"), (c.frank, "YES")):
        assert vote(who, m, choice).status_code == 201
    advance_to(w, w.scalar("SELECT vote_ends_at FROM dispute WHERE id = %s", d), 2)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    cmids = {w.cmid(c.cid, x) for x in (c.dave, c.erin, c.frank)}
    decided = entries(w, c.cid)["DISPUTE_DECIDED"][0]
    assert decided["votes"] == [] and decided["tally"] == {"yes": "1", "no": "2", "invalid": "0"}
    assert decided["votes_root"] == votes_root(w, c.cid, m.id, d)[0]
    assert (decided["decision"], decided["outcome"]) == ("CONFIRM", "NO")
    for viewer in (c.alice, c.bob, c.carol):
        data = view(viewer, m)
        assert data["vote_tally"] == {"YES": 1, "NO": 2, "INVALID": 0} and "votes" not in data
        assert data["my_vote"] is None
        assert not any(x in str(data) for x in cmids)
    assert view(c.dave, m)["my_vote"] == "NO"
    assert w.postings(market_id=m.id)[-1] == ("SETTLEMENT", {"escrow": -50 * YAP, "Carol": 50 * YAP})
    for x in cmids:  # the member-visible log carries no voter
        assert x not in str(entries(w, c.cid)["DISPUTE_DECIDED"])


def test_vote_boundary_at_vote_ends_at(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accepted iff ``t < vote_ends_at``; at the instant the tally wins: the cast is refused and the vote cast one
    microsecond earlier is counted."""
    w = world
    c = cast(w)
    pair = [voting(w, c) for _ in range(2)]
    (m1, m2) = pair
    ends = [w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id) for m in pair]

    def cast_(m: core.Market, who: Any) -> Any:
        with w.tx() as tx:
            return votes.cast_vote(tx, w.ctx, market_id=m.id, user_id=who.user_id, vote="YES")

    with monkeypatch.context() as mp:
        pinned(mp, ends[0] - ONE)
        _, t = cast_(m1, c.dave)
        assert t == ends[0] - ONE
    with monkeypatch.context() as mp:
        pinned(mp, ends[1])
        with pytest.raises(InvalidState):
            cast_(m2, c.dave)
        assert w.scalar("SELECT count(*) FROM dispute_vote") == 1 and status(w, m2) == "DISPUTED"
        with w.tx() as tx:
            core.advance_by_id(tx, w.ctx, m2.id, frozen=core.Frozen.SKIP)  # the request's advance tallies (no votes)
    assert status(w, m2) == "SETTLED" and settlement(w, m2)["outcome"] == "INVALID"  # no votes: refunds
    verify_settled(w, m2, outcome="INVALID", amounts={"Bob": 30 * YAP, "Carol": 20 * YAP})
    with monkeypatch.context() as mp:
        pinned(mp, ends[0])
        with w.tx() as tx:
            core.advance_by_id(tx, w.ctx, m1.id, frozen=core.Frozen.SKIP)
    assert status(w, m1) == "SETTLED"
    verify_settled(w, m1, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})  # the µs-early vote decided it


def test_voting_continues_under_a_freeze_and_the_tally_waits(world: World) -> None:
    w = world
    c = cast(w)
    m = voting(w, c)
    end = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
    freeze_settlement(w)
    assert vote(c.dave, m, "YES").status_code == 201  # no YAP moves: V1 continues (contracts §3.6)
    advance_to(w, end, 3)
    assert w.run_worker() == 0 and status(w, m) == "DISPUTED"  # M15 waits, stays due
    problem(vote(c.erin, m, "NO"), 409, "INVALID_STATE")  # but the vote is over at its deadline
    assert w.scalar("SELECT count(*) FROM dispute_vote") == 1
    lift_settlement(w)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    verify_settled(w, m, outcome="YES", amounts={"Bob": 50 * YAP, "Carol": 0})


def test_the_read_model_names_step_deadline_and_the_callers_actions(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin, extra=[(c.dave, "YES", 5 * YAP)])
    market = c.bob.get(f"/api/v1/markets/{m.id}").json()["data"]
    assert market["resolve_fallback_at"] == iso(m.resolve_by + timedelta(hours=72))
    assert market["resolve_void_at"] == iso(m.resolve_by + timedelta(hours=144))
    assert "PROPOSE" in c.alice.get(f"/api/v1/markets/{m.id}").json()["data"]["actions"]
    assert "PROPOSE" not in market["actions"]
    propose(c.alice, m, "NO")
    actions = {x.name: x_actions(x, m) for x in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank)}
    assert actions["Bob"] == actions["Carol"] == actions["Dave"] and "DISPUTE" in actions["Bob"]
    assert "DISPUTE" not in actions["Alice"] and "DISPUTE" not in actions["Erin"] and "DISPUTE" not in actions["Frank"]
    dispute(c.bob, m)
    actions = {x.name: x_actions(x, m) for x in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank)}
    assert "JOIN_DISPUTE" in actions["Carol"] and "JOIN_DISPUTE" in actions["Dave"]
    assert "JOIN_DISPUTE" not in actions["Bob"] and "JOIN_DISPUTE" not in actions["Alice"]  # claimant, proposer
    assert "JOIN_DISPUTE" not in actions["Frank"] and "DECIDE" in actions["Erin"] and "VOTE" not in actions["Frank"]
    d = view(c.erin, m)
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", m.id)
    assert (d["decider"]["step"], d["decider"]["step_deadline"], d["decider"]["i_am_eligible"]) == (
        "NAMED_REVIEWER", iso(deadline), True
    )  # fmt: skip
    assert d["vote_ends_at"] is None and d["decider"]["reviewer"]["cmid"] == w.cmid(c.cid, c.erin)
    advance_to(w, deadline, 2)  # M14a: the vote opens (Frank and Erin are the electorate)
    assert w.run_worker() == 1
    ends = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
    d = view(c.frank, m)
    assert (d["status"], d["decider"]["step"], d["vote_ends_at"], d["decider"]["step_deadline"]) == (
        "VOTING", "VOTE", iso(ends), iso(ends)
    )  # fmt: skip
    assert d["decider"]["reviewer"] is None and d["decider"]["i_am_eligible"] is True
    assert "VOTE" in x_actions(c.frank, m) and "VOTE" in x_actions(c.erin, m) and "VOTE" not in x_actions(c.bob, m)
    assert "DECIDE" not in x_actions(c.erin, m)
    assert vote(c.frank, m, "NO").status_code == 201
    assert "VOTE" not in x_actions(c.frank, m) and view(c.frank, m)["decider"]["i_am_eligible"] is False


def x_actions(who: Any, m: core.Market) -> list[str]:
    actions: list[str] = who.get(f"/api/v1/markets/{m.id}").json()["data"]["actions"]
    return actions


def test_a_dispute_without_a_decider_shows_step_none_until_the_next_cycle_voids_it(world: World) -> None:
    """No named reviewer and fewer than two eligible members (only Frank): step ``NONE``; the next ``advance`` voids."""
    w = world
    c = cast(w)
    m = closed_market(w, c, extra=[(c.dave, "YES", 5 * YAP), (c.erin, "NO", 5 * YAP)])
    propose(c.alice, m, "NO")
    r = dispute(c.bob, m)
    assert r.status_code == 201
    data = r.json()["data"]
    assert (data["status"], data["decider"]["step"], data["vote_ends_at"]) == ("OPEN", "NONE", None)
    assert x_actions(c.frank, m).count("VOTE") == 0
    advance_to(w, w.now(), 2)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    assert settlement(w, m)["void_cause"] == "NO_ELIGIBLE_REVIEWER"
    assert claim_hash(w, c.cid, m.id, c.bob.user_id, added_by=w.cmid(c.cid, c.bob))
    refund = {"Bob": 30 * YAP, "Carol": 20 * YAP, "Dave": 5 * YAP, "Erin": 5 * YAP}
    verify_settled(w, m, outcome="CANCELLED", void_cause="NO_ELIGIBLE_REVIEWER", amounts=refund)


def test_cast_vote_service_refuses_without_an_electorate_seat(world: World) -> None:
    w = world
    c = cast(w)
    m = voting(w, c)
    with pytest.raises(NotEligible), w.tx() as tx:
        votes.cast_vote(tx, w.ctx, market_id=m.id, user_id=c.bob.user_id, vote="YES")
    assert (
        w.scalar("SELECT count(*) FROM dispute_vote") == 0
        and w.scalar("SELECT count(*) FROM receipt WHERE receipt_type = 'VOTE'") == 0
    )
    assert core.get is not None  # the module under test imports the core as a module (frozen signatures)
