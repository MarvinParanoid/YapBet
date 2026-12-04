"""Stream E: email-code login, sign-up, sessions, logout, step-up and getMe through the API (M1.3 contracts §3.1,
§6.1–§6.4; auth SEC-L1–L12, SEC-S1, SEC-SE*, SEC-UP*, §6.2 limits) on a real PostgreSQL 18."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, Member, World, problem
from tests.support import factories as f
from tests.support import mail
from yapbet.config import ConfigError, load_settings
from yapbet.notifications import outbox
from yapbet.notifications.sinks import FileSink, make_sink

pytestmark = pytest.mark.db

LOGIN = "/api/v1/auth/login-requests"
VERIFY = "/api/v1/auth/login-requests/verify"
SIGNUP = "/api/v1/auth/signup"
H = {"Origin": ORIGIN}


def _ticket(world: World, email: str) -> str:
    c = world.client()
    assert c.post(LOGIN, json={"email": email}, headers=H).status_code == 202
    r = c.post(VERIFY, json={"code": world.code(email)}, headers=H)
    return str(r.json()["data"]["signup_ticket"])


def _signup_body(ticket: str, **over: object) -> dict[str, object]:
    return {"signup_ticket": ticket, "display_name": "Zoe", "locale": "en", "age_confirmed": True,
            "terms_version": "2026-12", **over}  # fmt: skip


# --- requestEmailLogin --------------------------------------------------------------------------------------------


def test_login_request_is_identical_for_known_unknown_and_suspended_addresses(world: World) -> None:
    known = world.sign_up("Known")
    suspended = world.sign_up("Suspended")
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (suspended.user_id,))
    bodies, cookies = [], []
    for address in (known.email, "nobody@example.org", suspended.email):
        c = world.client()
        r = c.post(LOGIN, json={"email": address, "locale": "en"}, headers=H)
        assert r.status_code == 202, r.text
        bodies.append(sorted(r.json()["data"]))
        set_cookie = r.headers["set-cookie"]
        assert set_cookie.startswith("__Host-yb_login=") and "Max-Age=900" in set_cookie
        assert all(a in set_cookie for a in ("Secure", "HttpOnly", "SameSite=strict", "Path=/"))
        cookies.append(set_cookie)
        assert "code" not in r.text
    assert bodies[0] == bodies[1] == bodies[2] == ["expires_at"]
    with world.pool.connection() as conn:
        assert mail.messages(conn, to=known.email)[-1]["template"] == "login_code"
        assert mail.messages(conn, to="nobody@example.org")[-1]["template"] == "signup_code"
        last = mail.messages(conn, to=suspended.email)[-1]
        assert last["template"] == "login_suspended" and "code" not in last  # SEC-L2: told, not given a code
        unknown_row = conn.execute(
            "SELECT user_id FROM yapbet.outbox_message WHERE payload ->> 'to' = 'nobody@example.org'"
        ).fetchone()
        assert unknown_row is not None and unknown_row[0] is None  # revision 0006: no account, address in payload


def test_login_request_needs_the_app_origin_and_a_valid_body(world: World) -> None:
    c = world.client()
    bad = problem(c.post(LOGIN, json={"email": "a@example.org"}, headers={"Origin": "https://evil.example"}), 403,
                  "CSRF_FAILED")  # fmt: skip
    problem(c.post(LOGIN, json={"email": "a@example.org"}), 403, "CSRF_FAILED")
    # no private configuration in the answer: neither the expected origin nor the offered one is echoed
    text = str(bad)
    assert world.settings.app_origin not in text and "evil.example" not in text
    body = problem(c.post(LOGIN, json={"email": "not-an-address"}, headers=H), 400, "VALIDATION_FAILED")
    assert body["errors"][0]["pointer"] == "/email"
    body = problem(c.post(LOGIN, json={"email": "a@example.org", "x": 1}, headers=H), 400, "VALIDATION_FAILED")
    assert body["errors"][0]["code"] == "UNKNOWN_FIELD"
    problem(c.post(LOGIN, json={"email": "a@example.org", "locale": "de"}, headers=H), 400, "VALIDATION_FAILED")


def test_login_request_limits_three_unexpired_per_address(world: World) -> None:
    address = "limit@example.org"
    for _ in range(3):
        assert world.client().post(LOGIN, json={"email": address}, headers=H).status_code == 202
    r = world.client().post(LOGIN, json={"email": address.upper().replace("EXAMPLE.ORG", "Example.org")}, headers=H)
    body = problem(r, 429, "RATE_LIMITED")
    assert int(r.headers["Retry-After"]) >= 1 and body["params"]["retry_after_seconds"] >= 1
    assert "limit@" not in r.text  # the body never names the key (SEC-RL1)
    assert world.scalar("SELECT count(*) FROM login_request") == 3  # the refused attempt applied nothing
    world.clock.advance(16 * 60)  # the three expire; the hourly address limit (5) still has room
    assert world.client().post(LOGIN, json={"email": address}, headers=H).status_code == 202


def test_login_request_limits_per_address_per_hour_and_per_ip(world: World) -> None:
    address = "hourly@example.org"
    for _ in range(5):
        c = world.client()
        assert c.post(LOGIN, json={"email": address}, headers=H).status_code == 202
        c.post(VERIFY, json={"code": world.code(address)}, headers=H)  # consumes them (SEC-L7)
    problem(world.client().post(LOGIN, json={"email": address}, headers=H), 429, "RATE_LIMITED")
    for i in range(14):  # 6 attempts above from this IP, 5 counted; 20 per IP per hour
        assert world.client().post(LOGIN, json={"email": f"ip{i}@example.org"}, headers=H).status_code == 202
    assert world.client().post(LOGIN, json={"email": "ip-last@example.org"}, headers=H).status_code == 202
    problem(world.client().post(LOGIN, json={"email": "ip-over@example.org"}, headers=H), 429, "RATE_LIMITED")
    world.clock.advance(3600)
    assert world.client().post(LOGIN, json={"email": "ip-over@example.org"}, headers=H).status_code == 202


# --- verifyLoginCode ----------------------------------------------------------------------------------------------


def test_known_address_signs_in_and_consumes_every_outstanding_request(world: World) -> None:
    alice = world.sign_up("Alice")
    first, second = world.client(), world.client()
    assert first.post(LOGIN, json={"email": alice.email}, headers=H).status_code == 202
    code_first = world.code(alice.email)
    assert second.post(LOGIN, json={"email": alice.email}, headers=H).status_code == 202
    r = second.post(VERIFY, json={"code": world.code(alice.email)}, headers=H)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "SIGNED_IN" and data["session"]["user"]["user_id"] == str(alice.user_id)
    assert data["session"]["session"]["auth_method"] == "EMAIL_CODE" and data["session"]["csrf_token"]
    assert "__Host-yb_session=" in r.headers["set-cookie"]
    me = second.get("/api/v1/users/me")
    assert me.status_code == 200 and me.json()["data"]["email"] == alice.email and "staff_role" not in me.json()["data"]
    # SEC-L7: the earlier request of the same address was consumed too
    problem(first.post(VERIFY, json={"code": code_first}, headers=H), 400, "TOKEN_INVALID")
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'LOGIN_SUCCEEDED'") == 1


def test_code_is_bound_to_the_requesting_browser_and_expires(world: World) -> None:
    alice = world.sign_up("Alice")
    asker, other = world.client(), world.client()
    asker.post(LOGIN, json={"email": alice.email}, headers=H)
    code = world.code(alice.email)
    problem(other.post(VERIFY, json={"code": code}, headers=H), 400, "TOKEN_INVALID")  # no handle (SEC-L10)
    world.clock.advance(15 * 60 + 1)  # SEC-L6: 15 minutes by the database clock
    problem(asker.post(VERIFY, json={"code": code}, headers=H), 400, "TOKEN_INVALID")
    problem(asker.post(VERIFY, json={"code": "1234"}, headers=H), 400, "VALIDATION_FAILED")


def test_five_wrong_codes_invalidate_the_request(world: World) -> None:
    alice = world.sign_up("Alice")
    c = world.client()
    c.post(LOGIN, json={"email": alice.email}, headers=H)
    code = world.code(alice.email)
    wrong = f"{(int(code) + 1) % 10**8:08d}"
    for _ in range(5):
        problem(c.post(VERIFY, json={"code": wrong}, headers=H), 400, "TOKEN_INVALID")
    assert world.scalar("SELECT max(wrong_attempts) FROM login_request") == 5  # counted although answered 400
    problem(c.post(VERIFY, json={"code": code}, headers=H), 400, "TOKEN_INVALID")  # invalidated (SEC-L8)


def test_wrong_codes_per_address_per_hour_are_limited(world: World) -> None:
    alice = world.sign_up("Alice")
    for _ in range(2):  # two requests × 5 wrong codes = 10 wrong codes for the address within the hour
        c = world.client()
        c.post(LOGIN, json={"email": alice.email}, headers=H)
        for _ in range(5):
            c.post(VERIFY, json={"code": "00000000"}, headers=H)
    c = world.client()
    c.post(LOGIN, json={"email": alice.email}, headers=H)
    problem(c.post(VERIFY, json={"code": world.code(alice.email)}, headers=H), 429, "RATE_LIMITED")


def test_suspended_account_cannot_sign_in(world: World) -> None:
    alice = world.sign_up("Alice")
    c = world.client()
    c.post(LOGIN, json={"email": alice.email}, headers=H)
    code = world.code(alice.email)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (alice.user_id,))
    problem(c.post(VERIFY, json={"code": code}, headers=H), 403, "ACCOUNT_SUSPENDED")
    assert alice.client.get("/api/v1/users/me").status_code == 401  # suspended sessions never resolve


# --- completeSignup -----------------------------------------------------------------------------------------------


def test_signup_creates_the_account_its_ledger_account_and_a_session(world: World) -> None:
    ticket = _ticket(world, "New.Person@Example.ORG")
    c = world.client()
    r = c.post(SIGNUP, json=_signup_body(ticket, display_name="  Zoë  "), headers=H)
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["user"]["email"] == "New.Person@example.org" and data["user"]["display_name"] == "Zoë"
    uid = UUID(data["user"]["user_id"])
    assert world.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,)) == 1
    assert world.scalar("SELECT age_threshold FROM app_user WHERE id = %s", (uid,)) == 18
    assert c.get("/api/v1/auth/session").json()["data"]["csrf_token"] == data["csrf_token"]
    # the same address in another case is the same account (SEC-L3)
    again = world.log_in("new.person@EXAMPLE.org")
    assert again.user_id == uid


def test_signup_ticket_is_single_use_expires_and_needs_the_age_confirmation(world: World) -> None:
    ticket = _ticket(world, "zoe@example.org")
    c = world.client()
    problem(c.post(SIGNUP, json=_signup_body(ticket, age_confirmed=False), headers=H), 400, "VALIDATION_FAILED")
    problem(
        c.post(SIGNUP, json=_signup_body(ticket, display_name="a" + chr(0x202E) + "b"), headers=H),
        400,
        "VALIDATION_FAILED",
    )
    assert c.post(SIGNUP, json=_signup_body(ticket), headers=H).status_code == 201
    problem(world.client().post(SIGNUP, json=_signup_body(ticket), headers=H), 400, "TOKEN_INVALID")
    late = _ticket(world, "late@example.org")
    world.clock.advance(15 * 60 + 1)
    problem(world.client().post(SIGNUP, json=_signup_body(late), headers=H), 400, "TOKEN_INVALID")
    problem(world.client().post(SIGNUP, json=_signup_body("x" * 43), headers=H), 400, "TOKEN_INVALID")


def test_signup_for_an_address_that_got_an_account_meanwhile_is_refused(world: World) -> None:
    first, second = _ticket(world, "twice@example.org"), None
    c2 = world.client()  # a second sign-up flow for the same address, verified before the first completes
    c2.post(LOGIN, json={"email": "twice@example.org"}, headers=H)
    second = c2.post(VERIFY, json={"code": world.code("twice@example.org")}, headers=H).json()["data"]
    assert world.client().post(SIGNUP, json=_signup_body(second["signup_ticket"]), headers=H).status_code == 201
    problem(world.client().post(SIGNUP, json=_signup_body(first), headers=H), 400, "TOKEN_INVALID")


# --- sessions, logout -----------------------------------------------------------------------------------------------


def test_session_endpoints_need_a_session_and_csrf(world: World) -> None:
    anon = world.client()
    problem(anon.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    problem(anon.get("/api/v1/users/me"), 401, "NOT_AUTHENTICATED")
    problem(anon.post("/api/v1/auth/logout", headers=H), 401, "NOT_AUTHENTICATED")
    alice = world.sign_up("Alice")
    problem(alice.client.post("/api/v1/auth/logout", headers=H), 403, "CSRF_FAILED")
    problem(alice.client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": alice.csrf, "Origin": "https://x.y"}),
            403, "CSRF_FAILED")  # fmt: skip
    s = alice.get("/api/v1/auth/session").json()["data"]
    assert s["user"]["user_id"] == str(alice.user_id) and s["session"]["current"] is True
    assert s["session"]["step_up_until"] is not None  # just authenticated by code


def test_logout_revokes_the_session_and_clears_the_cookie(world: World) -> None:
    alice = world.sign_up("Alice")
    token = alice.client.cookies.get("__Host-yb_session")
    r = alice.post("/api/v1/auth/logout", key=False)
    assert r.status_code == 204 and "Max-Age=0" in r.headers["set-cookie"]
    stale = world.client()
    stale.cookies.set("__Host-yb_session", str(token))
    problem(stale.get("/api/v1/users/me"), 401, "NOT_AUTHENTICATED")


def test_get_session_rebinds_a_session_created_outside_the_login_flow(world: World) -> None:
    from tests.support.auth import login  # noqa: PLC0415 - the F test double

    with world.pool.connection() as conn, conn.transaction():
        uid = f.create_user(conn)
    c = world.client()
    login(c, world.pool, uid)
    csrf = c.get("/api/v1/auth/session").json()["data"]["csrf_token"]
    assert c.get("/api/v1/auth/session").json()["data"]["csrf_token"] == csrf  # stable afterwards
    r = c.post("/api/v1/auth/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
    assert r.status_code == 204


# --- step-up ------------------------------------------------------------------------------------------------------


def test_step_up_rotates_the_session_and_unlocks_step_up_operations(world: World) -> None:
    alice = world.sign_up("Alice")
    world.clock.advance(11 * 60)  # SEC-UP1: older than 10 minutes
    key = uuid4()
    address = f.tyap_address()
    r = alice.post("/api/v1/users/me/wallet/addresses", {"address": address}, key=key)
    problem(r, 403, "STEP_UP_REQUIRED")
    assert world.scalar("SELECT count(*) FROM withdrawal_address") == 0  # nothing applied
    old_cookie = alice.client.cookies.get("__Host-yb_session")
    r = alice.post("/api/v1/auth/step-up/email-code", key=False)
    assert r.status_code == 202 and set(r.json()["data"]) == {"expires_at"}
    code = world.code(alice.email, "step_up_code")
    r = alice.post("/api/v1/auth/step-up/email-code/verify", {"code": code}, key=False)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["step_up_until"] and "__Host-yb_session=" in r.headers["set-cookie"]
    assert alice.client.cookies.get("__Host-yb_session") != old_cookie  # SEC-SE5
    stale = world.client()
    stale.cookies.set("__Host-yb_session", str(old_cookie))
    problem(stale.get("/api/v1/users/me"), 401, "NOT_AUTHENTICATED")
    problem(alice.post("/api/v1/users/me/wallet/addresses", {"address": address}, key=key), 403, "CSRF_FAILED")
    alice.csrf = alice.get("/api/v1/auth/session").json()["data"]["csrf_token"]
    r = alice.post("/api/v1/users/me/wallet/addresses", {"address": address}, key=key)  # same key after step-up
    assert r.status_code == 201, r.text
    problem(alice.post("/api/v1/auth/step-up/email-code/verify", {"code": code}, key=False), 400, "TOKEN_INVALID")


def test_step_up_wrong_code_rate_limit_and_optional_idempotency_key(world: World) -> None:
    alice = world.sign_up("Alice")
    key = uuid4()
    first = alice.post("/api/v1/auth/step-up/email-code", key=key)
    replay = alice.post("/api/v1/auth/step-up/email-code", key=key)
    assert first.status_code == replay.status_code == 202 and replay.headers.get("Idempotent-Replayed") == "true"
    assert first.content == replay.content
    with world.pool.connection() as conn:
        assert len(mail.messages(conn, to=alice.email, template="step_up_code")) == 1
    problem(alice.post("/api/v1/auth/step-up/email-code/verify", {"code": "00000000"}, key=False), 400,
            "TOKEN_INVALID")  # fmt: skip
    for _ in range(4):
        assert alice.post("/api/v1/auth/step-up/email-code", key=False).status_code == 202
    r = alice.post("/api/v1/auth/step-up/email-code", key=False)  # 6th within the hour (5/h per session)
    problem(r, 429, "RATE_LIMITED")
    assert r.headers["Retry-After"]
    problem(alice.post("/api/v1/auth/step-up/email-code", key=uuid4()), 429, "RATE_LIMITED")


# --- getMe and staff sessions -----------------------------------------------------------------------------------------


def test_staff_sign_in_by_code_and_get_staff_lifetimes(world: World) -> None:
    staff_email = world.scalar("SELECT email FROM app_user WHERE id = %s", (world.operator,))
    op = world.log_in(staff_email)
    me = op.get("/api/v1/users/me").json()["data"]
    assert me["staff_role"] == "OPERATOR"
    s = op.get("/api/v1/auth/session").json()["data"]["session"]
    assert world.scalar("SELECT is_staff FROM user_session WHERE id = %s", (s["session_id"],)) is True
    problem(op.get("/api/v1/users/me/wallet"), 404, "NOT_FOUND")  # staff are never members (SEC-ST2)
    world.clock.advance(31 * 60)  # staff idle timeout 30 minutes (SEC-SE4)
    problem(op.get("/api/v1/users/me"), 401, "NOT_AUTHENTICATED")


def test_member_session_lasts_beyond_the_staff_idle_timeout(world: World) -> None:
    alice = world.sign_up("Alice")
    world.clock.advance(DAY)
    assert alice.get("/api/v1/users/me").status_code == 200


# --- the development mail sink ----------------------------------------------------------------------------------------


def test_development_mail_sink_is_refused_in_production_and_delivers_codes_elsewhere(world: World,
                                                                                    tmp_path: Path) -> None:  # fmt: skip
    with pytest.raises(ConfigError):
        load_settings({"YAPBET_ENVIRONMENT": "production", "YAPBET_OUTBOX_SINK": "file",
                       "YAPBET_OUTBOX_SINK_DIR": str(tmp_path)})  # fmt: skip
    with pytest.raises(ValueError, match="not available in production"):
        make_sink("file", tmp_path, production=True)
    assert make_sink("log", tmp_path, production=False).name == "log"
    c = world.client()
    c.post(LOGIN, json={"email": "sink@example.org"}, headers=H)
    sink = make_sink("file", tmp_path, production=world.settings.is_production)
    assert isinstance(sink, FileSink)
    assert outbox.dispatch_once(world.pool, sink, lease_seconds=60) >= 1
    code = mail.latest_file_code(tmp_path, to="sink@example.org")
    assert code == world.code("sink@example.org")
    assert json.loads((tmp_path / "outbox.jsonl").read_text().splitlines()[-1])["template"] == "signup_code"


def test_codes_never_reach_the_logs(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    c = world.client()
    c.post(LOGIN, json={"email": "quiet@example.org"}, headers=H)
    code = world.code("quiet@example.org")
    c.post(VERIFY, json={"code": code}, headers=H)
    assert code not in caplog.text
    assert world.scalar("SELECT count(*) FROM audit_event WHERE details::text LIKE %s", (f"%{code}%",)) == 0


def test_member_helper_sanity(world: World) -> None:
    m: Member = world.sign_up("Helper")
    assert m.get("/api/v1/auth/session").json()["data"]["csrf_token"] == m.csrf
