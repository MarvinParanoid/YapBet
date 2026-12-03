"""Stream C (M1.8, D111, contracts §7.3): the in-app inbox — deterministic keys, no duplicates under duplicate events and
concurrent writers, transactional with the effect, recipients independent of hidden facts, privacy of every notification
type (names-hidden markets, challenges), removed items, reminders by the database clock."""

from __future__ import annotations

import secrets
import threading
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.c_support import disagree
from tests.challenges.support import advance_to, closed, pair, propose
from tests.markets.a_support import Staff
from tests.markets.world import World
from tests.notifications.support import (
    YAP,
    blob,
    cast,
    disputed,
    make_market,
    notes,
    place,
    settled,
)
from tests.notifications.support import (
    propose as market_propose,
)
from yapbet.markets import decider
from yapbet.notifications import inbox
from yapbet.resolution import proposals

pytestmark = pytest.mark.db


def kinds(w: World, who: Any) -> list[str]:
    return [n["kind"] for n in notes(w, who)]


def test_keys_are_deterministic_and_every_writer_is_idempotent(world: World) -> None:
    w = world
    c = cast(w)
    reviewer = c.erin
    m = disputed(w, c, reviewer=reviewer)
    did = UUID(str(w.scalar("SELECT id FROM dispute WHERE market_id = %s", m.id)))
    calls = [
        lambda tx: inbox.market_closed_resolve(tx, m.id),
        lambda tx: inbox.resolution_proposed(tx, m.id),
        lambda tx: inbox.dispute_opened(tx, m.id),
        lambda tx: inbox.dispute_needs_decider(tx, m.id, did, reviewer.user_id),
        lambda tx: inbox.vote_opened(tx, m.id, did),
        lambda tx: inbox.market_settled(tx, m.id),
    ]
    counts: list[int] = []
    for call in calls:
        with w.tx() as tx:
            call(tx)
    counts = [w.scalar("SELECT count(*) FROM notification")]
    for call in calls:  # the same events again: nothing new
        with w.tx() as tx:
            call(tx)
    assert w.scalar("SELECT count(*) FROM notification") == counts[0] > 0
    every = w.rows("SELECT dedupe_key, kind, user_id FROM notification")
    assert len({r[0] for r in every}) == len(every)
    for key, kind, user in every:
        assert str(key).startswith(f"{kind}:") and str(key).endswith(f":{user}")
    resolve = notes(w, c.alice, "MARKET_CLOSED_RESOLVE")
    assert [n["key"] for n in resolve] == [f"MARKET_CLOSED_RESOLVE:{m.id}:{c.alice.user_id}"]
    needs = notes(w, reviewer, "DISPUTE_NEEDS_DECIDER")
    assert [n["key"] for n in needs] == [f"DISPUTE_NEEDS_DECIDER:{did}:{reviewer.user_id}"]
    # not settled yet: no MARKET_SETTLED
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'MARKET_SETTLED'") == 0


def test_a_notification_exists_exactly_when_its_effect_committed(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)

    class BoomError(Exception):
        pass

    with pytest.raises(BoomError), w.tx() as tx:
        inbox.market_closed_resolve(tx, m.id)
        raise BoomError
    assert w.scalar("SELECT count(*) FROM notification") == 0
    with w.tx() as tx:
        inbox.market_closed_resolve(tx, m.id)
    assert w.scalar("SELECT count(*) FROM notification") == 1


def test_concurrent_writers_of_one_key_insert_once(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    results: list[int] = []
    gate = threading.Barrier(6)

    def go() -> None:
        with w.tx() as tx:
            gate.wait()
            inbox.resolution_proposed(tx, m.id)
            results.append(1)

    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(results) == 6
    members = w.scalar("SELECT count(*) FROM membership WHERE community_id = %s AND status = 'ACTIVE'", c.cid)
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'RESOLUTION_PROPOSED'") == members
    assert w.scalar("SELECT count(DISTINCT dedupe_key) FROM notification") == members


def test_recipient_sets_do_not_depend_on_positions_or_visibility(world: World) -> None:
    """T-PRV-15: four markets — Open and names-hidden, with different participants — notify the same members."""
    w = world
    c = cast(w)
    plans = [("OPEN", [(c.bob, "YES", 30 * YAP), (c.carol, "NO", 20 * YAP)]),
             ("NAMES_HIDDEN", [(c.bob, "YES", 30 * YAP), (c.carol, "NO", 20 * YAP)]),
             ("OPEN", [(c.dave, "YES", 7 * YAP), (c.erin, "NO", 5 * YAP)]),
             ("NAMES_HIDDEN", [(c.dave, "YES", 7 * YAP), (c.erin, "NO", 5 * YAP)])]  # fmt: skip
    markets = [settled(w, c, visibility=vis, positions=pos) for vis, pos in plans]
    active = {m.user_id for m in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank)}
    for m in markets:
        with w.tx() as tx:
            inbox.resolution_proposed(tx, m.id)
            inbox.dispute_opened(tx, m.id)
            inbox.market_settled(tx, m.id)
    for kind in ("RESOLUTION_PROPOSED", "DISPUTE_OPENED", "MARKET_SETTLED"):
        for m in markets:
            got = {UUID(str(r[0])) for r in w.rows(
                "SELECT user_id FROM notification WHERE kind = %s AND payload->'ref'->>'id' = %s", kind, str(m.id))}  # fmt: skip
            assert got == active, (kind, m.visibility)
    # the same keys in the payload for every recipient, except the participant's own result
    for m, (_vis, pos) in zip(markets, plans, strict=True):
        participants = {who.user_id for who, _s, _a in pos}
        for who in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank):
            (n,) = [x for x in notes(w, who, "MARKET_SETTLED") if x["payload"]["ref"]["id"] == str(m.id)]
            params = n["payload"]["params"]
            assert ("own_amount" in params) == (who.user_id in participants)
            assert set(params) - {"own_amount"} == {"title", "outcome", "void"}
            assert params["outcome"] == "YES" and params["void"] is False
    # own result equals the member's own settlement line; nobody sees another member's figure, side or stake
    names_hidden = markets[1]
    lines = {UUID(str(u)): int(a) for u, a in w.rows(
        "SELECT l.user_id, l.amount FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id WHERE s.market_id = %s",
        names_hidden.id)}  # fmt: skip
    for who in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank):
        (n,) = [x for x in notes(w, who, "MARKET_SETTLED") if x["payload"]["ref"]["id"] == str(names_hidden.id)]
        params = n["payload"]["params"]
        if who.user_id in lines:
            assert params["own_amount"] == str(lines[who.user_id])
        else:
            assert "own_amount" not in params
        for other, amount in lines.items():
            if other != who.user_id and amount > 0 and str(amount) != params.get("own_amount"):
                assert f'"{amount}"' not in blob(n) and str(amount) not in blob(n)  # nobody else's payout
    forbidden = [str(u.user_id) for u in (c.bob, c.carol, c.dave, c.erin)] + [
        w.cmid(c.cid, u) for u in (c.bob, c.carol)
    ]
    forbidden += [str(YAP * 30), str(YAP * 20)]
    for who in (c.alice, c.frank, c.dave):
        hit = [f for f in forbidden if f != str(who.user_id) and f in blob(notes(w, who))]
        assert not hit, (who.name, hit)


def test_vote_and_decider_notifications_follow_the_roles_and_own_eligibility(world: World) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c)  # no named reviewer: the vote opens at the dispute
    did = UUID(str(w.scalar("SELECT id FROM dispute WHERE market_id = %s", m.id)))
    assert w.scalar("SELECT status FROM dispute WHERE id = %s", did) == "VOTING"
    with w.tx() as tx:
        inbox.vote_opened(tx, m.id, did)
        sql_set = set(inbox.electorate(tx, did))
        proposal = tx.execute("SELECT proposer_user_id FROM resolution WHERE market_id = %s", (m.id,)).fetchone()
        assert proposal is not None
        claimants = [
            UUID(str(r[0]))
            for r in tx.execute("SELECT user_id FROM dispute_claim WHERE dispute_id = %s", (did,)).fetchall()
        ]
        # the production rule and this layer's SQL agree (parity)
        assert sql_set == set(decider.electorate(tx, m, proposer=UUID(str(proposal[0])), claimants=claimants))
    got = {UUID(str(r[0])) for r in w.rows("SELECT user_id FROM notification WHERE kind = 'VOTE_OPENED'")}
    assert got == sql_set == {c.dave.user_id, c.erin.user_id, c.frank.user_id}  # not Alice (resolver), Bob, Carol
    for who in (c.alice, c.bob, c.carol):
        assert notes(w, who, "VOTE_OPENED") == []
    # no kind implies that a member predicted, disputed or voted; nothing names a claimant
    text = blob(notes(w, c.dave))
    assert str(c.bob.user_id) not in text and "claim" not in text.lower() and "ground" not in text.lower()
    # the named-reviewer variant: only the reviewer
    m2 = disputed(w, c, reviewer=c.erin)
    did2 = UUID(str(w.scalar("SELECT id FROM dispute WHERE market_id = %s", m2.id)))
    with w.tx() as tx:
        inbox.dispute_needs_decider(tx, m2.id, did2, c.erin.user_id)
    assert {
        UUID(str(r[0])) for r in w.rows("SELECT user_id FROM notification WHERE kind = 'DISPUTE_NEEDS_DECIDER'")
    } == {c.erin.user_id}


def test_challenge_notifications_go_to_the_parties_and_never_carry_probabilities_or_reasons(world: World) -> None:
    w = world
    p = pair(w)
    reason = "The timetable record I checked says the bus was late."
    s = closed(p, a=1_000_000, c=600_000, f=250_000, arbiter=p.third)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert disagree(p.opponent, s.chid, reason).status_code == 200
    chid = UUID(s.chid)
    with w.tx() as tx:
        inbox.challenge_event(tx, chid, "CHALLENGE_RECEIVED", to="OPPONENT")
        inbox.challenge_event(tx, chid, "CHALLENGE_ACCEPTED", to="PROPOSER")
        inbox.challenge_event(tx, chid, "CHALLENGE_OUTCOME_PROPOSED", to="OPPONENT")
        inbox.challenge_event(tx, chid, "CHALLENGE_DISPUTED", to="BOTH", params={"reason": reason, "probability": 70})
        inbox.challenge_decider_invited(tx, chid, p.third.user_id)
        inbox.challenge_arbiter_declined(tx, chid)
        inbox.challenge_event(tx, chid, "CHALLENGE_SETTLED", to="BOTH", params={"outcome": "YES", "void": False})
        inbox.challenge_event(tx, chid, "CHALLENGE_EXPIRED", to="BOTH")
    assert {n["kind"] for n in notes(w, p.opponent)} >= {
        "CHALLENGE_RECEIVED",
        "CHALLENGE_DISPUTED",
        "CHALLENGE_SETTLED",
    }
    assert {n["kind"] for n in notes(w, p.third)} == {"INVITED_TO_DECIDE"}  # the arbiter, after assignment, only that
    for outsider in (p.owner,):
        assert notes(w, outsider) == []  # the community never gets a challenge notification
    everything = blob([notes(w, who) for who in (p.proposer, p.opponent, p.third, p.owner)])
    # the dispute reason and the probabilities are never in a notification, for any role
    probabilities = w.rows("SELECT proposer_probability, opponent_probability FROM challenge WHERE id = %s", chid)[0]
    assert reason not in everything and "probab" not in everything.lower() and '"reason"' not in everything
    assert '"probability"' not in everything and all(p_ is None or f'"{p_}"' not in everything for p_ in probabilities)
    # the declined notice is a second notification of the same kind: a variant key, once per party
    declined = notes(w, p.opponent, "CHALLENGE_DISPUTED")
    assert len(declined) == 2 and declined[1]["key"].endswith(":declined")
    assert declined[1]["payload"]["params"]["needs_nomination"] is True
    with w.tx() as tx:  # duplicate events change nothing
        inbox.challenge_arbiter_declined(tx, chid)
        inbox.challenge_event(tx, chid, "CHALLENGE_EXPIRED", to="BOTH")
    assert len(notes(w, p.opponent, "CHALLENGE_DISPUTED")) == 2
    with pytest.raises(ValueError), w.tx() as tx:
        inbox.challenge_event(tx, chid, "MARKET_SETTLED", to="BOTH")


def test_community_closed_goes_to_every_member_and_the_staff_notice_to_staff_only(world: World) -> None:
    w = world
    c = cast(w)

    staff = Staff(w, "MODERATOR")
    with w.tx() as tx:
        assert inbox.community_closed(tx, c.cid) == 6
        assert inbox.community_closed(tx, c.cid) == 0
        assert inbox.report_filed(tx, report_id=uuid4(), community_id=c.cid, category="SPAM") == 1
    for who in (c.alice, c.bob, c.frank):
        assert kinds(w, who) == ["COMMUNITY_CLOSED"]
    assert kinds(w, staff.user_id) == ["REPORT_FILED"]
    assert notes(w, staff.user_id)[0]["payload"]["params"] == {"category": "SPAM"}


def test_removed_items_leave_notifications_and_the_removal_notice_stays(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    with w.tx() as tx:
        inbox.market_closed_resolve(tx, m.id)
        inbox.resolution_proposed(tx, m.id)
    assert len(c.bob.get("/api/v1/users/me/notifications").json()["data"]) == 1
    action = uuid4()
    w.owner.execute(
        """INSERT INTO yapbet.moderation_action (id, community_id, actor_user_id, action, target_type, target_id, reason, t)
           VALUES (%s, %s, %s, 'REMOVE', 'MARKET', %s, 'test', now())""",
        (action, c.cid, c.alice.user_id, m.id),
    )
    w.owner.execute(
        """INSERT INTO yapbet.hidden_content (target_type, target_id, community_id, moderation_action_id, hidden_at)
           VALUES ('MARKET', %s, %s, %s, now())""",
        (m.id, c.cid, action),
    )
    assert c.bob.get("/api/v1/users/me/notifications").json()["data"] == []  # removed items leave the inbox
    assert c.alice.get("/api/v1/users/me/notifications").json()["data"] == []
    assert (
        c.bob.post("/api/v1/users/me/notifications/read", {"up_to": "2999-01-01T00:00:00Z"}).json()["data"][
            "unread_count"
        ]
        == 0
    )
    with w.tx() as tx:  # and none is written for it any more
        inbox.resolution_proposed(tx, m.id)
        inbox.dispute_opened(tx, m.id)
        assert inbox.content_removed(tx, author_id=c.alice.user_id, community_id=c.cid, target_type="MARKET",
                                     target_id=m.id, category="OTHER")  # fmt: skip
    assert w.scalar("SELECT count(*) FROM notification WHERE kind IN ('DISPUTE_OPENED')") == 0
    mine = c.alice.get("/api/v1/users/me/notifications").json()["data"]
    assert [n["kind"] for n in mine] == ["CONTENT_REMOVED"] and mine[0]["params"] == {"category": "OTHER"}


def test_reminders_follow_the_database_clock_and_are_written_once(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    advance_to(w, m.close_at, 2)  # closed for the resolver (CLOSED or about to be): void_at = resolve_by + 144 h
    void_at = w.scalar("SELECT resolve_by + interval '144 hours' FROM market WHERE id = %s", m.id)
    advance_to(w, void_at - timedelta(hours=24), -60)  # a minute before the 24 h mark
    with w.tx() as tx:
        assert inbox.write_due_reminders(tx) == 0
    advance_to(w, void_at - timedelta(hours=24), 60)
    with w.tx() as tx:
        assert inbox.write_due_reminders(tx) == 1
        assert inbox.write_due_reminders(tx) == 0  # idempotent by key
    (n,) = notes(w, c.alice, "MARKET_CLOSED_RESOLVE")
    assert n["key"] == f"MARKET_CLOSED_RESOLVE:{m.id}:{c.alice.user_id}:void-soon"
    assert n["payload"]["params"]["reminder"] is True
    for other in (c.bob, c.carol):
        assert notes(w, other) == []
    # after void_at there is nothing left to remind
    advance_to(w, void_at, 5)
    other_market = make_market(w, c.alice, c.cid)
    del other_market
    w.run_worker()
    assert c.alice.get("/api/v1/users/me/notifications").status_code == 200


def test_reviewer_and_voter_reminders(world: World) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c, reviewer=c.erin)
    row = w.rows("SELECT id, decider_deadline FROM dispute WHERE market_id = %s", m.id)[0]
    advance_to(w, row[1] - timedelta(hours=24), 60)
    with w.tx() as tx:
        assert inbox.write_due_reminders(tx, user_id=c.dave.user_id) == 0  # another recipient: nothing for Dave
        assert inbox.write_due_reminders(tx, user_id=c.erin.user_id) == 1
        assert inbox.write_due_reminders(tx) == 0
    asked, remind = notes(w, c.erin, "DISPUTE_NEEDS_DECIDER")  # the request of the effect (M11), then the reminder
    assert not asked["key"].endswith(":remind") and "reminder" not in asked["payload"]["params"]
    assert remind["key"].endswith(":remind") and remind["payload"]["params"]["reminder"] is True
    # at the deadline the vote opens (worker); the voters who have not voted are reminded 12 h before it ends
    advance_to(w, row[1], 5)
    w.run_worker()
    ends = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
    assert ends is not None

    with w.tx() as tx:
        proposals.insert_vote(tx, dispute_id=row[0], community_id=c.cid, user_id=c.dave.user_id, vote="NO",
                              t=tx.now(), salt=secrets.token_bytes(32))  # fmt: skip
    advance_to(w, ends - timedelta(hours=12), 60)
    with w.tx() as tx:
        assert (
            inbox.write_due_reminders(tx) == 2
        )  # Frank and Erin (the reviewer holds no position); not Dave, who voted
        assert inbox.write_due_reminders(tx) == 0
    reminded = {
        UUID(str(r[0]))
        for r in w.rows("SELECT user_id FROM notification WHERE kind = 'VOTE_OPENED' AND dedupe_key LIKE '%%:remind'")
    }
    assert reminded == {c.erin.user_id, c.frank.user_id}


def test_no_resolver_reminder_before_the_window_or_after_a_proposal(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    with w.tx() as tx:
        assert inbox.write_due_reminders(tx) == 0  # still open
    place(m, c.bob, "YES", YAP)
    advance_to(w, m.close_at, 2)
    w.run_worker()
    assert market_propose(c.alice, m.id, "YES").status_code == 201
    void_at = w.scalar("SELECT resolve_by + interval '144 hours' FROM market WHERE id = %s", m.id)
    advance_to(w, void_at - timedelta(hours=1), 0)  # a proposal exists: the resolver has nothing left to do
    with w.tx() as tx:
        assert inbox.write_due_reminders(tx) == 0
    # the request of the close (M5) exists; no last-day reminder is written once a proposal exists
    assert [n["key"] for n in notes(w, c.alice, "MARKET_CLOSED_RESOLVE") if n["key"].endswith(":void-soon")] == []
