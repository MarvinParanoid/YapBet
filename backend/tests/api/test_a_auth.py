"""Stream A (M1.5): email link login, sessions (list, revoke, log out everywhere), session fixation (D-5), device label
(D-4), request context in audit events, enumeration and timing, link and code rate limits — on PostgreSQL 18 through
the API (auth §3.1, §4.1, §6.2, §8.3; T-SEC-01…08, 16, 28, 45, 54)."""

from __future__ import annotations

import hashlib
import logging
import statistics
import time
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from tests.identity.a_support import (
    CHROME_ANDROID,
    FIREFOX_LINUX,
    audit_rows,
    link_token,
    messages,
    refresh_csrf,
    start_login,
)
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import ORIGIN, Member, World, problem
from tests.support.webauthn import b64url_decode
from yapbet.api.app import create_app
from yapbet.config import load_settings

pytestmark = pytest.mark.db

PREVIEW = "/api/v1/auth/login-links/preview"
CONSUME = "/api/v1/auth/login-links/consume"
VERIFY = "/api/v1/auth/login-requests/verify"
SESSIONS = "/api/v1/auth/sessions"
H = {"Origin": ORIGIN}


def _consume(client: TestClient, token: str, **headers: str) -> Any:
    return client.post(CONSUME, json={"token": token}, headers={**H, **headers})


def _member_from(client: TestClient, r: Any, email: str) -> Member:
    data = r.json()["data"]["session"]
    return Member(client, UUID(data["user"]["user_id"]), email, data["csrf_token"])


# --- T-SEC-01 / T-SEC-05: the link is stored hashed, previewed without consumption, single use, 15 minutes --------------


def test_t_sec_01_link_token_and_code_are_stored_only_as_hashes_and_used_once(world: World) -> None:
    m = world.sign_up("Ann")
    browser = world.client()
    start_login(world, browser, m.email)
    token = link_token(world, m.email)
    code = world.code(m.email, "login_code")
    row = world.scalar("SELECT row_to_json(r)::text FROM login_request r WHERE purpose = 'LOGIN'")
    assert token not in row and code not in row
    assert world.scalar("SELECT count(*) FROM login_request WHERE token_hash = %s",
                        (hashlib.sha256(b64url_decode(token)).digest(),)) == 1  # fmt: skip
    # a second outstanding request of the same address is consumed by the link login (SEC-L7)
    other = world.client()
    start_login(world, other, m.email)
    r = _consume(browser, token)
    assert r.status_code == 200 and r.json()["data"]["status"] == "SIGNED_IN", r.text
    assert world.scalar("""SELECT count(*) FROM login_request WHERE user_id = %s AND purpose = 'LOGIN'
                             AND consumed_at IS NULL""", (m.user_id,)) == 0  # fmt: skip
    problem(_consume(world.client(), token), 400, "TOKEN_INVALID")  # single use
    problem(other.post(VERIFY, json={"code": world.code(m.email, "login_code")}, headers=H), 400, "TOKEN_INVALID")


def test_t_sec_05_preview_consumes_nothing_and_shows_the_masked_account(world: World) -> None:
    m = world.sign_up("Ann", email=f"ann.{uuid4().hex[:6]}@example.org")
    start_login(world, world.client(), m.email)
    token = link_token(world, m.email)
    for _ in range(2):
        r = world.client().post(PREVIEW, json={"token": token}, headers=H)
        assert r.status_code == 200, r.text
        assert r.json()["data"]["email_masked"] == f"a***@{m.email.split('@')[1]}"
        assert r.json()["data"]["purpose"] == "LOGIN"
    assert world.scalar("SELECT count(*) FROM login_request WHERE consumed_at IS NULL AND purpose = 'LOGIN'") == 1
    # no route serves GET for the link API; the SPA page /auth/verify is static (no state change on GET)
    assert world.client().get(CONSUME).status_code in {404, 405}
    unknown = world.client().post(PREVIEW, json={"token": "A" * 43}, headers=H)
    problem(unknown, 400, "TOKEN_INVALID")
    assert _consume(world.client(), token).status_code == 200


def test_link_sign_up_for_an_unknown_address_returns_a_ticket(world: World) -> None:
    email = f"{uuid4().hex[:8]}@example.org"
    start_login(world, world.client(), email)
    assert messages(world, email)[-1]["template"] == "signup_code"
    token = link_token(world, email)
    assert world.client().post(PREVIEW, json={"token": token}, headers=H).json()["data"]["purpose"] == "SIGNUP"
    r = _consume(world.client(), token)
    assert (
        r.status_code == 200 and r.json()["data"]["status"] == "SIGNUP_REQUIRED" and r.json()["data"]["email"] == email
    )


def test_link_expires_after_fifteen_minutes_by_the_database_clock(world: World) -> None:
    m = world.sign_up()
    start_login(world, world.client(), m.email)
    token = link_token(world, m.email)
    world.clock.advance(15 * 60 + 1)
    problem(world.client().post(PREVIEW, json={"token": token}, headers=H), 400, "TOKEN_INVALID")
    problem(_consume(world.client(), token), 400, "TOKEN_INVALID")


def test_suspended_account_link_gives_account_suspended(world: World) -> None:
    m = world.sign_up()
    start_login(world, world.client(), m.email)
    token = link_token(world, m.email)
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (m.user_id,))
    problem(_consume(world.client(), token), 403, "ACCOUNT_SUSPENDED")


# --- T-SEC-06: cross-device link vs browser-bound code -----------------------------------------------------------------


def test_t_sec_06_link_works_cross_device_and_labels_the_session(world: World) -> None:
    m = world.sign_up()
    laptop = world.client()
    start_login(world, laptop, m.email)
    token = link_token(world, m.email)
    phone = TestClient(world.app, base_url=ORIGIN, headers={"User-Agent": CHROME_ANDROID})
    problem(phone.post(VERIFY, json={"code": world.code(m.email, "login_code")}, headers=H), 400, "TOKEN_INVALID")
    r = _consume(phone, token)
    assert r.status_code == 200, r.text
    label = r.json()["data"]["session"]["session"]["device_label"]
    assert label == "Chrome on Android · signed in by email link on another device"
    sid = r.json()["data"]["session"]["session"]["session_id"]
    assert world.scalar("SELECT link_other_device FROM user_session WHERE id = %s", (sid,)) is True
    notices = messages(world, m.email, "login_other_device")
    assert len(notices) == 1 and notices[0]["device"] == "Chrome on Android"
    assert audit_rows(world, "LOGIN_SUCCEEDED")[-1]["details"] == {"method": "EMAIL_LINK", "other_device": "true"}
    # the same browser that asked: no label, no cross-device notice
    start_login(world, laptop, m.email)
    r = _consume(laptop, link_token(world, m.email))
    assert r.status_code == 200 and "another device" not in r.json()["data"]["session"]["session"].get(
        "device_label", ""
    )
    assert world.scalar("SELECT link_other_device FROM user_session WHERE id = %s",
                        (r.json()["data"]["session"]["session"]["session_id"],)) is False  # fmt: skip
    assert len(messages(world, m.email, "login_other_device")) == 1


# --- T-SEC-45: session fixation (defect D-5) ---------------------------------------------------------------------------


def test_t_sec_45_a_presented_session_is_revoked_at_every_login(world: World) -> None:
    attacker = world.sign_up("Mallory")
    victim = world.sign_up("Victim")
    planted = attacker.client.cookies.get("__Host-yb_session")
    assert planted
    for path in ("code", "link"):
        browser = world.client()
        browser.cookies.set("__Host-yb_session", planted)
        assert browser.get("/api/v1/auth/session").status_code == 200  # the planted session is live
        start_login(world, browser, victim.email)
        if path == "code":
            r = browser.post(VERIFY, json={"code": world.code(victim.email, "login_code")}, headers=H)
        else:
            r = _consume(browser, link_token(world, victim.email))
        assert r.status_code == 200, r.text
        new = r.cookies.get("__Host-yb_session")
        assert new and new != planted
        stale = world.client()
        stale.cookies.set("__Host-yb_session", planted)
        problem(stale.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
        assert world.scalar("SELECT revoked_reason FROM user_session WHERE user_id = %s ORDER BY created_at LIMIT 1",
                            (attacker.user_id,)) == "REPLACED_AT_LOGIN"  # fmt: skip
        planted_session = world.sign_up("Mallory again")
        planted = planted_session.client.cookies.get("__Host-yb_session")
        attacker = planted_session


def test_t_sec_45_sign_up_revokes_a_presented_session(world: World) -> None:
    other = world.sign_up()
    planted = other.client.cookies.get("__Host-yb_session")
    browser = world.client()
    browser.cookies.set("__Host-yb_session", planted)
    email = f"{uuid4().hex[:8]}@example.org"
    start_login(world, browser, email)
    r = browser.post(VERIFY, json={"code": world.code(email)}, headers=H)
    r = browser.post("/api/v1/auth/signup", headers=H, json={
        "signup_ticket": r.json()["data"]["signup_ticket"], "display_name": "New", "locale": "en",
        "age_confirmed": True, "terms_version": "2026-12"})  # fmt: skip
    assert r.status_code == 201, r.text
    problem(other.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")


def test_signup_must_accept_the_configured_terms_version(world: World) -> None:
    email = f"{uuid4().hex[:8]}@example.org"
    c = world.client()
    start_login(world, c, email)
    ticket = c.post(VERIFY, json={"code": world.code(email)}, headers=H).json()["data"]["signup_ticket"]
    body = {"signup_ticket": ticket, "display_name": "N", "locale": "en", "age_confirmed": True,
            "terms_version": "2025-01"}  # fmt: skip
    problem(c.post("/api/v1/auth/signup", json=body, headers=H), 400, "VALIDATION_FAILED")
    assert c.post("/api/v1/auth/signup", json=body | {"terms_version": "2026-12"}, headers=H).status_code == 201


# --- D-4 device label, SEC-L14 new-device notice, SEC-AL1 request context ----------------------------------------------


def test_d4_sessions_carry_a_coarse_device_label_and_new_device_classes_are_notified(world: World) -> None:
    m = world.sign_up()
    ff = TestClient(world.app, base_url=ORIGIN, headers={"User-Agent": FIREFOX_LINUX})
    start_login(world, ff, m.email)
    r = ff.post(VERIFY, json={"code": world.code(m.email, "login_code")}, headers=H)
    assert r.status_code == 200
    session = r.json()["data"]["session"]["session"]
    assert session["device_label"] == "Firefox on Linux"
    assert world.scalar("SELECT user_agent_summary FROM user_session WHERE id = %s",
                        (session["session_id"],)) == "Firefox on Linux"  # fmt: skip
    assert FIREFOX_LINUX not in str(world.scalar("SELECT array_agg(user_agent_summary)::text FROM user_session"))
    assert [n["device"] for n in messages(world, m.email, "login_new_device")] == ["Firefox on Linux"]
    start_login(world, ff, m.email)  # the same device class again: no second notice
    ff.post(VERIFY, json={"code": world.code(m.email, "login_code")}, headers=H)
    assert len(messages(world, m.email, "login_new_device")) == 1


def test_audit_events_carry_the_request_id_ip_hash_and_device_label(world: World) -> None:
    m = world.sign_up()
    c = TestClient(world.app, base_url=ORIGIN, headers={"User-Agent": FIREFOX_LINUX})
    start_login(world, c, m.email)
    rid = str(uuid4())
    r = c.post(VERIFY, json={"code": world.code(m.email, "login_code")}, headers={**H, "X-Request-Id": rid})
    assert r.status_code == 200 and r.headers["X-Request-Id"] == rid
    row = audit_rows(world, "LOGIN_SUCCEEDED")[-1]
    assert str(row["request_id"]) == rid and row["user_agent_summary"] == "Firefox on Linux"
    assert row["ip_hash"] is not None and len(bytes(row["ip_hash"])) == 16
    assert world.scalar("SELECT ip_hash FROM user_session WHERE id = %s",
                        (r.json()["data"]["session"]["session"]["session_id"],)) == row["ip_hash"]  # fmt: skip
    assert world.scalar("SELECT count(*) FROM ip_hash_key WHERE key IS NOT NULL") == 1
    from yapbet.audit.events import verify  # noqa: PLC0415

    with world.pool.connection() as conn:
        assert verify(conn) is None  # the chain verifies with the new columns filled


# --- T-SEC-07 / T-SEC-08: session list, revoke, log out everywhere -----------------------------------------------------


def test_t_sec_08_list_revoke_and_log_out_everywhere(world: World) -> None:
    m = world.sign_up()
    second = world.log_in(m.email)
    third = world.log_in(m.email)
    r = m.get(SESSIONS, limit=2)
    assert r.status_code == 200, r.text
    first_page = r.json()
    assert len(first_page["data"]) == 2 and first_page["next_cursor"]
    rest = m.get(SESSIONS, limit=2, cursor=first_page["next_cursor"]).json()
    listed = first_page["data"] + rest["data"]
    assert len(listed) == 3 and rest["next_cursor"] is None
    assert [s["current"] for s in listed].count(True) == 1
    assert all(s["device_label"] == "HTTP client" for s in listed)
    second_id = second.client.get("/api/v1/auth/session").json()["data"]["session"]["session_id"]
    r = m.client.delete(f"{SESSIONS}/{second_id}", headers=m.headers())
    assert r.status_code == 204, r.text
    problem(second.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    problem(m.client.delete(f"{SESSIONS}/{second_id}", headers=m.headers()), 404, "NOT_FOUND")  # already revoked
    other = world.sign_up()
    other_sid = other.client.get("/api/v1/auth/session").json()["data"]["session"]["session_id"]
    problem(m.client.delete(f"{SESSIONS}/{other_sid}", headers=m.headers()), 404, "NOT_FOUND")  # not the caller's
    assert other.client.get("/api/v1/auth/session").status_code == 200
    problem(m.client.delete(f"{SESSIONS}/{second_id}", headers={"Origin": ORIGIN}), 403, "CSRF_FAILED")
    r = m.client.post(f"{SESSIONS}/revoke-all", headers=m.headers(key=uuid4()))
    assert r.status_code == 204 and "Max-Age=0" in r.headers["set-cookie"]
    problem(third.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    problem(m.client.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    assert world.scalar("SELECT count(*) FROM user_session WHERE user_id = %s AND revoked_at IS NULL",
                        (m.user_id,)) == 0  # fmt: skip
    assert len(audit_rows(world, "SESSION_REVOKED")) == 1 and len(audit_rows(world, "LOGOUT_EVERYWHERE")) == 1


def test_logout_is_audited_and_the_old_token_is_unknown(world: World) -> None:
    m = world.sign_up()
    token = m.client.cookies.get("__Host-yb_session")
    assert m.post("/api/v1/auth/logout", key=False).status_code == 204
    c = world.client()
    c.cookies.set("__Host-yb_session", token)
    problem(c.get("/api/v1/auth/session"), 401, "NOT_AUTHENTICATED")
    assert audit_rows(world, "LOGOUT")[-1]["actor_id"] == m.user_id


def test_t_sec_07_rotation_on_email_step_up_keeps_the_device_label(world: World) -> None:
    m = world.sign_up()
    before = m.client.cookies.get("__Host-yb_session")
    world.step_up(m)
    assert m.client.cookies.get("__Host-yb_session") != before
    rows = m.get(SESSIONS).json()["data"]
    assert len(rows) == 1 and rows[0]["device_label"] == "HTTP client" and rows[0]["step_up_until"]


# --- T-SEC-02 / T-SEC-03: enumeration and timing -----------------------------------------------------------------------


def _shape(r: Any) -> tuple[int, str, str]:
    cookie = r.headers["set-cookie"]
    attrs = sorted(p.strip().split("=")[0].lower() for p in cookie.split(";")[1:])
    return r.status_code, ",".join(sorted(r.json()["data"])), ",".join(attrs)


def test_t_sec_02_known_unknown_and_suspended_addresses_answer_identically(world: World) -> None:
    known = world.sign_up()
    suspended = world.sign_up()
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (suspended.user_id,))
    shapes = {_shape(start_login(world, world.client(), e)) for e in
              (known.email, suspended.email, f"{uuid4().hex[:8]}@example.org")}  # fmt: skip
    assert len(shapes) == 1
    # link preview: unknown and used tokens answer the same problem
    start_login(world, world.client(), known.email)
    token = link_token(world, known.email)
    assert _consume(world.client(), token).status_code == 200
    a = world.client().post(PREVIEW, json={"token": token}, headers=H).json()
    b = world.client().post(PREVIEW, json={"token": "B" * 43}, headers=H).json()
    assert {k: v for k, v in a.items() if k not in ("request_id", "server_time", "instance")} == {
        k: v for k, v in b.items() if k not in ("request_id", "server_time", "instance")
    }


def test_t_sec_03_login_request_timing_report(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    """Report only (as T-PRV-06): the handler writes the outbox on every branch, so known and unknown addresses take
    the same path; the paired p50s are printed for the M1.5 report."""
    known = [world.sign_up(f"K{i}").email for i in range(5)]  # 5 + 10 requests stay under 20/h per IP
    unknown = [f"{uuid4().hex[:8]}@example.org" for _ in range(5)]
    times: dict[str, list[float]] = {"known": [], "unknown": []}
    for k, u in zip(known, unknown, strict=True):
        for label, email in (("known", k), ("unknown", u)):
            t0 = time.perf_counter()
            start_login(world, world.client(), email)
            times[label].append(time.perf_counter() - t0)
    for email in known + unknown:
        assert len(messages(world, email)) >= 1  # the outbox is written in every branch
    p50 = {k: statistics.median(v) * 1000 for k, v in times.items()}
    with capsys.disabled():
        print(f"\nT-SEC-03 login request p50 ms: known={p50['known']:.2f} unknown={p50['unknown']:.2f}")


# --- T-SEC-04 / T-SEC-54 / T-SEC-16: limits ----------------------------------------------------------------------------


def test_t_sec_04_wrong_codes_per_ip_are_limited_across_addresses(world: World) -> None:
    members = [world.sign_up(f"M{i}") for i in range(7)]
    wrong = 0
    for m in members[:6]:
        c = world.client()
        start_login(world, c, m.email)
        good = world.code(m.email, "login_code")
        for _ in range(5):
            r = c.post(VERIFY, json={"code": f"{(int(good) + 1) % 10**8:08d}"}, headers=H)
            problem(r, 400, "TOKEN_INVALID")
            wrong += 1
    assert wrong == 30
    c = world.client()
    start_login(world, c, members[6].email)
    r = c.post(VERIFY, json={"code": world.code(members[6].email, "login_code")}, headers=H)
    body = problem(r, 429, "RATE_LIMITED")
    assert int(r.headers["Retry-After"]) > 0 and "ip" not in str(body.get("params", {})).lower()
    assert len(audit_rows(world, "LOGIN_CODE_FAILURES")) == 6  # aggregated: one per address and hour


def test_t_sec_54_link_preview_and_consume_share_thirty_per_ip_per_hour(world: World) -> None:
    c = world.client()
    for i in range(30):
        r = c.post(PREVIEW if i % 2 else CONSUME, json={"token": "C" * 43}, headers=H)
        problem(r, 400, "TOKEN_INVALID")  # unknown tokens are counted too (committed before the error)
    spoofed = c.post(PREVIEW, json={"token": "C" * 43}, headers={**H, "X-Forwarded-For": "203.0.113.9"})
    body = problem(spoofed, 429, "RATE_LIMITED")  # a client-chosen X-Forwarded-For never changes the key
    assert set(body["params"]) == {"retry_after_seconds"} and int(spoofed.headers["Retry-After"]) > 0
    world.clock.advance(3601)
    problem(c.post(PREVIEW, json={"token": "C" * 43}, headers=H), 400, "TOKEN_INVALID")


def test_rate_limits_come_from_the_configured_catalogue(world: World, db: Any) -> None:
    settings = load_settings(db.env(YAPBET_RATE_LIMITS="link.ip_hour=2/3600"))
    c = TestClient(create_app(settings, pool=world.pool), base_url=ORIGIN)
    for _ in range(2):
        problem(c.post(PREVIEW, json={"token": "D" * 43}, headers=H), 400, "TOKEN_INVALID")
    problem(c.post(PREVIEW, json={"token": "D" * 43}, headers=H), 429, "RATE_LIMITED")


def test_t_sec_16_per_ip_limit_is_exact_across_two_api_workers(world: World, db: Any) -> None:
    """Two API workers' apps (separate connection pools) share the PostgreSQL counters: the 20/h per-IP limit of login
    requests holds exactly across both."""
    from yapbet.db.pool import open_pool  # noqa: PLC0415

    pool2 = open_pool(db.target("app"), max_size=4, wait=True)
    try:
        clients = [TestClient(world.app, base_url=ORIGIN), TestClient(create_app(world.settings, pool=pool2),
                                                                      base_url=ORIGIN)]  # fmt: skip
        for i in range(20):
            r = clients[i % 2].post("/api/v1/auth/login-requests", json={"email": f"w{i}-{uuid4().hex[:6]}@ex.org"},
                                    headers=H)  # fmt: skip
            assert r.status_code == 202, r.text
        for c in clients:
            problem(c.post("/api/v1/auth/login-requests", json={"email": f"{uuid4().hex[:6]}@ex.org"}, headers=H),
                    429, "RATE_LIMITED")  # fmt: skip
        assert world.scalar("SELECT max(count) FROM rate_counter WHERE key LIKE 'login:ip-h:%%'") == 20
    finally:
        pool2.close()


# --- T-SEC-28: no code, link token or session token in the logs ---------------------------------------------------------


def test_t_sec_28_link_flow_secrets_never_reach_the_logs(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    m = world.sign_up()
    c = world.client()
    start_login(world, c, m.email)
    token = link_token(world, m.email)
    code = world.code(m.email, "login_code")
    c.post(PREVIEW, json={"token": token}, headers=H)
    r = _consume(c, token)
    session = c.cookies.get("__Host-yb_session")
    assert r.status_code == 200 and session
    text = caplog.text
    for secret in (token, code, session, m.email):
        assert secret not in text
    assert world.scalar("SELECT count(*) FROM audit_event WHERE details::text LIKE %s OR details::text LIKE %s",
                        (f"%{token}%", f"%{code}%")) == 0  # fmt: skip


def test_member_helper_still_works_after_rotations(world: World) -> None:
    m = world.sign_up()
    world.step_up(m)
    refresh_csrf(m)
    assert m.get("/api/v1/users/me").status_code == 200


# --- T-SEC-12 (A's operations), T-SEC-13/14 (API part) ------------------------------------------------------------------

A_WRITES = [
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/sessions/revoke-all"),
    ("DELETE", f"/api/v1/auth/sessions/{uuid4()}"),
    ("POST", "/api/v1/auth/step-up/email-code"),
    ("POST", "/api/v1/auth/passkeys/registration/begin"),
    ("POST", "/api/v1/auth/passkeys/registration/finish"),
    ("DELETE", f"/api/v1/auth/passkeys/{uuid4()}"),
    ("PATCH", "/api/v1/users/me"),
    ("POST", "/api/v1/users/me/email-change"),
    ("POST", "/api/v1/users/me/email-change/confirm"),
    ("DELETE", "/api/v1/users/me/email-change"),
]


@pytest.mark.parametrize(("method", "path"), A_WRITES)
def test_t_sec_12_session_writes_need_csrf_and_the_app_origin(world: World, method: str, path: str) -> None:
    m = world.sign_up()
    good = m.headers(uuid4())
    for headers in ({k: v for k, v in good.items() if k != "X-CSRF-Token"},
                    {**good, "X-CSRF-Token": "A" * 43},
                    {**good, "Origin": "https://evil.test"}):  # fmt: skip
        r = m.client.request(method, path, json={}, headers=headers)
        problem(r, 403, "CSRF_FAILED")
    if path != "/api/v1/auth/logout":  # OpenAPI documents no 415 for logout (hand-off finding)
        r = m.client.request(method, path, content=b"a=1",
                             headers={**good, "Content-Type": "application/x-www-form-urlencoded"})  # fmt: skip
        assert r.status_code in {403, 415}, r.text
    assert world.scalar("SELECT count(*) FROM user_session WHERE user_id = %s AND revoked_at IS NULL",
                        (m.user_id,)) == 1  # nothing applied  # fmt: skip


@pytest.mark.parametrize("path", ["/api/v1/auth/login-requests", PREVIEW, CONSUME,
                                  "/api/v1/auth/passkeys/authentication/begin",
                                  "/api/v1/auth/passkeys/authentication/finish"])  # fmt: skip
def test_t_sec_12_public_auth_writes_need_the_app_origin(world: World, path: str) -> None:
    problem(world.client().post(path, json={}, headers={"Origin": "https://evil.test"}), 403, "CSRF_FAILED")


def test_t_sec_13_14_api_headers_and_user_text_returned_verbatim(world: World) -> None:
    m = world.sign_up()
    name = "<script>alert(1)</script>"
    r = m.client.patch("/api/v1/users/me", json={"display_name": name}, headers=m.headers(uuid4()))
    assert r.status_code == 200 and r.json()["data"]["display_name"] == name
    assert r.headers["content-type"].startswith("application/json")
    assert "no-store" in r.headers.get("cache-control", "")
    for bad in ("a\u202eb", "a\u2066b", "a\x07b"):
        problem(m.client.patch("/api/v1/users/me", json={"display_name": bad}, headers=m.headers(uuid4())), 400,
                "VALIDATION_FAILED")  # fmt: skip
