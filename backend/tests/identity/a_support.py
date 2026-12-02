"""Stream A test helpers (M1.5): link tokens from the development mail sink, staff sessions, a production-mode app,
passkey ceremonies with the software authenticator (``tests/support/webauthn.py``), audit lookups."""

from __future__ import annotations

import dataclasses
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI

from tests.identity.flows import ORIGIN, Member, World
from tests.support import mail
from tests.support.webauthn import SoftwareAuthenticator, b64url_decode
from yapbet.api.app import create_app
from yapbet.config import Environment
from yapbet.db.tx import transaction
from yapbet.identity import admin_commands, staff

FIREFOX_LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0"
CHROME_ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Mobile"
PK = "/api/v1/auth/passkeys"


def messages(world: World, email: str, template: str | None = None) -> list[dict[str, Any]]:
    with world.pool.connection() as conn:
        return mail.messages(conn, to=email, template=template)


def link_token(world: World, email: str) -> str:
    """The token of the newest emailed sign-in link to ``email`` (from the URL fragment ``#t=``)."""
    found = [m for m in messages(world, email) if "link" in m]
    assert found, f"no link email to {email}"
    link = str(found[-1]["link"])
    assert link.startswith(f"{ORIGIN}/auth/verify#t="), link
    return link.split("#t=", 1)[1]


def start_login(world: World, client: Any, email: str, **headers: str) -> httpx.Response:
    r: httpx.Response = client.post("/api/v1/auth/login-requests", json={"email": email},
                                    headers={"Origin": ORIGIN, **headers})  # fmt: skip
    assert r.status_code == 202, r.text
    return r


def refresh_csrf(m: Member) -> None:
    s = m.client.get("/api/v1/auth/session")
    assert s.status_code == 200, s.text
    m.csrf = s.json()["data"]["csrf_token"]


def staff_member(world: World, role: str = "OPERATOR") -> Member:
    email = f"{role.lower()}-{uuid4().hex[:6]}@staff.example.org"
    with transaction(world.pool, strict_lock_order=True) as tx:
        staff.create_staff(tx, email=email, display_name=role.title(), role=role, granted_by=world.operator)
    return world.log_in(email)


def enrolment_code(world: World, staff_user: UUID, *, recovery_ticket: str | None = None) -> str:
    out = admin_commands.staff_passkey_enrolment(world.pool, world.settings, operator=world.operator,
                                                 staff_user=staff_user, recovery_ticket=recovery_ticket)  # fmt: skip
    return str(out["enrolment_code"])


def production_app(world: World) -> FastAPI:
    settings = dataclasses.replace(world.settings, environment=Environment.PRODUCTION)
    return create_app(settings, pool=world.pool)


def audit_rows(world: World, action: str) -> list[dict[str, Any]]:
    with world.pool.connection() as conn:
        rows = conn.execute(
            """SELECT actor_kind, actor_id, target_type, target_id, details, request_id, ip_hash, user_agent_summary,
                      reason, case_id
                 FROM audit_event WHERE action = %s ORDER BY seq""",
            (action,),
        ).fetchall()
    names = ["actor_kind", "actor_id", "target_type", "target_id", "details", "request_id", "ip_hash",
             "user_agent_summary", "reason", "case_id"]  # fmt: skip
    return [dict(zip(names, r, strict=True)) for r in rows]


# --- passkey ceremonies ------------------------------------------------------------------------------------------


def authenticator(world: World, **kw: Any) -> SoftwareAuthenticator:
    return SoftwareAuthenticator(rp_id=world.settings.webauthn_rp_id, origin=world.settings.webauthn_origin, **kw)


def begin_registration(m: Member, **headers: str) -> httpx.Response:
    return m.post(f"{PK}/registration/begin", None, key=False, **headers)


def register(m: Member, a: SoftwareAuthenticator, *, name: str = "Laptop", headers: dict[str, str] | None = None,
             **reg: Any) -> httpx.Response:  # fmt: skip
    """Both registration steps; on success the member's CSRF token follows the rotated session."""
    r = begin_registration(m, **(headers or {}))
    assert r.status_code == 200, r.text
    options = r.json()["data"]
    pk = options["public_key"]
    cred = a.register(challenge=b64url_decode(pk["challenge"]), user_handle=b64url_decode(pk["user"]["id"]), **reg)
    out = m.post(f"{PK}/registration/finish", {"ceremony_id": options["ceremony_id"], "credential": cred, "name": name})
    if out.status_code == 201:
        refresh_csrf(m)
    return out


def begin_login(client: Any) -> dict[str, Any]:
    r = client.post(f"{PK}/authentication/begin", json={"purpose": "LOGIN"}, headers={"Origin": ORIGIN})
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def finish(client: Any, ceremony_id: str, assertion: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    return client.post(f"{PK}/authentication/finish", json={"ceremony_id": ceremony_id, "credential": assertion},
                       headers=headers or {"Origin": ORIGIN})  # fmt: skip


def begin_step_up(m: Member) -> dict[str, Any]:
    r = m.post(f"{PK}/authentication/begin", {"purpose": "STEP_UP"}, key=False)
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def passkey_step_up(m: Member, a: SoftwareAuthenticator, **assert_kw: Any) -> httpx.Response:
    options = begin_step_up(m)
    assertion = a.assert_(challenge=b64url_decode(options["public_key"]["challenge"]), **assert_kw)
    r: httpx.Response = finish(m.client, options["ceremony_id"], assertion, m.headers())
    if r.status_code == 200:
        refresh_csrf(m)
    return r
