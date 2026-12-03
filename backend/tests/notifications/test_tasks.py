"""Stream C (M1.8, D111, D101, contracts §7.3): ``listMyTasks`` is derived from state by the database clock — every kind
appears and disappears with its state transitions and deadlines (no worker needed), only for the member whose own facts
and public roles call for it, never for a removed item or a closed community, with the privacy of the item reads."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from tests.challenges.c_support import disagree
from tests.challenges.support import advance_to, closed, pair
from tests.challenges.test_f_challenges import accept, create
from tests.challenges.test_f_challenges import propose as ch_propose
from tests.markets.a_support import Staff, consent, draft_hash, subject_market
from tests.markets.world import Member, World, iso
from tests.moderation.support import report
from tests.notifications.support import YAP, cast, disputed, make_market, place, tasks
from tests.notifications.support import propose as market_propose
from yapbet.markets import decider
from yapbet.resolution import proposals

pytestmark = pytest.mark.db

QUESTION = "Will the stream B suite pass?"
TASK_KEYS = {"kind", "community_id", "ref", "title", "due_at"}


def kinds(m: Member, **params: Any) -> list[str]:
    return [t["kind"] for t in tasks(m, **params)]


def of(m: Member, kind: str, **params: Any) -> list[dict[str, Any]]:
    return [t for t in tasks(m, **params) if t["kind"] == kind]


def test_resolve_market_follows_the_database_clock_without_the_worker(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    assert kinds(c.alice) == []
    advance_to(w, m.close_at, -20)  # shortly before close
    assert kinds(c.alice) == []
    advance_to(w, m.close_at, 2)  # closed by the clock; the worker has not run: the status is still OPEN
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "OPEN"
    (t,) = tasks(c.alice)
    void_at = m.resolve_by + timedelta(hours=144)
    assert t["kind"] == "RESOLVE_MARKET" and t["ref"] == {"type": "MARKET", "id": str(m.id)}
    assert t["title"] == QUESTION and t["community_id"] == str(c.cid) and t["due_at"] == iso(void_at)
    assert set(t) == TASK_KEYS
    for other in (c.bob, c.carol, c.dave):  # only the resolver
        assert tasks(other) == []
    assert market_propose(c.alice, m.id).status_code == 201
    assert tasks(c.alice) == []  # a proposal exists
    # a market nobody proposed for: the task ends at void_at by the clock, before M10 has run
    m2 = make_market(w, c.alice, c.cid)
    advance_to(w, m2.resolve_by + timedelta(hours=144), -30)
    assert len(of(c.alice, "RESOLVE_MARKET")) == 1
    advance_to(w, m2.resolve_by + timedelta(hours=144), 2)
    assert of(c.alice, "RESOLVE_MARKET") == []


def test_fallback_resolve_for_eligible_owner_or_admin_only(world: World) -> None:
    w = world
    c = cast(w)
    w.owner.execute("UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = ANY(%s)",
                    (c.cid, [c.carol.user_id, c.erin.user_id]))  # fmt: skip
    m = make_market(w, c.bob, c.cid, resolver=c.dave)  # Bob created, Dave resolves; Alice is the owner
    place(m, c.erin, "YES", YAP)  # Erin (admin) holds a position
    advance_to(w, m.resolve_by + timedelta(hours=72), -30)
    assert of(c.alice, "FALLBACK_RESOLVE_MARKET") == []
    advance_to(w, m.resolve_by + timedelta(hours=72), 2)
    for eligible in (c.alice, c.carol):  # the owner and an admin without a position
        (t,) = of(eligible, "FALLBACK_RESOLVE_MARKET")
        assert t["ref"]["id"] == str(m.id) and t["due_at"] == iso(m.resolve_by + timedelta(hours=144))
    assert of(c.erin, "FALLBACK_RESOLVE_MARKET") == []  # a position
    assert of(c.bob, "FALLBACK_RESOLVE_MARKET") == [] and of(c.frank, "FALLBACK_RESOLVE_MARKET") == []  # members
    assert [t["kind"] for t in tasks(c.dave)] == ["RESOLVE_MARKET"]  # the resolver has his own task, not the fallback
    advance_to(w, m.resolve_by + timedelta(hours=144), 2)
    assert of(c.alice, "FALLBACK_RESOLVE_MARKET") == []


def test_consent_task_for_the_subject_until_consent_or_deadline(world: World) -> None:
    w = world
    c = cast(w)
    pending = subject_market(w, c.cid, c.alice, c.bob)
    (t,) = tasks(c.bob)
    assert t["kind"] == "CONSENT_TO_MARKET" and t["ref"]["id"] == pending["market_id"] and t["title"]
    assert t["due_at"] == pending["consent_deadline"]
    assert tasks(c.alice) == [] and tasks(c.carol) == []
    assert consent(c.bob, pending["market_id"], draft_hash(w, pending["market_id"])).status_code == 200
    assert tasks(c.bob) == []  # consented: the market is open
    other = subject_market(w, c.cid, c.alice, c.carol)
    assert kinds(c.carol) == ["CONSENT_TO_MARKET"]
    advance_to(w, w.scalar("SELECT consent_deadline FROM market WHERE id = %s", UUID(other["market_id"])), -30)
    assert kinds(c.carol) == ["CONSENT_TO_MARKET"]
    advance_to(w, w.scalar("SELECT consent_deadline FROM market WHERE id = %s", UUID(other["market_id"])), 2)
    assert tasks(c.carol) == []  # past the consent deadline, by the clock


def test_dispute_tasks_for_the_reviewer_and_the_electorate(world: World) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c, reviewer=c.erin)
    row = w.rows("SELECT id, decider_deadline FROM dispute WHERE market_id = %s", m.id)[0]
    (t,) = tasks(c.erin)
    assert t["kind"] == "DECIDE_DISPUTE" and t["ref"]["id"] == str(m.id) and t["due_at"] == iso(row[1])
    for other in (c.alice, c.bob, c.carol, c.dave, c.frank):
        assert tasks(other) == []  # nobody else is asked, nobody sees who the claimant is
    advance_to(w, row[1], -30)
    assert kinds(c.erin) == ["DECIDE_DISPUTE"]
    advance_to(w, row[1], 2)
    assert kinds(c.erin) == []  # past the reviewer's deadline, even before the vote opened
    w.run_worker()  # the vote opens
    ends = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
    # Erin (the reviewer) holds no position: she may vote; Dave and Frank too; Alice, Bob, Carol never
    assert {k for who in (c.erin, c.dave, c.frank) for k in kinds(who)} == {"VOTE"}
    assert [kinds(x) for x in (c.alice, c.bob, c.carol)] == [[], [], []]
    (vt,) = tasks(c.dave)
    assert vt["due_at"] == iso(ends) and vt["ref"]["id"] == str(m.id)
    with w.tx() as tx:  # a cast vote ends the task (castDisputeVote is stream A's: the row is written directly)
        proposals.insert_vote(tx, dispute_id=row[0], community_id=c.cid, user_id=c.dave.user_id, vote="NO", t=tx.now(),
                              salt=secrets.token_bytes(32))  # fmt: skip
    assert tasks(c.dave) == [] and kinds(c.frank) == ["VOTE"]
    advance_to(w, ends, -30)
    assert kinds(c.frank) == ["VOTE"]
    advance_to(w, ends, 2)
    assert kinds(c.frank) == []  # voting has ended by the clock


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_vote_tasks_equal_the_electorate_and_reveal_nothing(world: World, visibility: str) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c, visibility=visibility)
    did = w.scalar("SELECT id FROM dispute WHERE market_id = %s", m.id)
    with w.tx() as tx:
        proposal = tx.execute("SELECT proposer_user_id FROM resolution WHERE market_id = %s", (m.id,)).fetchone()
        assert proposal is not None
        claimants = [
            UUID(str(r[0]))
            for r in tx.execute("SELECT user_id FROM dispute_claim WHERE dispute_id = %s", (did,)).fetchall()
        ]
        electorate = set(decider.electorate(tx, m, proposer=UUID(str(proposal[0])), claimants=claimants))
    everyone = (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank)
    assert (
        {x.user_id for x in everyone if of(x, "VOTE")}
        == electorate
        == {c.dave.user_id, c.erin.user_id, c.frank.user_id}
    )
    for x in everyone:
        for t in tasks(x):
            assert set(t) == TASK_KEYS and t["title"] == QUESTION
            blob = json.dumps(t)
            assert not any(
                str(y.user_id) in blob or w.cmid(c.cid, y) in blob for y in everyone
            )  # no identity, no label
    # the same rows for every eligible member: the shape does not depend on who holds a position elsewhere
    shapes = {json.dumps(of(x, "VOTE")[0], sort_keys=True) for x in (c.dave, c.erin, c.frank)}
    assert len(shapes) == 1


def test_challenge_tasks_across_the_lifecycle(world: World) -> None:
    w = world
    p = pair(w)
    cid = p.cid
    ch = create(w, p.proposer, cid, p.opponent, a=1_000_000, c=600_000, accept_in=3600, close_in=7200)
    chid = ch["challenge_id"]
    (t,) = tasks(p.opponent)
    assert (
        t["kind"] == "ACCEPT_CHALLENGE"
        and t["ref"] == {"type": "CHALLENGE", "id": chid}
        and t["due_at"] == ch["accept_deadline"]
    )
    assert t["title"] == "The bus arrives before nine tomorrow."
    assert tasks(p.proposer) == [] and tasks(p.third) == [] and tasks(p.owner) == []
    advance_to(w, w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid)), -30)
    assert kinds(p.opponent) == ["ACCEPT_CHALLENGE"]
    advance_to(w, w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid)), 2)
    assert tasks(p.opponent) == []  # expired by the clock, before H5 ran
    # a second challenge: accepted -> cancel consent -> propose -> respond -> disagree -> nominate
    ch2 = create(w, p.proposer, cid, p.opponent, a=1_000_000, c=600_000, accept_in=3600, close_in=14400)
    chid2 = ch2["challenge_id"]
    assert accept(p.opponent, chid2, 250_000, 416_666).status_code == 200
    assert tasks(p.opponent) == []
    assert p.proposer.post(f"/api/v1/challenges/{chid2}/cancel-consent").status_code == 200
    (cancel,) = tasks(p.opponent)  # the other party consented: the opponent can confirm
    assert cancel["kind"] == "CONFIRM_CHALLENGE_CANCEL" and cancel["due_at"] == ch2["close_at"]
    assert tasks(p.proposer) == []  # the consenting party has nothing to do
    close_at = w.scalar("SELECT close_at FROM challenge WHERE id = %s", UUID(chid2))
    advance_to(w, close_at, 2)  # closed by the clock (worker has not run)
    for who in (p.proposer, p.opponent):
        (t,) = tasks(who)
        assert t["kind"] == "PROPOSE_CHALLENGE_OUTCOME" and t["due_at"] == iso(close_at + timedelta(days=14))
    assert tasks(p.third) == [] and tasks(p.owner) == []
    w.run_worker()

    assert ch_propose(p.proposer, chid2, "YES").status_code == 200
    assert tasks(p.proposer) == []
    (resp,) = tasks(p.opponent)
    window = w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", UUID(chid2))
    assert resp["kind"] == "RESPOND_CHALLENGE" and resp["due_at"] == iso(window)
    reason = "The timetable record I checked says the bus was late."
    assert disagree(p.opponent, chid2, reason).status_code == 200  # no arbiter: the joint decider (H13)
    agreement = w.scalar("SELECT agreement_deadline FROM dispute WHERE challenge_id = %s", UUID(chid2))
    for who in (p.proposer, p.opponent):
        (t,) = tasks(who)
        assert t["kind"] == "NOMINATE_DECIDER" and t["due_at"] == iso(agreement)
        assert reason not in json.dumps(t)  # a task never carries a dispute reason
    assert tasks(p.third) == []
    with w.tx() as tx:  # a nomination by the proposer ends only his own task (nominate is stream B's: direct row)
        did = tx.execute("SELECT id FROM dispute WHERE challenge_id = %s", (UUID(chid2),)).fetchone()
        assert did is not None
        tx.execute(
            """INSERT INTO challenge_decider_nomination (id, dispute_id, community_id, by_user_id, nominee_user_id, t)
               VALUES (%s, %s, %s, %s, %s, now())""",
            (uuid4(), did[0], cid, p.proposer.user_id, p.third.user_id),
        )  # fmt: skip
    assert tasks(p.proposer) == [] and kinds(p.opponent) == ["NOMINATE_DECIDER"]
    advance_to(w, agreement, 2)
    assert tasks(p.opponent) == []  # the agreement window has ended by the clock


def test_arbiter_task_and_privacy_of_challenge_tasks(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=1_000_000, c=600_000, f=250_000, arbiter=p.third)

    assert ch_propose(p.proposer, s.chid, "YES").status_code == 200
    reason = "The record I checked contradicts the proposal."
    assert disagree(p.opponent, s.chid, reason).status_code == 200
    (t,) = tasks(p.third)
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE challenge_id = %s", UUID(s.chid))
    assert t["kind"] == "DECIDE_CHALLENGE" and t["due_at"] == iso(deadline)
    assert tasks(p.proposer) == [] and tasks(p.opponent) == [] and tasks(p.owner) == []  # nobody else is asked
    probabilities = w.rows(
        "SELECT proposer_probability, opponent_probability FROM challenge WHERE id = %s", UUID(s.chid)
    )[0]
    blob = json.dumps(t)
    assert reason not in blob and all(x is None or f'"{x}"' not in blob for x in probabilities)
    advance_to(w, deadline, 2)
    assert tasks(p.third) == []


def test_staff_see_the_report_queue_as_tasks_and_members_never(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    other = make_market(w, c.alice, c.cid)
    r1 = report(c.carol, c.cid, "MARKET", m.id, "SPAM").json()["data"]["report_id"]
    r2 = report(c.carol, c.cid, "MARKET", other.id, "OTHER").json()["data"]["report_id"]
    staff = Staff(w, "MODERATOR")
    got = tasks(staff)
    assert [(t["kind"], t["ref"]["id"], t["due_at"]) for t in got] == sorted(
        [("HANDLE_REPORT", r1, None), ("HANDLE_REPORT", r2, None)], key=lambda x: x[1]
    )
    assert {t["title"] for t in got} == {"SPAM", "OTHER"} and all(set(t) == TASK_KEYS for t in got)
    assert tasks(staff, community_id=str(uuid4())) == []
    assert len(tasks(staff, community_id=str(c.cid))) == 2
    for member in (c.alice, c.bob, c.carol):
        assert of(member, "HANDLE_REPORT") == []
    assert staff.post(f"/api/v1/staff/reports/{r1}/decision", {"action": "DISMISS", "reason": "no"}).status_code == 200
    assert [t["ref"]["id"] for t in tasks(staff)] == [r2]


def test_removed_items_and_closed_communities_have_no_tasks(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    advance_to(w, m.close_at, 2)
    assert kinds(c.alice) == ["RESOLVE_MARKET"]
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
    assert tasks(c.alice) == []  # a removed item leaves the tasks
    m2 = make_market(w, c.alice, c.cid)
    advance_to(w, m2.close_at, 2)
    assert kinds(c.alice) == ["RESOLVE_MARKET"]
    w.owner.execute("UPDATE yapbet.community SET closed_at = now() WHERE id = %s", (c.cid,))
    assert tasks(c.alice) == []  # a closed community is read-only


def test_order_paging_filter_and_cursor_binding(world: World) -> None:
    w = world
    c = cast(w)
    c2 = w.community(c.alice, [c.bob])
    ms = [make_market(w, c.alice, c.cid, close_in=60 * (i + 1)) for i in range(3)]
    other = make_market(w, c.alice, c2, close_in=60 * 5)
    advance_to(w, other.close_at, 2)
    got = tasks(c.alice)
    dues = [t["due_at"] for t in got]
    assert len(got) == 4 and dues == sorted(dues)  # due_at ascending
    assert [t["ref"]["id"] for t in got] == [str(m.id) for m in (*ms, other)]
    assert [t["ref"]["id"] for t in tasks(c.alice, community_id=str(c2))] == [str(other.id)]
    assert tasks(c.alice, community_id=str(uuid4())) == []
    seen: list[str] = []
    cursor = None
    for _ in range(6):
        params: dict[str, Any] = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = c.alice.get("/api/v1/users/me/tasks", **params).json()
        seen += [t["ref"]["id"] for t in page["data"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [t["ref"]["id"] for t in got]
    cur = c.alice.get("/api/v1/users/me/tasks", limit=1).json()["next_cursor"]
    assert c.bob.get("/api/v1/users/me/tasks", limit=1, cursor=cur).status_code == 400  # bound to the caller
    assert c.alice.get("/api/v1/users/me/tasks", limit=1, cursor=cur, community_id=str(c.cid)).status_code == 400
    assert c.alice.get("/api/v1/users/me/tasks", limit=0).status_code == 400
    assert c.alice.get("/api/v1/users/me/tasks", bogus=1).status_code == 400
    assert c.alice.get("/api/v1/users/me/tasks", community_id="not-a-uuid").status_code == 400
    outsider = w.member("Outsider")
    assert tasks(outsider) == []


def test_tasks_need_a_session(world: World) -> None:
    w = world
    c = cast(w)

    anonymous = TestClient(w.app, raise_server_exceptions=False)
    assert anonymous.get("/api/v1/users/me/tasks").status_code == 401
    assert c.alice.get("/api/v1/users/me/tasks").status_code == 200
