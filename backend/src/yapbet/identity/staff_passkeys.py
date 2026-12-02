"""Staff passkey enrolment by a one-time operator-issued code (auth SEC-ST1/ST3, M1.5 DEC-4, owner-accepted).

A staff session alone — even after an email step-up — can never register a passkey: a compromised staff mailbox must
not become a staff passkey. Enrolment needs, in addition, a code that only an operator with server access can issue
(``yapbet-admin staff-passkey-enrolment``; the command prints the code once and hands it to the staff member out of
band).

* **Code**: 128 bits from ``secrets.token_bytes(16)``, base32 without padding (26 characters). At 2^128 an online
  guess is hopeless even without limits; wrong attempts are nevertheless limited (5 per code, then it is dead;
  ``code_wrong.ip_hour`` per client IP) so a leaked partial code cannot be completed by trial.
* **Storage**: ``login_request`` with ``purpose = 'STAFF_PASSKEY_ENROL'`` (0008 i) bound to the staff account
  (``user_id``); only ``HMAC(k_session, "yapbet/v1/login-code" ‖ request id ‖ code)`` is stored. Valid **10 minutes**
  (database clock). Issuing a new code supersedes older ones; :func:`revoke` kills an outstanding code.
* **Use**: ``beginPasskeyRegistration`` from a staff session with a recent step-up and the header
  ``X-Staff-Enrolment-Code``; :func:`consume` checks it against the caller's own account only (another staff
  member's code never matches) and consumes it with one atomic ``UPDATE … WHERE consumed_at IS NULL AND expires_at
  > yb_now()`` (one success under concurrency). The registration challenge it unlocks is single use, 5 minutes,
  bound to that session; the credential must report **user verification** (``userVerification: "required"``).
* **Separate purpose**: login, sign-up, step-up and email-change verification select only their own purposes, so an
  enrolment code can never sign in or step up (tests).
* **Initial enrolment vs recovery**: a code for a staff account that already holds a passkey is **refused** unless
  the operator runs the explicit, audited recovery action (``recovery_ticket``): it removes the existing passkeys and
  revokes every session of that account in the same transaction (``STAFF_PASSKEY_RECOVERY``), so a code can never
  silently add a second passkey.
* **Audit** (no code, no hash of it): ``STAFF_PASSKEY_ENROLMENT_ISSUED``, ``STAFF_PASSKEY_ENROLMENT_REVOKED``,
  ``STAFF_PASSKEY_RECOVERY``, and ``STAFF_PASSKEY_ENROLLED`` at the successful registration (``identity.passkeys``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, NotFound, ValidationFailed
from yapbet.identity.emails import email_hash
from yapbet.identity.login import MAX_WRONG_PER_REQUEST, code_mac, count_wrong
from yapbet.identity.sessions import Principal, revoke_all
from yapbet.platform import limits
from yapbet.platform.limits import DEFAULTS, RateLimits

CODE_TTL = timedelta(minutes=10)
HEADER = "X-Staff-Enrolment-Code"
CODE_LENGTH = 26


@dataclass(frozen=True, slots=True)
class EnrolmentCode:
    code: str  # shown once to the operator; never stored, logged or audited
    expires_at: datetime
    request_id: UUID


def _new_code() -> str:
    return base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")


def normalise(code: str) -> str | None:
    text = code.strip().replace(" ", "").replace("-", "").upper()
    if len(text) != CODE_LENGTH or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in text):
        return None
    return text


def _active_operator(tx: Tx, operator_id: UUID) -> None:
    row = tx.execute(
        "SELECT 1 FROM staff_grant WHERE user_id = %s AND role = 'OPERATOR' AND revoked_at IS NULL", (operator_id,)
    ).fetchone()
    if row is None:
        raise Forbidden("--operator must be an active OPERATOR")


def issue(
    tx: Tx, k_session: bytes, *, operator_id: UUID, staff_user_id: UUID, recovery_ticket: str | None = None
) -> EnrolmentCode:
    """Issue a one-time enrolment code for an active staff account (operator CLI)."""
    _active_operator(tx, operator_id)
    staff = tx.execute(
        """SELECT u.email, u.status FROM app_user u JOIN staff_grant g ON g.user_id = u.id AND g.revoked_at IS NULL
            WHERE u.id = %s FOR UPDATE OF u""",
        (staff_user_id,),
    ).fetchone()
    if staff is None:
        raise NotFound("no active staff account with this id")
    if staff[1] != "ACTIVE":
        raise InvalidState("the staff account is not active")
    existing = tx.execute("SELECT count(*) FROM passkey_credential WHERE user_id = %s", (staff_user_id,)).fetchone()
    has_passkeys = existing is not None and int(existing[0]) > 0
    if has_passkeys and recovery_ticket is None:
        raise InvalidState(
            "the staff account already has a passkey; a new one needs the recovery procedure (--recovery-ticket), "
            "which removes the existing passkeys and sessions"
        )
    if recovery_ticket is not None:
        ref = recovery_ticket.strip()
        if not 1 <= len(ref) <= 64 or any(ord(c) < 0x20 for c in ref):
            raise ValidationFailed("--recovery-ticket: 1–64 printable characters")
        removed = tx.execute("DELETE FROM passkey_credential WHERE user_id = %s", (staff_user_id,)).rowcount
        sessions = revoke_all(tx, staff_user_id, "STAFF_PASSKEY_RECOVERY")
        audit.append(tx, actor_kind="STAFF", actor_id=operator_id, action="STAFF_PASSKEY_RECOVERY",
                     target_type="app_user", target_id=staff_user_id, case_id=ref,
                     reason="staff passkey recovery: existing passkeys removed before a new enrolment",
                     details={"passkeys_removed": str(removed), "sessions_revoked": str(sessions)})  # fmt: skip
    tx.execute(  # one outstanding code per staff account
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE user_id = %s AND purpose = 'STAFF_PASSKEY_ENROL' AND consumed_at IS NULL""",
        (staff_user_id,),
    )
    rid, code = uuid7(), _new_code()
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at)
           SELECT %s, %s, %s, 'STAFF_PASSKEY_ENROL', %s, %s, %s, n, n + %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, email_hash(k_session, str(staff[0])), staff_user_id, hashlib.sha256(secrets.token_bytes(32)).digest(),
         code_mac(k_session, rid, code), hashlib.sha256(secrets.token_bytes(32)).digest(), CODE_TTL),
    ).fetchone()  # fmt: skip
    assert row is not None
    audit.append(tx, actor_kind="STAFF", actor_id=operator_id, action="STAFF_PASSKEY_ENROLMENT_ISSUED",
                 target_type="app_user", target_id=staff_user_id, case_id=recovery_ticket,
                 details={"recovery": recovery_ticket is not None})  # fmt: skip
    return EnrolmentCode(code, row[0], rid)


def revoke(tx: Tx, *, operator_id: UUID, staff_user_id: UUID) -> bool:
    """Kill an outstanding enrolment code (operator CLI); ``True`` if one was outstanding."""
    _active_operator(tx, operator_id)
    got = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE user_id = %s AND purpose = 'STAFF_PASSKEY_ENROL' AND consumed_at IS NULL AND expires_at > yb_now()
           RETURNING id""",
        (staff_user_id,),
    ).fetchall()
    if not got:
        return False
    audit.append(tx, actor_kind="STAFF", actor_id=operator_id, action="STAFF_PASSKEY_ENROLMENT_REVOKED",
                 target_type="app_user", target_id=staff_user_id)  # fmt: skip
    return True


def consume(
    tx: Tx, k_session: bytes, principal: Principal, *, code: str | None, ip_digest: str,
    rate_limits: RateLimits = DEFAULTS,
) -> bool:  # fmt: skip
    """Check and consume the caller's own enrolment code. ``False`` (the caller commits — a wrong code is counted —
    and refuses) for a missing, malformed, wrong, used, revoked or expired code."""
    limits.exceeded(tx, [rate_limits.limit("code_wrong.ip_hour", f"code-wrong:ip-h:{ip_digest}")])
    row = tx.execute(
        """SELECT id, email_hash, code_hmac, wrong_attempts FROM login_request
            WHERE user_id = %s AND purpose = 'STAFF_PASSKEY_ENROL' AND consumed_at IS NULL AND expires_at > yb_now()
            ORDER BY created_at DESC LIMIT 1""",
        (principal.user_id,),
    ).fetchone()
    text = None if code is None else normalise(code)
    if row is None or int(row[3]) >= MAX_WRONG_PER_REQUEST:
        if code is not None:
            limits.add(tx, [rate_limits.limit("code_wrong.ip_hour", f"code-wrong:ip-h:{ip_digest}")])
        return False
    rid = UUID(str(row[0]))
    if text is None or not hmac.compare_digest(code_mac(k_session, rid, text), bytes(row[2])):
        count_wrong(tx, rid, bytes(row[1]), ip_digest, rate_limits)
        return False
    got = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE id = %s AND consumed_at IS NULL AND expires_at > yb_now() AND wrong_attempts < %s RETURNING id""",
        (rid, MAX_WRONG_PER_REQUEST),
    ).fetchone()
    return got is not None
