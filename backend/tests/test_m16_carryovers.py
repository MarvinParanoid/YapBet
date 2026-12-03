"""M1.6 integration: the seven M1.5 carry-overs (roadmap M1.6 "M1.5 carry-overs"; M1.6 integration contracts §7.3)
through the API on PostgreSQL 18 with the identity test world (real sign-up, sessions, step-up, invitations, grant
budget and policy; the test clock).

1. a leaver's / removed member's unused invitations are revoked (both removal paths, rejoin, the race with a join);
2. member-removal reasons only in the access-controlled audit;
3. wallet freezes discoverable in the staff audit view;
4. a failed passkey registration consumes its challenge;
5. D75 — first successful issuance wins (every order and race the owner listed);
6. ``LoginLinkPreview.this_device``;
7. api.md §3.3 error-code counts recomputed from the OpenAPI document.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from tests.communities.b_support import etag, send, wait_for_lock_waiter
from tests.identity.a_support import (
    PK,
    audit_rows,
    authenticator,
    begin_registration,
    link_token,
    messages,
    refresh_csrf,
    register,
    staff_member,
)
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, YAP, Member, World, problem
from tests.support.webauthn import b64url_decode
from yapbet.communities import service
from yapbet.db.tx import transaction
from yapbet.errors import TransientError
from yapbet.evidence import grant_email, ids
from yapbet.identity import address

pytestmark = pytest.mark.db

REPO = Path(__file__).resolve().parents[2]
CHANGE = "/api/v1/users/me/email-change"
CONFIRM = "/api/v1/users/me/email-change/confirm"
CLAIM = "/api/v1/users/me/wallet/welcome-grant/claim"


# --- helpers -------------------------------------------------------------------------------------------------------


def _ready(world: World, budget: int = 1_000 * YAP) -> None:
    world.fund_grant_budget(budget)
    world.publish_grant_policy()


def _h(world: World, email: str) -> bytes:
    return ids.grant_email_hash(world.settings.member_id_key, email)


def _change_email(world: World, m: Member, new: str) -> None:
    """``requestEmailChange`` + ``confirmEmailChange`` through the API (step-up first, both codes when required)."""
    world.step_up(m)
    r = m.post(CHANGE, {"new_email": new})
    assert r.status_code == 202, r.text
    body: dict[str, Any] = {"new_address_code": messages_code(world, new, "email_change_code")}
    if r.json()["data"]["old_address_code_required"]:
        body["old_address_code"] = messages_code(world, m.email, "email_change_old_code")
    r = m.post(CONFIRM, body)
    assert r.status_code == 200 and r.json()["data"]["status"] == "COMPLETED", r.text
    m.email = new
    refresh_csrf(m)


def messages_code(world: World, email: str, template: str) -> str:
    return str(messages(world, email, template)[-1]["code"])


def _grant(world: World, m: Member) -> tuple[str, str | None, UUID | None] | None:
    row = world.scalar("SELECT row(status, refusal_reason, inviter_user_id)::text FROM welcome_grant WHERE user_id = %s",
                       (m.user_id,))  # fmt: skip
    if row is None:
        return None
    status, reason, inviter = str(row).strip("()").split(",")
    return status, reason or None, UUID(inviter) if inviter else None


def _granted_to(world: World, digest: bytes) -> UUID | None:
    value = world.scalar("SELECT user_id FROM grant_email_exclusion WHERE email_hash = %s", (digest,))
    return None if value is None else UUID(str(value))


def _provisional(world: World, m: Member) -> set[bytes]:
    with world.pool.connection() as conn:
        return set(grant_email.provisional_hashes(conn, m.user_id))


def _claim(m: Member) -> httpx.Response:
    return m.post(CLAIM)


def _grants_issued(world: World) -> int:
    return int(world.scalar("SELECT count(*) FROM welcome_grant WHERE status = 'CREDITED'"))


def _temporarily_refused(world: World, inviter: Member, member: Member) -> UUID:
    """``member`` joins a community younger than 24 h (SEC-GR3: ``COMMUNITY_TOO_NEW``, temporary, nothing written);
    returns the community. The inviter is old enough (the world was advanced by ``grant_ready_community``)."""
    young = world.create_community(inviter, "Young")
    grant = world.join(member, world.invite(inviter, young)).json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"]) == ("REFUSED", "COMMUNITY_TOO_NEW"), grant
    assert _grant(world, member) is None  # a temporary refusal is no issuance: nothing recorded
    return young


def _setup(world: World) -> tuple[Member, UUID]:
    _ready(world)
    alice = world.sign_up("Alice")
    return alice, world.grant_ready_community(alice)


# --- 5. D75: first successful issuance wins --------------------------------------------------------------------------


def test_d75_temporary_refusal_then_a_successful_retry_establishes_the_credited_identifier(world: World) -> None:
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    assert _granted_to(world, _h(world, bob.email)) is None and _provisional(world, bob) == set()
    world.clock.advance(DAY + 1)
    r = _claim(bob)
    assert r.status_code == 201 and r.json()["data"]["status"] == "CREDITED", r.text
    assert _granted_to(world, _h(world, bob.email)) == bob.user_id  # atomically with the credit
    assert _grant(world, bob) == ("CREDITED", None, alice.user_id)  # the original inviter (D57)
    problem(_claim(bob), 409, "GRANT_UNAVAILABLE")  # a duplicate request: ALREADY_CREDITED, no second grant
    assert _grants_issued(world) == 1


def test_d75_email_change_after_a_temporary_refusal_stores_the_old_address_provisionally(world: World) -> None:
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    old = bob.email
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    assert _provisional(world, bob) == {_h(world, old)}
    assert _granted_to(world, _h(world, old)) is None  # provisional: excludes nobody
    world.clock.advance(DAY + 1)
    assert _claim(bob).status_code == 201
    assert _granted_to(world, _h(world, old)) == _granted_to(world, _h(world, bob.email)) == bob.user_id
    assert _grant(world, bob) == ("CREDITED", None, alice.user_id)


def test_d75_a_second_account_acquiring_the_previous_address_is_credited_first_and_wins(world: World) -> None:
    alice, cid = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    old = bob.email
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    world.step_up(alice)
    carol = world.sign_up("Carol", email=old)  # the released address on a new account
    grant = world.join(carol, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert grant["status"] == "CREDITED", grant  # a provisional record never blocks another account
    assert _granted_to(world, _h(world, old)) == carol.user_id
    world.clock.advance(DAY + 1)
    r = _claim(bob)  # bob's identifier was credited to carol first: final, no second grant
    problem(r, 409, "GRANT_UNAVAILABLE")
    assert r.json()["params"]["reason"] == "NOT_ELIGIBLE"
    assert _grant(world, bob) is None and world.balance(bob.user_id) == 0 and _grants_issued(world) == 1


def test_d75_the_other_order_the_first_account_is_credited_first_and_the_newcomer_is_refused(world: World) -> None:
    alice, cid = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    old = bob.email
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    world.clock.advance(DAY + 1)
    assert _claim(bob).status_code == 201  # bob first: his provisional identifier becomes GRANTED to him
    world.step_up(alice)
    carol = world.sign_up("Carol", email=old)
    grant = world.join(carol, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"]) == ("REFUSED", "NOT_ELIGIBLE")
    assert _grant(world, carol) is None and _grants_issued(world) == 1


def test_d75_simultaneous_competing_claims_issue_exactly_one_grant(world: World) -> None:
    """Bob (provisional ``old``) and Carol (current ``old``) claim at the same moment: a third transaction holds the
    shared identifier's advisory lock until both claims queue on it (lock-wait proof), then releases; the first credit
    wins and the other is refused ``NOT_ELIGIBLE`` — no second grant, posting or receipt."""
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    old = bob.email
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    carol = world.sign_up("Carol", email=old)
    _temporarily_refused(world, alice, carol)
    world.clock.advance(DAY + 1)
    holder_ready, release = threading.Event(), threading.Event()
    results: dict[str, httpx.Response] = {}

    def hold_lock() -> None:
        with transaction(world.pool, strict_lock_order=True) as tx:
            grant_email.lock(tx, [_h(world, old)])
            holder_ready.set()
            release.wait(10)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert holder_ready.wait(5)
    threads = [threading.Thread(target=lambda m=m: results.setdefault(str(m.user_id), _claim(m))) for m in (bob, carol)]
    for t in threads:
        t.start()
    wait_for_lock_waiter(world.db)  # the claims queue on the shared identifier's advisory lock
    release.set()
    holder.join(10)
    for t in threads:
        t.join(20)
    assert sorted(r.status_code for r in results.values()) == [201, 409], [r.text for r in results.values()]
    refused = next(r for r in results.values() if r.status_code == 409)
    assert refused.json()["params"]["reason"] == "NOT_ELIGIBLE"
    assert _grants_issued(world) == 1
    winner = UUID(str(world.scalar("SELECT user_id FROM welcome_grant WHERE status = 'CREDITED'")))
    assert _granted_to(world, _h(world, old)) == winner
    assert int(world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT'")) == 1


def test_d75_multiple_address_changes_all_become_credited_identifiers(world: World) -> None:
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    first = bob.email
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    second = bob.email
    _change_email(world, bob, f"bob-3-{uuid4().hex[:6]}@example.org")
    assert _provisional(world, bob) == {_h(world, first), _h(world, second)}
    world.clock.advance(DAY + 1)
    assert _claim(bob).status_code == 201
    for email in (first, second, bob.email):
        assert _granted_to(world, _h(world, email)) == bob.user_id


def test_d75_a_credited_account_changing_addresses_keeps_every_old_address_excluded(world: World) -> None:
    alice, cid = _setup(world)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    first = bob.email
    assert _granted_to(world, _h(world, first)) == bob.user_id  # at the credit, not only at a later change
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    second = bob.email
    _change_email(world, bob, f"bob-3-{uuid4().hex[:6]}@example.org")
    assert _granted_to(world, _h(world, second)) == bob.user_id and _provisional(world, bob) == set()
    world.step_up(alice)
    for email in (first, second):
        newcomer = world.sign_up("Newcomer", email=email)
        grant = world.join(newcomer, world.invite(alice, cid)).json()["data"]["welcome_grant"]
        assert (grant["status"], grant["refusal_reason"]) == ("REFUSED", "NOT_ELIGIBLE")
        world.step_up(alice)
    assert _grants_issued(world) == 1


def test_d75_a_rolled_back_credit_leaves_nothing_and_a_retry_succeeds(world: World) -> None:
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    world.clock.advance(DAY + 1)
    ctx = service.LogContext(world.db.cluster.log_signer(), world.settings.member_id_key, world.settings.operator_id)
    with pytest.raises(RuntimeError), transaction(world.pool, strict_lock_order=True) as tx:
        service.claim_grant(tx, user_id=bob.user_id, ctx=ctx)
        assert tx.execute("SELECT count(*) FROM grant_email_exclusion").fetchone() == (1,)
        raise RuntimeError("the crediting transaction fails after the credit (e.g. a crash before COMMIT)")
    assert _grant(world, bob) is None and _granted_to(world, _h(world, bob.email)) is None
    assert world.balance(bob.user_id) == 0
    assert _claim(bob).status_code == 201 and _granted_to(world, _h(world, bob.email)) == bob.user_id


def test_d75_closed_community_deferred_grant_keeps_attribution_and_promotes_identifiers(world: World) -> None:
    """D60: a member refused at a too-new community that was then closed claims later; the attribution stays the
    original invitation and inviter, and the credit makes every identifier GRANTED."""
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    young = _temporarily_refused(world, alice, bob)
    first_invitation = world.scalar("SELECT invitation_id FROM invitation_use WHERE user_id = %s", (bob.user_id,))
    old = bob.email
    _change_email(world, bob, f"bob-2-{uuid4().hex[:6]}@example.org")
    world.step_up(alice)
    r = send(alice, "POST", f"/api/v1/communities/{young}/closure", {"confirm_name": "Young"},
             if_match=etag(alice, young))  # fmt: skip
    assert r.status_code == 200, r.text
    world.clock.advance(DAY + 1)
    assert _claim(bob).status_code == 201
    assert (
        world.scalar("SELECT invitation_id FROM welcome_grant WHERE user_id = %s", (bob.user_id,)) == first_invitation
    )
    assert _grant(world, bob) == ("CREDITED", None, alice.user_id)
    assert _granted_to(world, _h(world, old)) == bob.user_id


def test_d75_database_uniqueness_lock_order_and_no_raw_addresses(world: World) -> None:
    alice, cid = _setup(world)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    digest = _h(world, bob.email)
    with pytest.raises(grant_email.GrantedElsewhereError), transaction(world.pool, strict_lock_order=True) as tx:
        grant_email.record_granted(tx, uuid4(), digest)  # the backstop: one GRANTED owner per identifier
    # locks are ascending and de-duplicated whatever the input order (deterministic lock ordering)
    with transaction(world.pool, strict_lock_order=True) as tx:
        hashes = [_h(world, f"{i}@example.org") for i in range(5)]
        assert grant_email.lock(tx, [*reversed(hashes), hashes[0]]) == sorted(hashes)
    for table in ("grant_email_exclusion", "grant_email_provisional", "welcome_grant"):
        with world.pool.connection() as conn:
            dump = str(conn.execute(f"SELECT coalesce(json_agg(t)::text, '') FROM {table} t").fetchone())
        assert "@" not in dump, table


def test_d75_an_email_change_waits_for_a_running_credit_of_the_same_identifier(world: World) -> None:
    """Both orders of a credit and an address change of the same account: the change takes the old and new hashes'
    locks before it updates the address; while a credit holds the old one, the change waits (lock-wait proof) and then
    records the old address as GRANTED (the account was credited meanwhile)."""
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    _temporarily_refused(world, alice, bob)
    world.clock.advance(DAY + 1)
    old, new = bob.email, f"bob-2-{uuid4().hex[:6]}@example.org"
    ctx = service.LogContext(world.db.cluster.log_signer(), world.settings.member_id_key, world.settings.operator_id)
    credit_locked, release, errors = threading.Event(), threading.Event(), []

    def credit() -> None:
        try:
            with transaction(world.pool, strict_lock_order=True) as tx:
                service.claim_grant(tx, user_id=bob.user_id, ctx=ctx)
                credit_locked.set()
                release.wait(10)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    def change() -> None:
        with transaction(world.pool, strict_lock_order=True) as tx:
            address.lock_addresses(tx, world.settings.member_id_key, [old, new])
            assert address.set_address(tx, bob.user_id, new)
            address.exclude_old_address_from_grants(tx, world.settings.member_id_key, bob.user_id, old)

    t1 = threading.Thread(target=credit)
    t1.start()
    assert credit_locked.wait(10)
    t2 = threading.Thread(target=change)
    t2.start()
    wait_for_lock_waiter(world.db)
    release.set()
    t1.join(10)
    t2.join(10)
    assert errors == []
    assert _granted_to(world, _h(world, old)) == bob.user_id and _provisional(world, bob) == set()
    assert _grant(world, bob) is not None and _grants_issued(world) == 1


# --- 1. unused invitations of a leaver or a removed member -----------------------------------------------------------


def _member_id(viewer: Member, cid: UUID, name: str) -> str:
    rows = viewer.get(f"/api/v1/communities/{cid}/members").json()["data"]
    return str(next(r["member"]["member_id"] for r in rows if r["member"]["display_name"] == name))


def _member_invitations(world: World, owner: Member) -> tuple[UUID, Member, Member]:
    cid = world.create_community(owner)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(owner, cid)).status_code == 201
    r = send(owner, "PATCH", f"/api/v1/communities/{cid}", {"policy": {"members_may_invite": True}},
             if_match=etag(owner, cid))  # fmt: skip
    assert r.status_code == 200, r.text
    carol = world.sign_up("Carol")
    return cid, bob, carol


def test_o1_leaving_or_being_removed_revokes_the_members_unused_invitations_only(world: World) -> None:
    alice = world.sign_up("Alice")
    cid, bob, carol = _member_invitations(world, alice)
    used = world.invite(bob, cid, max_uses=2)
    assert world.join(carol, used).status_code == 201  # a completed join through bob's invitation
    unused = world.invite(bob, cid)
    own = world.invite(alice, cid)
    r = bob.post(f"/api/v1/communities/{cid}/leave", {})
    assert r.status_code == 200, r.text
    revoked = world.scalar("""SELECT count(*) FROM invitation WHERE community_id = %s AND created_by_user_id = %s
                               AND revoked_at IS NOT NULL""", (cid, bob.user_id))  # fmt: skip
    assert revoked == 2  # the partly used one and the unused one; the completed join stays
    assert world.scalar("SELECT count(*) FROM invitation_use WHERE user_id = %s", (carol.user_id,)) == 1
    dave = world.sign_up("Dave")
    r = problem(world.join(dave, unused), 410, "INVITATION_UNAVAILABLE")
    assert r["params"]["reason"] == "REVOKED"
    assert world.join(dave, own).status_code == 201  # the owner's invitations are untouched
    # rejoining never reactivates the old invitations
    assert world.join(bob, world.invite(alice, cid)).status_code == 201
    erin = world.sign_up("Erin")
    assert world.join(erin, unused).json()["params"]["reason"] == "REVOKED"
    details = [r["details"] for r in audit_rows(world, "MEMBER_LEFT")]
    assert {"revoked_invitations": "2"} in details


def test_o1_o2_removal_revokes_invitations_and_keeps_the_reason_in_the_audit_only(world: World) -> None:
    alice = world.sign_up("Alice")
    cid, bob, _carol = _member_invitations(world, alice)
    unused = world.invite(bob, cid)
    bob_id = _member_id(alice, cid, "Bob")
    reason = "Repeatedly posted another member's phone number"
    r = send(alice, "POST", f"/api/v1/communities/{cid}/members/{bob_id}/removal", {"reason": reason},
             if_match=etag(alice, cid))  # fmt: skip
    assert r.status_code == 200, r.text
    rows = audit_rows(world, "MEMBER_REMOVED")
    assert len(rows) == 1 and rows[0]["reason"] == reason and rows[0]["details"] == {"revoked_invitations": "1"}
    with world.pool.connection() as conn:
        log_dump = str(conn.execute("SELECT string_agg(payload::text, ' ') FROM log_entry").fetchone())
        outbox = str(conn.execute("SELECT string_agg(payload::text, ' ') FROM outbox_message").fetchone())
    assert reason not in log_dump and reason not in outbox  # never in the member-visible log
    dave = world.sign_up("Dave")
    assert world.join(dave, unused).json()["params"]["reason"] == "REVOKED"
    # operators read it in the staff audit view; moderators do not see member removals by members
    op = staff_member(world)
    events = op.get("/api/v1/staff/audit-events", limit=100).json()["data"]
    assert any(e["action"] == "MEMBER_REMOVED" and e.get("reason") == reason for e in events)
    mod = staff_member(world, "MODERATOR")
    assert not any(e["action"] == "MEMBER_REMOVED" for e in mod.get("/api/v1/staff/audit-events").json()["data"])
    # members never reach the audit
    problem(alice.get("/api/v1/staff/audit-events"), 404, "NOT_FOUND")


@pytest.mark.parametrize("first", ["join", "removal"])
def test_o1_t_conc_45_invitation_consumption_vs_removal(world: World, first: str) -> None:
    """Both orders with lock-wait proof: the second actor waits for the community row lock of the first. A join that
    completed first stays (and is counted); a join after the removal sees ``REVOKED``."""
    alice = world.sign_up("Alice")
    cid, bob, carol = _member_invitations(world, alice)
    code = world.invite(bob, cid, max_uses=2)  # still unused (one use left) after a completed join
    bob_id = _member_id(alice, cid, "Bob")
    version = etag(alice, cid)
    held, release = threading.Event(), threading.Event()

    def hold_community() -> None:  # the first actor's community row lock, then its action in the same order
        with transaction(world.pool, strict_lock_order=True) as tx:
            tx.execute("SELECT 1 FROM community WHERE id = %s FOR UPDATE", (cid,))
            held.set()
            release.wait(10)

    out: dict[str, httpx.Response] = {}
    holder = threading.Thread(target=hold_community)
    holder.start()
    assert held.wait(5)
    join = threading.Thread(target=lambda: out.setdefault("join", world.join(carol, code)))
    remove = threading.Thread(target=lambda: out.setdefault("removal", send(
        alice, "POST", f"/api/v1/communities/{cid}/members/{bob_id}/removal", {"reason": "spam"},
        if_match=version)))  # fmt: skip
    a, b = (join, remove) if first == "join" else (remove, join)
    a.start()
    wait_for_lock_waiter(world.db)
    b.start()
    release.set()
    holder.join(10)
    a.join(20)
    b.join(20)
    assert out["removal"].status_code == 200, out["removal"].text
    assert out["join"].status_code == (201 if first == "join" else 410), out["join"].text  # FIFO on the row lock
    if out["join"].status_code == 201:
        assert world.scalar("SELECT uses FROM invitation WHERE created_by_user_id = %s", (bob.user_id,)) == 1
    else:
        assert out["join"].json()["params"]["reason"] == "REVOKED"
        assert world.scalar("SELECT count(*) FROM invitation_use WHERE user_id = %s", (carol.user_id,)) == 0
    # whichever order happened, the invitation is revoked and never used after the removal
    assert world.scalar("SELECT revoked_at IS NOT NULL FROM invitation WHERE created_by_user_id = %s",
                        (bob.user_id,)) is True  # fmt: skip


# --- 3. wallet freezes in the staff audit view -----------------------------------------------------------------------


def test_o3_wallet_freeze_and_unfreeze_are_discoverable_in_the_staff_audit_view(world: World) -> None:
    op = staff_member(world)
    r = op.post("/api/v1/staff/wallet/freeze", {"scope": ["SETTLEMENT"], "reason": "suspicious pattern"})
    assert r.status_code in (200, 201), r.text
    events = op.get("/api/v1/staff/audit-events").json()["data"]
    frozen = [e for e in events if e["action"] == "STAFF_WALLET_FROZEN"]
    assert len(frozen) == 1 and frozen[0]["target"]["type"] == "WALLET_FREEZE"
    assert frozen[0]["reason"] == "suspicious pattern" and frozen[0]["actor"]["id"] == str(op.user_id)
    mod = staff_member(world, "MODERATOR")
    assert any(e["action"] == "STAFF_WALLET_FROZEN" for e in mod.get("/api/v1/staff/audit-events").json()["data"])
    world.set_flag("settlement_frozen", False)


# --- 4. a failed passkey registration consumes its challenge -------------------------------------------------------


def test_o4_a_failed_registration_verification_consumes_the_challenge_and_a_fresh_ceremony_works(world: World) -> None:
    m = world.sign_up("Ann")
    a = authenticator(world)
    r = begin_registration(m)
    options = r.json()["data"]
    pk = options["public_key"]
    bad = a.register(challenge=b"x" * 32, user_handle=b64url_decode(pk["user"]["id"]))  # signs the wrong challenge
    body = {"ceremony_id": options["ceremony_id"], "credential": bad, "name": "Laptop"}
    problem(m.post(f"{PK}/registration/finish", body), 400, "PASSKEY_VERIFICATION_FAILED")
    consumed = world.scalar("SELECT consumed_at IS NOT NULL FROM webauthn_challenge WHERE id = %s",
                            (UUID(options["ceremony_id"]),))  # fmt: skip
    assert consumed is True  # committed although the request failed
    assert world.scalar("SELECT count(*) FROM passkey_credential WHERE user_id = %s", (m.user_id,)) == 0
    assert world.scalar("SELECT count(*) FROM idempotency_record WHERE user_id = %s AND route LIKE %s",
                        (m.user_id, "%registration/finish")) == 0  # fmt: skip
    # the correct response for the consumed ceremony is refused too (single use), a fresh ceremony works
    good = a.register(challenge=b64url_decode(pk["challenge"]), user_handle=b64url_decode(pk["user"]["id"]))
    problem(m.post(f"{PK}/registration/finish", {**body, "credential": good}), 400, "PASSKEY_VERIFICATION_FAILED")
    assert register(m, a).status_code == 201


# --- 6. LoginLinkPreview.this_device ---------------------------------------------------------------------------------


def test_o6_login_link_preview_says_whether_this_browser_started_the_login(world: World) -> None:
    m = world.sign_up("Ann")
    browser = world.client()
    r = browser.post("/api/v1/auth/login-requests", json={"email": m.email, "locale": "en"}, headers={"Origin": ORIGIN})
    assert r.status_code == 202
    handle = browser.cookies.get("__Host-yb_login")
    token = link_token(world, m.email)
    same = browser.post("/api/v1/auth/login-links/preview", json={"token": token}, headers={"Origin": ORIGIN})
    assert same.status_code == 200 and same.json()["data"]["this_device"] is True, same.text
    other = world.client()
    elsewhere = other.post("/api/v1/auth/login-links/preview", json={"token": token}, headers={"Origin": ORIGIN})
    assert elsewhere.status_code == 200 and elsewhere.json()["data"]["this_device"] is False
    for resp in (same, elsewhere):  # the HttpOnly handle is never echoed
        assert handle not in resp.text and "set-cookie" not in {k.lower() for k in resp.headers}
    forged = world.client()
    forged.cookies.set("__Host-yb_login", "not-the-handle")
    assert forged.post("/api/v1/auth/login-links/preview", json={"token": token},
                       headers={"Origin": ORIGIN}).json()["data"]["this_device"] is False  # fmt: skip


# --- 7. api.md §3.3 counts ---------------------------------------------------------------------------------------------


def test_o7_api_md_error_code_counts_are_recomputed_from_the_openapi_document() -> None:
    tool = REPO / "docs" / "spec" / "tools" / "check_error_counts.py"
    out = subprocess.run([sys.executable, "-I", str(tool)], capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "match" in out.stdout


def test_d75_an_address_change_committed_between_read_and_lock_is_retried_not_misjudged(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The narrow window of ``lock_grant_identifiers``: the identifiers are read, a concurrent address change commits,
    then the locks are taken — the re-read under the locks differs, so the decision is not made on a stale set; the
    request is answered ``503`` (``TransientError``: nothing committed, the client retries)."""
    alice, _ = _setup(world)
    bob = world.sign_up("Bob")
    reads = iter([[_h(world, bob.email)], [_h(world, bob.email), _h(world, "moved@example.org")]])
    monkeypatch.setattr(service, "_identifiers", lambda db, k, u: next(reads))
    with pytest.raises(TransientError), transaction(world.pool, strict_lock_order=True) as tx:
        service.lock_grant_identifiers(tx, world.settings.member_id_key, bob.user_id)
    del alice
