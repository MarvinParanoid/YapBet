"""Owner decision G-3 (2026-12-02): SEC-GR3 grant eligibility is temporary and separate from membership. Regression
tests through the API on a real PostgreSQL 18: each condition clears and the claim then succeeds; a persistent
condition keeps refusing; concurrent claims credit once; the original invitation attribution cannot be bypassed by
joining elsewhere; nothing is posted or written before a successful claim."""

from __future__ import annotations

import threading
from uuid import UUID

import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, YAP, Member, World, problem

pytestmark = pytest.mark.db

CLAIM = "/api/v1/users/me/wallet/welcome-grant/claim"


def _ready(world: World, **policy: object) -> None:
    world.fund_grant_budget(1_000 * YAP)
    world.publish_grant_policy(**policy)


def _joined(world: World, inviter: Member, cid: UUID, name: str) -> tuple[Member, dict[str, object]]:
    m = world.sign_up(name)
    r = world.join(m, world.invite(inviter, cid))
    assert r.status_code == 201, r.text
    return m, r.json()["data"]["welcome_grant"]


def _nothing_written(world: World, m: Member) -> None:
    assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (m.user_id,)) == 0
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (m.user_id,)) == 0
    assert world.balance(m.user_id) == 0


def _credited(world: World, m: Member) -> None:
    r = m.post(CLAIM)
    assert r.status_code == 201, r.text
    assert r.json()["data"]["status"] == "CREDITED"
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (m.user_id,)) == 1
    assert world.balance(m.user_id) == 100 * YAP


def test_community_too_new_then_claim_after_24_hours(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    world.clock.advance(7 * DAY + 1)  # the inviter is old enough; the community is created now
    cid = world.create_community(alice)
    bob, grant = _joined(world, alice, cid, "Bob")
    assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", "COMMUNITY_TOO_NEW", False)
    assert bob.get("/api/v1/users/me/wallet").json()["data"]["welcome_grant"]["refusal_reason"] == "COMMUNITY_TOO_NEW"
    assert problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "COMMUNITY_TOO_NEW"
    _nothing_written(world, bob)
    world.clock.advance(DAY + 1)
    assert bob.get("/api/v1/users/me/wallet").json()["data"]["welcome_grant"]["claimable"] is True
    _credited(world, bob)


def test_inviter_too_new_then_claim_after_seven_days(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    world.clock.advance(2 * DAY)  # community old enough, inviter not
    bob, grant = _joined(world, alice, cid, "Bob")
    assert (grant["refusal_reason"], grant["claimable"]) == ("NOT_YET_ELIGIBLE", False)
    assert problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "NOT_YET_ELIGIBLE"
    _nothing_written(world, bob)
    world.clock.advance(5 * DAY + 1)
    _credited(world, bob)


def test_suspended_inviter_is_not_revealed_and_lifting_the_suspension_allows_the_claim(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    code = world.invite(alice, cid)
    # operator suspension (no suspension operation in the slice: the owner role stands in for the operator)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (alice.user_id,))
    bob = world.sign_up("Bob")
    r = world.join(bob, code)  # membership rules unchanged: the invitation itself is valid
    assert r.status_code == 201, r.text
    assert r.json()["data"]["welcome_grant"]["refusal_reason"] == "NOT_YET_ELIGIBLE"
    claim = bob.post(CLAIM)
    assert problem(claim, 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "NOT_YET_ELIGIBLE"
    assert "SUSPEND" not in r.text.upper() and "SUSPEND" not in claim.text.upper()
    _nothing_written(world, bob)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'ACTIVE' WHERE id = %s", (alice.user_id,))
    _credited(world, bob)


def test_persistent_ineligibility_keeps_refusing_without_writing_anything(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    code = world.invite(alice, cid, expires_in="P30D")
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (alice.user_id,))
    bob = world.sign_up("Bob")
    assert world.join(bob, code).status_code == 201
    for _ in range(3):
        world.clock.advance(10 * DAY)
        assert problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "NOT_YET_ELIGIBLE"
        world.step_up(bob)  # keeps the member session warm across the clock jumps
    _nothing_written(world, bob)


def test_concurrent_claims_credit_one_grant(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    bob, _ = _joined(world, alice, cid, "Bob")
    world.clock.advance(7 * DAY + 1)
    clients = [world.client() for _ in range(4)]
    for c in clients:
        c.cookies.set("__Host-yb_session", str(bob.client.cookies.get("__Host-yb_session")))
    twins = [Member(c, bob.user_id, bob.email, bob.csrf) for c in clients]
    results: list[tuple[int, str]] = []
    barrier = threading.Barrier(4)

    def go(m: Member) -> None:
        barrier.wait()
        r = m.post(CLAIM)
        results.append((r.status_code, r.json().get("params", {}).get("reason", "")))

    threads = [threading.Thread(target=go, args=(t,)) for t in twins]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [(201, ""), (409, "ALREADY_CREDITED"), (409, "ALREADY_CREDITED"),
                               (409, "ALREADY_CREDITED")]  # fmt: skip
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (bob.user_id,)) == 1
    assert world.balance(bob.user_id) == 100 * YAP


def test_joining_elsewhere_never_changes_the_original_attribution(world: World) -> None:
    _ready(world)
    alice, dave = world.sign_up("Alice"), world.sign_up("Dave")
    old = world.grant_ready_community(dave)  # Dave and his community are old enough
    young = world.create_community(alice)  # Alice's community is new: her invitees' grants wait
    carol, grant = _joined(world, alice, young, "Carol")
    assert grant["refusal_reason"] == "COMMUNITY_TOO_NEW"
    r = world.join(carol, world.invite(dave, old))  # a second join through an eligible inviter
    assert r.status_code == 201 and r.json()["data"]["welcome_grant"] is None
    assert problem(carol.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "COMMUNITY_TOO_NEW"
    _nothing_written(world, carol)
    world.clock.advance(DAY + 1)
    _credited(world, carol)
    inviter = world.scalar("SELECT inviter_user_id FROM welcome_grant WHERE user_id = %s", (carol.user_id,))
    assert inviter == alice.user_id  # the first join's inviter, not Dave


def test_inviter_cap_cannot_be_bypassed_through_another_invitation(world: World) -> None:
    _ready(world, per_inviter_cap=1)
    alice, dave = world.sign_up("Alice"), world.sign_up("Dave")
    aged = world.grant_ready_community(alice)
    old = world.create_community(dave)
    young = world.create_community(alice, "Young")
    world.clock.advance(DAY + 1)  # Dave's community and Alice's first one are old enough; "Young" too now
    _, grant = _joined(world, alice, aged, "Bob")
    assert grant["status"] == "CREDITED"  # Alice's one grant
    code = world.invite(alice, young)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (alice.user_id,))
    carol = world.sign_up("Carol")
    grant = world.join(carol, code).json()["data"]["welcome_grant"]  # deferred, attributed to Alice
    assert grant["refusal_reason"] == "NOT_YET_ELIGIBLE"
    assert world.join(carol, world.invite(dave, old)).json()["data"]["welcome_grant"] is None
    world.owner.execute("UPDATE yapbet.app_user SET status = 'ACTIVE' WHERE id = %s", (alice.user_id,))
    body = problem(carol.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    assert body["params"]["reason"] == "INVITER_CAP"  # Alice's cap, not Dave's free quota
    assert problem(carol.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "INVITER_CAP"  # stays final
    _nothing_written(world, carol)
