"""Stream A (M1.5): passkeys with the software authenticator against py_webauthn 3.0.1 through the API — member
registration, discoverable login and step-up, list and delete; every owner-required negative case (T-SEC-46); the
parallel finish (T-CONC-41); staff enrolment by the operator-issued one-time code (DEC-4) and the staff passkey
step-up that production requires (T-SEC-47) — on PostgreSQL 18."""

from __future__ import annotations

import logging
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.identity.a_support import (
    PK,
    audit_rows,
    authenticator,
    begin_login,
    begin_registration,
    begin_step_up,
    enrolment_code,
    finish,
    messages,
    passkey_step_up,
    production_app,
    refresh_csrf,
    register,
    staff_member,
)
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import ORIGIN, Member, World, problem
from tests.support.webauthn import SoftwareAuthenticator, b64url_decode
from yapbet.db.tx import transaction
from yapbet.errors import Forbidden, InvalidState
from yapbet.identity import admin_commands, login, staff_passkeys
from yapbet.identity.refusals import TokenInvalid
from yapbet.identity.sessions import AuthMethod, Principal

pytestmark = pytest.mark.db

H = {"Origin": ORIGIN}
STAFF_USERS = "/api/v1/staff/users"


def _member_with_passkey(world: World, name: str = "Ann") -> tuple[Member, SoftwareAuthenticator]:
    m = world.sign_up(name)
    a = authenticator(world)
    r = register(m, a)
    assert r.status_code == 201, r.text
    return m, a


def _login_assertion(world: World, a: SoftwareAuthenticator, **kw: Any) -> tuple[TestClient, str, dict[str, Any]]:
    client = world.client()
    options = begin_login(client)
    assert options["public_key"].get("allowCredentials", []) == []  # discoverable (username-less)
    return client, options["ceremony_id"], a.assert_(challenge=b64url_decode(options["public_key"]["challenge"]), **kw)


# --- member registration, login, step-up, list, delete ------------------------------------------------------------------


def test_t_sec_46_member_registers_logs_in_steps_up_lists_and_deletes(world: World) -> None:
    m = world.sign_up("Ann")
    a = authenticator(world)
    before = m.client.cookies.get("__Host-yb_session")
    r = begin_registration(m)
    pk = r.json()["data"]["public_key"]
    assert pk["rp"]["id"] == "yapbet.test" and pk["attestation"] == "none"
    assert pk["authenticatorSelection"]["userVerification"] == "preferred"
    assert pk["authenticatorSelection"]["residentKey"] == "preferred"
    assert len(b64url_decode(pk["user"]["id"])) == 64 and m.user_id.bytes not in b64url_decode(pk["user"]["id"])
    cred = a.register(challenge=b64url_decode(pk["challenge"]), user_handle=b64url_decode(pk["user"]["id"]))
    r = m.post(f"{PK}/registration/finish", {"ceremony_id": r.json()["data"]["ceremony_id"], "credential": cred,
                                              "name": "Laptop"})  # fmt: skip
    assert r.status_code == 201 and r.json()["data"]["name"] == "Laptop", r.text
    assert r.cookies.get("__Host-yb_session") not in (None, before)  # rotated (SEC-SE5)
    stale = world.client()
    stale.cookies.set("__Host-yb_session", before)
    problem(stale.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    refresh_csrf(m)
    assert [p["name"] for p in m.get(PK).json()["data"]] == ["Laptop"]
    assert messages(world, m.email, "passkey_added")[-1]["name"] == "Laptop"
    # second registration excludes the first credential
    excl = begin_registration(m).json()["data"]["public_key"]["excludeCredentials"]
    assert len(excl) == 1
    # discoverable login from a fresh browser
    client, cid, assertion = _login_assertion(world, a)
    r = finish(client, cid, assertion)
    assert r.status_code == 200 and r.json()["data"]["purpose"] == "LOGIN", r.text
    assert r.json()["data"]["session"]["session"]["auth_method"] == "PASSKEY"
    assert audit_rows(world, "LOGIN_SUCCEEDED")[-1]["details"]["method"] == "PASSKEY"
    # step-up with the passkey
    world.clock.advance(11 * 60)
    r = passkey_step_up(m, a)
    assert r.status_code == 200 and r.json()["data"]["purpose"] == "STEP_UP", r.text
    assert audit_rows(world, "STEP_UP")[-1]["details"]["method"] == "PASSKEY"
    # delete (step-up held)
    pid = m.get(PK).json()["data"][0]["passkey_id"]
    assert m.client.delete(f"{PK}/{pid}", headers=m.headers()).status_code == 204
    assert m.get(PK).json()["data"] == []
    assert len(audit_rows(world, "PASSKEY_ADDED")) == 1 and len(audit_rows(world, "PASSKEY_REMOVED")) == 1
    assert messages(world, m.email, "passkey_removed")


def test_registration_and_deletion_need_a_recent_authentication(world: World) -> None:
    m, _ = _member_with_passkey(world)
    world.clock.advance(10 * 60 + 1)
    problem(begin_registration(m), 403, "STEP_UP_REQUIRED")
    pid = m.get(PK).json()["data"][0]["passkey_id"]
    problem(m.client.delete(f"{PK}/{pid}", headers=m.headers()), 403, "STEP_UP_REQUIRED")
    other, _ = _member_with_passkey(world, "Bob")
    problem(other.client.delete(f"{PK}/{pid}", headers=other.headers()), 404, "NOT_FOUND")  # not the caller's


def test_at_most_ten_passkeys(world: World) -> None:
    m = world.sign_up()
    for _ in range(10):
        world.step_up(m)
        assert register(m, authenticator(world)).status_code == 201
    world.step_up(m)
    problem(begin_registration(m), 429, "RATE_LIMITED")  # passkey_register.user_day (10/day)
    world.clock.advance(86_400)
    world.step_up(m)
    problem(begin_registration(m), 400, "VALIDATION_FAILED")  # at most 10 passkeys (SEC-PK6)


# --- T-SEC-46 negative cases ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["origin", "rp_id", "signature", "challenge", "unknown_credential", "user_handle"])
def test_t_sec_46_login_assertions_that_must_fail(world: World, case: str) -> None:
    _, a = _member_with_passkey(world)
    client = world.client()
    options = begin_login(client)
    challenge = b64url_decode(options["public_key"]["challenge"])
    cases: dict[str, dict[str, Any]] = {
        "origin": {"origin": "https://evil.test"},
        "rp_id": {"rp_id": "evil.test"},
        "signature": {"forge_signature": True},
        "challenge": {},
        "unknown_credential": {"credential_id": b"x" * 32},
        "user_handle": {},
    }
    kw = cases[case]
    if case == "challenge":
        challenge = b"z" * 32  # a challenge the server never issued for this ceremony
    if case == "user_handle":
        a.credentials[0].user_handle = b"h" * 64
    assertion = a.assert_(challenge=challenge, **kw)
    problem(finish(client, options["ceremony_id"], assertion), 400, "PASSKEY_VERIFICATION_FAILED")
    # the ceremony is consumed by the failure: even a correct assertion cannot reuse it
    good = a.assert_(challenge=b64url_decode(options["public_key"]["challenge"]))
    problem(finish(client, options["ceremony_id"], good), 400, "PASSKEY_VERIFICATION_FAILED")
    assert world.scalar("SELECT count(*) FROM user_session WHERE auth_method = 'PASSKEY'") == 0


def test_t_sec_46_challenge_replay_is_refused(world: World) -> None:
    _, a = _member_with_passkey(world)
    client, cid, assertion = _login_assertion(world, a)
    assert finish(client, cid, assertion).status_code == 200
    problem(finish(world.client(), cid, assertion), 400, "PASSKEY_VERIFICATION_FAILED")


def test_t_sec_46_expired_challenge_is_refused(world: World) -> None:
    _, a = _member_with_passkey(world)
    client, cid, assertion = _login_assertion(world, a)
    world.clock.advance(5 * 60 + 1)
    problem(finish(client, cid, assertion), 400, "PASSKEY_VERIFICATION_FAILED")


def test_t_sec_46_another_users_credential_never_steps_a_session_up(world: World) -> None:
    alice, _ = _member_with_passkey(world, "Alice")
    _, bob_key = _member_with_passkey(world, "Bob")
    options = begin_step_up(alice)
    assertion = bob_key.assert_(challenge=b64url_decode(options["public_key"]["challenge"]))
    problem(finish(alice.client, options["ceremony_id"], assertion, alice.headers()), 400,
            "PASSKEY_VERIFICATION_FAILED")  # fmt: skip
    # nor can Alice finish a step-up ceremony begun by another session
    other = world.log_in(alice.email)
    opts = begin_step_up(other)
    problem(finish(alice.client, opts["ceremony_id"], bob_key.assert_(
        challenge=b64url_decode(opts["public_key"]["challenge"])), alice.headers()), 400,
        "PASSKEY_VERIFICATION_FAILED")  # fmt: skip


@pytest.mark.parametrize("case", ["origin", "rp_id", "replay", "expired", "other_session"])
def test_t_sec_46_registrations_that_must_fail(world: World, case: str) -> None:
    m = world.sign_up()
    a = authenticator(world)
    r = begin_registration(m)
    options = r.json()["data"]
    pk = options["public_key"]
    kw: dict[str, Any] = {"origin": {"origin": "https://evil.test"}, "rp_id": {"rp_id": "evil.test"}}.get(case, {})
    cred = a.register(challenge=b64url_decode(pk["challenge"]), user_handle=b64url_decode(pk["user"]["id"]), **kw)
    body = {"ceremony_id": options["ceremony_id"], "credential": cred}
    if case == "replay":
        assert m.post(f"{PK}/registration/finish", body).status_code == 201
        refresh_csrf(m)
        cred2 = a.register(challenge=b64url_decode(pk["challenge"]), user_handle=b64url_decode(pk["user"]["id"]))
        body = {"ceremony_id": options["ceremony_id"], "credential": cred2}
    if case == "expired":
        world.clock.advance(5 * 60 + 1)
        world.step_up(m)
    if case == "other_session":
        m = world.log_in(m.email)
    problem(m.post(f"{PK}/registration/finish", body), 400, "PASSKEY_VERIFICATION_FAILED")


def test_t_sec_46_sign_count_regression_is_logged_and_notified_but_not_blocking(world: World) -> None:
    m, a = _member_with_passkey(world)
    for _ in range(3):
        client, cid, assertion = _login_assertion(world, a)
        assert finish(client, cid, assertion).status_code == 200
    assert world.scalar("SELECT sign_count FROM passkey_credential") == 3
    client, cid, assertion = _login_assertion(world, a, sign_count=2)  # lower than stored: a cloned authenticator?
    assert finish(client, cid, assertion).status_code == 200
    row = audit_rows(world, "PASSKEY_SIGN_COUNT_REGRESSION")
    assert len(row) == 1 and row[0]["details"] == {"stored": "3", "presented": "2"}
    assert messages(world, m.email, "passkey_sign_count")
    assert world.scalar("SELECT sign_count FROM passkey_credential") == 3  # never decreases
    # synced passkeys report 0 throughout: no event
    m2 = world.sign_up()
    zero = authenticator(world)
    assert register(m2, zero).status_code == 201
    for _ in range(2):
        client, cid, assertion = _login_assertion(world, zero, sign_count=0)
        assert finish(client, cid, assertion).status_code == 200
    assert len(audit_rows(world, "PASSKEY_SIGN_COUNT_REGRESSION")) == 1


def test_t_conc_41_a_ceremony_finished_twice_in_parallel_gives_one_session(world: World) -> None:
    _, a = _member_with_passkey(world)
    _, cid, assertion = _login_assertion(world, a)
    clients = [world.client() for _ in range(4)]
    results: list[int] = []
    barrier = threading.Barrier(len(clients))

    def go(c: TestClient) -> None:
        barrier.wait()
        results.append(finish(c, cid, assertion).status_code)

    threads = [threading.Thread(target=go, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200, 400, 400, 400]
    assert world.scalar("SELECT count(*) FROM user_session WHERE auth_method = 'PASSKEY'") == 1


def test_t_sec_45_passkey_login_revokes_the_presented_session(world: World) -> None:
    _, a = _member_with_passkey(world)
    other = world.sign_up("Other")
    planted = other.client.cookies.get("__Host-yb_session")
    client, cid, assertion = _login_assertion(world, a)
    client.cookies.set("__Host-yb_session", planted)
    r = finish(client, cid, assertion)
    assert r.status_code == 200 and r.cookies.get("__Host-yb_session") != planted
    problem(other.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")


def test_suspended_member_cannot_log_in_with_a_passkey(world: World) -> None:
    m, a = _member_with_passkey(world)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (m.user_id,))
    client, cid, assertion = _login_assertion(world, a)
    problem(finish(client, cid, assertion), 403, "ACCOUNT_SUSPENDED")


# --- staff: DEC-4 enrolment, UV required, step-up, production fail-closed ------------------------------------------------


def _enrol(world: World, s: Member, a: SoftwareAuthenticator | None = None) -> SoftwareAuthenticator:
    a = a or authenticator(world)
    code = enrolment_code(world, s.user_id)
    r = register(s, a, name="YubiKey", headers={staff_passkeys.HEADER: code})
    assert r.status_code == 201, r.text
    return a


def test_dec4_staff_enrolment_needs_the_operator_code_and_user_verification(world: World,
                                                                            caplog: pytest.LogCaptureFixture) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    s = staff_member(world)
    problem(begin_registration(s), 403, "STAFF_ENROLMENT_CODE_INVALID")  # no code: an email session alone never enrols
    code = enrolment_code(world, s.user_id)
    assert len(code) == 26 and code.isalnum()
    r = begin_registration(s, **{staff_passkeys.HEADER: code})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["public_key"]["authenticatorSelection"]["userVerification"] == "required"
    options = r.json()["data"]
    pk = options["public_key"]
    no_uv = authenticator(world, user_verification=False)
    cred = no_uv.register(challenge=b64url_decode(pk["challenge"]), user_handle=b64url_decode(pk["user"]["id"]))
    problem(s.post(f"{PK}/registration/finish", {"ceremony_id": options["ceremony_id"], "credential": cred}), 400,
            "PASSKEY_VERIFICATION_FAILED")  # UV missing  # fmt: skip
    problem(
        begin_registration(s, **{staff_passkeys.HEADER: code}), 403, "STAFF_ENROLMENT_CODE_INVALID"
    )  # the code was used
    a = _enrol(world, s)
    enrolled = audit_rows(world, "STAFF_PASSKEY_ENROLLED")
    assert len(enrolled) == 1 and enrolled[0]["details"] == {"user_verified": True, "enrolment": "OPERATOR_CODE"}
    assert len(audit_rows(world, "STAFF_PASSKEY_ENROLMENT_ISSUED")) == 2
    # the code is never in a log line, an audit row or the database
    assert code not in caplog.text
    assert world.scalar("SELECT count(*) FROM audit_event WHERE row_to_json(audit_event)::text LIKE %s",
                        (f"%{code}%",)) == 0  # fmt: skip
    assert world.scalar("SELECT count(*) FROM login_request WHERE row_to_json(login_request)::text LIKE %s",
                        (f"%{code}%",)) == 0  # fmt: skip
    assert world.scalar("SELECT count(*) FROM outbox_message WHERE payload::text LIKE %s", (f"%{code}%",)) == 0
    # the enrolled passkey steps the staff session up (UV), staff passkey login is refused (two steps, SEC-ST3)
    world.clock.advance(6 * 60)
    assert passkey_step_up(s, a).status_code == 200
    client, cid, assertion = _login_assertion(world, a)
    problem(finish(client, cid, assertion), 400, "PASSKEY_VERIFICATION_FAILED")


@pytest.mark.parametrize("case", ["expired", "wrong_account", "revoked", "malformed", "reissued"])
def test_dec4_enrolment_codes_that_must_not_work(world: World, case: str) -> None:
    s = staff_member(world)
    code = enrolment_code(world, s.user_id)
    if case == "expired":
        world.clock.advance(10 * 60 + 1)
        world.step_up(s)
    elif case == "wrong_account":
        s = staff_member(world, "MODERATOR")  # a code issued for another staff account
    elif case == "revoked":
        out = admin_commands.revoke_staff_passkey_enrolment(world.pool, world.settings, operator=world.operator,
                                                            staff_user=s.user_id)  # fmt: skip
        assert out["revoked"] is True and len(audit_rows(world, "STAFF_PASSKEY_ENROLMENT_REVOKED")) == 1
    elif case == "malformed":
        code = code[:-1] + "1"
    elif case == "reissued":
        enrolment_code(world, s.user_id)  # supersedes the first code
    problem(begin_registration(s, **{staff_passkeys.HEADER: code}), 403, "STAFF_ENROLMENT_CODE_INVALID")
    assert world.scalar("SELECT count(*) FROM webauthn_challenge WHERE purpose = 'REGISTER'") == 0


def test_dec4_wrong_codes_are_limited_and_kill_the_code(world: World) -> None:
    s = staff_member(world)
    code = enrolment_code(world, s.user_id)
    wrong = "A" * 26 if code != "A" * 26 else "B" * 26
    for _ in range(5):
        problem(begin_registration(s, **{staff_passkeys.HEADER: wrong}), 403, "STAFF_ENROLMENT_CODE_INVALID")
    problem(
        begin_registration(s, **{staff_passkeys.HEADER: code}), 403, "STAFF_ENROLMENT_CODE_INVALID"
    )  # dead after 5 wrong
    # per client IP: 30 wrong codes an hour across codes → 429
    for _ in range(25):
        begin_registration(s, **{staff_passkeys.HEADER: wrong})
    code = enrolment_code(world, s.user_id)
    problem(begin_registration(s, **{staff_passkeys.HEADER: code}), 429, "RATE_LIMITED")


def test_dec4_concurrent_use_of_one_code_enrols_once(world: World) -> None:
    s = staff_member(world)
    code = enrolment_code(world, s.user_id)
    others = [world.log_in(s.email) for _ in range(3)]
    results: list[int] = []
    barrier = threading.Barrier(len(others))

    def go(m: Member) -> None:
        barrier.wait()
        results.append(begin_registration(m, **{staff_passkeys.HEADER: code}).status_code)

    threads = [threading.Thread(target=go, args=(m,)) for m in others]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200, 403, 403]


def test_dec4_enrolment_code_is_not_a_login_or_step_up_code(world: World) -> None:
    s = staff_member(world)
    code = enrolment_code(world, s.user_id)
    k = world.settings.session_key
    with transaction(world.pool, strict_lock_order=True) as tx:
        now = tx.now()
        sid = tx.execute("SELECT id FROM user_session WHERE user_id = %s LIMIT 1", (s.user_id,)).fetchone()[0]  # type: ignore[index]
        p = Principal(s.user_id, sid, "ACTIVE", "OPERATOR", AuthMethod.EMAIL_CODE, now, b"")
        with pytest.raises(TokenInvalid):
            login.verify_step_up(tx, k, p, code=code)
        with pytest.raises(TokenInvalid):
            login.verify_login_code(tx, k, handle="any-handle", code=code, ip_digest="x")
    problem(s.post("/api/v1/auth/step-up/email-code/verify", {"code": code}, key=False), 400, "VALIDATION_FAILED")
    # still unused: it enrols afterwards
    assert register(s, authenticator(world), headers={staff_passkeys.HEADER: code}).status_code == 201


def test_dec4_a_code_for_a_staff_account_with_a_passkey_needs_the_audited_recovery(world: World) -> None:
    s = staff_member(world)
    _enrol(world, s)
    with pytest.raises(InvalidState):
        enrolment_code(world, s.user_id)
    code = enrolment_code(world, s.user_id, recovery_ticket="TICKET-42")
    assert world.scalar("SELECT count(*) FROM passkey_credential WHERE user_id = %s", (s.user_id,)) == 0
    problem(s.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")  # every session revoked
    rec = audit_rows(world, "STAFF_PASSKEY_RECOVERY")
    assert len(rec) == 1 and rec[0]["case_id"] == "TICKET-42"
    s2 = world.log_in(s.email)
    assert register(s2, authenticator(world), headers={staff_passkeys.HEADER: code}).status_code == 201


def test_dec4_only_an_active_operator_issues_codes_and_only_for_staff(world: World) -> None:
    mod = staff_member(world, "MODERATOR")
    member = world.sign_up()
    with pytest.raises(Forbidden):
        admin_commands.staff_passkey_enrolment(world.pool, world.settings, operator=mod.user_id,
                                               staff_user=mod.user_id)  # fmt: skip
    from yapbet.errors import NotFound  # noqa: PLC0415

    with pytest.raises(NotFound):
        enrolment_code(world, member.user_id)
    assert begin_registration(member).status_code == 200  # members need no code


def test_t_sec_47_production_staff_actions_need_a_passkey_step_up(world: World) -> None:
    app = production_app(world)
    s = staff_member(world)
    a = _enrol(world, s)
    member = world.sign_up()
    prod = TestClient(app, base_url=ORIGIN)
    for name, value in s.client.cookies.items():
        prod.cookies.set(name, value)
    s = Member(prod, s.user_id, s.email, s.csrf)
    problem(prod.get(f"{STAFF_USERS}/{member.user_id}"), 403, "STEP_UP_REQUIRED")  # email session: fail closed
    world.step_up(s)  # an email step-up does not count in production
    problem(prod.get(f"{STAFF_USERS}/{member.user_id}"), 403, "STEP_UP_REQUIRED")
    assert passkey_step_up(s, a, uv=False).status_code == 400  # staff assertion without UV
    assert passkey_step_up(s, a).status_code == 200
    assert prod.get(f"{STAFF_USERS}/{member.user_id}").status_code == 200
    world.clock.advance(5 * 60 + 1)
    problem(prod.get(f"{STAFF_USERS}/{member.user_id}"), 403, "STEP_UP_REQUIRED")
