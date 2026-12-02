"""Stream E: communities, invitations and members through the API (M1.3 contracts §3.1; auth SEC-I1–I7, SEC-P2/P3,
SEC-GR1/GR3; api.md §5 idempotency, §8.2 hidden resources, PG-1–PG-4) on a real PostgreSQL 18."""

from __future__ import annotations

import threading
from uuid import UUID, uuid4

import pytest
from yapbet_canonical import KeyTimeline
from yapbet_canonical.verify.log import verify_log

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, YAP, World, problem, without_volatile
from yapbet.evidence import log

pytestmark = pytest.mark.db


def _log_types(world: World, cid: UUID) -> list[str]:
    with world.pool.connection() as conn:
        return [str(r[0]) for r in conn.execute(
            "SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", (cid,)).fetchall()]  # fmt: skip


# --- createCommunity ----------------------------------------------------------------------------------------------


def test_create_community_logs_creation_and_owner_join_and_replays(world: World) -> None:
    alice = world.sign_up("Alice")
    key = uuid4()
    body = {"name": "Chess club", "locale": "en", "description": "Weekly", "house_rules": ["Be kind", "No spoilers"],
            "policy": {"min_stake": "1000000", "stake_cap": "1000000000", "dispute_window": "PT24H",
                       "resolver_may_predict": True}}  # fmt: skip
    r = alice.post("/api/v1/communities", body, key=key)
    assert r.status_code == 201, r.text
    assert r.headers["ETag"] == '"v1"'
    data = r.json()["data"]
    assert data["policy"] == {"version": 1, "min_stake": "1000000", "stake_cap": "1000000000",
                              "dispute_window": "PT24H", "resolver_may_predict": True, "subject_may_predict": False,
                              "default_visibility": "OPEN", "members_may_invite": False, "challenges_enabled": True,
                              "member_markets_allowed": True}  # fmt: skip
    assert data["house_rules"] == ["Be kind", "No spoilers"] and data["house_rules_version"] == 1
    assert data["my_membership"]["role"] == "OWNER" and data["active_member_count"] == 1
    cid = UUID(data["community_id"])
    assert _log_types(world, cid) == ["COMMUNITY_CREATED", "MEMBER_JOINED"]
    replay = alice.post("/api/v1/communities", body, key=key)
    assert replay.status_code == 201 and replay.content == r.content
    assert replay.headers["Idempotent-Replayed"] == "true" and replay.headers["ETag"] == '"v1"'
    assert world.scalar("SELECT count(*) FROM community") == 1
    problem(alice.post("/api/v1/communities", {**body, "name": "Other"}, key=key), 422, "IDEMPOTENCY_KEY_REUSED")
    problem(alice.post("/api/v1/communities", body, key=False), 400, "IDEMPOTENCY_KEY_REQUIRED")
    # the log verifies end to end against the registered key (canonical formats §6)
    with world.pool.connection() as conn:
        items = log.items(conn, cid)
        head = log.latest_head(conn, cid)
        activated = conn.execute("SELECT activated_at FROM signing_key").fetchone()
    signer = world.db.cluster.log_signer()
    assert head is not None and activated is not None
    timeline = KeyTimeline(signer.key_id, signer.public_key.hex(), log.format_timestamp(activated[0]))
    result = verify_log(items, [head], timeline, community_id=str(cid), operator_id="yapbet-test")
    assert result.verified_to == 1


def test_create_community_full_policy_and_validation(world: World) -> None:
    """M1.5 (stream B) lifts the M1.3 restriction: every CommunityPolicyInput field may be set at creation."""
    alice = world.sign_up("Alice")
    policy = {"members_may_invite": True, "default_visibility": "NAMES_HIDDEN", "subject_may_predict": True,
              "member_markets_allowed": False}  # fmt: skip
    r = alice.post("/api/v1/communities", {"name": "Club", "locale": "en", "policy": policy})
    assert r.status_code == 201, r.text
    assert {k: r.json()["data"]["policy"][k] for k in policy} == policy
    problem(alice.post("/api/v1/communities", {"name": "Club", "locale": "en",
                                               "policy": {"default_visibility": "SECRET"}}), 400, "VALIDATION_FAILED")  # fmt: skip
    world.clock.advance(DAY + 1)  # community creation: 3 per user and day (auth §6.2)
    cases = [
        ({"min_stake": "9999"}, "OUT_OF_RANGE"),
        ({"stake_cap": "10000000001"}, "OUT_OF_RANGE"),
        ({"min_stake": "5000000", "stake_cap": "1000000"}, "OUT_OF_RANGE"),
        ({"dispute_window": "PT12H"}, "OUT_OF_RANGE"),
        ({"dispute_window": "two days"}, "INVALID_FORMAT"),
        ({"min_stake": 10000}, "INVALID_TYPE"),
    ]
    for policy, code in cases:
        body = problem(alice.post("/api/v1/communities", {"name": "Club", "locale": "en", "policy": policy}), 400,
                       "VALIDATION_FAILED")  # fmt: skip
        assert body["errors"][0]["code"] == code, (policy, body)
    problem(alice.post("/api/v1/communities", {"name": "ab", "locale": "en"}), 400, "VALIDATION_FAILED")
    problem(alice.post("/api/v1/communities", {"name": "Club", "locale": "fr"}), 400, "VALIDATION_FAILED")
    problem(alice.post("/api/v1/communities", {"name": "Club", "locale": "en", "x": 1}), 400, "VALIDATION_FAILED")
    assert world.scalar("SELECT count(*) FROM community") == 1


def test_at_most_five_owned_communities(world: World) -> None:
    alice = world.sign_up("Alice")
    for i in range(5):
        if i == 3:
            world.clock.advance(DAY + 1)  # at most 3 creations per user and day (auth §6.2)
            world.step_up(alice)  # keeps the session warm across the clock jump
        world.create_community(alice, f"Club {i}")
    problem(alice.post("/api/v1/communities", {"name": "Club 6", "locale": "en"}), 422, "OWNED_COMMUNITY_LIMIT")


def test_create_community_needs_csrf_and_is_not_for_staff(world: World) -> None:
    alice = world.sign_up("Alice")
    r = alice.client.post("/api/v1/communities", json={"name": "Club", "locale": "en"},
                          headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())})  # fmt: skip
    problem(r, 403, "CSRF_FAILED")
    staff_email = world.scalar("SELECT email FROM app_user WHERE id = %s", (world.operator,))
    op = world.log_in(staff_email)
    problem(op.post("/api/v1/communities", {"name": "Club", "locale": "en"}), 404, "NOT_FOUND")


# --- reads and isolation ------------------------------------------------------------------------------------------


def test_non_members_get_the_same_404_as_for_unknown_ids(world: World) -> None:
    alice, mallory = world.sign_up("Alice"), world.sign_up("Mallory")
    cid = world.create_community(alice)
    unknown = uuid4()
    for path in ("/api/v1/communities/{}", "/api/v1/communities/{}/members"):
        hidden = problem(mallory.get(path.format(cid)), 404, "NOT_FOUND")
        missing = problem(mallory.get(path.format(unknown)), 404, "NOT_FOUND")
        assert without_volatile(hidden) == without_volatile(missing)
    # createInvitation: membership is decided before the body is validated (api.md §3.2)
    hidden = problem(mallory.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 999}), 404, "NOT_FOUND")
    missing = problem(mallory.post(f"/api/v1/communities/{unknown}/invitations", {"max_uses": 999}), 404, "NOT_FOUND")
    assert without_volatile(hidden) == without_volatile(missing)
    assert mallory.get("/api/v1/communities").json()["data"] == []
    problem(world.client().get(f"/api/v1/communities/{cid}"), 401, "NOT_AUTHENTICATED")


def test_get_list_and_members_for_members(world: World) -> None:
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).status_code == 201
    r = bob.get(f"/api/v1/communities/{cid}")
    assert r.status_code == 200 and r.headers["ETag"] == '"v1"'
    assert r.json()["data"]["my_membership"]["role"] == "MEMBER" and r.json()["data"]["active_member_count"] == 2
    members = bob.get(f"/api/v1/communities/{cid}/members").json()
    assert [m["role"] for m in members["data"]] == ["OWNER", "MEMBER"] and members["next_cursor"] is None
    mine = [m for m in members["data"] if m["member"]["is_me"]]
    assert len(mine) == 1 and mine[0]["member"]["member_id"] == r.json()["data"]["my_membership"]["member_id"]
    assert "user_id" not in str(members["data"]) and bob.email not in str(members["data"])
    other = world.create_community(alice, "Second")
    a_bob = [m["member"]["member_id"] for m in bob.get(f"/api/v1/communities/{cid}/members").json()["data"]]
    a_alice = alice.get(f"/api/v1/communities/{other}/members").json()["data"][0]["member"]["member_id"]
    assert a_alice not in a_bob  # member ids differ per community (MemberRef)
    problem(bob.get(f"/api/v1/communities/{cid}/members", status="SOME"), 400, "VALIDATION_FAILED")
    problem(bob.get(f"/api/v1/communities/{cid}", foo="1"), 400, "VALIDATION_FAILED")
    assert len(bob.get(f"/api/v1/communities/{cid}/members", status="ALL").json()["data"]) == 2


def test_list_my_communities_pages_with_signed_cursors(world: World) -> None:
    alice, bob = world.sign_up("Alice"), world.sign_up("Bob")
    ids = [str(world.create_community(alice, f"Club {i}")) for i in range(3)]
    first = alice.get("/api/v1/communities", limit=2).json()
    assert [c["community_id"] for c in first["data"]] == ids[:2] and first["next_cursor"]
    second = alice.get("/api/v1/communities", limit=2, cursor=first["next_cursor"]).json()
    assert [c["community_id"] for c in second["data"]] == ids[2:] and second["next_cursor"] is None
    problem(bob.get("/api/v1/communities", limit=2, cursor=first["next_cursor"]), 400, "INVALID_CURSOR")
    problem(alice.get("/api/v1/communities", limit=2, cursor=first["next_cursor"][:-2] + "AA"), 400, "INVALID_CURSOR")
    problem(alice.get("/api/v1/communities", include_closed="false", cursor=first["next_cursor"]), 400,
            "INVALID_CURSOR")  # fmt: skip
    problem(alice.get("/api/v1/communities", limit=0), 400, "VALIDATION_FAILED")
    problem(alice.get("/api/v1/communities", sort="name"), 400, "VALIDATION_FAILED")
    world.clock.advance(DAY + 1)
    problem(alice.get("/api/v1/communities", limit=2, cursor=first["next_cursor"]), 400, "INVALID_CURSOR")


# --- invitations --------------------------------------------------------------------------------------------------


def test_create_invitation_owner_only_logged_and_code_shown_once(world: World) -> None:
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    r = alice.post(f"/api/v1/communities/{cid}/invitations", {"expires_in": "P2D", "max_uses": 3})
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    code = data["code"]
    assert len(code) == 26 and data["invitation"]["max_uses"] == 3 and data["invitation"]["status"] == "ACTIVE"
    assert data["invitation"]["created_by"]["is_me"] is True
    assert world.scalar("SELECT count(*) FROM invitation WHERE code_hash = sha256(%s::bytea)", (code.encode(),)) == 1
    assert _log_types(world, cid)[-1] == "INVITATION_CREATED"
    bob = world.sign_up("Bob")
    assert world.join(bob, code).status_code == 201
    problem(bob.post(f"/api/v1/communities/{cid}/invitations", {}), 403, "FORBIDDEN")  # members_may_invite deferred
    for expires in ("PT0H", "P31D"):
        body = problem(alice.post(f"/api/v1/communities/{cid}/invitations", {"expires_in": expires}), 400,
                       "VALIDATION_FAILED")  # fmt: skip
        assert body["errors"][0]["code"] == "OUT_OF_RANGE"
    problem(alice.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 51}), 400, "VALIDATION_FAILED")


def test_invitation_preview_is_public_and_minimal(world: World) -> None:
    alice = world.sign_up("Alice")
    cid = world.create_community(alice, "Readers", house_rules=["Read"], description="Books")
    code = world.invite(alice, cid, expires_in="P1D")
    anon = world.client()
    r = anon.get(f"/api/v1/invitations/{code.lower()}")
    assert r.status_code == 200 and r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["Cache-Control"] == "no-store"
    data = r.json()["data"]
    assert set(data) == {"community_name", "description", "house_rules", "house_rules_version", "active_member_count",
                         "locale", "expires_at", "invited_by"}  # fmt: skip
    assert data["community_name"] == "Readers" and data["invited_by"] == "Alice"
    assert "YAP" not in r.text and "grant" not in r.text.lower()  # SEC-I3: no inducement
    assert alice.get(f"/api/v1/invitations/{code}").json()["data"]["already_member"] is True
    problem(anon.get(f"/api/v1/invitations/{'A' * 26}"), 404, "NOT_FOUND")
    problem(anon.get("/api/v1/invitations/short"), 400, "VALIDATION_FAILED")
    world.clock.advance(DAY + 1)
    body = problem(anon.get(f"/api/v1/invitations/{code}"), 410, "INVITATION_UNAVAILABLE")
    assert body["params"]["reason"] == "EXPIRED"


# --- acceptInvitation ---------------------------------------------------------------------------------------------


def test_join_creates_membership_cmid_log_and_decides_the_grant_once(world: World) -> None:
    world.fund_grant_budget(1_000 * YAP)
    world.publish_grant_policy()
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    other = world.create_community(alice, "Second")
    world.clock.advance(DAY + 1)
    bob = world.sign_up("Bob")
    key = uuid4()
    r = bob.post(f"/api/v1/invitations/{world.invite(alice, cid)}/join", {"house_rules_version": 1}, key=key)
    assert r.status_code == 201, r.text
    grant = r.json()["data"]["welcome_grant"]
    assert grant["status"] == "CREDITED" and grant["amount"] == "100000000" and grant["claimable"] is False
    assert world.scalar("SELECT count(*) FROM membership_cmid WHERE community_id = %s AND user_id = %s",
                        (cid, bob.user_id)) == 1  # fmt: skip
    assert _log_types(world, cid)[-1] == "MEMBER_JOINED"
    # owner negative case: duplicate welcome grant — a second join decides nothing and posts nothing
    r2 = world.join(bob, world.invite(alice, other))
    assert r2.status_code == 201 and r2.json()["data"]["welcome_grant"] is None
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (bob.user_id,)) == 1
    assert world.balance(bob.user_id) == 100 * YAP
    problem(world.join(bob, world.invite(alice, cid)), 409, "ALREADY_MEMBER")


def test_join_replay_terms_and_unavailable_invitations(world: World) -> None:
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    code = world.invite(alice, cid, max_uses=1)
    bob, carol = world.sign_up("Bob"), world.sign_up("Carol")
    body = problem(bob.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 2}), 409, "TERMS_CHANGED")
    assert body["params"]["current_house_rules_version"] == 1
    key = uuid4()
    first = bob.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1}, key=key)
    again = bob.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1}, key=key)
    assert first.status_code == again.status_code == 201 and first.content == again.content
    assert again.headers["Idempotent-Replayed"] == "true"
    body = problem(world.join(carol, code), 410, "INVITATION_UNAVAILABLE")
    assert body["params"]["reason"] == "USED_UP"
    problem(world.join(carol, "A" * 26), 404, "NOT_FOUND")
    problem(carol.post(f"/api/v1/invitations/{'A' * 26}/join", {"x": 1}), 404, "NOT_FOUND")  # 404 before 400
    problem(carol.post(f"/api/v1/invitations/{world.invite(alice, cid)}/join", {}), 400, "VALIDATION_FAILED")


def test_join_without_the_sec_gr3_ages_defers_the_grant(world: World) -> None:
    """Owner decision G-3: membership is granted; the grant is not decided (temporary reason, nothing written)."""
    world.fund_grant_budget(1_000 * YAP)
    world.publish_grant_policy()
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    bob = world.sign_up("Bob")
    r = world.join(bob, world.invite(alice, cid))
    assert r.status_code == 201 and r.json()["data"]["community"]["my_membership"]["status"] == "ACTIVE"
    grant = r.json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", "COMMUNITY_TOO_NEW", False)
    assert world.scalar("SELECT count(*) FROM welcome_grant") == 0
    body = problem(bob.post("/api/v1/users/me/wallet/welcome-grant/claim", None), 409, "GRANT_UNAVAILABLE")
    assert body["params"]["reason"] == "COMMUNITY_TOO_NEW"


def test_concurrent_joins_never_exceed_max_uses(world: World) -> None:
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    code = world.invite(alice, cid, max_uses=1)
    joiners = [world.sign_up(f"J{i}") for i in range(4)]
    results: list[int] = []

    def go(i: int) -> None:
        results.append(world.join(joiners[i], code).status_code)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [201, 410, 410, 410]
    assert world.scalar("SELECT uses FROM invitation") == 1
    assert world.scalar("SELECT count(*) FROM membership WHERE community_id = %s", (cid,)) == 2
