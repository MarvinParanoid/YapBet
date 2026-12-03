"""Passkeys — optional login and step-up for members, step-up for staff (auth SEC-PK1–PK7, SEC-UP2, SEC-ST3; M1.5
DEC-1/DEC-4). WebAuthn parsing and verification are **py_webauthn only** (SEC-AU5); nothing here does cryptography.

Passkeys authenticate to YapBet only: they never sign, authorize or derive a YapChain transaction, a log entry or a
receipt (SEC-PK7); no key of any kind is derived from them.

* RP ID = the exact application host, expected origin = the exact application origin (SEC-PK2, ``Settings``).
* Challenges: 32 random bytes, 5 minutes, single use (``webauthn_challenge``; consumed by one atomic ``UPDATE … WHERE
  consumed_at IS NULL AND expires_at > yb_now()``, so a replay or a parallel second finish fails — T-CONC-41).
  ``REGISTER`` and ``STEP_UP`` challenges are bound to the session that began them (0008 f); ``AUTHENTICATE`` (login)
  ones to nobody (discoverable credentials, username-less).
* Registration (``beginPasskeyRegistration`` / ``finishPasskeyRegistration``): recent authentication (checked by the
  API), ``attestation: "none"``, ``residentKey: "preferred"``, ``userVerification: "preferred"`` (members) /
  ``"required"`` (staff, plus the DEC-4 enrolment code — ``identity.staff_passkeys``), ``excludeCredentials``, at most
  10 passkeys and 10 registrations a day, a random 64-byte user handle per account. Success rotates the session
  (SEC-SE5), audits ``PASSKEY_ADDED`` (staff: ``STAFF_PASSKEY_ENROLLED``) and mails a notice.
* Authentication (``beginPasskeyAuthentication`` / ``finishPasskeyAuthentication``): ``LOGIN`` creates a session
  (members only — a staff login is email **and** passkey, SEC-ST3, so a staff passkey is used as the second step,
  ``STEP_UP``); ``STEP_UP`` needs the session's own challenge and one of the session user's credentials (another
  user's credential fails — ownership) and rotates the session with ``auth_method = PASSKEY``, which is what the
  production staff step-up requires. Staff assertions must carry user verification.
* Sign count (SEC-PK5): a non-increasing non-zero counter is a security event (audit ``PASSKEY_SIGN_COUNT_REGRESSION``
  and an email) but does not block (synced passkeys report 0). py_webauthn's own counter check is therefore given
  the count 0 and the comparison is made here; the stored count never decreases.
* Failures that consume a challenge are committed (verdict ``FAILED``) before the API answers
  ``PASSKEY_VERIFICATION_FAILED``.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid7

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    CredentialDeviceType,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import NotFound
from yapbet.identity.ip_hashing import NO_CONTEXT, RequestContext
from yapbet.identity.login import Verified, account_state, actor_kind, sign_in
from yapbet.identity.refusals import PasskeyVerificationFailed
from yapbet.identity.sessions import AuthMethod, NewSession, Principal, rotate
from yapbet.identity.users import ts
from yapbet.notifications import outbox
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.idempotency import CommitThenRefuse
from yapbet.platform.limits import DEFAULTS, RateLimits

CHALLENGE_TTL = timedelta(minutes=5)
MAX_PASSKEYS = 10
RP_NAME = "YapBet"
DEFAULT_NAME = "Passkey"
_TIMEOUT_MS = 300_000


def _too_many() -> ProblemError:
    return validation_failed([{"pointer": "", "code": "TOO_MANY", "message": "at most 10 passkeys (SEC-PK6)"}])


@dataclass(frozen=True, slots=True)
class RelyingParty:
    rp_id: str
    origin: str


def _ceremony(tx: Tx, *, user_id: UUID | None, purpose: str, session_id: UUID | None) -> tuple[UUID, bytes, datetime]:
    cid, challenge = uuid7(), secrets.token_bytes(32)
    row = tx.execute(
        """INSERT INTO webauthn_challenge (id, user_id, challenge, purpose, created_at, expires_at, session_id)
           SELECT %s, %s, %s, %s, n, n + %s, %s FROM (SELECT yb_now() AS n) AS now RETURNING expires_at""",
        (cid, user_id, challenge, purpose, CHALLENGE_TTL, session_id),
    ).fetchone()
    assert row is not None
    return cid, challenge, row[0]


def _options(cid: UUID, options: Any, expires_at: datetime) -> dict[str, Any]:
    return {"ceremony_id": str(cid), "public_key": json.loads(options_to_json(options)), "expires_at": ts(expires_at)}


def _credential_ids(tx: Tx, user_id: UUID) -> list[bytes]:
    rows = tx.execute("SELECT credential_id FROM passkey_credential WHERE user_id = %s", (user_id,)).fetchall()
    return [bytes(r[0]) for r in rows]


def _user_handle(tx: Tx, user_id: UUID) -> bytes:
    """SEC-PK3: a random 64-byte handle per account (never the user id or the address), created on first use."""
    tx.execute(
        "UPDATE app_user SET webauthn_user_handle = %s WHERE id = %s AND webauthn_user_handle IS NULL",
        (secrets.token_bytes(64), user_id),
    )
    row = tx.execute("SELECT webauthn_user_handle FROM app_user WHERE id = %s", (user_id,)).fetchone()
    assert row is not None and row[0] is not None
    return bytes(row[0])


# --- registration -----------------------------------------------------------------------------------------------


def begin_registration(
    tx: Tx, principal: Principal, rp: RelyingParty, *, rate_limits: RateLimits = DEFAULTS
) -> dict[str, Any]:
    """``beginPasskeyRegistration`` (recent authentication and, for staff, the enrolment code checked by the caller)."""
    limits.consume(tx, [rate_limits.limit("passkey_register.user_day", f"passkey-register:user:{principal.user_id}")])
    existing = _credential_ids(tx, principal.user_id)
    if len(existing) >= MAX_PASSKEYS:
        raise _too_many()
    user = tx.execute("SELECT email, display_name FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert user is not None
    handle = _user_handle(tx, principal.user_id)
    cid, challenge, expires_at = _ceremony(tx, user_id=principal.user_id, purpose="REGISTER",
                                           session_id=principal.session_id)  # fmt: skip
    uv = UserVerificationRequirement.REQUIRED if principal.is_staff else UserVerificationRequirement.PREFERRED
    options = generate_registration_options(
        rp_id=rp.rp_id, rp_name=RP_NAME, user_name=str(user[0]), user_id=handle, user_display_name=str(user[1]),
        challenge=challenge, timeout=_TIMEOUT_MS, attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
                                                               user_verification=uv),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=c) for c in existing],
    )  # fmt: skip
    return _options(cid, options, expires_at)


def passkey_json(row: Any) -> dict[str, Any]:
    """OpenAPI ``Passkey`` from ``(id, user_label, created_at, last_used_at)``."""
    return {
        "passkey_id": str(row[0]),
        "name": str(row[1] or DEFAULT_NAME),
        "created_at": ts(row[2]),
        "last_used_at": None if row[3] is None else ts(row[3]),
    }


def _transports(credential: dict[str, Any]) -> list[str]:
    response = credential.get("response")
    raw = response.get("transports") if isinstance(response, dict) else None
    known = {t.value for t in AuthenticatorTransport}
    return sorted({t for t in raw if isinstance(t, str) and t in known}) if isinstance(raw, list) else []


@dataclass(frozen=True, slots=True)
class Registered:
    passkey: dict[str, Any]
    session: NewSession


def finish_registration(
    tx: Tx,
    k_session: bytes,
    principal: Principal,
    rp: RelyingParty,
    *,
    ceremony_id: UUID,
    credential: dict[str, Any],
    name: str | None,
    ctx: RequestContext = NO_CONTEXT,
) -> Registered:
    """``finishPasskeyRegistration``: :class:`PasskeyVerificationFailed` for any failure. An unknown, used or expired
    ceremony applies nothing; a response that fails verification consumes the challenge (committed) and applies
    nothing else (:class:`~yapbet.platform.idempotency.CommitThenRefuse`, M1.5 carry-over 4)."""
    row = tx.execute(
        """UPDATE webauthn_challenge SET consumed_at = yb_now()
            WHERE id = %s AND purpose = 'REGISTER' AND user_id = %s AND session_id = %s
              AND consumed_at IS NULL AND expires_at > yb_now()
           RETURNING challenge""",
        (ceremony_id, principal.user_id, principal.session_id),
    ).fetchone()
    if row is None:
        raise PasskeyVerificationFailed("the ceremony is unknown, used or expired")
    try:
        verified = verify_registration_response(
            credential=credential, expected_challenge=bytes(row[0]), expected_rp_id=rp.rp_id,
            expected_origin=rp.origin, require_user_verification=principal.is_staff,
        )  # fmt: skip
    except (WebAuthnException, ValueError, KeyError, TypeError) as exc:
        # M1.5 carry-over 4: a completed but failed verification consumes the challenge — the consumption above
        # commits (atomically with nothing else) and the request then answers PASSKEY_VERIFICATION_FAILED; a replay of
        # the same response fails as "used", a fresh ceremony works
        raise CommitThenRefuse(PasskeyVerificationFailed("the passkey could not be verified")) from exc
    tx.execute("SELECT 1 FROM app_user WHERE id = %s FOR UPDATE", (principal.user_id,))  # serialise the 10-passkey cap
    if len(_credential_ids(tx, principal.user_id)) >= MAX_PASSKEYS:
        raise _too_many()
    label = (name or "").strip()[:40] or DEFAULT_NAME
    pid = uuid7()
    inserted = tx.execute(
        """INSERT INTO passkey_credential (id, user_id, credential_id, public_key, sign_count, transports,
                                           backup_eligible, backup_state, aaguid, user_label, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, yb_now())
           ON CONFLICT (credential_id) DO NOTHING
           RETURNING id, user_label, created_at, last_used_at""",
        (pid, principal.user_id, verified.credential_id, verified.credential_public_key, verified.sign_count,
         _transports(credential), verified.credential_device_type == CredentialDeviceType.MULTI_DEVICE,
         verified.credential_backed_up, UUID(verified.aaguid) if verified.aaguid else None, label),
    ).fetchone()  # fmt: skip
    if inserted is None:
        raise PasskeyVerificationFailed("the passkey is already registered")
    session = rotate(tx, k_session, principal, auth_method=principal.auth_method, reason="PASSKEY_REGISTERED")
    action = "STAFF_PASSKEY_ENROLLED" if principal.is_staff else "PASSKEY_ADDED"
    details: dict[str, Any] = {"user_verified": verified.user_verified}
    if principal.is_staff:
        details["enrolment"] = "OPERATOR_CODE"
    audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action=action,
                 target_type="passkey_credential", target_id=pid, details=details, **ctx.audit(tx))  # fmt: skip
    _notify(tx, principal.user_id, "passkey_added", label, f"passkey-added:{pid}")
    return Registered(passkey_json(inserted), session)


def _notify(tx: Tx, user_id: UUID, template: str, name: str, dedupe_key: str) -> None:
    user = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (user_id,)).fetchone()
    assert user is not None
    outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template=template,
                   payload={"to": str(user[0]), "locale": str(user[1] or "en"), "name": name},
                   dedupe_key=dedupe_key)  # fmt: skip


# --- authentication ---------------------------------------------------------------------------------------------


def ceremony_purpose(db: Any, ceremony_id: UUID) -> str | None:
    """The purpose of a ceremony (``AUTHENTICATE`` / ``STEP_UP`` / ``REGISTER``), to pick the API's checks."""
    row = db.execute("SELECT purpose FROM webauthn_challenge WHERE id = %s", (ceremony_id,)).fetchone()
    return None if row is None else str(row[0])


def begin_authentication(
    tx: Tx,
    rp: RelyingParty,
    *,
    principal: Principal | None,
    ip_digest: str,
    rate_limits: RateLimits = DEFAULTS,
) -> dict[str, Any]:
    """``beginPasskeyAuthentication``: ``principal`` ``None`` = ``LOGIN`` (discoverable), else ``STEP_UP``."""
    if principal is None:
        limits.consume(tx, [rate_limits.limit("login.ip_hour", f"passkey-login:ip-h:{ip_digest}")])
        cid, challenge, expires_at = _ceremony(tx, user_id=None, purpose="AUTHENTICATE", session_id=None)
        allow: list[PublicKeyCredentialDescriptor] = []
        uv = UserVerificationRequirement.PREFERRED
    else:
        limits.consume(tx, [rate_limits.limit("step_up.session_hour", f"step-up:session-h:{principal.session_id}")])
        cid, challenge, expires_at = _ceremony(tx, user_id=principal.user_id, purpose="STEP_UP",
                                               session_id=principal.session_id)  # fmt: skip
        allow = [PublicKeyCredentialDescriptor(id=c) for c in _credential_ids(tx, principal.user_id)]
        uv = UserVerificationRequirement.REQUIRED if principal.is_staff else UserVerificationRequirement.PREFERRED
    options = generate_authentication_options(rp_id=rp.rp_id, challenge=challenge, timeout=_TIMEOUT_MS,
                                              allow_credentials=allow, user_verification=uv)  # fmt: skip
    return _options(cid, options, expires_at)


class Outcome(StrEnum):
    FAILED = "FAILED"  # the challenge (if any) is consumed; answer PASSKEY_VERIFICATION_FAILED after the commit
    SUSPENDED = "SUSPENDED"
    LOGGED_IN = "LOGGED_IN"
    STEPPED_UP = "STEPPED_UP"


@dataclass(frozen=True, slots=True)
class Authenticated:
    outcome: Outcome
    login: Verified | None = None
    session: NewSession | None = None


_FAILED = Authenticated(Outcome.FAILED)


def finish_authentication(  # noqa: PLR0911 - one return per refusal reason, all FAILED to the caller
    tx: Tx,
    k_session: bytes,
    rp: RelyingParty,
    *,
    ceremony_id: UUID,
    credential: dict[str, Any],
    principal: Principal | None,
    ctx: RequestContext = NO_CONTEXT,
    presented: str | None = None,
) -> Authenticated:
    """``finishPasskeyAuthentication``; ``principal`` given = ``STEP_UP`` of that session, ``None`` = ``LOGIN``."""
    if principal is None:
        row = tx.execute(
            """UPDATE webauthn_challenge SET consumed_at = yb_now()
                WHERE id = %s AND purpose = 'AUTHENTICATE' AND consumed_at IS NULL AND expires_at > yb_now()
               RETURNING challenge""",
            (ceremony_id,),
        ).fetchone()
    else:
        row = tx.execute(
            """UPDATE webauthn_challenge SET consumed_at = yb_now()
                WHERE id = %s AND purpose = 'STEP_UP' AND user_id = %s AND session_id = %s
                  AND consumed_at IS NULL AND expires_at > yb_now()
               RETURNING challenge""",
            (ceremony_id, principal.user_id, principal.session_id),
        ).fetchone()
    if row is None:
        return _FAILED
    try:
        parsed = parse_authentication_credential_json(credential)
    except WebAuthnException, ValueError, KeyError, TypeError:
        return _FAILED
    cred = tx.execute(
        """SELECT c.id, c.user_id, c.public_key, c.sign_count, c.user_label, u.webauthn_user_handle
             FROM passkey_credential c JOIN app_user u ON u.id = c.user_id WHERE c.credential_id = %s
              FOR UPDATE OF c""",
        (parsed.raw_id,),
    ).fetchone()
    if cred is None:
        return _FAILED
    owner = UUID(str(cred[1]))
    if principal is not None and owner != principal.user_id:
        return _FAILED  # another user's credential never steps this session up
    handle = parsed.response.user_handle
    if handle is not None and (cred[5] is None or bytes(handle) != bytes(cred[5])):
        return _FAILED
    account = account_state(tx, owner)
    if account is None or account[0] == "DELETED":
        return _FAILED
    staff_role = account[1]
    if principal is None and staff_role is not None:
        return _FAILED  # SEC-ST3: staff log in by email, then use the passkey as the second step
    try:
        verified = verify_authentication_response(
            credential=parsed, expected_challenge=bytes(row[0]), expected_rp_id=rp.rp_id, expected_origin=rp.origin,
            credential_public_key=bytes(cred[2]), credential_current_sign_count=0,
            require_user_verification=staff_role is not None,
        )  # fmt: skip
    except WebAuthnException, ValueError, KeyError, TypeError:
        return _FAILED
    stored, new = int(cred[3]), int(verified.new_sign_count)
    pid, label = UUID(str(cred[0])), str(cred[4] or DEFAULT_NAME)
    tx.execute(
        """UPDATE passkey_credential SET sign_count = greatest(sign_count, %s), last_used_at = yb_now(),
                  backup_state = %s WHERE id = %s""",
        (new, verified.credential_backed_up, pid),
    )
    if account[0] == "SUSPENDED":
        return Authenticated(Outcome.SUSPENDED)
    if (new > 0 or stored > 0) and new <= stored:  # SEC-PK5: logged and notified, not blocking
        audit.append(tx, actor_kind=actor_kind(staff_role), actor_id=owner, action="PASSKEY_SIGN_COUNT_REGRESSION",
                     target_type="passkey_credential", target_id=pid,
                     details={"stored": str(stored), "presented": str(new)}, **ctx.audit(tx))  # fmt: skip
        _notify(tx, owner, "passkey_sign_count", label, f"passkey-sign-count:{ceremony_id}")
    if principal is None:
        uv = "true" if verified.user_verified else "false"
        login = sign_in(tx, k_session, user_id=owner, staff_role=None, method=AuthMethod.PASSKEY, ctx=ctx,
                        presented=presented, details={"user_verified": uv})  # fmt: skip
        return Authenticated(Outcome.LOGGED_IN, login=login)
    session = rotate(tx, k_session, principal, auth_method=AuthMethod.PASSKEY, reason="STEP_UP")
    audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action="STEP_UP",
                 target_type="user_session", target_id=session.session_id,
                 details={"method": AuthMethod.PASSKEY.value, "user_verified": verified.user_verified},
                 **ctx.audit(tx))  # fmt: skip
    return Authenticated(Outcome.STEPPED_UP, session=session)


# --- list and delete --------------------------------------------------------------------------------------------


def list_page(
    db: Any, user_id: UUID, *, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """``listPasskeys``: newest first, keyset ``(created_at, id)``."""
    pos = None if after is None else (after[0], UUID(after[1]))
    rows = db.execute(
        """SELECT id, user_label, created_at, last_used_at FROM passkey_credential
            WHERE user_id = %s AND (%s::timestamptz IS NULL OR (created_at, id) < (%s::timestamptz, %s::uuid))
            ORDER BY created_at DESC, id DESC LIMIT %s""",
        (user_id, None if pos is None else pos[0], None if pos is None else pos[0], None if pos is None else pos[1],
         limit + 1),
    ).fetchall()  # fmt: skip
    page = rows[:limit]
    nxt = [page[-1][2].isoformat(), str(page[-1][0])] if len(rows) > limit else None
    return [passkey_json(r) for r in page], nxt


def delete(tx: Tx, principal: Principal, passkey_id: UUID, *, ctx: RequestContext = NO_CONTEXT) -> None:
    """``deletePasskey`` (step-up checked by the API): another user's or an unknown id → :class:`NotFound`."""
    row = tx.execute(
        "DELETE FROM passkey_credential WHERE id = %s AND user_id = %s RETURNING user_label",
        (passkey_id, principal.user_id),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action="PASSKEY_REMOVED",
                 target_type="passkey_credential", target_id=passkey_id, **ctx.audit(tx))  # fmt: skip
    _notify(tx, principal.user_id, "passkey_removed", str(row[0] or DEFAULT_NAME), f"passkey-removed:{passkey_id}")
