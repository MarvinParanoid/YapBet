"""Operator-assisted email reassignment (auth SEC-R2/R3; M1.5 DEC-5) — the audited CLI procedure.

Procedure (operations runbook; never on knowledge questions, community-admin vouching or identity documents):

1. The person writes to the operator **from the new address**. The operator runs ``issue`` (``yapbet-admin
   reassign-email --operator … --user … --new-email … --ticket …``): an ``EMAIL_CHANGE`` request with the ticket
   reference (0008 d) and a code mailed to the new address (template ``email_reassignment_code``, valid 24 h). Audit
   ``STAFF_EMAIL_REASSIGNED`` (stage ``REQUESTED``, ``case_id`` = ticket; no address in the audit row).
2. The person proves control of the **account**: signs in with a registered passkey or uses an existing session and
   enters the code with ``confirmEmailChange`` (in-app confirmation, :func:`confirm`). That starts the **72-hour
   delay** (``reassignment_effective_at``) and mails a notice to the old address. Audit
   ``EMAIL_REASSIGNMENT_CONFIRMED``.
3. During the delay the change is cancelled by :func:`cancel` — from any session of the account through
   ``cancelEmailChange`` (``identity.email_change.cancel``) or by the operator (``yapbet-admin
   reassign-email-cancel``). Audit ``EMAIL_REASSIGNMENT_CANCELLED``.
4. :func:`apply_due` (worker step, wired by the integration) applies confirmed changes whose delay has passed: the
   address changes, the SEC-W8 24-hour security hold starts, every session is revoked, the old address is notified
   and kept out of a second grant; audit ``ACCOUNT_EMAIL_CHANGED`` (``method = OPERATOR_REASSIGNMENT``, ticket as
   ``case_id``).

If SEC-R3 is impossible the answer is a new account (SEC-R4); nothing here moves YAP between accounts.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, NotFound, ValidationFailed
from yapbet.identity import emails
from yapbet.identity.address import exclude_old_address_from_grants, lock_addresses, set_address
from yapbet.identity.ip_hashing import NO_CONTEXT, RequestContext
from yapbet.identity.login import code_mac, new_code
from yapbet.identity.sessions import Principal, revoke_all
from yapbet.identity.users import ts
from yapbet.notifications import outbox

CODE_TTL = timedelta(hours=24)
DELAY = timedelta(hours=72)
KEEP_AFTER_EFFECTIVE = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class Issued:
    request_id: UUID
    expires_at: datetime


def _operator(tx: Tx, operator_id: UUID) -> None:
    ok = tx.execute(
        "SELECT 1 FROM staff_grant WHERE user_id = %s AND role = 'OPERATOR' AND revoked_at IS NULL", (operator_id,)
    ).fetchone()
    if ok is None:
        raise Forbidden("--operator must be an active OPERATOR")


def issue(tx: Tx, k_session: bytes, *, operator_id: UUID, user_id: UUID, new_email: str, ticket: str) -> Issued:
    """Step 1 (operator CLI). Refuses staff accounts, deleted accounts and an address in use."""
    _operator(tx, operator_id)
    ref = ticket.strip()
    if not 1 <= len(ref) <= 64 or any(ord(c) < 0x20 for c in ref):
        raise ValidationFailed("--ticket: 1–64 printable characters")
    try:
        address = emails.normalize(new_email)
    except emails.InvalidEmail as exc:
        raise ValidationFailed(f"--new-email: {exc}") from None
    user = tx.execute(
        """SELECT u.status, u.locale, EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = u.id)
             FROM app_user u WHERE u.id = %s FOR UPDATE""",
        (user_id,),
    ).fetchone()
    if user is None or user[0] == "DELETED":
        raise NotFound("no such account")
    if user[2]:
        raise InvalidState("staff accounts are re-created by the operator, not reassigned")
    if tx.execute("SELECT 1 FROM app_user WHERE lower(email) = lower(%s)", (address,)).fetchone() is not None:
        raise InvalidState("the new address already belongs to an account")
    tx.execute(  # one reassignment at a time: an earlier unapplied one is superseded
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND reassignment_ref IS NOT NULL AND consumed_at IS NULL""",
        (user_id,),
    )
    rid, code = uuid7(), new_code()
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at, email_change_to, reassignment_ref)
           SELECT %s, %s, %s, 'EMAIL_CHANGE', %s, %s, %s, n, n + %s, %s, %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, emails.email_hash(k_session, address), user_id, hashlib.sha256(secrets.token_bytes(32)).digest(),
         code_mac(k_session, rid, code), hashlib.sha256(secrets.token_bytes(32)).digest(), CODE_TTL, address, ref),
    ).fetchone()  # fmt: skip
    assert row is not None
    outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template="email_reassignment_code",
                   payload={"to": address, "locale": str(user[1] or "en"), "code": code, "ticket": ref,
                            "expires_at": ts(row[0])},
                   dedupe_key=f"login-request:{rid}")  # fmt: skip
    audit.append(tx, actor_kind="STAFF", actor_id=operator_id, action="STAFF_EMAIL_REASSIGNED", target_type="app_user",
                 target_id=user_id, case_id=ref, reason="operator-assisted email reassignment (SEC-R3)",
                 details={"stage": "REQUESTED"})  # fmt: skip
    return Issued(rid, row[0])


def confirm(tx: Tx, principal: Principal, *, ctx: RequestContext = NO_CONTEXT) -> datetime:
    """Step 2 (called by ``email_change.confirm`` after the code matched): start the 72-hour delay; returns the
    earliest application time."""
    row = tx.execute(
        """UPDATE login_request SET reassignment_confirmed_at = yb_now(),
                  reassignment_effective_at = yb_now() + %s, expires_at = yb_now() + %s
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND reassignment_ref IS NOT NULL
              AND reassignment_confirmed_at IS NULL AND consumed_at IS NULL AND expires_at > yb_now()
           RETURNING id, reassignment_effective_at, email_change_to, reassignment_ref""",
        (DELAY, DELAY + KEEP_AFTER_EFFECTIVE, principal.user_id),
    ).fetchone()
    if row is None:
        raise InvalidState("no reassignment awaits confirmation")
    me = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert me is not None
    outbox.enqueue(tx, channel="EMAIL", user_id=principal.user_id, template="email_reassignment_pending",
                   payload={"to": str(me[0]), "locale": str(me[1] or "en"),
                            "new_email_hint": emails.mask(str(row[2])), "effective_at": ts(row[1])},
                   dedupe_key=f"reassignment-pending:{row[0]}")  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=principal.user_id, action="EMAIL_REASSIGNMENT_CONFIRMED",
                 target_type="app_user", target_id=principal.user_id, case_id=str(row[3]), **ctx.audit(tx))  # fmt: skip
    effective: datetime = row[1]
    return effective


def cancel(tx: Tx, user_id: UUID, *, actor_kind: str, actor_id: UUID | None,
           ctx: RequestContext = NO_CONTEXT) -> bool:  # fmt: skip
    """Step 3: cancel an unapplied reassignment (confirmed or not); ``True`` if one was pending."""
    row = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND reassignment_ref IS NOT NULL AND consumed_at IS NULL
           RETURNING reassignment_ref""",
        (user_id,),
    ).fetchone()
    if row is None:
        return False
    audit.append(tx, actor_kind=actor_kind, actor_id=actor_id, action="EMAIL_REASSIGNMENT_CANCELLED",
                 target_type="app_user", target_id=user_id, case_id=str(row[0]), **ctx.audit(tx))  # fmt: skip
    return True


def apply_due(tx: Tx, k_member: bytes | None, *, limit: int = 50) -> int:
    """Step 4 (worker): apply confirmed reassignments whose delay has passed; returns the number applied. An address
    that another account took meanwhile cancels the reassignment (audited) instead of failing the batch."""
    due = tx.execute(
        """SELECT r.id, r.user_id, r.email_change_to, r.reassignment_ref, u.email, u.locale
             FROM login_request r JOIN app_user u ON u.id = r.user_id
            WHERE r.purpose = 'EMAIL_CHANGE' AND r.reassignment_confirmed_at IS NOT NULL AND r.consumed_at IS NULL
              AND r.reassignment_effective_at <= yb_now() AND u.status IN ('ACTIVE', 'SUSPENDED')
            ORDER BY r.reassignment_effective_at LIMIT %s FOR UPDATE OF r SKIP LOCKED""",
        (limit,),
    ).fetchall()
    # D75: every old and new address of this batch is locked once, ascending, before any address changes
    lock_addresses(tx, k_member, [str(e) for row in due for e in (row[2], row[4])])
    applied = 0
    for rid, uid, new_email, ref, old_email, locale in due:
        user_id = UUID(str(uid))
        tx.execute("UPDATE login_request SET consumed_at = yb_now() WHERE id = %s", (rid,))
        if not set_address(tx, user_id, str(new_email)):
            audit.append(tx, actor_kind="SYSTEM", action="EMAIL_REASSIGNMENT_CANCELLED", target_type="app_user",
                         target_id=user_id, case_id=str(ref), details={"cause": "ADDRESS_TAKEN"})  # fmt: skip
            continue
        exclude_old_address_from_grants(tx, k_member, user_id, str(old_email))
        revoke_all(tx, user_id, "EMAIL_REASSIGNED")
        outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template="email_changed",
                       payload={"to": str(old_email), "locale": str(locale or "en"),
                                "new_email_hint": emails.mask(str(new_email))},
                       dedupe_key=f"email-changed:{rid}")  # fmt: skip
        audit.append(tx, actor_kind="SYSTEM", action="ACCOUNT_EMAIL_CHANGED", target_type="app_user",
                     target_id=user_id, case_id=str(ref), details={"method": "OPERATOR_REASSIGNMENT"})  # fmt: skip
        applied += 1
    return applied
