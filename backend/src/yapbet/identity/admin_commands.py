"""Server-side operator procedures of stream A, as functions for ``yapbet-admin`` (registration in ``cli/admin.py`` is
done by the integration step, M1.5 contracts §12). Each runs one transaction on the application pool and returns the
JSON the command prints. The staff enrolment code is returned exactly once (to the operator's terminal) and is never
logged or audited.

=====================================  ===================================================================
``staff-passkey-enrolment``            :func:`staff_passkey_enrolment` (DEC-4; ``--recovery-ticket`` for
                                       a staff account that already has a passkey)
``staff-passkey-enrolment-revoke``     :func:`revoke_staff_passkey_enrolment`
``reassign-email``                     :func:`reassign_email` (SEC-R3 step 1)
``reassign-email-cancel``              :func:`cancel_email_reassignment` (SEC-R3 step 3, by the operator)
=====================================  ===================================================================

Worker steps for the integration: ``identity.reassignment.apply_due`` (SEC-R3 step 4),
``identity.suspension.reinstate_due`` (automatic reinstatement) and ``identity.retention.run`` (maintenance role).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.config import Settings
from yapbet.db.tx import transaction
from yapbet.errors import Forbidden
from yapbet.identity import reassignment, staff_passkeys
from yapbet.identity.users import ts


def staff_passkey_enrolment(
    pool: ConnectionPool, settings: Settings, *, operator: UUID, staff_user: UUID, recovery_ticket: str | None = None
) -> dict[str, Any]:
    with transaction(pool, strict_lock_order=not settings.is_production) as tx:
        code = staff_passkeys.issue(tx, settings.session_key, operator_id=operator, staff_user_id=staff_user,
                                    recovery_ticket=recovery_ticket)  # fmt: skip
    return {"staff_user_id": str(staff_user), "enrolment_code": code.code, "expires_at": ts(code.expires_at),
            "header": staff_passkeys.HEADER}  # fmt: skip


def revoke_staff_passkey_enrolment(
    pool: ConnectionPool, settings: Settings, *, operator: UUID, staff_user: UUID
) -> dict[str, Any]:
    with transaction(pool, strict_lock_order=not settings.is_production) as tx:
        revoked = staff_passkeys.revoke(tx, operator_id=operator, staff_user_id=staff_user)
    return {"staff_user_id": str(staff_user), "revoked": revoked}


def reassign_email(
    pool: ConnectionPool, settings: Settings, *, operator: UUID, user: UUID, new_email: str, ticket: str
) -> dict[str, Any]:
    with transaction(pool, strict_lock_order=not settings.is_production) as tx:
        issued = reassignment.issue(tx, settings.session_key, operator_id=operator, user_id=user,
                                    new_email=new_email, ticket=ticket)  # fmt: skip
    return {"user_id": str(user), "code_sent_to_new_address": True, "code_expires_at": ts(issued.expires_at)}


def cancel_email_reassignment(
    pool: ConnectionPool, settings: Settings, *, operator: UUID, user: UUID
) -> dict[str, Any]:
    with transaction(pool, strict_lock_order=not settings.is_production) as tx:
        row = tx.execute(
            "SELECT 1 FROM staff_grant WHERE user_id = %s AND role = 'OPERATOR' AND revoked_at IS NULL", (operator,)
        ).fetchone()
        if row is None:
            raise Forbidden("--operator must be an active OPERATOR")
        cancelled = reassignment.cancel(tx, user, actor_kind="STAFF", actor_id=operator)
    return {"user_id": str(user), "cancelled": cancelled}
