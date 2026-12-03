"""Stream A (M1.7) API on real PostgreSQL 18: ``listChallenges`` and ``listMyChallenges`` (views, keyset cursors, T-SEC-22
community scope), the ``Challenge`` read model — ``actions`` by role and state with the guards of the transitions,
every deadline, the frozen waits and the freeze flags (D101), the dispute reason visibility (D99), probabilities
(D94) — and the permission matrix of the stream's operations (contracts §7.1, §8.4; T-API, T-SEC-22)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest
from yapbet_canonical import parse_canonical_value

from tests.challenges.a_support import YAP, Member, World, accept, aworld, code, norm, post, setup
from tests.challenges.support import Pair, disagree_stand_in, freeze_settlement, lift_settlement
from tests.challenges.test_f_challenges import propose
from tests.markets.a_support import Staff, same_404
from tests.markets.test_f_market_rules import _freeze, _lift
from yapbet.challenges import views
from yapbet.freeze import flags

pytestmark = pytest.mark.db
world = aworld


def _get(m: Member, chid: str) -> dict[str, Any]:
    r = m.get(f"/api/v1/challenges/{chid}")
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def _ids(m: Member, url: str, **params: Any) -> list[str]:
    out: list[str] = []
    cursor = None
    while True:
        q = {"limit": 2, **params, **({"cursor": cursor} if cursor else {})}
        r = m.get(url, **q)
        assert r.status_code == 200, r.text
        out += [x["challenge_id"] for x in r.json()["data"]]
        cursor = r.json()["next_cursor"]
        if cursor is None:
            return out


def _new(w: World, who: Member, cid: UUID, opp: Member, **kw: Any) -> str:
    r = post(who, w, cid, opp, **kw)
    assert r.status_code == 201, r.text
    return str(r.json()["data"]["challenge_id"])


# --- lists ---------------------------------------------------------------------------------------------------------------


def test_list_views_order_paging_and_membership_of_each_view(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    url = f"/api/v1/communities/{cid}/challenges"
    c1 = _new(w, bob, cid, carol, accept_in=5000, close_in=9000)
    c2 = _new(w, bob, cid, carol, accept_in=2000, close_in=9000)
    c3 = _new(w, bob, cid, carol, accept_in=3000, close_in=7000)
    c4 = _new(w, carol, cid, bob, accept_in=4000, close_in=9000, arbiter_member_id=w.member_id(cid, dave))
    assert accept(carol, c3, YAP, YAP).status_code == 200  # c3 now waits for close_at (7000 s)
    # ACTIVE: by next deadline ascending (accept deadlines of OPEN, close_at of ACCEPTED), any member, any page size
    expected = [c2, c4, c1, c3]
    for viewer in (alice, bob, dave):
        assert _ids(viewer, url) == expected == _ids(viewer, url, view="ACTIVE", limit=1)
    assert _ids(alice, url, view="ENDED") == []
    # MINE: a party or the arbiter, newest first (created_at descending)
    assert _ids(bob, url, view="MINE") == [c4, c3, c2, c1]
    assert _ids(dave, url, view="MINE") == [c4]  # the arbiter
    assert _ids(alice, url, view="MINE") == []
    # ENDED: newest first; the two lapsed ones
    w.advance_clock(2001)
    w.run_worker()
    assert _ids(alice, url, view="ENDED") == [c2]
    w.advance_clock(3000)
    w.run_worker()
    assert _ids(alice, url, view="ENDED") == [c1, c4, c2]  # newest first: the worker expired c4 before c1
    ended = [r["ended_at"] for r in alice.get(url, view="ENDED").json()["data"]]
    assert ended == sorted(ended, reverse=True)
    assert _ids(alice, url) == [c3]  # only the accepted one is still active
    page = alice.get(url, view="ENDED", limit=2).json()
    assert len(page["data"]) == 2 and page["next_cursor"] is not None and "server_time" in page


def test_list_validation_cursors_and_scope(world: World) -> None:
    w = world
    (alice, bob, carol, *_), cid = setup(w)
    other_owner = w.member("Olaf", fund=100 * YAP)
    other_member = w.member("Mia", fund=100 * YAP)
    other = w.community(other_owner, [other_member])
    url = f"/api/v1/communities/{cid}/challenges"
    ids = [_new(w, bob, cid, carol) for _ in range(3)]
    foreign = _new(w, other_owner, other, other_member)
    first = alice.get(url, limit=2).json()
    for wrong in (
        bob.get(url, limit=2, cursor=first["next_cursor"]),  # another user's cursor
        alice.get(url, view="ENDED", cursor=first["next_cursor"]),  # another view
        alice.get(url, cursor="not-a-cursor"),
        alice.get(url, limit=2, cursor=first["next_cursor"][:-2] + "AA"),
    ):
        assert wrong.status_code == 400 and code(wrong) == "INVALID_CURSOR", wrong.text
    for bad in (alice.get(url, view="POPULAR"), alice.get(url, limit=0), alice.get(url, limit=101),
                alice.get(url, nope=1), alice.get(url, limit="x")):  # fmt: skip
        assert bad.status_code == 400 and code(bad) == "VALIDATION_FAILED", bad.text
    w.advance_clock(25 * 3600)
    assert alice.get(url, limit=2, cursor=first["next_cursor"]).status_code == 400  # a cursor expires after 24 h
    # T-SEC-22: a community's list never shows another community's challenges, and ids do not cross communities
    mine = _ids(alice, url)
    assert foreign not in mine and set(ids) <= set(mine)
    assert [x["challenge_id"] for x in other_owner.get(f"/api/v1/communities/{other}/challenges").json()["data"]] == [
        foreign
    ]
    unknown = alice.get(f"/api/v1/challenges/{uuid4()}")
    hidden = alice.get(f"/api/v1/challenges/{foreign}")  # a member of another community
    assert hidden.status_code == 404 and norm(hidden)[:2] == norm(unknown)[:2]
    assert alice.get(f"/api/v1/communities/{other}/challenges").status_code == 404
    assert alice.get(f"/api/v1/communities/{uuid4()}/challenges").status_code == 404


def test_list_my_challenges_across_communities_with_filters_and_paging(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), one = setup(w)
    two = w.community(alice, [bob, carol])
    a1 = _new(w, bob, one, carol, accept_in=1000)
    a2 = _new(w, bob, two, carol, accept_in=1000)
    a3 = _new(w, carol, one, bob, arbiter_member_id=w.member_id(one, dave))
    url = "/api/v1/users/me/challenges"
    assert _ids(bob, url) == [a3, a2, a1]  # newest first, across communities
    assert _ids(bob, url, community_id=str(two)) == [a2]
    assert _ids(bob, url, community_id=str(uuid4())) == []  # unknown or foreign id: an empty page, never an error
    assert _ids(dave, url) == [a3] and _ids(alice, url) == []
    assert _ids(bob, url, state="ACTIVE") == [a3, a2, a1] and _ids(bob, url, state="ENDED") == []
    w.advance_clock(1001)
    w.run_worker()
    assert _ids(bob, url, state="ENDED") == [a2, a1] and _ids(bob, url, state="ACTIVE") == [a3]
    assert _ids(bob, url, state="ALL", limit=1) == [a3, a2, a1]
    for bad in (bob.get(url, state="SOON"), bob.get(url, community_id="x"), bob.get(url, view="MINE")):
        assert bad.status_code == 400, bad.text
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
        (two, bob.user_id),
    )
    assert _ids(bob, url) == [a3, a1]  # a community the caller left is not listed
    anonymous = w.second_client(bob).client
    anonymous.cookies.clear()
    assert anonymous.get(url).status_code == 401


# --- the read model ------------------------------------------------------------------------------------------------------


def _scenario(w: World) -> tuple[Any, ...]:
    """Bob (proposer), Carol (opponent), Dave (arbiter), Alice (another member); returns the people and ids."""
    people, cid = setup(w, 5)
    return (*people, cid)


def _actions(w: World, chid: str, cast: dict[str, Member]) -> dict[str, list[str]]:
    return {name: _get(m, chid)["actions"] for name, m in cast.items()}


def test_actions_by_role_and_state(world: World) -> None:
    w = world
    alice, bob, carol, dave, _erin, cid = _scenario(w)
    cast = {"proposer": bob, "opponent": carol, "arbiter": dave, "other": alice}
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "accept_arbiter": True}
    chid = _new(w, bob, cid, carol, arbiter_member_id=w.member_id(cid, dave), accept_in=1000, close_in=3000)
    assert _actions(w, chid, cast) == {"proposer": ["WITHDRAW"], "opponent": ["ACCEPT", "DECLINE"], "arbiter": [],
                                       "other": []}  # fmt: skip
    assert carol.post(f"/api/v1/challenges/{chid}/acceptance", terms).status_code == 200
    assert _actions(w, chid, cast) == {"proposer": ["CONSENT_TO_CANCEL"], "opponent": ["CONSENT_TO_CANCEL"],
                                       "arbiter": [], "other": []}  # fmt: skip
    w.advance_clock(3001)
    w.run_worker()
    assert _actions(w, chid, cast) == {"proposer": ["PROPOSE_OUTCOME"], "opponent": ["PROPOSE_OUTCOME"], "arbiter": [],
                                       "other": []}  # fmt: skip
    assert propose(bob, chid, "YES").status_code == 200
    assert _actions(w, chid, cast) == {"proposer": [], "opponent": ["CONFIRM", "DISAGREE"], "arbiter": [], "other": []}
    disagree_stand_in(Pair(w, cid, alice, bob, carol, dave), chid, disputer=carol, decider=dave)
    assert _actions(w, chid, cast) == {"proposer": [], "opponent": [], "arbiter": ["DECIDE"], "other": []}
    assert _get(dave, chid)["arbiter_accepted"] is True


def test_deadlines_are_absolute_and_the_actions_follow_the_clock(world: World) -> None:
    w = world
    alice, bob, carol, dave, _erin, cid = _scenario(w)
    chid = _new(w, bob, cid, carol, accept_in=1000, close_in=3000)
    view = _get(alice, chid)
    assert "no_proposal_deadline" not in view and view["accept_deadline"] < view["close_at"]
    assert alice.get(f"/api/v1/challenges/{chid}").json()["server_time"] <= view["accept_deadline"]
    deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid))
    w.advance_clock((deadline - w.now()).total_seconds() - 5)
    assert _get(carol, chid)["actions"] == ["ACCEPT", "DECLINE"]
    w.advance_clock(10)  # past accept_deadline, before the worker: the status stays, the actions are gone
    waiting = _get(carol, chid)
    assert waiting["status"] == "OPEN" and waiting["actions"] == [] and _get(bob, chid)["actions"] == []
    assert w.run_worker() == 1
    assert _get(carol, chid)["status"] == "EXPIRED" and _get(carol, chid)["ended_at"]
    # CLOSED carries no_proposal_deadline = close_at + 14 days (the scheduled close, not the time H7 was applied)
    chid = _new(w, bob, cid, carol, accept_in=1000, close_in=3000)
    assert accept(carol, chid, YAP, YAP).status_code == 200
    w.advance_clock(3000 + 600)  # the worker applies H7 late
    w.run_worker()
    closed = _get(bob, chid)
    assert closed["status"] == "CLOSED"
    assert closed["no_proposal_deadline"] == w.scalar(
        "SELECT to_char((close_at + interval '14 days') AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')"
        " FROM challenge WHERE id = %s",
        UUID(chid),
    )
    assert _get(alice, chid)["no_proposal_deadline"] == closed["no_proposal_deadline"]
    w.advance_clock(14 * 86400 - 600 - 5)  # seconds before the H9 deadline
    assert _get(bob, chid)["actions"] == ["PROPOSE_OUTCOME"]
    w.advance_clock(10)  # after it, before the worker: still CLOSED, nothing to do but wait
    after = _get(bob, chid)
    assert after["status"] == "CLOSED" and after["actions"] == []
    del dave


def test_frozen_waits_and_freeze_flags_in_the_read_model(world: World) -> None:
    w = world
    alice, bob, carol, dave, _erin, cid = _scenario(w)
    cast = {"proposer": bob, "opponent": carol, "arbiter": dave, "other": alice}
    chid = _new(w, bob, cid, carol, arbiter_member_id=w.member_id(cid, dave), accept_in=1000, close_in=3000)
    # exposure_frozen: ACCEPT omitted, DECLINE and WITHDRAW stay
    _freeze(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    assert _actions(w, chid, cast) == {"proposer": ["WITHDRAW"], "opponent": ["DECLINE"], "arbiter": [], "other": []}
    _lift(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "accept_arbiter": True}
    assert carol.post(f"/api/v1/challenges/{chid}/acceptance", terms).status_code == 200
    # settlement_frozen: CONSENT_TO_CANCEL omitted (D92)
    freeze_settlement(w)
    assert _actions(w, chid, cast)["proposer"] == [] and _actions(w, chid, cast)["opponent"] == []
    lift_settlement(w)
    assert _get(bob, chid)["actions"] == ["CONSENT_TO_CANCEL"]
    w.advance_clock(3001)
    w.run_worker()
    assert propose(bob, chid, "YES").status_code == 200
    freeze_settlement(w)  # CONFIRM omitted, DISAGREE stays
    assert _get(carol, chid)["actions"] == ["DISAGREE"]
    window_end = w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", UUID(chid))
    w.advance_clock((window_end - w.now()).total_seconds() + 5)  # the window passed during the freeze: a frozen wait
    w.run_worker()
    waiting = _get(carol, chid)
    assert waiting["status"] == "PROPOSED" and waiting["actions"] == [] and waiting["proposal"]["response"] == "PENDING"
    assert _get(alice, chid)["status"] == "PROPOSED"
    lift_settlement(w)
    assert w.run_worker() == 1
    done = _get(carol, chid)
    assert done["status"] == "SETTLED" and done["proposal"]["response"] == "CONFIRMED_BY_SILENCE"
    assert done["settlement_summary"]["outcome"] == "YES" and done["actions"] == []


def test_the_dispute_reason_is_for_the_parties_and_the_arbiter_only(world: World) -> None:
    w = world
    alice, bob, carol, dave, erin, cid = _scenario(w)
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "accept_arbiter": True}
    chid = _new(w, bob, cid, carol, arbiter_member_id=w.member_id(cid, dave), accept_in=1000, close_in=3000)
    assert carol.post(f"/api/v1/challenges/{chid}/acceptance", terms).status_code == 200
    w.advance_clock(3001)
    w.run_worker()
    assert propose(bob, chid, "YES").status_code == 200
    dispute_id = disagree_stand_in(Pair(w, cid, alice, bob, carol, dave), chid, disputer=carol, decider=dave)
    claim_id = uuid7()
    reason = "The timetable shows the bus came at 09:05."
    w.owner.execute(
        """INSERT INTO yapbet.dispute_claim (id, dispute_id, community_id, user_id, criterion, reason, t, claim_salt)
           VALUES (%s, %s, %s, %s, 'DISAGREE', %s, yb_now(), %s)""",
        (claim_id, dispute_id, cid, carol.user_id, reason, b"\x01" * 32),
    )
    w.owner.execute(
        """INSERT INTO yapbet.evidence_item (id, community_id, dispute_claim_id, added_by_user_id, kind, note,
                                             content_hash, created_at)
           VALUES (%s, %s, %s, %s, 'NOTE', 'Screenshot of the timetable', %s, yb_now())""",
        (uuid7(), cid, claim_id, carol.user_id, b"\x02" * 32),
    )
    for viewer in (bob, carol, dave):  # the two parties and the named decider
        d = _get(viewer, chid)["dispute"]
        assert d["reason"] == reason and [e["text"] for e in d["evidence"]] == ["Screenshot of the timetable"], (
            viewer.name
        )
    for viewer in (alice, erin):  # everyone else sees that a dispute exists, who decides and the deadlines
        d = _get(viewer, chid)["dispute"]
        assert d["reason"] == "" and d["evidence"] == [], viewer.name
        assert d["decider_source"] == "ARBITER" and d["decider"]["cmid"] == w.cmid(cid, dave)
        assert d["decider_deadline"] and d["agreement_deadline"] is None and d["decision"] is None
        assert reason not in str(_get(viewer, chid)) and "Screenshot" not in str(_get(viewer, chid))
    listed = alice.get(f"/api/v1/communities/{cid}/challenges").json()
    assert reason not in str(listed) and "Screenshot" not in str(listed)
    assert _get(bob, chid)["proposal"]["response"] == "DISAGREED"


def test_the_dispute_view_without_an_arbiter_and_the_decision_shape() -> None:
    """No arbiter: ``NONE_YET`` with the 48 h ``agreement_deadline``; the arbiter's decision is ``REVIEWER`` and its
    reason follows the dispute reason (D99, contracts §11 O4); ``decision`` is ``null`` after the H15 void."""
    from dataclasses import replace  # noqa: PLC0415
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from yapbet.challenges import core  # noqa: PLC0415

    t = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    d = core.Dispute(uuid4(), uuid4(), "OPEN", t, None, None, t + timedelta(hours=48))
    ch: Any = type("C", (), {"id": uuid4()})()
    plain = views._dispute(ch, d, None, [], None, {}, sees_reason=False)
    assert plain["decider_source"] == "NONE_YET" and plain["decider"] is None and plain["decision"] is None
    assert plain["agreement_deadline"].endswith("Z") and plain["decider_deadline"] is None
    arbiter, verdict = uuid4(), {"decider": None, "decision": "CHANGE", "outcome": "NO", "reason": "Because", "t": t}
    d2 = replace(d, decider_user_id=arbiter, decider_deadline=t + timedelta(hours=72), agreement_deadline=None)
    ref = {arbiter: {"member_id": str(uuid4()), "cmid": "x"}}
    with pytest.raises(Exception, match="verdict without a decider"):
        views._dispute(ch, d2, None, [], verdict, ref, sees_reason=True)
    verdict["decider"] = arbiter
    seen = views._dispute(ch, d2, None, [], verdict, ref, sees_reason=True)["decision"]
    assert seen["decided_by_kind"] == "REVIEWER" and seen["reason"] == "Because" and seen["outcome"] == "NO"
    hidden = views._dispute(ch, d2, None, [], verdict, ref, sees_reason=False)["decision"]
    assert "reason" not in hidden and hidden["decision"] == "CHANGE"


def test_cancel_consents_show_and_lapse_with_the_close(world: World) -> None:
    w = world
    alice, bob, carol, _dave, _erin, cid = _scenario(w)
    chid = _new(w, bob, cid, carol, accept_in=1000, close_in=3000)
    assert accept(carol, chid, YAP, YAP).status_code == 200
    assert _get(alice, chid)["cancel_consents"] == []
    w.owner.execute(
        "INSERT INTO yapbet.challenge_cancel_consent (challenge_id, user_id, community_id, t) VALUES (%s, %s, %s, yb_now())",
        (UUID(chid), bob.user_id, cid),
    )  # the first consent (B's operation is not mounted yet): a fact row
    seen = _get(alice, chid)["cancel_consents"]
    assert [x["cmid"] for x in seen] == [w.cmid(cid, bob)]
    assert _get(bob, chid)["actions"] == [] and _get(carol, chid)["actions"] == ["CONSENT_TO_CANCEL"]
    w.advance_clock(3001)
    w.run_worker()
    closed = _get(alice, chid)  # a single consent lapses with the close: stays recorded, ignored
    assert closed["status"] == "CLOSED" and closed["cancel_consents"] == []
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent") == 1


def test_probabilities_never_reach_another_members_response_the_log_or_the_lists(world: World) -> None:
    w = world
    alice, bob, carol, dave, _erin, cid = _scenario(w)
    chid = _new(w, bob, cid, carol, probability=37, arbiter_member_id=w.member_id(cid, dave))
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "accept_arbiter": True,
             "probability": 83}  # fmt: skip
    assert carol.post(f"/api/v1/challenges/{chid}/acceptance", terms).status_code == 200
    for viewer, mine in ((bob, 37), (carol, 83)):
        assert _get(viewer, chid)["my_probability"] == mine
        listed = viewer.get(f"/api/v1/communities/{cid}/challenges").json()["data"][0]
        assert listed["my_probability"] == mine
        assert viewer.get("/api/v1/users/me/challenges").json()["data"][0]["my_probability"] == mine
    for viewer in (alice, dave):  # not a party: no probability key at all, in any read
        texts = (str(_get(viewer, chid)), viewer.get(f"/api/v1/communities/{cid}/challenges").text,
                 viewer.get("/api/v1/users/me/challenges").text, viewer.get(f"/api/v1/communities/{cid}/activity").text,
                 viewer.get(f"/api/v1/communities/{cid}/log/entries").text)  # fmt: skip
        for text in texts:
            assert "my_probability" not in text, viewer.name
            assert "probability" not in text.replace("implied_probability", ""), viewer.name
    payloads = [parse_canonical_value(bytes(r[0])) for r in w.rows("SELECT payload FROM log_entry")]
    assert all("probab" not in k for p in payloads for k in p)


# --- permission matrix ---------------------------------------------------------------------------------------------------


def test_permission_matrix_of_the_stream_operations(world: World) -> None:
    w = world
    alice, bob, carol, dave, erin, cid = _scenario(w)
    left = w.member("Lena", fund=YAP)
    w.join(cid, left)
    outsider, staff = w.member("Olga", fund=100 * YAP), Staff(w)
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
        (cid, left.user_id),
    )
    chid = _new(w, bob, cid, carol, arbiter_member_id=w.member_id(cid, dave))
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "accept_arbiter": True}
    anonymous = w.second_client(bob).client
    anonymous.cookies.clear()
    # getChallenge and quoteChallengeAcceptance: every active member; outsiders, staff and former members get one 404
    unknown = bob.get(f"/api/v1/challenges/{uuid4()}")
    for m in (bob, carol, dave, alice, erin):
        assert m.get(f"/api/v1/challenges/{chid}").status_code == 200, m.name
        assert m.get(f"/api/v1/challenges/{chid}/quote", amount=str(YAP)).status_code == 200, m.name
        assert m.get("/api/v1/users/me/challenges").status_code == 200
    for m in (outsider, staff, left):
        hidden = m.get(f"/api/v1/challenges/{chid}")
        assert hidden.status_code == 404 and norm(hidden)[:2] == norm(unknown)[:2], m.name
        assert m.get(f"/api/v1/challenges/{chid}/quote", amount=str(YAP)).status_code == 404
        assert m.get(f"/api/v1/communities/{cid}/challenges").status_code == 404
    assert staff.get("/api/v1/users/me/challenges").status_code == 404
    assert anonymous.get(f"/api/v1/challenges/{chid}").status_code == 401
    # acceptChallenge by role: the proposer FORBIDDEN, a non-party (the arbiter included) NOT_PARTICIPANT
    acceptance = f"/api/v1/challenges/{chid}/acceptance"
    assert code(bob.post(acceptance, terms)) == "FORBIDDEN"
    for m in (dave, alice, erin):
        assert code(m.post(acceptance, terms)) == "NOT_PARTICIPANT", m.name
    for m in (outsider, staff, left):
        assert m.post(acceptance, terms).status_code == 404, m.name
    no_csrf = carol.client.post(acceptance, json=terms, headers={"Origin": carol.session.origin,
                                                                  "Idempotency-Key": str(uuid4())})  # fmt: skip
    assert no_csrf.status_code == 403 and code(no_csrf) == "CSRF_FAILED"
    no_key = carol.client.post(acceptance, json=terms, headers=carol.session.write_headers())
    assert no_key.status_code == 400 and code(no_key) == "IDEMPOTENCY_KEY_REQUIRED"
    assert status(w, chid) == "OPEN"
    assert carol.post(acceptance, terms).status_code == 200
    # createChallenge: any active member; outsiders, staff and former members cannot reach the community
    for m in (outsider, staff, left):
        assert post(m, w, cid, carol).status_code == 404, m.name
    assert anonymous.post(f"/api/v1/communities/{cid}/challenges", json={}).status_code in (401, 403)
    assert post(alice, w, cid, carol).status_code == 201 and post(erin, w, cid, dave).status_code == 201
    # the unmounted M1.8 operations stay 404 (no stub that moves YAP)
    for who, path in ((bob, f"/api/v1/challenges/{chid}/decider-nomination"),
                      (staff, f"/api/v1/staff/challenges/{chid}/removal")):  # fmt: skip
        assert who.post(path, {}).status_code == 404, path


def status(w: World, chid: str) -> str:
    return str(w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(chid)))


def test_same_404_for_unknown_and_hidden_challenges_in_every_read(world: World) -> None:
    w = world
    alice, bob, carol, _dave, _erin, cid = _scenario(w)
    outsider = w.member("Olga")
    chid = _new(w, bob, cid, carol)
    for suffix in ("", "/quote?amount=1000000", "/settlement"):
        a = outsider.client.get(f"/api/v1/challenges/{chid}{suffix}")
        b = outsider.client.get(f"/api/v1/challenges/{uuid4()}{suffix}")
        same_404(a, b)
    assert alice.get("/api/v1/challenges/not-a-uuid").status_code == 404
