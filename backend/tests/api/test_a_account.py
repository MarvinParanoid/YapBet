"""Stream A (M1.5): account settings and lifecycle through the API on PostgreSQL 18 — ``updateMe``; the email change
with both addresses, enumeration safety, session revocation and rotation, the SEC-W8 security hold, the 3/30-day limit,
the grant exclusion and the address race (T-SEC-10, 49 (A's part), 50; T-CONC-40); the SEC-R3 operator reassignment
(72 h, in-app confirmation, cancellation, ``STAFF_EMAIL_REASSIGNED``); suspension and reinstatement (T-SEC-51); the
staff user view and the audit list; the step-up table of A's operations (T-SEC-09)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.identity.a_support import (
    PK,
    audit_rows,
    authenticator,
    messages,
    passkey_step_up,
    refresh_csrf,
    register,
    staff_member,
)
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, YAP, Member, World, problem
from yapbet.db.tx import transaction
from yapbet.errors import Forbidden, InvalidState
from yapbet.evidence.ids import grant_email_hash
from yapbet.identity import admin_commands, reassignment, suspension
from yapbet.identity.users import ts

pytestmark = pytest.mark.db

ME = "/api/v1/users/me"
CHANGE = "/api/v1/users/me/email-change"
CONFIRM = "/api/v1/users/me/email-change/confirm"
STAFF_USERS = "/api/v1/staff/users"
AUDIT = "/api/v1/staff/audit-events"


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**8:08d}"


def _new_address() -> str:
    return f"new-{uuid4().hex[:8]}@example.org"


# --- updateMe --------------------------------------------------------------------------------------------------------


def test_update_me_changes_name_and_language_with_the_text_rules(world: World) -> None:
    m = world.sign_up("Ann")
    r = m.client.patch(ME, json={"display_name": "  Анна  ", "locale": "ru"}, headers=m.headers(uuid4()))
    assert r.status_code == 200 and r.json()["data"]["display_name"] == "Анна" and r.json()["data"]["locale"] == "ru"
    problem(m.client.patch(ME, json={}, headers=m.headers(uuid4())), 400, "VALIDATION_FAILED")
    problem(m.client.patch(ME, json={"display_name": "a\u202eb"}, headers=m.headers(uuid4())), 400,
            "VALIDATION_FAILED")  # fmt: skip
    problem(m.client.patch(ME, json={"email": "x@example.org"}, headers=m.headers(uuid4())), 400, "VALIDATION_FAILED")
    problem(m.client.patch(ME, json={"locale": "en"}, headers=m.headers()), 400, "IDEMPOTENCY_KEY_REQUIRED")


# --- email change ----------------------------------------------------------------------------------------------------


def test_t_sec_10_email_change_confirms_the_new_address_rotates_and_holds_withdrawals(world: World) -> None:
    m = world.sign_up()
    other_session = world.log_in(m.email)
    new = _new_address()
    world.clock.advance(11 * 60)
    problem(m.post(CHANGE, {"new_email": new}), 403, "STEP_UP_REQUIRED")  # SEC-E1
    world.step_up(m)
    r = m.post(CHANGE, {"new_email": new})
    assert r.status_code == 202, r.text
    assert r.json()["data"]["status"] == "CODES_SENT" and r.json()["data"]["old_address_code_required"] is False
    assert r.json()["data"]["new_email_hint"] == f"n***@{new.split('@')[1]}"
    me = m.get(ME).json()["data"]
    assert me["pending_email_change"]["status"] == "CODES_SENT"
    code = messages(world, new, "email_change_code")[-1]["code"]
    problem(m.post(CONFIRM, {"new_address_code": _wrong(code)}), 400, "TOKEN_INVALID")
    assert world.scalar("SELECT wrong_attempts FROM login_request WHERE purpose = 'EMAIL_CHANGE'") == 1  # counted
    before = m.client.cookies.get("__Host-yb_session")
    r = m.post(CONFIRM, {"new_address_code": code})
    assert r.status_code == 200 and r.json()["data"]["status"] == "COMPLETED", r.text
    assert r.cookies.get("__Host-yb_session") not in (None, before)  # rotated
    refresh_csrf(m)
    me = m.get(ME).json()["data"]
    assert me["email"] == new and "pending_email_change" not in me
    problem(other_session.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")  # other sessions revoked
    hold, now = (
        world.scalar("SELECT security_hold_until FROM app_user WHERE id = %s", (m.user_id,)),
        world.scalar("SELECT yb_now()"),
    )
    assert timedelta(hours=23, minutes=59) < hold - now <= timedelta(hours=24)  # SEC-W8 (stream C enforces it)
    notice = messages(world, m.email, "email_changed")
    assert len(notice) == 1 and notice[0]["new_email_hint"] == f"n***@{new.split('@')[1]}"
    assert len(audit_rows(world, "ACCOUNT_EMAIL_CHANGED")) == 1
    assert world.log_in(new).user_id == m.user_id  # the new address signs in
    problem(m.post(CONFIRM, {"new_address_code": code}), 400, "TOKEN_INVALID")  # single use (another key)


def test_t_sec_50_a_taken_address_gets_the_identical_response_and_a_notice(world: World) -> None:
    owner = world.sign_up("Owner")
    m = world.sign_up()
    free = world.sign_up()
    a = m.post(CHANGE, {"new_email": owner.email})
    b = free.post(CHANGE, {"new_email": _new_address()})
    assert a.status_code == b.status_code == 202
    assert sorted(a.json()["data"]) == sorted(b.json()["data"])
    assert a.json()["data"]["status"] == b.json()["data"]["status"]
    notices = messages(world, owner.email, "email_change_taken")
    assert len(notices) == 1 and "code" not in notices[0]
    assert messages(world, owner.email, "email_change_code") == []
    problem(m.post(CONFIRM, {"new_address_code": "12345678"}), 400, "TOKEN_INVALID")
    assert m.get(ME).json()["data"]["email"] == m.email


def test_t_sec_50_after_a_passkey_step_up_the_old_address_must_confirm_too(world: World) -> None:
    m = world.sign_up()
    a = authenticator(world)
    assert register(m, a).status_code == 201
    world.clock.advance(11 * 60)
    assert passkey_step_up(m, a).status_code == 200
    new = _new_address()
    r = m.post(CHANGE, {"new_email": new})
    assert r.json()["data"]["old_address_code_required"] is True
    assert m.get(ME).json()["data"]["pending_email_change"]["old_address_code_required"] is True
    new_code = messages(world, new, "email_change_code")[-1]["code"]
    old_code = messages(world, m.email, "email_change_old_code")[-1]["code"]
    problem(m.post(CONFIRM, {"new_address_code": new_code}), 400, "TOKEN_INVALID")
    problem(m.post(CONFIRM, {"new_address_code": new_code, "old_address_code": _wrong(old_code)}), 400,
            "TOKEN_INVALID")  # fmt: skip
    r = m.post(CONFIRM, {"new_address_code": new_code, "old_address_code": old_code})
    assert r.status_code == 200 and r.json()["data"]["old_address_code_required"] is True, r.text


def test_t_sec_50_three_email_changes_per_thirty_days(world: World) -> None:
    m = world.sign_up()
    for _ in range(3):
        assert m.post(CHANGE, {"new_email": _new_address()}).status_code == 202
    r = m.post(CHANGE, {"new_email": _new_address()})
    problem(r, 429, "RATE_LIMITED")
    assert int(r.headers["Retry-After"]) > 0


def test_t_sec_50_the_old_address_of_a_granted_account_is_excluded_from_grants(world: World) -> None:
    world.fund_grant_budget(1_000 * YAP)
    world.publish_grant_policy()
    owner = world.sign_up("Owner")
    cid = world.grant_ready_community(owner)  # community and inviter old enough (SEC-GR3)
    m = world.sign_up("Joiner")
    assert world.join(m, world.invite(owner, cid)).status_code in {200, 201}
    assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (m.user_id,)) == 1
    world.step_up(m)
    new = _new_address()
    m.post(CHANGE, {"new_email": new})
    assert (
        m.post(CONFIRM, {"new_address_code": messages(world, new, "email_change_code")[-1]["code"]}).status_code == 200
    )
    excluded = world.scalar("SELECT user_id FROM grant_email_exclusion WHERE email_hash = %s",
                            (grant_email_hash(world.settings.member_id_key, m.email),))  # fmt: skip
    assert excluded == m.user_id


def test_t_conc_40_two_accounts_racing_for_one_new_address(world: World) -> None:
    target = _new_address()
    a, b = world.sign_up("A"), world.sign_up("B")
    for m in (a, b):
        assert m.post(CHANGE, {"new_email": target}).status_code == 202
    codes = [c["code"] for c in messages(world, target, "email_change_code")]
    results: dict[str, int] = {}
    barrier = threading.Barrier(2)

    def go(m: Member, code: str) -> None:
        barrier.wait()
        results[m.email] = m.post(CONFIRM, {"new_address_code": code}).status_code

    threads = [threading.Thread(target=go, args=(m, c)) for m, c in ((a, codes[0]), (b, codes[1]))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results.values()) == [200, 400]
    assert world.scalar("SELECT count(*) FROM app_user WHERE lower(email) = lower(%s)", (target,)) == 1


def test_t_conc_40_email_change_versus_sign_up_of_the_same_address(world: World) -> None:
    target = _new_address()
    m = world.sign_up()
    m.post(CHANGE, {"new_email": target})
    code = messages(world, target, "email_change_code")[-1]["code"]
    world.sign_up("Squatter", email=target)  # the address got an account meanwhile
    problem(m.post(CONFIRM, {"new_address_code": code}), 400, "TOKEN_INVALID")  # same answer as a wrong code
    assert m.get(ME).json()["data"]["email"] == m.email


# --- SEC-R3 operator reassignment --------------------------------------------------------------------------------------


def _reassign(world: World, m: Member, new: str, ticket: str = "T-1001") -> dict[str, Any]:
    return admin_commands.reassign_email(world.pool, world.settings, operator=world.operator, user=m.user_id,
                                         new_email=new, ticket=ticket)  # fmt: skip


def test_sec_r3_reassignment_confirmed_in_app_waits_72_hours_then_holds(world: World) -> None:
    m = world.sign_up()
    second = world.log_in(m.email)
    new = _new_address()
    _reassign(world, m, new)
    issued = audit_rows(world, "STAFF_EMAIL_REASSIGNED")
    assert len(issued) == 1 and issued[0]["case_id"] == "T-1001" and issued[0]["actor_id"] == world.operator
    assert new not in str(issued[0])  # no address in the audit row
    code = messages(world, new, "email_reassignment_code")[-1]["code"]
    assert m.get(ME).json()["data"]["pending_email_change"]["status"] == "CODES_SENT"
    r = m.post(CONFIRM, {"new_address_code": code})  # in-app confirmation from an existing session
    assert r.status_code == 200 and r.json()["data"]["status"] == "REASSIGNMENT_PENDING", r.text
    effective = r.json()["data"]["effective_at"]
    assert r.json()["data"]["expires_at"] == effective
    shown = m.get(ME).json()["data"]["pending_email_change"]
    assert shown["status"] == "REASSIGNMENT_PENDING" and shown["effective_at"] == effective
    pending = messages(world, m.email, "email_reassignment_pending")
    assert len(pending) == 1 and pending[0]["effective_at"] == effective
    with transaction(world.pool, strict_lock_order=True) as tx:
        assert reassignment.apply_due(tx, world.settings.member_id_key) == 0  # not before 72 h
    world.clock.advance(72 * 3600 + 1)
    with transaction(world.pool, strict_lock_order=True) as tx:
        assert reassignment.apply_due(tx, world.settings.member_id_key) == 1
    assert world.scalar("SELECT email FROM app_user WHERE id = %s", (m.user_id,)) == new
    assert world.scalar("SELECT security_hold_until > yb_now() FROM app_user WHERE id = %s", (m.user_id,))
    problem(second.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    changed = audit_rows(world, "ACCOUNT_EMAIL_CHANGED")
    assert changed[-1]["details"] == {"method": "OPERATOR_REASSIGNMENT"} and changed[-1]["case_id"] == "T-1001"
    assert messages(world, m.email, "email_changed")
    with transaction(world.pool, strict_lock_order=True) as tx:
        assert reassignment.apply_due(tx, world.settings.member_id_key) == 0  # applied once


def test_sec_r3_reassignment_can_be_cancelled_during_the_delay(world: World) -> None:
    m = world.sign_up()
    other_session = world.log_in(m.email)
    new = _new_address()
    _reassign(world, m, new)
    m.post(CONFIRM, {"new_address_code": messages(world, new, "email_reassignment_code")[-1]["code"]})
    # cancelEmailChange (CR-A3) from **another** session of the account (SEC-R3: cancellation from any session)
    r = other_session.client.delete("/api/v1/users/me/email-change", headers=other_session.headers())
    assert r.status_code == 204, r.text
    assert "pending_email_change" not in m.get(ME).json()["data"]
    problem(other_session.client.delete("/api/v1/users/me/email-change", headers=other_session.headers()), 404,
            "NOT_FOUND")  # nothing pending any more  # fmt: skip
    cancelled = audit_rows(world, "EMAIL_REASSIGNMENT_CANCELLED")
    assert len(cancelled) == 1 and cancelled[0]["actor_kind"] == "USER" and cancelled[0]["request_id"] is not None
    world.clock.advance(73 * 3600)
    with transaction(world.pool, strict_lock_order=True) as tx:
        assert reassignment.apply_due(tx, world.settings.member_id_key) == 0
    assert world.scalar("SELECT email FROM app_user WHERE id = %s", (m.user_id,)) == m.email
    assert len(audit_rows(world, "EMAIL_REASSIGNMENT_CANCELLED")) == 1
    out = admin_commands.cancel_email_reassignment(world.pool, world.settings, operator=world.operator,
                                                   user=m.user_id)  # fmt: skip
    assert out["cancelled"] is False


def test_sec_r3_refusals(world: World) -> None:
    m, other = world.sign_up(), world.sign_up()
    with pytest.raises(InvalidState):
        _reassign(world, m, other.email)  # the address is in use
    with pytest.raises(Forbidden):
        admin_commands.reassign_email(world.pool, world.settings, operator=m.user_id, user=m.user_id,
                                      new_email=_new_address(), ticket="T")  # fmt: skip
    s = staff_member(world)
    with pytest.raises(InvalidState):
        _reassign(world, s, _new_address())  # staff accounts are re-created, not reassigned
    _reassign(world, m, _new_address())
    problem(m.post(CONFIRM, {"new_address_code": "00000000"}), 400, "TOKEN_INVALID")


# --- suspension (T-SEC-51), staff user view, audit list ------------------------------------------------------------------


def _suspend(s: Member, user: UUID, **body: Any) -> Any:
    return s.post(f"{STAFF_USERS}/{user}/suspension", {"reason": "spam", **body})


def test_t_sec_51_suspension_revokes_sessions_and_blocks_login(world: World) -> None:
    op = staff_member(world)
    m = world.sign_up()
    r = _suspend(op, m.user_id)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["action"] == "SUSPENDED" and data["target"] == {"type": "USER", "id": str(m.user_id)}
    digest = world.scalar("SELECT entry_hash FROM audit_event WHERE action = 'USER_SUSPENDED'")
    assert data["audit_event_id"] == str(suspension.audit_event_id(bytes(digest)))
    problem(m.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    c = world.client()
    c.post("/api/v1/auth/login-requests", json={"email": m.email}, headers={"Origin": ORIGIN})
    assert messages(world, m.email)[-1]["template"] == "login_suspended"
    assert messages(world, m.email, "account_suspended")
    problem(_suspend(op, m.user_id), 409, "INVALID_STATE")
    view = op.get(f"{STAFF_USERS}/{m.user_id}").json()["data"]
    assert view["status"] == "SUSPENDED" and view["suspended_until"] is None and set(view) == {
        "user_id", "display_name", "status", "created_at", "suspended_until"}  # fmt: skip
    assert audit_rows(world, "STAFF_VIEWED")[-1]["target_id"] == m.user_id
    r = op.post(f"{STAFF_USERS}/{m.user_id}/reinstatement", {"reason": "appeal accepted"})
    assert r.status_code == 200 and r.json()["data"]["action"] == "REINSTATED", r.text
    assert world.log_in(m.email).user_id == m.user_id
    problem(op.post(f"{STAFF_USERS}/{m.user_id}/reinstatement", {"reason": "again"}), 409, "INVALID_STATE")


def test_t_sec_51_moderators_suspend_for_at_most_seven_days_and_suspensions_end(world: World) -> None:
    mod = staff_member(world, "MODERATOR")
    m = world.sign_up()
    now = world.scalar("SELECT yb_now()")
    problem(_suspend(mod, m.user_id), 403, "FORBIDDEN")  # open-ended
    problem(_suspend(mod, m.user_id, until=ts(now + timedelta(days=8))), 403, "FORBIDDEN")
    problem(_suspend(mod, m.user_id, until=ts(now - timedelta(minutes=1))), 400, "VALIDATION_FAILED")
    r = _suspend(mod, m.user_id, until=ts(now + timedelta(days=2)))
    assert r.status_code == 200, r.text
    problem(mod.post(f"{STAFF_USERS}/{m.user_id}/reinstatement", {"reason": "x"}), 404, "NOT_FOUND")  # OPERATOR only
    world.clock.advance(2 * DAY + 1)
    with transaction(world.pool, strict_lock_order=True) as tx:
        assert suspension.reinstate_due(tx) == 1
    assert world.scalar("SELECT status FROM app_user WHERE id = %s", (m.user_id,)) == "ACTIVE"
    assert audit_rows(world, "USER_REINSTATED")[-1]["actor_kind"] == "SYSTEM"


def test_staff_user_operations_are_staff_only_and_hide_staff_accounts(world: World) -> None:
    op = staff_member(world)
    m = world.sign_up()
    problem(m.get(f"{STAFF_USERS}/{m.user_id}"), 404, "NOT_FOUND")
    problem(_suspend(m, m.user_id), 404, "NOT_FOUND")
    problem(op.get(f"{STAFF_USERS}/{uuid4()}"), 404, "NOT_FOUND")
    problem(_suspend(op, op.user_id), 404, "NOT_FOUND")
    world.clock.advance(5 * 60 + 1)  # staff step-up window (SEC-UP1): 5 minutes
    problem(op.get(f"{STAFF_USERS}/{m.user_id}"), 403, "STEP_UP_REQUIRED")
    problem(_suspend(op, m.user_id), 403, "STEP_UP_REQUIRED")


def test_staff_audit_list_operator_sees_all_moderator_sees_moderation(world: World) -> None:
    op = staff_member(world)
    mod = staff_member(world, "MODERATOR")
    users = [world.sign_up(f"U{i}") for i in range(3)]
    now = world.scalar("SELECT yb_now()")
    for u in users:
        assert _suspend(mod, u.user_id, until=ts(now + timedelta(days=1))).status_code == 200
    op.get(f"{STAFF_USERS}/{users[0].user_id}")  # STAFF_VIEWED
    page = op.get(AUDIT, limit=2).json()
    assert len(page["data"]) == 2 and page["next_cursor"]
    rest = op.get(AUDIT, limit=50, cursor=page["next_cursor"]).json()
    actions = [e["action"] for e in page["data"] + rest["data"]]
    assert "STAFF_VIEWED" in actions and actions.count("USER_SUSPENDED") == 3 and "STAFF_GRANTED" in actions
    assert page["data"][0]["actor"]["kind"] == "STAFF"
    mod_actions = {e["action"] for e in mod.get(AUDIT, limit=100).json()["data"]}
    assert mod_actions == {"USER_SUSPENDED"}
    problem(users[0].get(AUDIT), 404, "NOT_FOUND")  # staff routes do not exist for anyone else
    other = world.sign_up()
    problem(other.get(AUDIT), 404, "NOT_FOUND")


# --- T-SEC-09: step-up on every SEC-UP3 operation of stream A ----------------------------------------------------------


@pytest.mark.parametrize("op", ["requestEmailChange", "beginPasskeyRegistration", "finishPasskeyRegistration",
                                "deletePasskey"])  # fmt: skip
def test_t_sec_09_member_operations_need_a_recent_authentication(world: World, op: str) -> None:
    m = world.sign_up()
    assert register(m, authenticator(world)).status_code == 201
    pid = m.get(PK).json()["data"][0]["passkey_id"]
    world.clock.advance(10 * 60 + 1)
    calls: dict[str, Callable[[], Any]] = {
        "requestEmailChange": lambda: m.post(CHANGE, {"new_email": _new_address()}),
        "beginPasskeyRegistration": lambda: m.post(f"{PK}/registration/begin", None, key=False),
        "finishPasskeyRegistration": lambda: m.post(
            f"{PK}/registration/finish", {"ceremony_id": str(uuid4()), "credential": {}}
        ),
        "deletePasskey": lambda: m.client.delete(f"{PK}/{pid}", headers=m.headers()),
    }
    r = calls[op]()
    problem(r, 403, "STEP_UP_REQUIRED")
