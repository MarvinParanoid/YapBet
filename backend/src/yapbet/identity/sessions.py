"""Server-side sessions, CSRF tokens and the request principal (auth SEC-SE1–SE9, SEC-CS1, SEC-UP1; M1.3 contracts §6).

Shared foundation of M1.3: streams E (login, sign-up, logout, step-up) and F (every market and challenge endpoint)
both depend on it; E extends it, nobody else writes ``user_session``.

* **Tokens.** The browser holds an opaque 256-bit token (``secrets.token_bytes(32)``, base64url) in
  ``__Host-yb_session``; the database stores only ``HMAC-SHA-256(k_session, "yapbet/v1/session" ‖ token)``. The CSRF
  token is **derived** from the session token, ``csrf = HMAC(k_session, "yapbet/v1/csrf-derive" ‖ token)`` (256 bits,
  base64url), so ``getSession`` can return it from the cookie without storing it (:func:`csrf_token`); it is stored as
  ``HMAC(k_session, "yapbet/v1/csrf" ‖ csrf)`` and compared with ``hmac.compare_digest`` (SEC-CS1). Knowing it
  requires the session token, which another origin never has. Both rotate together (:func:`rotate`). (M1.3
  integration: replaces stream E's re-binding adapter ``identity/csrf.py``.)
* **Lifetimes (SEC-SE4).** Members: idle 14 days, absolute 60 days; staff: idle 30 minutes, absolute 12 hours. Every
  check uses the database clock ``yb_now()``; ``last_seen_at`` and the idle deadline move at most once per 5 minutes.
* **Principal.** :func:`resolve` returns the :class:`Principal` of a live session of an ``ACTIVE`` account (or of a
  ``DELETION_PENDING`` one, which the API restricts further, api.md §2) and ``None`` for anything else — unknown,
  revoked, expired, suspended or deleted are indistinguishable (SEC-SE7).
* **Recent authentication (SEC-UP1).** ``authenticated_at`` ≥ now − 10 min (members) or − 5 min (staff).
* At most 20 live sessions per user (SEC-SE9): creating the 21st revokes the least recently used.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, LiteralString, Protocol
from uuid import UUID, uuid7

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.db.tx import Tx

MEMBER_IDLE = timedelta(days=14)
MEMBER_ABSOLUTE = timedelta(days=60)
STAFF_IDLE = timedelta(minutes=30)
STAFF_ABSOLUTE = timedelta(hours=12)
MEMBER_RECENT_AUTH = timedelta(minutes=10)
STAFF_RECENT_AUTH = timedelta(minutes=5)
TOUCH_INTERVAL = timedelta(minutes=5)
MAX_SESSIONS = 20
_SESSION_TAG = b"yapbet/v1/session"
_CSRF_TAG = b"yapbet/v1/csrf"
_CSRF_DERIVE_TAG = b"yapbet/v1/csrf-derive"


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


class AuthMethod(StrEnum):
    EMAIL_LINK = "EMAIL_LINK"
    EMAIL_CODE = "EMAIL_CODE"
    PASSKEY = "PASSKEY"


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller of one request (read from the database on every request, SEC-P1)."""

    user_id: UUID
    session_id: UUID
    user_status: str  # ACTIVE or DELETION_PENDING (others never resolve)
    staff_role: str | None  # OPERATOR / MODERATOR for staff sessions, else None
    auth_method: AuthMethod
    authenticated_at: datetime
    csrf_token_hash: bytes

    @property
    def is_staff(self) -> bool:
        return self.staff_role is not None

    def recently_authenticated(self, now: datetime) -> bool:
        window = STAFF_RECENT_AUTH if self.is_staff else MEMBER_RECENT_AUTH
        return self.authenticated_at >= now - window


@dataclass(frozen=True, slots=True)
class NewSession:
    """A created session: the two secrets exist only here and in the client (cookie, ``getSession``)."""

    session_id: UUID
    token: str
    csrf_token: str
    absolute_expires_at: datetime
    max_age_seconds: int


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode(token: str) -> bytes | None:
    if not 40 <= len(token) <= 64:
        return None
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except binascii.Error, ValueError:
        return None
    return raw if len(raw) == 32 else None


def _mac(k_session: bytes, tag: bytes, raw: bytes) -> bytes:
    if len(k_session) != 32:
        raise ValueError("k_session is 32 bytes")
    return hmac.new(k_session, tag + raw, hashlib.sha256).digest()


def token_hash(k_session: bytes, token: str) -> bytes | None:
    raw = _decode(token)
    return None if raw is None else _mac(k_session, _SESSION_TAG, raw)


def csrf_token(k_session: bytes, session_token: str) -> str | None:
    """The CSRF token of the session whose cookie value is ``session_token`` (``None`` for a malformed token)."""
    raw = _decode(session_token)
    return None if raw is None else _b64(_mac(k_session, _CSRF_DERIVE_TAG, raw))


def csrf_matches(k_session: bytes, principal: Principal, presented: str | None) -> bool:
    """SEC-CS1: the ``X-CSRF-Token`` value belongs to this session (constant-time comparison)."""
    raw = _decode(presented or "")
    if raw is None:
        return False
    return hmac.compare_digest(_mac(k_session, _CSRF_TAG, raw), principal.csrf_token_hash)


def _staff_role(db: Executor, user_id: UUID) -> str | None:
    row = db.execute("SELECT role FROM staff_grant WHERE user_id = %s AND revoked_at IS NULL", (user_id,)).fetchone()
    return None if row is None else str(row[0])


def create_session(
    tx: Tx,
    k_session: bytes,
    *,
    user_id: UUID,
    auth_method: AuthMethod,
    user_agent_summary: str | None = None,
) -> NewSession:
    """Insert a new session for ``user_id`` (login, sign-up, rotation). Staff-ness comes from ``staff_grant``."""
    is_staff = _staff_role(tx, user_id) is not None
    token_raw = secrets.token_bytes(32)
    csrf_raw = _mac(k_session, _CSRF_DERIVE_TAG, token_raw)
    idle, absolute = (STAFF_IDLE, STAFF_ABSOLUTE) if is_staff else (MEMBER_IDLE, MEMBER_ABSOLUTE)
    sid = uuid7()
    row = tx.execute(
        """INSERT INTO user_session (id, user_id, token_hash, csrf_token_hash, auth_method, is_staff, created_at,
                                     last_seen_at, authenticated_at, idle_expires_at, absolute_expires_at,
                                     user_agent_summary)
           SELECT %s, %s, %s, %s, %s, %s, n, n, n, n + %s, n + %s, %s FROM (SELECT yb_now() AS n) AS now
           RETURNING absolute_expires_at, absolute_expires_at - created_at""",
        (sid, user_id, _mac(k_session, _SESSION_TAG, token_raw), _mac(k_session, _CSRF_TAG, csrf_raw),
         AuthMethod(auth_method).value, is_staff, idle, absolute,
         None if user_agent_summary is None else user_agent_summary[:100]),
    ).fetchone()  # fmt: skip
    assert row is not None
    tx.execute(
        """UPDATE user_session SET revoked_at = yb_now(), revoked_reason = 'SESSION_LIMIT'
            WHERE id IN (SELECT id FROM user_session
                          WHERE user_id = %s AND revoked_at IS NULL AND id <> %s
                          ORDER BY last_seen_at DESC OFFSET %s)""",
        (user_id, sid, MAX_SESSIONS - 1),
    )
    return NewSession(sid, _b64(token_raw), _b64(csrf_raw), row[0], int(row[1].total_seconds()))


def resolve(db: Executor, k_session: bytes, token: str | None, *, touch: bool = True) -> Principal | None:
    """The principal of a live session, or ``None`` (unknown, revoked, expired, account not usable)."""
    digest = token_hash(k_session, token or "")
    if digest is None:
        return None
    row = db.execute(
        """SELECT s.id, s.user_id, u.status, s.auth_method, s.authenticated_at, s.csrf_token_hash, s.is_staff,
                  s.last_seen_at < yb_now() - %s
             FROM user_session s JOIN app_user u ON u.id = s.user_id
            WHERE s.token_hash = %s AND s.revoked_at IS NULL
              AND s.idle_expires_at > yb_now() AND s.absolute_expires_at > yb_now()
              AND u.status IN ('ACTIVE', 'DELETION_PENDING')""",
        (TOUCH_INTERVAL, digest),
    ).fetchone()
    if row is None:
        return None
    sid, uid = UUID(str(row[0])), UUID(str(row[1]))
    role = _staff_role(db, uid)
    if bool(row[6]) != (role is not None):
        return None  # a staff grant changed since login: the session is no longer valid (SEC-SE5)
    if touch and row[7]:
        idle = STAFF_IDLE if row[6] else MEMBER_IDLE
        db.execute(
            """UPDATE user_session SET last_seen_at = yb_now(),
                      idle_expires_at = least(yb_now() + %s, absolute_expires_at)
                WHERE id = %s AND revoked_at IS NULL""",
            (idle, sid),
        )
    return Principal(uid, sid, str(row[2]), role, AuthMethod(row[3]), row[4], bytes(row[5]))


def revoke(db: Executor, session_id: UUID, reason: str) -> bool:
    """SEC-SE7: revoke one session (logout, revocation); ``True`` if it was live."""
    cur = db.execute(
        "UPDATE user_session SET revoked_at = yb_now(), revoked_reason = %s WHERE id = %s AND revoked_at IS NULL",
        (reason[:64], session_id),
    )
    return cur.rowcount == 1


def revoke_all(db: Executor, user_id: UUID, reason: str) -> int:
    """SEC-SE8: revoke every live session of a user (suspension, deletion grace, logout everywhere)."""
    cur = db.execute(
        """UPDATE user_session SET revoked_at = yb_now(), revoked_reason = %s
            WHERE user_id = %s AND revoked_at IS NULL""",
        (reason[:64], user_id),
    )
    return cur.rowcount


def rotate(tx: Tx, k_session: bytes, principal: Principal, *, auth_method: AuthMethod, reason: str) -> NewSession:
    """SEC-SE5: a new token and CSRF token (step-up, email change, passkey registration); the old row is revoked.
    The new session's ``authenticated_at`` is now (the caller has just re-authenticated)."""
    revoke(tx, principal.session_id, reason)
    return create_session(tx, k_session, user_id=principal.user_id, auth_method=auth_method)
