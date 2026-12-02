"""Staff accounts (auth SEC-ST1, SEC-ST2; M1.3 contracts §6.5): created only by ``yapbet-admin create-staff``.

A staff account is a dedicated ``app_user`` with a ``staff_grant``; it has no ``MEMBER`` ledger account (staff hold
no YAP, SEC-ST2) and is never a community member (``membership_not_staff`` backstops it). Staff log in with the same
email code; their sessions get the staff lifetimes.

Rules: ``granted_by`` must be an active ``OPERATOR``; only the very first operator of a deployment may be created
without one (bootstrap, audited as a ``SYSTEM`` action). An address that already belongs to an account is refused —
in particular a community member's address (SEC-ST2: a person who is also a member uses a separate member account)
— unless it is already a staff account with the same role (idempotent repeat). Audit event ``STAFF_GRANTED``.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, ValidationFailed
from yapbet.identity import emails

ROLES = ("OPERATOR", "MODERATOR")
STAFF_TERMS_VERSION = "staff-cli"


@dataclass(frozen=True, slots=True)
class StaffAccount:
    user_id: UUID
    role: str
    created: bool


def create_staff(tx: Tx, *, email: str, display_name: str, role: str, granted_by: UUID | None) -> StaffAccount:
    if role not in ROLES:
        raise ValidationFailed(f"role is one of {', '.join(ROLES)}")
    try:
        address = emails.normalize(email)
    except emails.InvalidEmail as exc:
        raise ValidationFailed(f"email: {exc}") from None
    name = display_name.strip()
    if not 1 <= len(name) <= 40 or any(ord(ch) < 0x20 for ch in name):
        raise ValidationFailed("display name: 1–40 characters, no control characters")
    if granted_by is not None:
        ok = tx.execute(
            "SELECT 1 FROM staff_grant WHERE user_id = %s AND role = 'OPERATOR' AND revoked_at IS NULL", (granted_by,)
        ).fetchone()
        if ok is None:
            raise Forbidden("--granted-by must be an active OPERATOR")
    elif tx.execute("SELECT 1 FROM staff_grant WHERE role = 'OPERATOR' AND revoked_at IS NULL").fetchone():
        raise Forbidden("--granted-by is required once an operator exists")
    elif role != "OPERATOR":
        raise Forbidden("the first staff account of a deployment is an OPERATOR")
    existing = tx.execute(
        """SELECT u.id, g.role, g.revoked_at IS NULL FROM app_user u LEFT JOIN staff_grant g ON g.user_id = u.id
            WHERE lower(u.email) = lower(%s)""",
        (address,),
    ).fetchone()
    if existing is not None:
        if existing[1] == role and existing[2]:
            return StaffAccount(UUID(str(existing[0])), role, created=False)
        member = tx.execute("SELECT 1 FROM membership WHERE user_id = %s", (existing[0],)).fetchone()
        why = "a community member" if member is not None else "an existing account"
        raise InvalidState(f"the address belongs to {why}; staff use a separate, dedicated account (SEC-ST2)")
    uid = uuid7()
    tx.execute(
        """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                 terms_version, terms_accepted_at, created_at)
           SELECT %s, %s, %s, 'en', 'ACTIVE', n, 18, %s, n, n FROM (SELECT yb_now() AS n) AS now""",
        (uid, address, name, STAFF_TERMS_VERSION),
    )
    tx.execute(
        "INSERT INTO staff_grant (user_id, role, granted_at, granted_by) VALUES (%s, %s, yb_now(), %s)",
        (uid, role, granted_by),
    )
    audit.append(tx, actor_kind="SYSTEM" if granted_by is None else "STAFF", actor_id=granted_by,
                 action="STAFF_GRANTED", target_type="app_user", target_id=uid, details={"role": role})  # fmt: skip
    return StaffAccount(uid, role, created=True)
