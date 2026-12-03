"""M1.8 integration: the effects write their notifications in their own transaction (contracts §7.3, D111). Real
operations on PostgreSQL 18, no direct call of an inbox writer; a re-run of the worker and of the reminder pass writes
nothing twice."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.challenges.support import closed, pair
from tests.challenges.support import propose as propose_challenge
from tests.markets.s0_support import advance_to
from tests.markets.world import World
from tests.notifications.support import YAP, cast, disputed, make_market, notes, place, propose
from yapbet.markets import jobs as market_jobs

pytestmark = pytest.mark.db


def _kinds(w: World, who: object) -> list[str]:
    return [n["kind"] for n in notes(w, who)]  # type: ignore[arg-type]


def test_market_effects_notify_members_by_public_role_and_own_eligibility(world: World) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c)  # Bob YES, Carol NO; Alice resolves (NO); Bob disputes; no reviewer: the vote opens
    everyone = (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank)
    for who in everyone:  # proposal and dispute: every active member, by membership only
        got = _kinds(w, who)
        assert got.count("RESOLUTION_PROPOSED") == 1 and got.count("DISPUTE_OPENED") == 1, who.name
    assert _kinds(w, c.alice).count("MARKET_CLOSED_RESOLVE") == 1  # M5: the resolver
    assert all("MARKET_CLOSED_RESOLVE" not in _kinds(w, x) for x in everyone if x is not c.alice)
    voters = {x.name for x in everyone if "VOTE_OPENED" in _kinds(w, x)}
    assert voters == {"Dave", "Erin", "Frank"}  # no position, not the resolver or proposer: each one's own facts
    # nothing is written twice by a re-run of the worker and of the reminder pass
    before = w.scalar("SELECT count(*) FROM notification")
    w.run_worker()
    market_jobs.write_reminders(w.pool, strict_lock_order=True)
    assert w.scalar("SELECT count(*) FROM notification") == before
    # the vote ends: the market settles and every member is told the result; the staker also gets the own payout
    end = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
    advance_to(w, end, 2)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "SETTLED"
    for who in everyone:
        assert _kinds(w, who).count("MARKET_SETTLED") == 1, who.name
    own = {x.name: notes(w, x, "MARKET_SETTLED")[0]["payload"]["params"].get("own_amount") for x in everyone}
    assert own["Dave"] is None and own["Erin"] is None and own["Bob"] is not None and own["Carol"] is not None
    after = w.scalar("SELECT count(*) FROM notification")
    w.run_worker()
    market_jobs.write_reminders(w.pool, strict_lock_order=True)
    assert w.scalar("SELECT count(*) FROM notification") == after


def test_the_fallback_proposal_notifies_like_the_resolvers(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, resolver=c.frank)
    place(m, c.bob, "YES", 3 * YAP)
    advance_to(w, m.close_at, 2)
    w.run_worker()
    assert _kinds(w, c.frank).count("MARKET_CLOSED_RESOLVE") == 1 and "MARKET_CLOSED_RESOLVE" not in _kinds(w, c.alice)
    advance_to(w, m.fallback_at, 5)
    assert propose(c.alice, m.id, "YES").status_code == 201  # M9b by an owner
    assert all(_kinds(w, x).count("RESOLUTION_PROPOSED") == 1 for x in (c.alice, c.bob, c.carol, c.frank))


def test_challenge_effects_notify_the_parties_only(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=1_000_000, c=600_000, f=250_000)  # created, accepted, closed
    assert _kinds(w, p.opponent) == ["CHALLENGE_RECEIVED"] and _kinds(w, p.proposer) == ["CHALLENGE_ACCEPTED"]
    assert _kinds(w, p.third) == [] and _kinds(w, p.owner) == []  # the community never gets one
    assert propose_challenge(p.proposer, s.chid, "YES").status_code == 200
    assert _kinds(w, p.opponent).count("CHALLENGE_OUTCOME_PROPOSED") == 1
    assert "CHALLENGE_OUTCOME_PROPOSED" not in _kinds(w, p.proposer)
    assert p.opponent.post(f"/api/v1/challenges/{s.chid}/confirmation").status_code == 200
    for who in (p.proposer, p.opponent):
        done = notes(w, who, "CHALLENGE_SETTLED")
        assert len(done) == 1 and done[0]["payload"]["params"]["own_amount"] is not None
        assert not any("probab" in k or "reason" in k for k in done[0]["payload"]["params"])
    assert _kinds(w, p.third) == []
    before = w.scalar("SELECT count(*) FROM notification")
    w.run_worker()
    market_jobs.write_reminders(w.pool, strict_lock_order=True)
    assert w.scalar("SELECT count(*) FROM notification") == before


def test_a_disputed_challenge_invites_the_arbiter_and_the_nominee(world: World) -> None:
    w = world
    p = pair(w)
    arb = closed(p, a=1_000_000, c=600_000, f=250_000, arbiter=p.third)
    assert propose_challenge(p.proposer, arb.chid, "YES").status_code == 200
    r = p.opponent.post(f"/api/v1/challenges/{arb.chid}/disagreement", {"reason": "No."})
    assert r.status_code == 200, r.text
    assert _kinds(w, p.third) == ["INVITED_TO_DECIDE"]  # the accepted arbiter, after the dispute only
    assert all(_kinds(w, x).count("CHALLENGE_DISPUTED") == 1 for x in (p.proposer, p.opponent))


def test_the_worker_pass_writes_due_reminders_once(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, resolver=c.frank)
    place(m, c.bob, "YES", 3 * YAP)
    advance_to(w, m.close_at, 2)
    w.run_worker()
    assert market_jobs.write_reminders(w.pool, strict_lock_order=True) == 0  # long before the last day
    advance_to(w, m.void_at - timedelta(hours=23), 0)
    assert market_jobs.write_reminders(w.pool, strict_lock_order=True) == 1  # the resolver's last day
    assert market_jobs.write_reminders(w.pool, strict_lock_order=True) == 0  # by key: not twice
    got = notes(w, c.frank, "MARKET_CLOSED_RESOLVE")
    assert len(got) == 2 and sum(1 for n in got if n["payload"]["params"].get("reminder")) == 1
