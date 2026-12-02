"""Welcome grants (state machines §11.4 GR-1…GR-4, accounting §4.6; P3): ``grant_budget → member``, once per user.

:func:`claim_welcome_grant` runs in the caller's transaction (the sign-up / first-invitation-join transaction in
M1.3+), atomically and idempotently:

1. eligibility — the user is ``ACTIVE``, not closing or deleting an account (PRV-DL2), not their own inviter;
   otherwise :class:`~yapbet.errors.GrantUnavailable` with ``reason = NOT_ELIGIBLE`` and nothing is written;
2. ``exposure_frozen`` → :class:`~yapbet.errors.ExposureFrozen` (grants are frozen with exposure, §9.5);
3. one ``lock_accounts`` call over ``GRANT_BUDGET`` and the member account (lock level ``LEDGER_ACCOUNTS``). The
   ``welcome_grant_caps`` trigger takes the same budget lock itself, so every crediting transaction is serialised
   and the caps it counts cannot change underneath;
4. under the lock: an existing ``CREDITED`` grant is returned unchanged (``grant:{user}`` is the key; a parallel
   claim gets the same answer); a final refusal (``INVITER_CAP``) is returned unchanged; otherwise the decision is
   made against the current policy, in this order: ``PAUSED``, ``INVITER_CAP`` (20 per inviter, ever),
   ``DAILY_CAP`` (20 per UTC day of ``credited_at``), ``BUDGET_EXHAUSTED`` (budget < amount: never an overdraft);
5. credited → the grant row (``CREDITED``, ``credited_at`` = database time after the lock) and the ``GRANT``
   posting; refused → the ``REFUSED`` row with its reason and no posting. A temporary refusal (``PAUSED``,
   ``DAILY_CAP``, ``BUDGET_EXHAUSTED``) becomes ``CREDITED`` on a later claim once the reason has cleared
   (``welcome_grant_guard`` allows only ``REFUSED → CREDITED``).

A refusal is a result, not an exception: the ``REFUSED`` row must commit. The database enforces the caps
independently (``welcome_grant_caps``), the budget (balance CHECK), one grant per user (``UNIQUE``) and grant ⇔
posting (``welcome_grant_status_check``) — the service checks first so the trigger never has to refuse.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid7

from yapbet.db.tx import Tx
from yapbet.errors import GrantUnavailable, ValidationFailed
from yapbet.freeze.flags import Operation
from yapbet.ledger import naming
from yapbet.ledger._support import account, refuse_if_frozen
from yapbet.ledger.contracts import AccountKind, GrantRefusalReason, GrantStatus, PostingKind
from yapbet.ledger.posting import Entry, lock_accounts, post

DEFAULT_GRANT_AMOUNT = 100_000_000  # 100 YAP (GR-1, D35)
DEFAULT_DAILY_CAP = 20  # grants per UTC day = 2 000 YAP/day (grant policy v1)
DEFAULT_PER_INVITER_CAP = 20
FINAL_REFUSALS = frozenset({GrantRefusalReason.INVITER_CAP})


@dataclass(frozen=True, slots=True)
class GrantPolicy:
    version: int
    grant_amount: int
    daily_cap: int
    per_inviter_cap: int
    paused: bool


def publish_grant_policy(
    tx: Tx,
    *,
    created_by_user_id: UUID,
    grant_amount: int = DEFAULT_GRANT_AMOUNT,
    daily_cap: int = DEFAULT_DAILY_CAP,
    per_inviter_cap: int = DEFAULT_PER_INVITER_CAP,
    paused: bool = False,
) -> GrantPolicy:
    """Append the next policy version (``grant_policy`` is a fact table; pausing is a new version, GR-1)."""
    if grant_amount < 1 or not 0 <= daily_cap <= 100_000 or not 0 <= per_inviter_cap <= 1000:
        raise ValidationFailed("grant policy values out of range")
    row = tx.execute(
        """INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, paused, created_by_user_id)
           SELECT coalesce(max(version), 0) + 1, %s, %s, %s, %s, %s FROM grant_policy
           RETURNING version""",
        (grant_amount, per_inviter_cap, daily_cap, paused, created_by_user_id),
    ).fetchone()
    assert row is not None
    return GrantPolicy(int(row[0]), grant_amount, daily_cap, per_inviter_cap, paused)


def current_policy(tx: Tx) -> GrantPolicy | None:
    row = tx.execute(
        """SELECT version, grant_amount, daily_cap, per_inviter_cap, paused FROM grant_policy
            ORDER BY version DESC LIMIT 1"""
    ).fetchone()
    return None if row is None else GrantPolicy(int(row[0]), int(row[1]), int(row[2]), int(row[3]), bool(row[4]))


@dataclass(frozen=True, slots=True)
class GrantOutcome:
    grant_id: UUID
    status: GrantStatus
    refusal_reason: GrantRefusalReason | None
    posting_id: UUID | None
    changed: bool  # False: an earlier decision was returned unchanged (idempotent repeat or final refusal)


def _eligible(tx: Tx, user_id: UUID, inviter_user_id: UUID) -> bool:
    if user_id == inviter_user_id:
        return False
    row = tx.execute(
        """SELECT u.status = 'ACTIVE'
                  AND NOT EXISTS (SELECT 1 FROM deletion_request r WHERE r.user_id = u.id AND r.cancelled_at IS NULL)
             FROM app_user u WHERE u.id = %s""",
        (user_id,),
    ).fetchone()
    return bool(row and row[0])


def _refusal(
    tx: Tx, policy: GrantPolicy, inviter_user_id: UUID, now: datetime, budget: int
) -> GrantRefusalReason | None:
    if policy.paused:
        return GrantRefusalReason.PAUSED
    row = tx.execute(
        """SELECT (SELECT count(*) FROM welcome_grant g
                    WHERE g.status = 'CREDITED' AND g.inviter_user_id = %(inviter)s),
                  (SELECT count(*) FROM welcome_grant g
                    WHERE g.status = 'CREDITED'
                      AND (g.credited_at AT TIME ZONE 'UTC')::date
                        = (%(now)s::timestamptz AT TIME ZONE 'UTC')::date)""",
        {"inviter": inviter_user_id, "now": now},
    ).fetchone()
    assert row is not None
    if int(row[0]) >= policy.per_inviter_cap:
        return GrantRefusalReason.INVITER_CAP
    if int(row[1]) >= policy.daily_cap:
        return GrantRefusalReason.DAILY_CAP
    if budget < policy.grant_amount:
        return GrantRefusalReason.BUDGET_EXHAUSTED
    return None


def claim_welcome_grant(tx: Tx, *, user_id: UUID, invitation_id: UUID, inviter_user_id: UUID) -> GrantOutcome:
    """Decide (and, if allowed, credit) the user's welcome grant at their first invitation join."""
    if not _eligible(tx, user_id, inviter_user_id):
        raise GrantUnavailable("the account is not eligible for a welcome grant", params={"reason": "NOT_ELIGIBLE"})
    refuse_if_frozen(tx, Operation.GRANT)
    budget, member = account(tx, AccountKind.GRANT_BUDGET), account(tx, AccountKind.MEMBER, user_id)
    locked = lock_accounts(tx, (budget, member))
    existing = tx.execute(
        "SELECT id, status, refusal_reason, inviter_user_id FROM welcome_grant WHERE user_id = %s", (user_id,)
    ).fetchone()
    if existing is not None:
        gid, status = UUID(str(existing[0])), GrantStatus(existing[1])
        reason = None if existing[2] is None else GrantRefusalReason(existing[2])
        if status is GrantStatus.CREDITED:
            posting = tx.execute("SELECT id FROM posting WHERE grant_id = %s", (gid,)).fetchone()
            return GrantOutcome(gid, status, None, None if posting is None else UUID(str(posting[0])), changed=False)
        if reason in FINAL_REFUSALS:
            return GrantOutcome(gid, status, reason, None, changed=False)
        inviter_user_id = UUID(str(existing[3]))  # the grant belongs to the first invitation join (immutable)
    policy = current_policy(tx)
    if policy is None:
        raise GrantUnavailable("no grant policy is published", params={"reason": "PAUSED"})
    now = tx.now()
    refusal = _refusal(tx, policy, inviter_user_id, now, locked[budget].balance)
    gid = UUID(str(existing[0])) if existing is not None else uuid7()
    if refusal is not None:
        if existing is None:
            tx.execute(
                """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount,
                                             status, refusal_reason, t)
                   VALUES (%s, %s, %s, %s, %s, %s, 'REFUSED', %s, %s)""",
                (gid, user_id, invitation_id, inviter_user_id, policy.version, policy.grant_amount, refusal, now),
            )
        else:
            tx.execute(
                """UPDATE welcome_grant SET refusal_reason = %s, policy_version = %s, amount = %s, t = %s
                    WHERE id = %s AND status = 'REFUSED'""",
                (refusal, policy.version, policy.grant_amount, now, gid),
            )
        return GrantOutcome(gid, GrantStatus.REFUSED, refusal, None, changed=True)
    if existing is None:
        tx.execute(
            """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status,
                                         t, credited_at)
               VALUES (%s, %s, %s, %s, %s, %s, 'CREDITED', %s, %s)""",
            (gid, user_id, invitation_id, inviter_user_id, policy.version, policy.grant_amount, now, now),
        )
    else:
        tx.execute(
            """UPDATE welcome_grant SET status = 'CREDITED', refusal_reason = NULL, policy_version = %s, amount = %s,
                      t = %s, credited_at = %s
                WHERE id = %s AND status = 'REFUSED'""",
            (policy.version, policy.grant_amount, now, now, gid),
        )
    result = post(
        tx,
        PostingKind.GRANT,
        naming.grant(user_id),
        [Entry(budget, -policy.grant_amount), Entry(member, policy.grant_amount)],
        user_id=user_id,
        grant_id=gid,
    )
    return GrantOutcome(gid, GrantStatus.CREDITED, None, result.id, changed=True)
