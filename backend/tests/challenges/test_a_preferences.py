"""Stream A (M1.7) challenge preferences (contracts §7.6, §8.1; SEC-CH3, D93): the switch and the global block list,
exposed per community — replace semantics, scope (blocks of users who are not members of this community stay), the
uniform ``NOT_A_MEMBER`` (no membership oracle), self-block, limits, authorization, optional idempotency key, privacy
(never logged, never in another member's response)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from tests.challenges.a_support import Member, World, aworld, code, norm, post, prefs_get, prefs_put, setup
from tests.markets.a_support import Staff, log_count, same_404

pytestmark = pytest.mark.db
world = aworld


def _blocked_rows(w: World, blocker: Member) -> set[UUID]:
    return {
        r[0] for r in w.rows("SELECT blocked_user_id FROM challenge_block WHERE blocker_user_id = %s", blocker.user_id)
    }


def test_defaults_replace_semantics_and_the_switch(world: World) -> None:
    w = world
    (_alice, bob, carol, dave, erin), cid = setup(w)
    assert prefs_get(bob, cid).json()["data"] == {"accepting_challenges": True, "blocked_member_ids": []}
    ids = sorted([w.member_id(cid, carol), w.member_id(cid, dave)])
    r = prefs_put(bob, cid, False, ids)
    assert r.status_code == 200 and r.json()["data"] == {"accepting_challenges": False, "blocked_member_ids": ids}
    assert prefs_get(bob, cid).json()["data"] == {"accepting_challenges": False, "blocked_member_ids": ids}
    assert _blocked_rows(w, bob) == {carol.user_id, dave.user_id}
    assert w.scalar("SELECT accepts_challenges FROM app_user WHERE id = %s", bob.user_id) is False
    r = prefs_put(bob, cid, True, [w.member_id(cid, erin), w.member_id(cid, dave)])  # replaces: carol is lifted
    assert r.json()["data"]["blocked_member_ids"] == sorted([w.member_id(cid, erin), w.member_id(cid, dave)])
    assert _blocked_rows(w, bob) == {erin.user_id, dave.user_id}
    assert prefs_put(bob, cid, True, []).json()["data"] == {"accepting_challenges": True, "blocked_member_ids": []}
    assert _blocked_rows(w, bob) == set()
    # naturally idempotent: the same state twice
    assert prefs_put(bob, cid, True, []).status_code == 200


def test_scope_blocks_are_global_but_a_community_lists_and_replaces_only_its_members(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), one = setup(w)
    two = w.community(alice, [bob, carol, erin])  # dave is not a member of the second community
    assert prefs_put(bob, one, True, [w.member_id(one, carol), w.member_id(one, dave)]).status_code == 200
    assert prefs_get(bob, two).json()["data"]["blocked_member_ids"] == [w.member_id(two, carol)]  # carol only
    assert prefs_put(bob, two, True, [w.member_id(two, erin)]).status_code == 200  # replaces carol, keeps dave's block
    assert _blocked_rows(w, bob) == {dave.user_id, erin.user_id}
    assert sorted(prefs_get(bob, one).json()["data"]["blocked_member_ids"]) == sorted(
        [w.member_id(one, dave), w.member_id(one, erin)]
    )
    # a blocked user who left the community is no longer listed there, and the block row stays (global)
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
        (one, dave.user_id),
    )
    assert prefs_get(bob, one).json()["data"]["blocked_member_ids"] == [w.member_id(one, erin)]
    assert prefs_put(bob, one, True, []).status_code == 200
    assert _blocked_rows(w, bob) == {dave.user_id}  # dave left: not a member here, so his block is untouched


def test_unknown_foreign_left_and_own_ids_are_refused_uniformly(world: World) -> None:
    w = world
    (_alice, bob, carol, dave, erin), cid = setup(w)
    stranger = w.member("Olga")
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
        (cid, erin.user_id),
    )
    cases = {
        "unknown": str(uuid4()),
        "not a member here": w.member_id(cid, stranger),
        "left": w.member_id(cid, erin),
    }
    shapes = {}
    for name, mid in cases.items():
        r = prefs_put(bob, cid, True, [mid])
        assert r.status_code == 400 and code(r) == "VALIDATION_FAILED", name
        err = r.json()["errors"][0]
        assert (err["pointer"], err["code"]) == ("/blocked_member_ids/0", "NOT_A_MEMBER"), name
        shapes[name] = norm(r)[:2]
    assert len({str(v) for v in shapes.values()}) == 1  # one uniform answer: no membership oracle
    me = prefs_put(bob, cid, True, [w.member_id(cid, bob)])
    assert me.status_code == 400 and me.json()["errors"][0]["code"] == "MUST_DIFFER"
    mixed = prefs_put(bob, cid, True, [w.member_id(cid, carol), str(uuid4())])
    assert mixed.status_code == 400
    assert _blocked_rows(w, bob) == set()  # nothing applied on a refusal
    assert w.scalar("SELECT accepts_challenges FROM app_user WHERE id = %s", bob.user_id) is True
    del dave


def test_input_limits_and_unknown_fields(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    url = f"/api/v1/communities/{cid}/me/challenge-preferences"
    h = bob.session.write_headers(key=uuid4())
    one = w.member_id(cid, carol)
    for payload in (
        {"accepting_challenges": True, "blocked_member_ids": [one, one]},  # not unique
        {"accepting_challenges": True, "blocked_member_ids": [str(uuid4()) for _ in range(201)]},  # > 200
        {"accepting_challenges": True},
        {"blocked_member_ids": []},
        {"accepting_challenges": "yes", "blocked_member_ids": []},
        {"accepting_challenges": True, "blocked_member_ids": "x"},
        {"accepting_challenges": True, "blocked_member_ids": ["not-a-uuid"]},
        {"accepting_challenges": True, "blocked_member_ids": [], "extra": 1},
    ):
        r = bob.client.put(url, json=payload, headers={**h, "Idempotency-Key": str(uuid4())})
        assert r.status_code == 400 and code(r) == "VALIDATION_FAILED", payload
    r = bob.get(url + "?x=1")
    assert r.status_code == 400
    assert prefs_get(bob, cid).json()["data"] == {"accepting_challenges": True, "blocked_member_ids": []}


def test_authorization_non_members_staff_and_missing_credentials(world: World) -> None:
    w = world
    (_alice, bob, *_), cid = setup(w)
    stranger, staff = w.member("Olga"), Staff(w)
    unknown = f"/api/v1/communities/{uuid4()}/me/challenge-preferences"
    for m in (stranger,):
        same_404(prefs_get(m, cid), m.get(unknown))
        same_404(prefs_put(m, cid), prefs_put(m, uuid4()))
    same_404(staff.get(f"/api/v1/communities/{cid}/me/challenge-preferences"), staff.get(unknown))
    anonymous = w.second_client(bob).client
    anonymous.cookies.clear()
    assert anonymous.get(f"/api/v1/communities/{cid}/me/challenge-preferences").status_code == 401
    no_csrf = bob.client.put(
        f"/api/v1/communities/{cid}/me/challenge-preferences",
        json={"accepting_challenges": True, "blocked_member_ids": []},
        headers={"Origin": bob.session.origin},
    )
    assert no_csrf.status_code == 403 and code(no_csrf) == "CSRF_FAILED"
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
        (cid, bob.user_id),
    )
    assert prefs_get(bob, cid).status_code == 404 and prefs_put(bob, cid).status_code == 404


def test_the_idempotency_key_is_optional_and_honoured_when_sent(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    url = f"/api/v1/communities/{cid}/me/challenge-preferences"
    payload = {"accepting_challenges": False, "blocked_member_ids": [w.member_id(cid, carol)]}
    plain = bob.client.put(url, json=payload, headers=bob.session.write_headers())
    assert plain.status_code == 200 and "idempotent-replayed" not in plain.headers
    key = uuid4()
    first = bob.client.put(url, json=payload, headers=bob.session.write_headers(key=key))
    again = bob.client.put(url, json=payload, headers=bob.session.write_headers(key=key))
    assert first.status_code == again.status_code == 200 and again.headers["idempotent-replayed"] == "true"
    assert first.content == again.content


def test_settings_are_private_never_logged_and_never_in_another_members_response(world: World) -> None:
    w = world
    (alice, bob, carol, *_), cid = setup(w)
    logs, outbox = log_count(w, cid), w.scalar("SELECT count(*) FROM outbox_message")
    assert prefs_put(carol, cid, False, [w.member_id(cid, bob)]).status_code == 200
    assert log_count(w, cid) == logs and w.scalar("SELECT count(*) FROM outbox_message") == outbox
    assert w.scalar("SELECT count(*) FROM audit_event WHERE actor_id = %s", carol.user_id) == 0
    for viewer in (alice, bob):
        assert prefs_get(viewer, cid).json()["data"] == {"accepting_challenges": True, "blocked_member_ids": []}
    blocked = post(bob, w, cid, carol)
    assert blocked.status_code == 403 and code(blocked) == "NOT_ELIGIBLE"
    assert str(carol.user_id) not in blocked.text and w.member_id(cid, bob) not in blocked.text
    for path in (
        f"/api/v1/communities/{cid}",
        f"/api/v1/communities/{cid}/log/entries",
    ):
        r = bob.get(path)
        assert r.status_code == 200 and "accepting_challenges" not in r.text and "blocked" not in r.text, path
