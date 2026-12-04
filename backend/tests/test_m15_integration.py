"""M1.5 integration (contracts §7 cross-stream contracts, §12 integration responsibilities): the checks that need
more than one stream's code, on a real PostgreSQL 18 through the API and the real worker wiring.

* X1 — A → C: an email change sets the SEC-W8 security hold; a withdrawal goes ``COOLING_OFF`` until it ends, even to
  a verified address, and an approval of a withdrawal requested before the change waits for it.
* X2 — A → C: in the production configuration only a passkey step-up with user verification (≤ 5 min) admits the staff
  wallet actions (freeze, unfreeze, attribute, return, reject); an email step-up or an assertion without UV fails
  closed.
* X3 — A → B (B2): invitation retention keeps the D57 attribution and grant uniqueness, through a claim over the API
  (exclusion check, grant receipt, ``grant_credited`` notice, ``WELCOME_GRANT_CREDITED`` with the request context)
  and an email change (the old address is excluded from a second grant).
* X5 — B, C and the reserve: deposits, a grant and a withdrawal produce account receipts that verify with
  ``yapbet_canonical``, the invariant check passes and the reserve mirror equals the chain facts (what the gateway's
  reconciliation compares; the real reconciliation PASS is in the localnet acceptance).
* X6 — C (CR-C1): the real ``Worker`` ingests deposits through the sealed lookup — a rotated code within its grace, a
  current sealed code and a legacy plaintext code sealed by ``yapbet-admin seal-deposit-codes``.
* X7 — C K5 with A and B: ``invariant_check`` verifies audit rows with A's request-context fields and B's new log entry
  types, and detects tampering with either.
* Suspension (A) stops withdrawals, grant claims and invitations; T-SEC-12 generated over every mounted state-changing
  operation; the worker's retention, account-lifecycle and signed-heads steps; the ``yapbet-admin`` M1.5 commands.

X4 (closure against market and challenge creation, DEC-2) is B's
``tests/api/test_b_communities.py::test_closure_against_market_and_challenge_creation_in_both_orders``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest
import yaml
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from yapbet_canonical import canonicalize, parse_canonical_value

from tests.communities.b_support import etag, send
from tests.identity.a_support import (
    audit_rows,
    authenticator,
    enrolment_code,
    messages,
    passkey_step_up,
    production_app,
    refresh_csrf,
    register,
    staff_member,
)
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, Member, World, problem
from tests.support import factories as f
from tests.support import procs
from tests.test_m13_foundation import OPENAPI, _openapi_operations
from tests.transfers import c_support as c
from tests.transfers.c_support import FEE_NEW, YAP, W
from yapbet.api import auth
from yapbet.api.gating import capability_of
from yapbet.api.routes import ROUTERS
from yapbet.db.deployment import CAPABILITY_MODE, Mode
from yapbet.db.tx import transaction
from yapbet.errors import InvalidState
from yapbet.identity import staff_passkeys
from yapbet.identity.sessions import AuthMethod, Principal
from yapbet.ledger import invariants
from yapbet.platform.errors import ProblemError
from yapbet.transfers.deposits import codes
from yapbet.transfers.withdrawals import service
from yapbet.worker.main import Worker

pytestmark = pytest.mark.db

CHANGE = "/api/v1/users/me/email-change"
CLAIM = f"{W}/welcome-grant/claim"
S = "/api/v1/staff/wallet"


# --- helpers ---------------------------------------------------------------------------------------------------------


def _ready(world: World, amount: int = 300 * YAP, name: str = "Ready") -> tuple[Member, UUID]:
    """A member older than 7 days with ``amount`` deposited by code from an address verified more than 24 h after its
    registration: withdrawals to it need a step-up only (no cooling-off, no review up to 100 YAP)."""
    m = world.sign_up(name)
    sender = f.tyap_address()
    aid = world.add_address(m, sender)
    world.clock.advance(2 * DAY)
    c.deposit(world, m, amount, sender=sender)
    world.clock.advance(7 * DAY)
    world.step_up(m)
    return m, aid


def _withdraw(m: Member, address_id: UUID, amount: int, fee: int = f.MIN_FEE) -> dict[str, Any]:
    r = m.post(f"{W}/withdrawals", {"address_id": str(address_id), "amount": str(amount), "fee": str(fee)})
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def _status(world: World, wid: str) -> str:
    return str(world.scalar("SELECT status FROM withdrawal WHERE id = %s", (wid,)))


def _change_email(world: World, m: Member) -> str:
    """A self-service email change through the API (A: SEC-E1–E4); returns the new address."""
    world.step_up(m)
    new = f"new-{uuid4().hex[:8]}@example.org"
    r = m.post(CHANGE, {"new_email": new})
    assert r.status_code == 202, r.text
    r = m.post(f"{CHANGE}/confirm", {"new_address_code": messages(world, new, "email_change_code")[-1]["code"]})
    assert r.status_code == 200 and r.json()["data"]["status"] == "COMPLETED", r.text
    refresh_csrf(m)
    m.email = new
    return new


def _grant_budget(world: World, **policy: Any) -> None:
    world.fund_grant_budget(1_000 * YAP)
    world.publish_grant_policy(**policy)


def _member_id(viewer: Member, cid: UUID, target: Member) -> str:
    r = viewer.get(f"/api/v1/communities/{cid}/members", limit=100)
    assert r.status_code == 200, r.text
    name = target.client.get("/api/v1/users/me").json()["data"]["display_name"]
    found = [x["member"]["member_id"] for x in r.json()["data"] if x["member"]["display_name"] == name]
    assert len(found) == 1, r.json()
    return str(found[0])


def _worker(world: World, maintenance_pool: ConnectionPool | None = None) -> Worker:
    """The real worker wiring (CR-C1: sealer and receipt issuer from the settings), stepped by the test."""
    return Worker(world.settings, world.pool, maintenance_pool)


def _reserve_pass(world: World) -> None:
    """A passing reserve reconciliation that started now (the gateway's run; the owner stands in)."""
    world.owner.execute(
        """INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, failures, cut_height,
                  chain_balance, mirror_balance, result, explained_low, explained_high, run_trigger)
           VALUES (%s, 'RESERVE', clock_timestamp(), clock_timestamp(), true, '[]', 7, 0, 0, 'PASS', 0, 0,
                   'SCHEDULED')""",
        (uuid7(),),
    )


def _suspense(world: World, amount: int) -> UUID:
    tid = c.deposit(world, None, amount, sender=f.tyap_address(), memo=b"")
    did = world.scalar("SELECT id FROM deposit WHERE yap_tx_id = %s", (tid,))
    assert world.scalar("SELECT status FROM deposit WHERE id = %s", (did,)) == "SUSPENSE"
    return UUID(str(did))


# --- X1: email change → security hold → withdrawals ------------------------------------------------------------------


def test_x1_email_change_hold_forces_cooling_off_and_blocks_an_earlier_withdrawal(world: World) -> None:
    m, aid = _ready(world)
    before = _withdraw(m, aid, 10 * YAP)  # requested before the change: no cooling-off, not yet approved
    assert (before["status"], before["review_required"]) == ("REQUESTED", False)
    _change_email(world, m)
    hold = world.scalar("SELECT security_hold_until FROM app_user WHERE id = %s", (m.user_id,))
    assert hold is not None and timedelta(hours=23, minutes=59) < hold - world.scalar("SELECT yb_now()") <= timedelta(
        hours=24
    )
    # an approval of the earlier withdrawal waits for the end of the hold (worker and direct)
    c.run_worker(world)
    assert _status(world, before["withdrawal_id"]) == "REQUESTED"
    with transaction(world.pool, strict_lock_order=True) as tx, pytest.raises(InvalidState, match="security hold"):
        service.approve_tx(tx, UUID(before["withdrawal_id"]))
    # a new withdrawal to the VERIFIED address cools off until the hold ends
    world.step_up(m)
    during = _withdraw(m, aid, 10 * YAP)
    assert (during["status"], during["cooling_off_reason"]) == ("COOLING_OFF", "SECURITY_HOLD")
    assert datetime.fromisoformat(during["cooling_off_until"]) == hold.astimezone(UTC)
    c.run_worker(world)
    assert {_status(world, x["withdrawal_id"]) for x in (before, during)} == {"REQUESTED", "COOLING_OFF"}
    world.clock.advance(DAY)
    c.run_worker(world)
    assert {_status(world, x["withdrawal_id"]) for x in (before, during)} == {"APPROVED"}


# --- X2: passkey step-up and the staff wallet in production ---------------------------------------------------------


def test_x2_passkey_step_up_admits_staff_wallet_actions_in_production_and_nothing_else_does(world: World) -> None:
    op = staff_member(world)
    a = authenticator(world)
    r = register(op, a, name="Staff key", headers={staff_passkeys.HEADER: enrolment_code(world, op.user_id)})
    assert r.status_code == 201, r.text
    # the items the actions work on (member flows on the test app)
    m = world.sign_up("New")
    world.credit_deposit(m.user_id, 100 * YAP)
    aid = world.add_address(m)
    r = m.post(f"{W}/withdrawals", {"address_id": str(aid), "amount": str(40 * YAP), "fee": str(FEE_NEW)})
    assert r.status_code == 201 and r.json()["data"]["review_required"] is True, r.text
    review = r.json()["data"]["withdrawal_id"]
    attribute, ret = _suspense(world, 5 * YAP), _suspense(world, 3 * YAP)
    # the staff session on a production API instance
    prod = TestClient(production_app(world), base_url=ORIGIN)
    for name, value in op.client.cookies.items():
        prod.cookies.set(name, value)
    s = Member(prod, op.user_id, op.email, op.csrf)
    actions = {
        "freeze": lambda: s.post(f"{S}/freeze", {"scope": ["SETTLEMENT"], "reason": "drill"}),
        "unfreeze": lambda: s.post(f"{S}/unfreeze", {"scope": ["SETTLEMENT"], "reason": "drill over"}),
        "attribute": lambda: s.post(
            f"{S}/suspense-deposits/{attribute}/attribution",
            {"user_id": str(m.user_id), "reason": "ticket", "proof": "later deposit", "case_id": "SUP-1"},
        ),
        "return": lambda: s.post(f"{S}/suspense-deposits/{ret}/return", {"reason": "sender asked", "case_id": "SUP-2"}),
        "reject": lambda: s.post(f"{S}/withdrawals/{review}/rejection", {"reason": "not plausible"}),
    }
    # fail closed: the email session alone, an email step-up, an assertion without user verification
    for call in actions.values():
        problem(call(), 403, "STEP_UP_REQUIRED")
    world.step_up(s)  # an email step-up does not count for staff in production (SEC-ST3, DEC-4)
    problem(actions["freeze"](), 403, "STEP_UP_REQUIRED")
    assert passkey_step_up(s, a, uv=False).status_code == 400
    problem(actions["freeze"](), 403, "STEP_UP_REQUIRED")
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active") == 0
    # a passkey assertion with UV admits every staff wallet action for 5 minutes
    assert passkey_step_up(s, a).status_code == 200
    assert actions["freeze"]().status_code == 200
    _reserve_pass(world)
    for name in ("unfreeze", "attribute", "return", "reject"):
        out = actions[name]()
        assert out.status_code == 200, (name, out.text)
    assert world.scalar("SELECT status FROM deposit WHERE id = %s", (attribute,)) == "CREDITED"
    assert _status(world, review) == "REJECTED"
    staff_events = {r["actor_id"] for a_ in ("STAFF_WALLET_FROZEN", "STAFF_DEPOSIT_ATTRIBUTED",
                                              "STAFF_DEPOSIT_RETURNED") for r in audit_rows(world, a_)}  # fmt: skip
    assert staff_events == {op.user_id}
    assert all(r["request_id"] is not None for r in audit_rows(world, "STAFF_DEPOSIT_ATTRIBUTED"))  # C5
    world.clock.advance(5 * 60 + 1)
    problem(actions["freeze"](), 403, "STEP_UP_REQUIRED")  # the window is 5 minutes


# --- X3: retention, D57 attribution, grant uniqueness, API claim, email change --------------------------------------


def test_x3_retention_keeps_attribution_and_uniqueness_through_an_api_claim_and_an_email_change(
    world: World, maintenance_pool: ConnectionPool
) -> None:
    from yapbet.communities import retention  # noqa: PLC0415

    def purge() -> retention.InvitationPurge:
        with maintenance_pool.connection() as conn, conn.transaction():
            return retention.purge_invitations(conn)

    _grant_budget(world, per_inviter_cap=5)
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)  # too new for grants: Bob's grant is deferred (SEC-GR3)
    bob = world.sign_up("Bob")
    first = alice.post(f"/api/v1/communities/{cid}/invitations", {"expires_in": "P1D"}).json()["data"]
    joined = world.join(bob, first["code"]).json()["data"]["welcome_grant"]
    assert (joined["status"], joined["refusal_reason"]) == ("REFUSED", "COMMUNITY_TOO_NEW")
    world.clock.advance(92 * DAY)  # the invitation ended more than 90 days ago
    kept = purge()
    assert (kept.uses_deleted, kept.uses_protected) == (0, 1)  # Bob's first use is his D57 attribution
    # the claim through the API (CR-B2): original attribution, grant receipt, notice, audit with request context
    alice, bob = world.log_in(alice.email), world.log_in(bob.email)
    r = bob.post(CLAIM)
    assert r.status_code == 201 and r.json()["data"]["status"] == "CREDITED", r.text
    row = world.scalar("SELECT row(invitation_id, inviter_user_id)::text FROM welcome_grant WHERE user_id = %s",
                       (bob.user_id,))  # fmt: skip
    assert row == f"({first['invitation']['invitation_id']},{alice.user_id})"
    receipts = bob.get(f"{W}/receipts", type="GRANT").json()["data"]
    assert len(receipts) == 1
    verified = c.verify(world, bob.user_id, {k: receipts[0][k] for k in ("record", "key_id", "signature")}, "GRANT")
    assert verified.record["amount"] == str(world.scalar("SELECT amount FROM welcome_grant WHERE user_id = %s",
                                                         (bob.user_id,)))  # fmt: skip
    credited = [x for x in audit_rows(world, "WELCOME_GRANT_CREDITED") if x["actor_id"] == bob.user_id]
    assert len(credited) == 1 and credited[0]["details"] == {"via": "CLAIM"}
    assert credited[0]["request_id"] is not None and credited[0]["ip_hash"] is not None  # C5: the request context
    assert len(messages(world, bob.email, "grant_credited")) == 1
    problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    # now the grant row alone keeps the attribution: the use and the invitation are purged
    done = purge()
    assert (done.uses_deleted, done.invitations_deleted, done.uses_protected) == (1, 1, 0)
    assert world.scalar("SELECT row(invitation_id, inviter_user_id)::text FROM welcome_grant WHERE user_id = %s",
                        (bob.user_id,)) == row  # fmt: skip
    # email change (A): the old address is excluded from a grant on any account, ever (SEC-GR1)
    old = bob.email
    _change_email(world, bob)
    problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    again = world.sign_up("Bob again", email=old)
    late = world.join(again, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (late["status"], late["refusal_reason"]) == ("REFUSED", "NOT_ELIGIBLE")
    body = problem(again.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    assert body["params"]["reason"] == "NOT_ELIGIBLE"  # the API claim checks the exclusion too (CR-B2)
    wallet = again.get(W).json()["data"]["welcome_grant"]
    assert wallet["status"] == "REFUSED" and wallet["refusal_reason"] == "NOT_ELIGIBLE"  # getYapBalance with k_member
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT'") == 1


# --- X5: account receipts and the reserve ----------------------------------------------------------------------------


def test_x5_account_receipts_coexist_with_the_invariant_check_and_the_reserve_mirror(world: World) -> None:
    _grant_budget(world)
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    worker = _worker(world)
    sender = f.tyap_address()
    aid = world.add_address(bob, sender)
    world.clock.advance(2 * DAY)
    for amount in (30 * YAP, 20 * YAP):  # two deposits by code from Bob's own address (it becomes verified)
        f.record_chain_tx(world.owner, sender=sender, recipient=world.reserve.hot, amount=amount,
                          memo=c.code_of(bob).encode())  # fmt: skip
        worker.run_chain_ingest()
    world.clock.advance(7 * DAY)
    world.step_up(bob)
    wd = _withdraw(bob, aid, 40 * YAP)
    worker.run_withdrawals()
    assert _status(world, wd["withdrawal_id"]) == "APPROVED"
    signed = c.sign(world, wd["withdrawal_id"])
    c.gateway(world).execute(signed)
    worker.run_withdrawals()
    worker.run_chain_ingest()
    assert _status(world, wd["withdrawal_id"]) == "FINAL"
    data = bob.get(f"{W}/receipts", limit=20).json()["data"]
    kinds = sorted((x["type"], x["record"].get("stage", "")) for x in data)
    assert kinds == [("DEPOSIT", ""), ("DEPOSIT", ""), ("GRANT", ""), ("WITHDRAWAL", "FINAL"),
                     ("WITHDRAWAL", "REQUESTED")]  # fmt: skip
    for item in data:
        c.verify(world, bob.user_id, {k: item[k] for k in ("record", "key_id", "signature")}, item["type"])
    report = worker.run_invariant_check()
    assert report is not None and report.ok, report.failures if report else None
    # what the gateway's reconciliation compares: the reserve mirror equals the chain facts at the hot address
    hot = world.reserve.hot
    chain_in = int(world.scalar("SELECT coalesce(sum(amount), 0) FROM chain_tx WHERE recipient = %s", (hot,)))
    chain_out = int(world.scalar("SELECT coalesce(sum(amount + fee), 0) FROM chain_tx WHERE sender = %s", (hot,)))
    mirror = -int(world.scalar(
        "SELECT sum(balance) FROM ledger_account WHERE kind IN ('CHAIN_RESERVE', 'NETWORK_FEES')"))  # fmt: skip
    assert mirror == chain_in - chain_out
    assert int(bob.get(W).json()["data"]["balance"]["available"]) == world.balance(bob.user_id)


# --- X6: sealed deposit codes through the real worker ----------------------------------------------------------------


def test_x6_worker_ingests_rotated_sealed_and_migrated_legacy_codes(world: World) -> None:
    m = world.sign_up("Rotating")
    old = c.code_of(m)
    r = m.post(f"{W}/deposit-code/rotation")
    assert r.status_code == 201, r.text
    new = c.code_of(m)
    assert new != old
    legacy_user = world.sign_up("Legacy")
    legacy = codes.generate_code()
    with transaction(world.pool, strict_lock_order=True) as tx:  # a revision-0007 row: plaintext, before SEC-DC2
        tx.execute("INSERT INTO deposit_code (id, user_id, code) VALUES (%s, %s, %s)",
                   (uuid7(), legacy_user.user_id, legacy))  # fmt: skip
    out = procs.run("yapbet-admin", world.db.env(), "seal-deposit-codes", "--batch", "1")
    assert out.returncode == 0, out.stdout + out.stderr
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result == {"sealed": 1, "batches": 1, "plaintext_remaining": 0}
    assert legacy not in out.stdout + out.stderr
    assert world.scalar("SELECT count(*) FROM deposit_code WHERE code IS NOT NULL") == 0
    worker = _worker(world)
    assert worker.sealer is not None and worker.receipts is not None
    for memo, amount in ((old, 3 * YAP), (new, 4 * YAP), (legacy, 5 * YAP)):
        f.record_chain_tx(world.owner, sender=f.tyap_address(), recipient=world.reserve.hot, amount=amount,
                          memo=memo.encode())  # fmt: skip
    report = worker.run_chain_ingest()
    assert sum(report.outcomes.values()) == 3
    assert world.balance(m.user_id) == 7 * YAP and world.balance(legacy_user.user_id) == 5 * YAP
    assert world.scalar("SELECT count(*) FROM deposit WHERE status = 'SUSPENSE'") == 0
    for who, n in ((m, 2), (legacy_user, 1)):
        data = who.get(f"{W}/receipts").json()["data"]
        assert [x["record"]["attribution"] for x in data] == ["DEPOSIT_CODE"] * n
        for item in data:
            c.verify(world, who.user_id, {k: item[k] for k in ("record", "key_id", "signature")}, "DEPOSIT")


# --- X7: invariant_check over A's audit fields and B's log entry types ------------------------------------------------


def test_x7_invariant_check_covers_request_context_audit_rows_and_new_log_entries(world: World) -> None:
    alice, bob, carol = world.sign_up("Alice"), world.sign_up("Bob"), world.sign_up("Carol")
    cid = world.create_community(alice)
    for m in (bob, carol):
        assert world.join(m, world.invite(alice, cid)).status_code == 201
    r = send(alice, "PUT", f"/api/v1/communities/{cid}/members/{_member_id(alice, cid, bob)}/role", {"role": "ADMIN"},
             if_match=etag(alice, cid))  # fmt: skip
    assert r.status_code == 200, r.text
    assert send(carol, "POST", f"/api/v1/communities/{cid}/leave").status_code in (200, 204)
    inv = alice.post(f"/api/v1/communities/{cid}/invitations", {}).json()["data"]["invitation"]["invitation_id"]
    assert send(alice, "DELETE", f"/api/v1/communities/{cid}/invitations/{inv}").status_code == 204
    # a staff revocation: MODERATION_ACTION with target INVITATION (M1.5 publication corrections)
    inv2 = alice.post(f"/api/v1/communities/{cid}/invitations", {}).json()["data"]["invitation"]["invitation_id"]
    r = staff_member(world).post(f"/api/v1/staff/communities/{cid}/invitations/{inv2}/revocation", {"reason": "spam"})
    assert r.status_code == 204, r.text
    types = {str(t) for (t,) in world.owner.execute(
        "SELECT entry_type FROM yapbet.log_entry WHERE community_id = %s", (cid,)).fetchall()}  # fmt: skip
    assert {"ROLE_CHANGED", "MEMBER_LEFT", "INVITATION_REVOKED", "MODERATION_ACTION"} <= types
    # C5: B's API-path events carry the request context like A's
    for action in ("ROLE_CHANGED", "MEMBER_LEFT", "INVITATION_REVOKED", "COMMUNITY_CREATED"):
        rows = audit_rows(world, action)
        assert rows and all(x["request_id"] and x["ip_hash"] and x["user_agent_summary"] for x in rows), action
    assert invariants.run_invariant_check(world.pool, strict_lock_order=True).ok
    # tampering with an A-era request-context field breaks the audit chain
    seq = int(world.scalar("SELECT seq FROM audit_event WHERE action = 'ROLE_CHANGED'"))
    with world.db.owner() as owner:
        owner.execute("ALTER TABLE yapbet.audit_event DISABLE TRIGGER audit_event_append_only")
        try:
            owner.execute("UPDATE yapbet.audit_event SET user_agent_summary = 'curl' WHERE seq = %s", (seq,))
        finally:
            owner.execute("ALTER TABLE yapbet.audit_event ENABLE TRIGGER audit_event_append_only")
    report = invariants.run_invariant_check(world.pool, strict_lock_order=True)
    assert not report.ok and {f.acc for f in report.failures} == {"AUDIT"}
    # and with a B-era log entry (ROLE_CHANGED)
    idx = int(world.scalar("SELECT idx FROM log_entry WHERE community_id = %s AND entry_type = 'ROLE_CHANGED'",
                           (cid,)))  # fmt: skip
    payload = parse_canonical_value(bytes(world.scalar(
        "SELECT payload FROM log_entry WHERE community_id = %s AND idx = %s", (cid, idx))))  # fmt: skip
    assert isinstance(payload, dict)
    with world.db.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute("UPDATE yapbet.log_entry SET payload = %s WHERE community_id = %s AND idx = %s",
                      (canonicalize({**payload, "new_role": "MEMBER"}), cid, idx))  # fmt: skip
    report = invariants.run_invariant_check(world.pool, strict_lock_order=True)
    assert {f.acc for f in report.failures} == {"AUDIT", "LOG"}
    world.check_invariants_at_teardown = False


# --- suspension (A) stops C and B actions ----------------------------------------------------------------------------


def test_suspended_member_cannot_withdraw_claim_a_grant_or_invite(world: World) -> None:
    _grant_budget(world)
    m, aid = _ready(world, name="Suspended")
    cid = world.create_community(m)
    op = staff_member(world)
    r = op.post(f"/api/v1/staff/users/{m.user_id}/suspension", {"reason": "abuse"})
    assert r.status_code == 200, r.text
    # every session of the account is revoked (SEC-SE8): the API knows no such caller any more
    problem(m.post(f"{W}/withdrawals", {"address_id": str(aid), "amount": str(YAP), "fee": str(f.MIN_FEE)}), 401,
            "NOT_AUTHENTICATED")  # fmt: skip
    problem(m.post(CLAIM), 401, "NOT_AUTHENTICATED")
    problem(m.post(f"/api/v1/communities/{cid}/invitations", {}), 401, "NOT_AUTHENTICATED")
    c_ = world.client()
    c_.post("/api/v1/auth/login-requests", json={"email": m.email}, headers={"Origin": ORIGIN})
    assert messages(world, m.email)[-1]["template"] == "login_suspended"  # no code, no new session
    # the domain refuses too (defence in depth): C's request and A's account-state dependency
    with pytest.raises(service.AccountSuspended):
        service.request(world.pool, user_id=m.user_id, address_id=aid, gross=YAP, address_exists=True, strict=True)
    now = datetime.now(UTC)
    principal = Principal(user_id=m.user_id, session_id=uuid4(), user_status="SUSPENDED", staff_role=None,
                          auth_method=AuthMethod.EMAIL_CODE, authenticated_at=now, csrf_token_hash=b"")  # fmt: skip
    with pytest.raises(ProblemError) as refused:
        auth.require_active_account(principal)
    assert refused.value.code == "ACCOUNT_SUSPENDED"
    assert world.scalar("SELECT count(*) FROM withdrawal WHERE user_id = %s", (m.user_id,)) == 0


# --- T-SEC-12, generated over every mounted state-changing operation --------------------------------------------------


def _security() -> dict[str, list[dict[str, Any]]]:
    doc = yaml.safe_load(Path(OPENAPI).read_text(encoding="utf-8"))
    out: dict[str, list[dict[str, Any]]] = {}
    for item in doc["paths"].values():
        for op in item.values():
            if isinstance(op, dict) and "operationId" in op:
                out[op["operationId"]] = op.get("security", doc.get("security", []))
    return out


def test_t_sec_12_every_mounted_state_changing_operation_refuses_cross_site_requests(world: World) -> None:
    """Generated from the router registry and the OpenAPI document: every mounted POST/PUT/PATCH/DELETE refuses a
    foreign ``Origin`` (``403 CSRF_FAILED``), and every one that needs the CSRF header refuses a request without it —
    before anything else is looked at (api.md §3.2 step 3), so nothing is applied."""
    by_route = {route: op for op, route in _openapi_operations().items()}
    security = _security()
    member = world.sign_up("Member")
    operator = staff_member(world)
    checked: list[str] = []
    for _, router in ROUTERS:
        for route in router.routes:
            for method in sorted(getattr(route, "methods", set()) - {"GET", "HEAD"}):
                op = by_route[(method, route.path)]  # type: ignore[attr-defined]
                capability = capability_of(method, route.path)  # type: ignore[attr-defined]
                if capability is not None and CAPABILITY_MODE[capability] is not Mode.YAPCHAIN_BACKED:
                    # Standalone-only operations do not exist in this BACKED deployment: the mode gate answers 404
                    # NOT_AVAILABLE_IN_MODE before authentication and CSRF, like an unknown route (contract §7)
                    continue
                path = route.path.replace("{code}", "ABCD-EFGH-JKLM")  # type: ignore[attr-defined]
                for name in ("community_id", "market_id", "challenge_id", "invitation_id", "member_id", "user_id",
                             "deposit_id", "withdrawal_id", "address_id", "session_id", "passkey_id", "evidence_id",
                             "dispute_id", "receipt_id", "comment_id", "review_request_id", "report_id"):  # fmt: skip
                    path = path.replace("{" + name + "}", str(uuid4()))
                assert "{" not in path, path
                who = operator if path.startswith("/api/v1/staff/") else member
                # the CSRF header is required unless a public alternative ({} or no requirement) exists
                csrf = bool(security[op]) and all("csrfHeader" in req for req in security[op])
                good = who.headers(uuid4())
                r = who.client.request(method, path, json={}, headers={**good, "Origin": "https://evil.test"})
                problem(r, 403, "CSRF_FAILED")
                if csrf:
                    r = who.client.request(method, path, json={},
                                           headers={k: v for k, v in good.items() if k != "X-CSRF-Token"})  # fmt: skip
                    problem(r, 403, "CSRF_FAILED")
                checked.append(op)
    assert len(checked) == len(set(checked)) >= 50  # 54 at M1.5: every mounted write of the M1.5 subset
    assert "cancelEmailChange" in checked and "claimWelcomeGrant" in checked and "staffReturnDeposit" in checked
    # M1.6 (CR-C3): the market, comment, declaration and review writes of streams A, B and C are generated too
    assert {"createMarket", "placePrediction", "reviseForecast", "postComment", "deleteComment", "hideComment",
            "cancelMarket", "setMyInfluenceDeclaration", "staffDecideReviewRequest"} <= set(checked)  # fmt: skip
    assert world.scalar("SELECT count(*) FROM idempotency_record") == 0  # nothing was applied


# --- worker wiring: retention, account lifecycle, signed heads; admin commands ------------------------------------


def test_worker_retention_lifecycle_and_heads_steps_are_wired(world: World, maintenance_pool: ConnectionPool) -> None:
    worker = _worker(world, maintenance_pool)
    m = world.sign_up("Member")
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    # suspension that ends, and a reassignment confirmed in the app: both applied by the account-lifecycle step
    mod = staff_member(world, "MODERATOR")
    until = (world.scalar("SELECT yb_now()") + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert mod.post(f"/api/v1/staff/users/{m.user_id}/suspension", {"reason": "x", "until": until}).status_code == 200
    target = f"moved-{uuid4().hex[:6]}@example.org"
    out = procs.run("yapbet-admin", world.db.env(), "reassign-email", "--operator", str(world.operator), "--user",
                    str(alice.user_id), "--new-email", target, "--ticket", "T-77")  # fmt: skip
    assert out.returncode == 0, out.stdout + out.stderr
    r = alice.post(f"{CHANGE}/confirm", {"new_address_code": messages(world, target, "email_reassignment_code")[-1][
        "code"]})  # fmt: skip
    assert r.status_code == 200 and r.json()["data"]["status"] == "REASSIGNMENT_PENDING", r.text
    # old rows for the retention step: a finished outbox message and an old rate counter
    world.clock.advance(73 * 3600)
    assert worker.run_account_lifecycle() == 2
    assert world.scalar("SELECT status FROM app_user WHERE id = %s", (m.user_id,)) == "ACTIVE"
    assert world.scalar("SELECT email FROM app_user WHERE id = %s", (alice.user_id,)) == target
    worker.dispatch_outbox()
    world.clock.advance(40 * DAY)
    counters = world.scalar("SELECT count(*) FROM rate_counter")
    sent = world.scalar("SELECT count(*) FROM outbox_message WHERE sent_at IS NOT NULL")
    assert counters > 0 and sent > 0
    worker.run_retention()
    assert world.scalar("SELECT count(*) FROM rate_counter") == 0
    assert world.scalar("SELECT count(*) FROM outbox_message WHERE sent_at IS NOT NULL") == 0
    assert world.scalar("SELECT count(*) FROM login_request WHERE expires_at < yb_now() - interval '24 hours'") == 0
    # the signed-heads job: healthy logs need nothing; a lost head is re-signed through evidence.log
    healthy = worker.run_signed_heads()
    assert healthy is not None and healthy.ok and healthy.signed == []
    with world.db.owner() as owner:
        owner.execute("ALTER TABLE yapbet.signed_head DISABLE TRIGGER USER")
        owner.execute("DELETE FROM yapbet.signed_head WHERE community_id = %s AND idx = 0", (cid,))
        owner.execute("ALTER TABLE yapbet.signed_head ENABLE TRIGGER USER")
    filled = worker.run_signed_heads()
    assert filled is not None and filled.signed == [(cid, 0)]
    assert invariants.run_invariant_check(world.pool, strict_lock_order=True).ok


def test_admin_staff_passkey_enrolment_commands_print_the_code_once_and_audit(world: World) -> None:
    op = staff_member(world)
    env = world.db.env()
    issued = procs.run("yapbet-admin", env, "staff-passkey-enrolment", "--operator", str(world.operator),
                       "--staff-user", str(op.user_id))  # fmt: skip
    assert issued.returncode == 0, issued.stdout + issued.stderr
    out = json.loads(issued.stdout.strip().splitlines()[-1])
    assert len(out["enrolment_code"]) == 26 and out["header"] == staff_passkeys.HEADER
    assert out["enrolment_code"] not in issued.stderr
    revoked = procs.run("yapbet-admin", env, "staff-passkey-enrolment-revoke", "--operator", str(world.operator),
                        "--staff-user", str(op.user_id))  # fmt: skip
    assert revoked.returncode == 0 and json.loads(revoked.stdout.strip().splitlines()[-1])["revoked"] is True
    r = op.post("/api/v1/auth/passkeys/registration/begin", None, key=False,
                **{staff_passkeys.HEADER: out["enrolment_code"]})  # fmt: skip
    problem(r, 403, "STAFF_ENROLMENT_CODE_INVALID")
    assert len(audit_rows(world, "STAFF_PASSKEY_ENROLMENT_ISSUED")) == 1
    assert len(audit_rows(world, "STAFF_PASSKEY_ENROLMENT_REVOKED")) == 1
    m = world.sign_up("Member")
    reassigned = procs.run("yapbet-admin", env, "reassign-email", "--operator", str(world.operator), "--user",
                           str(m.user_id), "--new-email", f"x-{uuid4().hex[:6]}@example.org", "--ticket", "T-1")  # fmt: skip
    assert reassigned.returncode == 0, reassigned.stdout + reassigned.stderr
    cancelled = procs.run("yapbet-admin", env, "reassign-email-cancel", "--operator", str(world.operator), "--user",
                          str(m.user_id))  # fmt: skip
    assert json.loads(cancelled.stdout.strip().splitlines()[-1]) == {"user_id": str(m.user_id), "cancelled": True}
    refused = procs.run("yapbet-admin", env, "reassign-email", "--operator", str(m.user_id), "--user", str(m.user_id),
                        "--new-email", "y@example.org", "--ticket", "T-2")  # fmt: skip
    assert refused.returncode == 3


def test_staff_get_user_is_operator_only_and_records_the_case(world: World) -> None:
    op, mod = staff_member(world), staff_member(world, "MODERATOR")
    m = world.sign_up("Member")
    problem(mod.get(f"/api/v1/staff/users/{m.user_id}"), 404, "NOT_FOUND")  # auth §7.2 row 58, c26
    assert op.get(f"/api/v1/staff/users/{m.user_id}", case_id="SUP-9").status_code == 200
    problem(op.get(f"/api/v1/staff/users/{m.user_id}", case_id="two words"), 400, "VALIDATION_FAILED")
    viewed = audit_rows(world, "STAFF_VIEWED")
    assert viewed[-1]["case_id"] == "SUP-9" and viewed[-1]["target_id"] == m.user_id
    # the audit list shows member events to operators (CR-A5: MEMBER actors, SESSION/PASSKEY targets)
    sid = m.client.get("/api/v1/auth/sessions").json()["data"][0]["session_id"]
    other = world.log_in(m.email)
    assert other.client.delete(f"/api/v1/auth/sessions/{sid}", headers=other.headers()).status_code == 204
    events = op.get("/api/v1/staff/audit-events", limit=100).json()["data"]
    revoked = [e for e in events if e["action"] == "SESSION_REVOKED"]
    assert revoked and revoked[0]["actor"]["kind"] == "MEMBER" and revoked[0]["target"]["type"] == "SESSION"
    moderation = {"USER_SUSPENDED", "USER_REINSTATED", "MODERATION_ACTION", "STAFF_MEMBER_REMOVED",
                  "STAFF_INVITATION_REVOKED", "STAFF_WALLET_FROZEN", "STAFF_REVIEW_REQUEST_APPROVED",
                  "STAFF_REVIEW_REQUEST_REJECTED", "STAFF_REVIEW_REQUEST_APPROVAL_FAILED"}  # fmt: skip
    assert {e["action"] for e in mod.get("/api/v1/staff/audit-events", limit=100).json()["data"]} <= moderation
