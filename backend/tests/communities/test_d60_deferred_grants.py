"""D60 (owner acceptance of the M1.5 interpretation): a welcome grant deferred before its community closed stays
claimable after the closure, with every D56/D57 rule unchanged, while the closed community refuses new invitations
and joins. Regression tests through the API on a real PostgreSQL 18 (tests.identity.flows world, test clock only).

Covered after the closure: the ORIGINAL inviter attribution (D57, also after a later join elsewhere); ``INVITER_CAP``
stays final; ``PAUSED`` (policy and exposure freeze), ``DAILY_CAP`` and ``BUDGET_EXHAUSTED`` stay retryable and
credit once cleared; SEC-GR3 inviter age and inviter suspension are re-evaluated at each claim, atomically (parallel
claims credit once); one grant per user and one per address ever; no posting, budget movement, receipt or grant row
before a successful issuance; no invitation, join or membership in the closed community."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from tests.communities.b_support import etag, send
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, YAP, Member, World, problem
from yapbet.evidence import ids

pytestmark = pytest.mark.db

CLAIM = "/api/v1/users/me/wallet/welcome-grant/claim"


def _ready(world: World, budget: int = 1_000 * YAP, **policy: Any) -> None:
    if budget:
        world.fund_grant_budget(budget)
    world.publish_grant_policy(**policy)


def _close(world: World, owner: Member, cid: UUID) -> None:
    """``closeCommunity`` by its owner (step-up, ``If-Match``, the name echo); nothing is open in these communities."""
    world.step_up(owner)
    name = owner.get(f"/api/v1/communities/{cid}").json()["data"]["name"]
    r = send(owner, "POST", f"/api/v1/communities/{cid}/closure", {"confirm_name": name}, if_match=etag(owner, cid))
    assert r.status_code == 200, r.text
    assert r.json()["data"]["community"]["status"] == "CLOSED"


def _budget(world: World) -> int:
    return int(world.scalar("SELECT balance FROM ledger_account WHERE kind = 'GRANT_BUDGET'"))


def _issued(world: World, m: Member) -> tuple[int, int, int, int]:
    """(grant postings, member balance, grant receipts, credited grant rows) of ``m``."""
    receipts = "SELECT count(*) FROM account_receipt WHERE user_id = %s AND receipt_type = 'GRANT'"
    credited = "SELECT count(*) FROM welcome_grant WHERE user_id = %s AND status = 'CREDITED'"
    return (
        int(world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (m.user_id,))),
        world.balance(m.user_id),
        int(world.scalar(receipts, (m.user_id,))),
        int(world.scalar(credited, (m.user_id,))),
    )


def _refused(world: World, m: Member, reason: str, *, status: int = 409, code: str = "GRANT_UNAVAILABLE") -> None:
    budget = _budget(world)
    body = problem(m.post(CLAIM), status, code)
    if code == "GRANT_UNAVAILABLE":
        assert body["params"]["reason"] == reason
    assert _issued(world, m) == (0, 0, 0, 0)  # nothing posted, reserved, receipted or credited
    assert _budget(world) == budget


def _credited(world: World, m: Member, *, inviter: Member, invitation_id: UUID) -> None:
    budget = _budget(world)
    r = m.post(CLAIM)
    assert r.status_code == 201, r.text
    assert r.json()["data"]["status"] == "CREDITED"
    assert _issued(world, m) == (1, 100 * YAP, 1, 1)
    assert _budget(world) == budget - 100 * YAP
    row = world.scalar("SELECT ARRAY[inviter_user_id::text, invitation_id::text] FROM welcome_grant WHERE user_id = %s",
                       (m.user_id,))  # fmt: skip
    assert row == [str(inviter.user_id), str(invitation_id)]  # the original attribution (D57)
    assert problem(m.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "ALREADY_CREDITED"


def _first_invitation(world: World, m: Member) -> UUID:
    return UUID(str(world.scalar("SELECT invitation_id FROM invitation_use WHERE user_id = %s ORDER BY used_at LIMIT 1",
                                 (m.user_id,))))  # fmt: skip


def _join(world: World, m: Member, code: str) -> dict[str, Any]:
    r = world.join(m, code)
    assert r.status_code == 201, r.text
    grant: dict[str, Any] = r.json()["data"]["welcome_grant"]
    return grant


def _closed_community_refuses_new_invitations_and_joins(world: World, owner: Member, cid: UUID, code: str) -> None:
    problem(owner.post(f"/api/v1/communities/{cid}/invitations", {}), 409, "COMMUNITY_CLOSED")
    outsider = world.sign_up("Outsider")
    body = problem(world.join(outsider, code), 410, "INVITATION_UNAVAILABLE")
    assert body["params"]["reason"] == "COMMUNITY_CLOSED"
    assert world.scalar("SELECT count(*) FROM membership WHERE user_id = %s", (outsider.user_id,)) == 0
    assert world.scalar("SELECT count(*) FROM invitation_use WHERE user_id = %s", (outsider.user_id,)) == 0
    assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (outsider.user_id,)) == 0
    usable = "SELECT count(*) FROM invitation WHERE community_id = %s AND revoked_at IS NULL AND uses < max_uses"
    assert world.scalar(usable, (cid,)) == 0  # the closure revoked every live invitation (PRV-CC1)


def _next_utc_noon(world: World) -> float:
    now = datetime.now(UTC) + timedelta(seconds=world.clock.offset)
    target = (now + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return (target - now).total_seconds()


def test_deferred_grant_is_claimable_after_closure_with_the_original_attribution(world: World) -> None:
    _ready(world)
    alice, dave = world.sign_up("Alice"), world.sign_up("Dave")
    world.clock.advance(7 * DAY + 1)  # both inviters old enough for SEC-GR3
    other = world.create_community(dave, "Other")
    young = world.create_community(alice, "Young")  # younger than 24 h: SEC-GR3 defers the grant
    spare = world.invite(alice, young, max_uses=5)  # a live invitation at closure time
    carol = world.sign_up("Carol")
    assert _join(world, carol, world.invite(alice, young))["refusal_reason"] == "COMMUNITY_TOO_NEW"
    first = _first_invitation(world, carol)
    world.clock.advance(DAY + 1)  # Dave's community is old enough now; Alice's too, but Carol has not claimed yet
    assert _join(world, carol, world.invite(dave, other)) is None  # a later join decides nothing
    _close(world, alice, young)
    _closed_community_refuses_new_invitations_and_joins(world, alice, young, spare)
    assert carol.get("/api/v1/users/me/wallet").json()["data"]["welcome_grant"]["claimable"] is True
    _credited(world, carol, inviter=alice, invitation_id=first)  # Alice's invitation, not Dave's
    audit = world.scalar("SELECT details FROM audit_event WHERE actor_id = %s AND action = 'WELCOME_GRANT_CREDITED'",
                         (carol.user_id,))  # fmt: skip
    assert audit == {"via": "CLAIM"}


def test_sec_gr3_is_re_evaluated_after_closure_inviter_age_and_suspension(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    world.clock.advance(2 * DAY)  # the community is old enough, Alice (the inviter) is not
    bob = world.sign_up("Bob")
    assert _join(world, bob, world.invite(alice, cid))["refusal_reason"] == "NOT_YET_ELIGIBLE"
    first = _first_invitation(world, bob)
    _close(world, alice, cid)
    _refused(world, bob, "NOT_YET_ELIGIBLE")  # the inviter's age still applies after the closure
    world.clock.advance(5 * DAY + 1)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (alice.user_id,))
    claim = bob.post(CLAIM)
    assert problem(claim, 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "NOT_YET_ELIGIBLE"
    assert "SUSPEND" not in claim.text.upper()  # the inviter's suspension is never revealed
    assert _issued(world, bob) == (0, 0, 0, 0)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'ACTIVE' WHERE id = %s", (alice.user_id,))
    world.step_up(bob)  # keeps the member session warm across the clock jumps
    _credited(world, bob, inviter=alice, invitation_id=first)


def test_inviter_cap_stays_final_after_closure(world: World) -> None:
    _ready(world, per_inviter_cap=1)
    alice = world.sign_up("Alice")
    aged = world.grant_ready_community(alice)  # Alice and this community: older than 7 days
    young = world.create_community(alice, "Young")
    assert _join(world, world.sign_up("Bob"), world.invite(alice, aged))["status"] == "CREDITED"  # Alice's one grant
    carol = world.sign_up("Carol")
    assert _join(world, carol, world.invite(alice, young))["refusal_reason"] == "COMMUNITY_TOO_NEW"
    _close(world, alice, young)
    world.clock.advance(DAY + 1)
    _refused(world, carol, "INVITER_CAP")
    world.publish_grant_policy(per_inviter_cap=1)  # nothing that happens later reopens it
    world.fund_grant_budget(1_000 * YAP)
    _refused(world, carol, "INVITER_CAP")


@pytest.mark.parametrize("cause", ["POLICY_PAUSED", "EXPOSURE_FROZEN", "DAILY_CAP", "BUDGET_EXHAUSTED"])
def test_temporary_refusals_recorded_before_closure_stay_retryable(world: World, cause: str) -> None:
    """A refusal recorded at the join (``PAUSED``, ``DAILY_CAP``, ``BUDGET_EXHAUSTED``) or a join deferred by the
    exposure freeze: after the closure the claim keeps refusing while the cause holds and credits once it clears."""
    _ready(world, budget=50 * YAP if cause == "BUDGET_EXHAUSTED" else 1_000 * YAP,
           paused=cause == "POLICY_PAUSED", daily_cap=1 if cause == "DAILY_CAP" else 20)  # fmt: skip
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    if cause == "DAILY_CAP":
        assert _join(world, world.sign_up("Early"), world.invite(alice, cid))["status"] == "CREDITED"
    if cause == "EXPOSURE_FROZEN":
        world.set_flag("exposure_frozen", True)
    bob = world.sign_up("Bob")
    grant = _join(world, bob, world.invite(alice, cid))
    reason = {"POLICY_PAUSED": "PAUSED", "EXPOSURE_FROZEN": "PAUSED"}.get(cause, cause)
    assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", reason, True)
    first = _first_invitation(world, bob)
    world.step_up(alice)
    _close(world, alice, cid)
    if cause == "EXPOSURE_FROZEN":
        _refused(world, bob, "", status=503, code="RESERVE_FROZEN")
        world.set_flag("exposure_frozen", False)
    else:
        _refused(world, bob, reason)
        if cause == "POLICY_PAUSED":
            world.publish_grant_policy(paused=False)
        elif cause == "DAILY_CAP":
            world.clock.advance(_next_utc_noon(world))  # the next UTC day, by the test clock
            world.step_up(bob)
        else:
            world.fund_grant_budget(100 * YAP)
    _credited(world, bob, inviter=alice, invitation_id=first)
    assert _budget(world) >= 0


def test_parallel_claims_after_closure_credit_one_grant(world: World) -> None:
    _ready(world)
    alice = world.sign_up("Alice")
    world.clock.advance(7 * DAY + 1)
    cid = world.create_community(alice)
    bob = world.sign_up("Bob")
    assert _join(world, bob, world.invite(alice, cid))["refusal_reason"] == "COMMUNITY_TOO_NEW"
    _close(world, alice, cid)
    world.clock.advance(DAY + 1)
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
    assert _issued(world, bob) == (1, 100 * YAP, 1, 1)


def test_one_grant_per_user_and_per_address_ever_after_closure(world: World) -> None:
    """A deferred grant of a closed community never becomes a second grant: not for the same user (a later join
    elsewhere decides nothing) and not for an address that already received a grant (SEC-GR1)."""
    _ready(world)
    alice = world.sign_up("Alice")
    aged = world.grant_ready_community(alice)
    young = world.create_community(alice, "Young")
    first = world.sign_up("First")
    assert _join(world, first, world.invite(alice, aged))["status"] == "CREDITED"
    # the granted account's address moves on (stream A's e-mail change stand-in: the exclusion and the new address)
    old = world.scalar("SELECT email FROM app_user WHERE id = %s", (first.user_id,))
    # D75 (M1.6 integration): the credit already recorded the address as GRANTED; the stand-in insert is a no-op now
    world.owner.execute("""INSERT INTO yapbet.grant_email_exclusion (email_hash, user_id) VALUES (%s, %s)
                           ON CONFLICT (email_hash) DO NOTHING""",
                        (ids.grant_email_hash(world.settings.member_id_key, old), first.user_id))  # fmt: skip
    world.owner.execute("UPDATE yapbet.app_user SET email = 'moved@example.org' WHERE id = %s", (first.user_id,))
    world.step_up(alice)
    second = world.sign_up("Second", email=old)  # the same address on a new account
    assert _join(world, second, world.invite(alice, young))["refusal_reason"] == "NOT_ELIGIBLE"
    carol = world.sign_up("Carol")
    assert _join(world, carol, world.invite(alice, young))["refusal_reason"] == "COMMUNITY_TOO_NEW"
    _close(world, alice, young)
    world.clock.advance(DAY + 1)
    _refused(world, second, "NOT_ELIGIBLE")  # one grant per address ever, also after the closure
    world.step_up(carol)
    _credited(world, carol, inviter=alice, invitation_id=_first_invitation(world, carol))
    world.step_up(alice)
    assert _join(world, carol, world.invite(alice, aged)) is None  # one grant per user: nothing new is decided
    assert _issued(world, carol) == (1, 100 * YAP, 1, 1)
    assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (carol.user_id,)) == 1
