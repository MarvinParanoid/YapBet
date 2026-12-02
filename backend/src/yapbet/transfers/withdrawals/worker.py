"""Worker steps of the withdrawal lifecycle (M1.2 contract §6.2): idempotent scans, one transaction per item.

* :func:`approve_due` — ``REQUESTED`` (no review needed, or approved) and ``COOLING_OFF`` past its end → ``APPROVED``.
* :func:`mark_sent` — ``APPROVED`` → ``SENT`` once the obligation has a signed attempt.
* :func:`finalize_executed` — the obligation's intent is ``FINAL`` (set by the gateway's watcher from a chain fact):
  withdrawal → ``FINAL`` and ``WITHDRAWAL_FINAL`` keyed ``withdrawal:{id}:final`` with the executed fee (WD-3,
  WD-6). Runs also while frozen (accounting §9.5): it records what already happened on chain.
* :func:`complete_cancellations` — ``CANCEL_PENDING_PROOF`` whose obligation is ``PROVEN_NOT_EXECUTED`` → obligation
  ``CANCELLED`` + withdrawal ``REJECTED`` + ``WITHDRAWAL_REJECT`` in one transaction (WD-4).
* :func:`post_reserve_transfer_fees` — ``RESERVE_TRANSFER_FEE`` for executed reserve transfers (ACC-24).

* :func:`flag_anomalies` (M1.5, SEC-W7) — an open withdrawal of an account with an anomaly flag needs review.
* :func:`cancel_revoked` (M1.5, SEC-W5) — open withdrawals to a revoked address are cancelled (``ADDRESS_REVOKED``):
  the API cancels them right after the revocation; this step completes the job after a crash in between.

:func:`run_once` runs them in that order and returns counts. Wiring into ``yapbet-worker`` is a change request
(contract §12): ``run_once(pool, strict=…, receipts=…)`` every poll round; with a ``receipts`` issuer the ``FINAL``
and ``REJECTED`` account receipts are issued in the finalising transaction, and the member is notified (SEC-W3).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet import failpoints
from yapbet.errors import DomainError, InternalError, InvalidState, TransientError
from yapbet.ledger import naming
from yapbet.ledger.contracts import (
    AccountKind,
    CancelReason,
    ObligationExecState,
    PostingKind,
    WithdrawalStatus,
)
from yapbet.ledger.posting import Entry, find_account, lock_accounts, post
from yapbet.transfers import notices, obligations
from yapbet.transfers import receipts as account_receipts
from yapbet.transfers.receipts import ReceiptIssuer
from yapbet.transfers.withdrawals.service import (
    _audit,
    _lock_withdrawal,
    _release,
    _singleton,
    _tx,
    approve,
    cancel_for_revoked,
    get,
    open_withdrawals,
)


@dataclass(frozen=True, slots=True)
class Executed:
    """The executed transaction of a ``FINAL`` intent (a chain fact recorded by the gateway's watcher)."""

    yap_tx_id: bytes
    amount: int
    fee: int


def _executed(db: object, obligation_id: UUID) -> Executed | None:
    row = db.execute(  # type: ignore[attr-defined]
        """SELECT t.yap_tx_id, t.amount, t.fee FROM chain_intent i JOIN chain_tx t ON t.yap_tx_id = i.final_yap_tx_id
           WHERE i.obligation_id = %s AND i.status = 'FINAL'""",
        (obligation_id,),
    ).fetchone()
    return None if row is None else Executed(bytes(row[0]), int(row[1]), int(row[2]))


# --- single items ---------------------------------------------------------------------------------------------------


def finalize(pool: ConnectionPool, withdrawal_id: UUID, *, strict: bool = False,
             receipts: ReceiptIssuer | None = None) -> bool:  # fmt: skip
    """Finalise one executed withdrawal; ``True`` when this call wrote the posting (``False``: nothing to do yet, or
    already final). A second confirmation of the same execution writes nothing (idempotent key and status)."""
    with _tx(pool, strict) as tx:
        w = _lock_withdrawal(tx, withdrawal_id)
        if w.status in (WithdrawalStatus.FINAL, WithdrawalStatus.REJECTED):
            return False
        ob = obligations.find_for_withdrawal(tx, w.id)
        if ob is None:
            return False
        obligations.lock(tx, ob.id)
        ex = _executed(tx, ob.id)
        if ex is None:
            return False
        failpoints.hit("withdrawal.finalize.before_posting")
        if w.status is WithdrawalStatus.APPROVED:  # executed before mark_sent ran
            tx.execute("UPDATE withdrawal SET status = 'SENT', sent_at = yb_now() WHERE id = %s", (w.id,))
        tx.execute(
            "UPDATE withdrawal SET status = 'FINAL', final_at = yb_now(), sent_at = coalesce(sent_at, yb_now()) "
            "WHERE id = %s",
            (w.id,),
        )
        pending = find_account(tx, AccountKind.PENDING_WITHDRAWAL, w.id)
        assert pending is not None
        entries = [
            Entry(pending, -w.pending_amount),
            Entry(_singleton(tx, AccountKind.CHAIN_RESERVE), ex.amount),
            Entry(_singleton(tx, AccountKind.NETWORK_FEES), ex.fee),
        ]
        if w.fee_waived:
            rest = w.fee_reserved - ex.fee  # WD-6: the unused reserve back to operator_fees
            if rest > 0:
                entries.append(Entry(_singleton(tx, AccountKind.OPERATOR_FEES), rest))
        else:
            rest = w.gross - w.net - ex.fee  # WD-2/WD-3: the unused account-creation surcharge back to the member
            if rest > 0:
                member = find_account(tx, AccountKind.MEMBER, w.user_id)
                assert member is not None
                entries.append(Entry(member, rest))
        if rest < 0:
            raise InternalError(f"withdrawal {w.id}: executed fee {ex.fee} above the reserved {w.fee_reserved}")
        lock_accounts(tx, (e.account_id for e in entries))
        result = post(tx, PostingKind.WITHDRAWAL_FINAL, naming.withdrawal(w.id, "final"), entries,
                      user_id=w.user_id, withdrawal_id=w.id, obligation_id=ob.id, yap_tx_id=ex.yap_tx_id)  # fmt: skip
        done = get(tx, w.id)
        account_receipts.withdrawal_stage(tx, receipts, done, "FINAL", executed=ex.yap_tx_id)
        _audit(tx, "WITHDRAWAL_FINAL", None, done)
        notices.withdrawal(tx, done, "withdrawal_final", cancel_too_late=str(done.cancel_reason is not None).lower())
        return result.created


def complete_cancellation(pool: ConnectionPool, withdrawal_id: UUID, *, strict: bool = False,
                          receipts: ReceiptIssuer | None = None) -> bool:  # fmt: skip
    """``CANCEL_PENDING_PROOF`` + ``PROVEN_NOT_EXECUTED`` → released (``True``); otherwise nothing (``False``)."""
    with _tx(pool, strict) as tx:
        w = _lock_withdrawal(tx, withdrawal_id)
        if w.status is not WithdrawalStatus.CANCEL_PENDING_PROOF:
            return False
        ob = obligations.find_for_withdrawal(tx, w.id)
        assert ob is not None
        obligations.lock(tx, ob.id)
        if obligations.exec_state(tx, ob.id) is not ObligationExecState.PROVEN_NOT_EXECUTED:
            return False
        assert w.cancel_reason is not None
        obligations.complete_cancel(tx, ob.id, CancelReason(w.cancel_reason), None)
        tx.execute(
            "UPDATE withdrawal SET status = 'REJECTED', reject_reason = cancel_reason, rejected_at = yb_now() "
            "WHERE id = %s",
            (w.id,),
        )
        _release(tx, w)
        done = get(tx, w.id)
        account_receipts.withdrawal_stage(tx, receipts, done, "REJECTED")
        notices.withdrawal(tx, done, "withdrawal_rejected", end_reason=str(done.reject_reason))
        return True


def mark_sent_one(pool: ConnectionPool, withdrawal_id: UUID, *, strict: bool = False) -> bool:
    with _tx(pool, strict) as tx:
        w = _lock_withdrawal(tx, withdrawal_id)
        if w.status is not WithdrawalStatus.APPROVED:
            return False
        ob = obligations.find_for_withdrawal(tx, w.id)
        if ob is None or obligations.exec_state(tx, ob.id) is ObligationExecState.NEVER_SIGNED:
            return False
        tx.execute("UPDATE withdrawal SET status = 'SENT', sent_at = yb_now() WHERE id = %s", (w.id,))
        return True


def post_reserve_transfer_fee(pool: ConnectionPool, obligation_id: UUID, *, strict: bool = False) -> bool:
    """``RESERVE_TRANSFER_FEE`` (operator_fees → network_fees, the executed fee), keyed by the obligation key."""
    with _tx(pool, strict) as tx:
        ob = obligations.lock(tx, obligation_id)
        ex = _executed(tx, ob.id)
        if ex is None:
            return False
        entries = [Entry(_singleton(tx, AccountKind.OPERATOR_FEES), -ex.fee),
                   Entry(_singleton(tx, AccountKind.NETWORK_FEES), ex.fee)]  # fmt: skip
        lock_accounts(tx, (e.account_id for e in entries))
        return post(tx, PostingKind.RESERVE_TRANSFER_FEE, ob.key, entries, obligation_id=ob.id,
                    yap_tx_id=ex.yap_tx_id).created  # fmt: skip


# --- scans ------------------------------------------------------------------------------------------------------------


def _ids(pool: ConnectionPool, query: str) -> list[UUID]:
    with pool.connection() as conn:
        return [UUID(str(r[0])) for r in conn.execute(query).fetchall()]


def flag_anomalies(pool: ConnectionPool) -> int:
    """SEC-W7: open, undecided withdrawals of an account with an anomaly flag (``app_user.anomaly_flagged_at``, set
    by staff tooling) are flagged for staff review; ``review_required`` is never dropped once set."""
    with pool.connection() as conn, conn.transaction():
        cur = conn.execute(
            """UPDATE withdrawal w SET review_required = true
                WHERE w.status IN ('REQUESTED','COOLING_OFF') AND NOT w.review_required AND w.review_decision IS NULL
                  AND EXISTS (SELECT 1 FROM app_user u WHERE u.id = w.user_id AND u.anomaly_flagged_at IS NOT NULL)"""
        )
        return cur.rowcount


def cancel_revoked(pool: ConnectionPool, *, strict: bool = False, receipts: ReceiptIssuer | None = None) -> int:
    """SEC-W5 completion: cancel the open withdrawals to revoked addresses (``ADDRESS_REVOKED``)."""
    with pool.connection() as conn:
        addresses = [
            (UUID(str(r[0])), UUID(str(r[1])))
            for r in conn.execute(
                """SELECT DISTINCT a.id, a.user_id FROM withdrawal_address a JOIN withdrawal w ON w.address_id = a.id
                    WHERE a.status = 'REVOKED' AND w.status NOT IN ('FINAL','REJECTED','CANCEL_PENDING_PROOF')"""
            ).fetchall()
        ]
        todo = [(user, open_withdrawals(conn, aid)) for aid, user in addresses]
        conn.rollback()
    return sum(
        len(cancel_for_revoked(pool, ids, actor_user_id=user, receipts=receipts, strict=strict)) for user, ids in todo
    )


@dataclass(slots=True)
class RunReport:
    approved: int = 0
    sent: int = 0
    finalized: int = 0
    released: int = 0
    transfer_fees: int = 0
    flagged: int = 0
    revoked_cancelled: int = 0
    errors: list[str] = field(default_factory=list)


def _each(ids: list[UUID], fn: Callable[[UUID], bool], report: RunReport) -> int:
    done = 0
    for item in ids:
        try:
            done += 1 if fn(item) else 0
        except (DomainError, TransientError) as exc:  # lost a race or busy: next round
            report.errors.append(f"{item}: {type(exc).__name__}: {exc}")
    return done


def approve_due(pool: ConnectionPool, *, strict: bool = False, report: RunReport | None = None) -> int:
    report = report or RunReport()
    ids = _ids(
        pool,
        """SELECT id FROM withdrawal
           WHERE (status = 'REQUESTED' OR (status = 'COOLING_OFF' AND cooling_off_until <= yb_now()))
             AND (NOT review_required OR review_decision = 'APPROVED')
           ORDER BY requested_at""",
    )

    def one(wid: UUID) -> bool:
        try:
            return approve(pool, wid, strict=strict).status is WithdrawalStatus.APPROVED
        except InvalidState:
            return False

    return _each(ids, one, report)


def run_once(pool: ConnectionPool, *, strict: bool = False, auto_approve: bool = True,
             receipts: ReceiptIssuer | None = None) -> RunReport:  # fmt: skip
    report = RunReport()
    report.flagged = flag_anomalies(pool)
    report.revoked_cancelled = cancel_revoked(pool, strict=strict, receipts=receipts)
    if auto_approve:
        report.approved = approve_due(pool, strict=strict, report=report)
    report.sent = _each(
        _ids(pool, "SELECT id FROM withdrawal WHERE status = 'APPROVED' ORDER BY approved_at"),
        lambda w: mark_sent_one(pool, w, strict=strict),
        report,
    )
    report.finalized = _each(
        _ids(
            pool,
            """SELECT w.id FROM withdrawal w JOIN chain_obligation o ON o.withdrawal_id = w.id
                 JOIN chain_intent i ON i.obligation_id = o.id
               WHERE i.status = 'FINAL' AND w.status NOT IN ('FINAL','REJECTED') ORDER BY i.updated_at""",
        ),
        lambda w: finalize(pool, w, strict=strict, receipts=receipts),
        report,
    )
    report.released = _each(
        _ids(pool, "SELECT id FROM withdrawal WHERE status = 'CANCEL_PENDING_PROOF' ORDER BY cancel_requested_at"),
        lambda w: complete_cancellation(pool, w, strict=strict, receipts=receipts),
        report,
    )
    report.transfer_fees = _each(
        _ids(
            pool,
            """SELECT o.id FROM chain_obligation o JOIN chain_intent i ON i.obligation_id = o.id
               WHERE o.kind = 'RESERVE_TRANSFER' AND i.status = 'FINAL'
                 AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.obligation_id = o.id) ORDER BY i.updated_at""",
        ),
        lambda o: post_reserve_transfer_fee(pool, o, strict=strict),
        report,
    )
    return report


__all__ = [
    "RunReport",
    "approve_due",
    "cancel_revoked",
    "complete_cancellation",
    "finalize",
    "flag_anomalies",
    "get",
    "mark_sent_one",
    "post_reserve_transfer_fee",
    "run_once",
]
