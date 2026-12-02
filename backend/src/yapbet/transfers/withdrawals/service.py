"""Withdrawal lifecycle of the application (state machines §11.2; M1.2 contract §6.2, §7).

Every operation is one ``READ COMMITTED`` transaction with the contract's lock order: the withdrawal row (``ITEM``),
its obligation (``OBLIGATION``), the ledger accounts (``LEDGER_ACCOUNTS``, one call), the audit chain last. The
database is the backstop for every rule below (``withdrawal_transition_guard``, the review CHECKs,
``chain_obligation_guard``, ``chain_obligation_cancel_guard``, ``posting_check``, ``withdrawal_status_check``); the
service checks first and raises the taxonomy errors of ``yapbet.errors``.

Money rules:

* WD-1 request: ``WITHDRAWAL_REQUEST`` member → ``pending_withdrawal:{id}`` (gross) in the request transaction.
* WD-2 fee: ``fee_reserved = min_fee (+ account_creation_fee if the address does not exist at the preview)``;
  ``net = gross − fee_reserved ≥ 1``. The obligation pays ``net`` with ``max_fee = fee_reserved``.
* WD-3 final: ``WITHDRAWAL_FINAL`` pending −gross, chain_reserve +net, network_fees +fee **signed and executed**,
  member +(gross − net − fee) (the unused surcharge, else nothing).
* WD-4 release: ``WITHDRAWAL_REJECT`` only when no signed transaction capable of execution exists (no obligation, or
  obligation ``CANCELLED`` from ``NEVER_SIGNED``/``PROVEN_NOT_EXECUTED``); otherwise ``CANCEL_PENDING_PROOF``.
* WD-6 fee waiver: the whole available balance of a ``CLOSING`` account; ``FEE_WAIVER`` operator_fees → pending
  (``fee_reserved``) at the request; at ``FINAL`` the unused reserve returns to operator_fees.

M1.5 (stream C):

* SEC-W8 security hold: while ``app_user.security_hold_until`` (set by an e-mail change or an operator reassignment,
  stream A) is in the future, every request enters ``COOLING_OFF`` until at least then — even to a verified address —
  and approval is refused until it has passed (a hold set after the request is honoured too). A verification during
  the hold lifts nothing: ``cooling_off_until`` is fixed at the request.
* A ``SUSPENDED`` account cannot request (``ACCOUNT_SUSPENDED``) and its open withdrawals are not approved (SEC-GR4).
* SEC-W7 anomaly flag (``app_user.anomaly_flagged_at``): a request is flagged for review; an open withdrawal of a
  flagged account is not approved without an approving review (the worker flags it, :mod:`.worker`).
* A revoked address (SEC-W5) is never approved; the request reads the address ``FOR SHARE`` so a request and a
  revocation serialise (the revocation then finds the request and cancels it).
* Account receipts (``yapbet.withdrawal-receipt/1``) at ``REQUESTED``, ``REJECTED`` (and ``FINAL`` in the worker) in
  the balance-changing transaction when a :class:`~yapbet.transfers.receipts.ReceiptIssuer` is given; the member's
  e-mails (SEC-W3) and the SEC-AL2 audit events in the same transaction.
* Transaction-scoped :func:`cancel_tx` and :func:`revoke_address_tx` for the API (commit with the idempotency
  record, M1.3 contracts §9.1).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid7

from psycopg_pool import ConnectionPool

from yapbet import failpoints
from yapbet.audit import events as audit
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.errors import (
    AddressInvalid,
    FeeChanged,
    Forbidden,
    InsufficientBalance,
    InvalidState,
    NotFound,
    ValidationFailed,
    WithdrawalAlreadyFinal,
    WithdrawalBelowFee,
    WithdrawalLimitExceeded,
)
from yapbet.freeze import flags as freeze
from yapbet.freeze.flags import Operation
from yapbet.ledger import naming
from yapbet.ledger.contracts import (
    AccountKind,
    AddressStatus,
    CancelReason,
    ChainOp,
    ObligationExecState,
    ObligationKind,
    PostingKind,
    ReserveRole,
    ReviewDecision,
    WithdrawalStatus,
)
from yapbet.ledger.posting import Entry, create_account, find_account, lock_accounts, post
from yapbet.transfers import notices, obligations
from yapbet.transfers import receipts as account_receipts
from yapbet.transfers.obligations import CancelOutcome
from yapbet.transfers.receipts import ReceiptIssuer


class AccountSuspended(Forbidden):
    """SEC-GR4: a suspended account cannot withdraw (``403 ACCOUNT_SUSPENDED``)."""

    code = "ACCOUNT_SUSPENDED"


BIGINT_MAX = 2**63 - 1
COOLING_OFF = timedelta(hours=24)  # SEC-W4: an unverified address waits 24 h after its registration
DAILY_LIMIT_YIP = 1_000 * 1_000_000  # SEC-W6: 1 000 YAP per rolling 24 h
_W_COLUMNS = (
    "id, user_id, address_id, address, gross, fee_reserved, net, fee_waived, status, requested_at, "
    "cooling_off_until, approved_at, sent_at, final_at, rejected_at, reject_reason, cancel_requested_at, "
    "cancel_reason, review_required, review_decision, reviewed_by_user_id, reviewed_at"
)


@dataclass(frozen=True, slots=True)
class Withdrawal:
    id: UUID
    user_id: UUID
    address_id: UUID
    address: str
    gross: int
    fee_reserved: int
    net: int
    fee_waived: bool
    status: WithdrawalStatus
    requested_at: Any
    cooling_off_until: Any
    approved_at: Any
    sent_at: Any
    final_at: Any
    rejected_at: Any
    reject_reason: str | None
    cancel_requested_at: Any
    cancel_reason: str | None
    review_required: bool
    review_decision: str | None
    reviewed_by_user_id: UUID | None
    reviewed_at: Any

    @property
    def pending_amount(self) -> int:
        """What ``pending_withdrawal:{id}`` holds while open (gross, + the waived fee reserve)."""
        return self.gross + (self.fee_reserved if self.fee_waived else 0)


def _w(r: tuple[Any, ...]) -> Withdrawal:
    return Withdrawal(
        id=UUID(str(r[0])),
        user_id=UUID(str(r[1])),
        address_id=UUID(str(r[2])),
        address=r[3],
        gross=int(r[4]),
        fee_reserved=int(r[5]),
        net=int(r[6]),
        fee_waived=bool(r[7]),
        status=WithdrawalStatus(r[8]),
        requested_at=r[9],
        cooling_off_until=r[10],
        approved_at=r[11],
        sent_at=r[12],
        final_at=r[13],
        rejected_at=r[14],
        reject_reason=r[15],
        cancel_requested_at=r[16],
        cancel_reason=r[17],
        review_required=bool(r[18]),
        review_decision=r[19],
        reviewed_by_user_id=r[20],
        reviewed_at=r[21],
    )


@contextmanager
def _tx(pool: ConnectionPool, strict: bool) -> Iterator[Tx]:
    """One transaction whose database errors (including the deferred ones at commit) are translated."""
    with translate_db_errors(), transaction(pool, strict_lock_order=strict) as tx:
        yield tx


def _lock_withdrawal(tx: Tx, withdrawal_id: UUID) -> Withdrawal:
    row = tx.lock(
        LockLevel.ITEM, f"SELECT {_W_COLUMNS} FROM withdrawal WHERE id = %s FOR UPDATE", (withdrawal_id,),
        key=f"withdrawal:{withdrawal_id}",
    ).fetchone()  # fmt: skip
    if row is None:
        raise NotFound(f"withdrawal {withdrawal_id} not found")
    return _w(row)


def get(db: Any, withdrawal_id: UUID) -> Withdrawal:
    row = db.execute(f"SELECT {_W_COLUMNS} FROM withdrawal WHERE id = %s", (withdrawal_id,)).fetchone()
    if row is None:
        raise NotFound(f"withdrawal {withdrawal_id} not found")
    return _w(row)


def _singleton(db: Any, kind: AccountKind) -> UUID:
    acct = find_account(db, kind)
    if acct is None:
        raise InvalidState(f"the {kind} account is missing: run the singleton bootstrap")
    return acct


def _chain_fees(db: Any) -> tuple[int, int]:
    row = db.execute("SELECT min_fee, account_creation_fee FROM chain_network").fetchone()
    if row is None:
        raise InvalidState("chain_network is not configured")
    return int(row[0]), int(row[1])


def _audit(tx: Tx, action: str, actor: UUID | None, w: Withdrawal, reason: str | None = None) -> int:
    return audit.append(
        tx,
        actor_kind="SYSTEM" if actor is None else ("USER" if actor == w.user_id else "STAFF"),
        actor_id=actor,
        action=action,
        target_type="withdrawal",
        target_id=w.id,
        reason=reason,
    )


def _is_active_staff(db: Any, user_id: UUID | None) -> bool:
    if user_id is None:
        return False
    row = db.execute("SELECT 1 FROM staff_grant WHERE user_id = %s AND revoked_at IS NULL", (user_id,)).fetchone()
    return row is not None


# --- addresses ------------------------------------------------------------------------------------------------------


def verify_address_by_deposit(tx: Tx, *, user_id: UUID, sender: str, yap_tx_id: bytes) -> list[UUID]:
    """``UNVERIFIED → VERIFIED`` for the member's registered withdrawal address ``sender``, because an executed deposit
    from it was credited to that member by their deposit code (accounting §4.4 rule 4; REQ-W3; the deposit proves
    control of the address). Called by ``chain_ingest`` in the crediting transaction, after the posting.

    Nothing happens for a revoked or already verified address, an address the member never registered, or an
    address another member already verified (``withdrawal_address_verified_uq``: attribution by sender must stay
    unambiguous). Returns the ids of the addresses verified now."""
    rows = tx.execute(
        """UPDATE withdrawal_address a SET status = 'VERIFIED', verified_at = yb_now(), verified_by_yap_tx_id = %s
            WHERE a.user_id = %s AND a.address = %s AND a.status = 'UNVERIFIED'
              AND NOT EXISTS (SELECT 1 FROM withdrawal_address b WHERE b.address = a.address AND b.status = 'VERIFIED')
           RETURNING a.id""",
        (yap_tx_id, user_id, sender),
    ).fetchall()
    return [UUID(str(r[0])) for r in rows]


def register_address_tx(tx: Tx, *, user_id: UUID, address: str, label: str | None = None) -> tuple[UUID, bool]:
    """Transaction-scoped :func:`register_address` (M1.3 contracts §9.1): ``(address id, created)``; an address the
    member already registered returns its id with ``created = False``. ``created_at`` is the database clock
    ``yb_now()`` (TIME-1), so the SEC-W4 cooling-off follows the test clock."""
    if tx.execute("SELECT 1 FROM reserve_address WHERE address = %s", (address,)).fetchone():
        raise AddressInvalid("a reserve address cannot be a withdrawal address", params={"reason": "RESERVE_ADDRESS"})
    aid = uuid7()
    row = tx.execute(
        """INSERT INTO withdrawal_address (id, user_id, address, label, created_at) VALUES (%s, %s, %s, %s, yb_now())
           ON CONFLICT (user_id, address) DO NOTHING RETURNING id""",
        (aid, user_id, address, label),
    ).fetchone()
    if row is not None:
        return UUID(str(row[0])), True
    found = tx.execute(
        "SELECT id FROM withdrawal_address WHERE user_id = %s AND address = %s", (user_id, address)
    ).fetchone()
    assert found is not None
    return UUID(str(found[0])), False


def register_address(pool: ConnectionPool, *, user_id: UUID, address: str, label: str | None = None,
                     strict: bool = False) -> UUID:  # fmt: skip
    """Register a withdrawal address (``UNVERIFIED``; step-up and the Bech32m/HRP check are the API's, out of
    scope in M1.2). A reserve address is refused (``ADDRESS_INVALID``, reason ``RESERVE_ADDRESS``)."""
    with _tx(pool, strict) as tx:
        return register_address_tx(tx, user_id=user_id, address=address, label=label)[0]


@dataclass(frozen=True, slots=True)
class Revocation:
    address_id: UUID
    revoked: bool  # False: it was already revoked (revoking twice is a no-op)
    open_withdrawals: list[UUID]  # the member's non-terminal withdrawals to it, cancelled after the commit


def revoke_address_tx(tx: Tx, *, user_id: UUID, address_id: UUID) -> Revocation:
    """Transaction-scoped revocation (SEC-W5): ``REVOKED`` at once (``NOT_FOUND`` for an unknown or another member's
    address; a second revocation changes nothing). The open withdrawals to it are returned for :func:`cancel` (one
    item per transaction, M1.2 contract §7) — until then none of them can be approved (:func:`approve_tx`), and the
    worker's ``cancel_revoked`` step completes the cancellation after a crash."""
    row = tx.execute(
        "SELECT status FROM withdrawal_address WHERE id = %s AND user_id = %s FOR UPDATE", (address_id, user_id)
    ).fetchone()
    if row is None:
        raise NotFound("withdrawal address not found")
    revoked = AddressStatus(row[0]) is not AddressStatus.REVOKED
    if revoked:
        tx.execute("UPDATE withdrawal_address SET status = 'REVOKED', revoked_at = yb_now() WHERE id = %s",
                   (address_id,))  # fmt: skip
        audit.append(tx, actor_kind="USER", actor_id=user_id, action="WITHDRAWAL_ADDRESS_REVOKED",
                     target_type="withdrawal_address", target_id=address_id)  # fmt: skip
    return Revocation(address_id, revoked, open_withdrawals(tx, address_id))


def open_withdrawals(db: Any, address_id: UUID) -> list[UUID]:
    """Withdrawals to ``address_id`` that a revocation still has to cancel (not terminal, not already pending a
    proof)."""
    return [
        UUID(str(r[0]))
        for r in db.execute(
            """SELECT id FROM withdrawal WHERE address_id = %s
                  AND status NOT IN ('FINAL','REJECTED','CANCEL_PENDING_PROOF') ORDER BY requested_at""",
            (address_id,),
        ).fetchall()
    ]


def cancel_for_revoked(pool: ConnectionPool, withdrawal_ids: list[UUID], *, actor_user_id: UUID | None,
                       receipts: ReceiptIssuer | None = None, strict: bool = False) -> list[CancelResult]:  # fmt: skip
    """Cancel each open withdrawal of a revoked address (reason ``ADDRESS_REVOKED``), one transaction each; one that
    moved on meanwhile (final, rejected) is skipped."""
    done = []
    for wid in withdrawal_ids:
        with suppress(InvalidState, WithdrawalAlreadyFinal):
            done.append(cancel(pool, wid, reason=CancelReason.ADDRESS_REVOKED, actor_user_id=actor_user_id,
                               receipts=receipts, strict=strict))  # fmt: skip
    return done


def revoke_address(pool: ConnectionPool, *, user_id: UUID, address_id: UUID, strict: bool = False,
                   receipts: ReceiptIssuer | None = None) -> list[UUID]:  # fmt: skip
    """Revoke an address and cancel the member's open withdrawals to it (SEC-W5, reason ``ADDRESS_REVOKED``).

    M1.2 behaviour kept for its callers: an already revoked address is ``INVALID_STATE``."""
    with _tx(pool, strict) as tx:
        r = revoke_address_tx(tx, user_id=user_id, address_id=address_id)
        if not r.revoked:
            raise InvalidState("address not found or already revoked")
    cancel_for_revoked(pool, r.open_withdrawals, actor_user_id=user_id, receipts=receipts, strict=strict)
    return r.open_withdrawals


# --- request ------------------------------------------------------------------------------------------------------


def quote_fee(db: Any, *, address_exists: bool) -> int:
    """WD-2 fee: ``min_fee`` (+ ``account_creation_fee`` when the address does not exist on chain at the preview;
    the caller learns existence from the own node — the gateway's preview, not the application)."""
    min_fee, creation = _chain_fees(db)
    return min_fee + (0 if address_exists else creation)


def _request_checks(tx: Tx, user_id: UUID, address_id: UUID) -> tuple[tuple[Any, ...], Any, bool]:
    """The account and address rules of a request: ``(address row, cooling_off_until or None, anomaly flagged)``."""
    user = tx.execute(
        "SELECT status, security_hold_until, anomaly_flagged_at FROM app_user WHERE id = %s", (user_id,)
    ).fetchone()
    if user is None:
        raise NotFound("the member has no account")
    if user[0] == "SUSPENDED":
        raise AccountSuspended("the account is suspended")
    # the address row FOR SHARE (not a tracked item lock: a sub-row of this request): a concurrent revocation either
    # committed first (REVOKED is seen here) or waits for this request and then cancels it (SEC-W5)
    addr = tx.execute(
        "SELECT address, status, created_at FROM withdrawal_address WHERE id = %s AND user_id = %s FOR SHARE",
        (address_id, user_id),
    ).fetchone()
    if addr is None:
        raise NotFound("withdrawal address not found")
    if AddressStatus(addr[1]) is AddressStatus.REVOKED:
        raise AddressInvalid("the address is revoked", params={"reason": "REVOKED"})
    cooling_until = addr[2] + COOLING_OFF if AddressStatus(addr[1]) is AddressStatus.UNVERIFIED else None
    hold = user[1]
    if hold is not None and hold > tx.now():  # SEC-W8: even a verified address waits until the hold ends
        cooling_until = hold if cooling_until is None else max(cooling_until, hold)
    return tuple(addr), cooling_until, user[2] is not None


def request_tx(
    tx: Tx,
    *,
    user_id: UUID,
    address_id: UUID,
    gross: int,
    address_exists: bool,
    echoed_fee: int | None = None,
    review_required: bool = False,
    fee_waived: bool = False,
    withdrawal_id: UUID | None = None,
    receipts: ReceiptIssuer | None = None,
) -> Withdrawal:
    """Transaction-scoped :func:`request` (M1.3 contracts §9.1): the effect commits with the caller's transaction (the
    API's idempotency record). The single production caller is ``createWithdrawal`` (T-SEC-48)."""
    if isinstance(gross, bool) or not isinstance(gross, int) or not 1 <= gross <= BIGINT_MAX:
        raise ValidationFailed("gross is an integer number of yip between 1 and 2^63 − 1")
    wid = withdrawal_id or uuid7()
    # accounting §9.5 through the single freeze check (best effort without a lock; signing re-checks in the
    # database: obligation_signing_guard); a waived fee leaves R from operator funds (FEE_WAIVER)
    freeze.check(tx, Operation.WITHDRAWAL_REQUEST)
    if fee_waived:
        freeze.check(tx, Operation.FEE_WAIVER)
    fee = quote_fee(tx, address_exists=address_exists)
    if echoed_fee is not None and echoed_fee != fee:
        raise FeeChanged("the network fee changed", params={"fee": str(fee)})
    net = gross if fee_waived else gross - fee
    if net < 1:
        raise WithdrawalBelowFee("the amount does not cover the network fee", params={"fee": str(fee)})
    addr, cooling_until, flagged = _request_checks(tx, user_id, address_id)
    review_required = review_required or flagged  # SEC-W7 anomaly flag
    tx.mark(LockLevel.ITEM, f"withdrawal:{wid}")  # the new row
    tx.execute(
        """INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, fee_waived, status,
                   requested_at, cooling_off_until, review_required)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, yb_now(), %s, %s)""",
        (wid, user_id, address_id, addr[0], gross, fee, net, fee_waived,
         WithdrawalStatus.COOLING_OFF if cooling_until is not None else WithdrawalStatus.REQUESTED,
         cooling_until, review_required),
    )  # fmt: skip
    member = find_account(tx, AccountKind.MEMBER, user_id)
    if member is None:
        raise NotFound("the member has no account")
    pending = create_account(tx, AccountKind.PENDING_WITHDRAWAL, wid)
    accounts = [member, pending]
    if fee_waived:
        accounts.append(_singleton(tx, AccountKind.OPERATOR_FEES))
    locked = lock_accounts(tx, accounts)
    if locked[member].balance < gross:
        raise InsufficientBalance("the available balance does not cover the amount")
    if fee_waived and locked[member].balance != gross:
        raise ValidationFailed("a fee-free final withdrawal takes the whole available balance (WD-6)")
    if fee_waived and locked[accounts[2]].balance < fee:
        raise InsufficientBalance("operator fees cannot cover the waived fee")
    recent = tx.execute(
        """SELECT coalesce(sum(gross), 0) FROM withdrawal WHERE user_id = %s AND id <> %s
             AND status <> 'REJECTED' AND requested_at > yb_now() - interval '24 hours'""",
        (user_id, wid),
    ).fetchone()
    if recent is not None and int(recent[0]) + gross > DAILY_LIMIT_YIP:
        raise WithdrawalLimitExceeded("the 24-hour withdrawal limit would be exceeded")
    post(tx, PostingKind.WITHDRAWAL_REQUEST, naming.withdrawal(wid, "request"),
         [Entry(member, -gross), Entry(pending, gross)], user_id=user_id, withdrawal_id=wid)  # fmt: skip
    if fee_waived:
        post(tx, PostingKind.FEE_WAIVER, naming.withdrawal(wid, "fee-waiver"),
             [Entry(accounts[2], -fee), Entry(pending, fee)], user_id=user_id, withdrawal_id=wid)  # fmt: skip
    w = get(tx, wid)
    account_receipts.withdrawal_stage(tx, receipts, w, "REQUESTED")
    notices.withdrawal(tx, w, "withdrawal_requested")
    _audit(tx, "WITHDRAWAL_REQUESTED", user_id, w)
    return w


def request(
    pool: ConnectionPool,
    *,
    user_id: UUID,
    address_id: UUID,
    gross: int,
    address_exists: bool,
    echoed_fee: int | None = None,
    review_required: bool = False,
    fee_waived: bool = False,
    withdrawal_id: UUID | None = None,
    strict: bool = False,
    receipts: ReceiptIssuer | None = None,
) -> Withdrawal:
    """WD-1: create the withdrawal and move ``gross`` member → pending in one transaction.

    Step-up, the API idempotency key and the address checks are the API's (out of scope in M1.2); the address must be
    the member's and not revoked. ``REQUESTED`` for a verified address, ``COOLING_OFF`` for an unverified one
    (SEC-W4). ``echoed_fee`` is the fee the client was shown (``FEE_CHANGED`` when it differs)."""
    with _tx(pool, strict) as tx:
        return request_tx(
            tx, user_id=user_id, address_id=address_id, gross=gross, address_exists=address_exists,
            echoed_fee=echoed_fee, review_required=review_required, fee_waived=fee_waived,
            withdrawal_id=withdrawal_id, receipts=receipts,
        )  # fmt: skip


# --- review and approval ------------------------------------------------------------------------------------------


def require_review(pool: ConnectionPool, withdrawal_id: UUID, *, strict: bool = False) -> Withdrawal:
    """Flag a withdrawal for staff review before approval (SEC-W7); never dropped once set."""
    with _tx(pool, strict) as tx:
        w = _lock_withdrawal(tx, withdrawal_id)
        if w.status not in (WithdrawalStatus.REQUESTED, WithdrawalStatus.COOLING_OFF):
            raise InvalidState(f"a review can be required only before approval (status {w.status})")
        tx.execute("UPDATE withdrawal SET review_required = true WHERE id = %s", (w.id,))
        return get(tx, w.id)


def _release(tx: Tx, w: Withdrawal) -> None:
    """``WITHDRAWAL_REJECT``: pending → member (gross) [+ the waived reserve → operator_fees]. The caller has set the
    withdrawal ``REJECTED`` (and its obligation ``CANCELLED``, if any) in this transaction; ``posting_check``
    refuses the release otherwise (ACC-23)."""
    pending = find_account(tx, AccountKind.PENDING_WITHDRAWAL, w.id)
    member = find_account(tx, AccountKind.MEMBER, w.user_id)
    assert pending is not None and member is not None
    entries = [Entry(pending, -w.pending_amount), Entry(member, w.gross)]
    if w.fee_waived:
        entries.append(Entry(_singleton(tx, AccountKind.OPERATOR_FEES), w.fee_reserved))
    lock_accounts(tx, (e.account_id for e in entries))
    post(tx, PostingKind.WITHDRAWAL_REJECT, naming.withdrawal(w.id, "reject"), entries,
         user_id=w.user_id, withdrawal_id=w.id)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ReviewResult:
    withdrawal: Withdrawal
    audit_seq: int  # the audit event of the decision (SEC-ST5)


def decide_review_tx(tx: Tx, withdrawal_id: UUID, *, staff_user_id: UUID, decision: ReviewDecision,
                     reason: str | None = None, receipts: ReceiptIssuer | None = None) -> ReviewResult:  # fmt: skip
    """Transaction-scoped :func:`decide_review` (M1.3 contracts §9.1); ``reason`` is the staff reason recorded in the
    audit event (mandatory through the API, SEC-ST5) — never shown to the member, who is told the category only
    (``STAFF_REJECTED``). Audit actions ``STAFF_WITHDRAWAL_APPROVED`` / ``STAFF_WITHDRAWAL_REJECTED`` (SEC-AL2)."""
    decision = ReviewDecision(decision)
    w = _lock_withdrawal(tx, withdrawal_id)
    if not w.review_required:
        raise InvalidState("this withdrawal needs no review")
    if w.review_decision is not None:
        raise InvalidState("the review decision is recorded once")
    if w.status not in (WithdrawalStatus.REQUESTED, WithdrawalStatus.COOLING_OFF):
        raise InvalidState(f"reviewed only before approval (status {w.status})")
    if staff_user_id == w.user_id or not _is_active_staff(tx, staff_user_id):
        raise Forbidden("reviewed by an active staff member other than the member")
    if decision is ReviewDecision.APPROVED:
        tx.execute(
            """UPDATE withdrawal SET review_decision = 'APPROVED', reviewed_by_user_id = %s, reviewed_at = yb_now()
               WHERE id = %s""",
            (staff_user_id, w.id),
        )
    else:
        tx.execute(
            """UPDATE withdrawal SET review_decision = 'REJECTED', reviewed_by_user_id = %s, reviewed_at = yb_now(),
                      status = 'REJECTED', reject_reason = 'STAFF_REJECTED', rejected_at = yb_now()
               WHERE id = %s""",
            (staff_user_id, w.id),
        )
        _release(tx, w)
    seq = _audit(tx, f"STAFF_WITHDRAWAL_{decision.value}", staff_user_id, w, reason)
    after = get(tx, w.id)
    if decision is ReviewDecision.REJECTED:
        account_receipts.withdrawal_stage(tx, receipts, after, "REJECTED")
        notices.withdrawal(tx, after, "withdrawal_rejected", end_reason="STAFF_REJECTED")
    else:
        notices.withdrawal(tx, after, "withdrawal_approved")
    return ReviewResult(after, seq)


def decide_review(pool: ConnectionPool, withdrawal_id: UUID, *, staff_user_id: UUID, decision: ReviewDecision,
                  strict: bool = False) -> Withdrawal:  # fmt: skip
    """Record the staff decision once (SEC-W7). ``REJECTED`` ends the withdrawal ``REJECTED``/``STAFF_REJECTED`` in the
    same statement and releases the funds (no obligation exists before approval)."""
    with _tx(pool, strict) as tx:
        return decide_review_tx(tx, withdrawal_id, staff_user_id=staff_user_id, decision=decision).withdrawal


def _approval_blockers(tx: Tx, w: Withdrawal, now: Any) -> None:
    """M1.5 conditions read under the withdrawal lock: the address not revoked (SEC-W5), the account not suspended
    (SEC-GR4), no active security hold (SEC-W8), no anomaly flag without an approving review (SEC-W7)."""
    row = tx.execute(
        """SELECT a.status, u.status, u.security_hold_until, u.anomaly_flagged_at
             FROM withdrawal_address a JOIN app_user u ON u.id = a.user_id WHERE a.id = %s""",
        (w.address_id,),
    ).fetchone()
    assert row is not None
    if row[0] == AddressStatus.REVOKED:
        raise InvalidState("the address is revoked", params={"reason": "ADDRESS_REVOKED"})
    if row[1] == "SUSPENDED":
        raise InvalidState("the account is suspended", params={"reason": "ACCOUNT_SUSPENDED"})
    if row[2] is not None and now < row[2]:
        raise InvalidState("the account's security hold has not ended", params={"reason": "SECURITY_HOLD"})
    if row[3] is not None and w.review_decision != ReviewDecision.APPROVED:
        raise InvalidState("staff review required before approval", params={"reason": "REVIEW_REQUIRED"})


def approve_tx(tx: Tx, withdrawal_id: UUID) -> Withdrawal:
    """Transaction-scoped :func:`approve` (M1.3 contracts §9.1)."""
    w = _lock_withdrawal(tx, withdrawal_id)
    if w.status is WithdrawalStatus.APPROVED:
        return w
    if w.status not in (WithdrawalStatus.REQUESTED, WithdrawalStatus.COOLING_OFF):
        raise InvalidState(f"cannot approve a {w.status} withdrawal")
    if w.review_required and w.review_decision != ReviewDecision.APPROVED:
        raise InvalidState("staff review required before approval", params={"reason": "REVIEW_REQUIRED"})
    now = tx.now()
    if w.status is WithdrawalStatus.COOLING_OFF and w.cooling_off_until is not None and now < w.cooling_off_until:
        raise InvalidState("the cooling-off period has not ended", params={"reason": "COOLING_OFF"})
    _approval_blockers(tx, w, now)
    freeze.check(tx, Operation.WITHDRAWAL_APPROVAL)  # under the withdrawal lock (contract §8.1)
    hot = tx.execute(
        "SELECT address FROM reserve_address WHERE role = %s AND retired_at IS NULL", (ReserveRole.HOT,)
    ).fetchone()
    if hot is None:
        raise InvalidState("no active hot reserve address")
    tx.execute("UPDATE withdrawal SET status = 'APPROVED', approved_at = yb_now() WHERE id = %s", (w.id,))
    obligations.create(
        tx,
        ObligationKind.WITHDRAWAL,
        sender=hot[0],
        recipient=w.address,
        op=ChainOp.TRANSFER,
        amount=w.net,
        max_fee=w.fee_reserved,
        memo=obligations.EMPTY_MEMO,
        key=naming.withdrawal_obligation(w.id),
        withdrawal_id=w.id,
    )
    return get(tx, w.id)


def approve(pool: ConnectionPool, withdrawal_id: UUID, *, strict: bool = False) -> Withdrawal:
    """``REQUESTED``/``COOLING_OFF`` → ``APPROVED`` and the obligation with fixed terms (sender = the active hot
    address, recipient = the address, amount = net, ``max_fee = fee_reserved``, an empty memo). Refused without an
    approving review decision when one is required, before the cooling-off ends, and while withdrawals are frozen
    (read under the withdrawal lock). Idempotent for an already approved withdrawal."""
    with _tx(pool, strict) as tx:
        return approve_tx(tx, withdrawal_id)


# --- cancellation -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CancelResult:
    withdrawal: Withdrawal
    released: bool  # True: WITHDRAWAL_REJECT posted; False: CANCEL_PENDING_PROOF (funds stay pending)


def cancel_tx(tx: Tx, withdrawal_id: UUID, *, reason: CancelReason, actor_user_id: UUID | None,
              receipts: ReceiptIssuer | None = None) -> CancelResult:  # fmt: skip
    """Transaction-scoped :func:`cancel` (M1.3 contracts §9.1): the release (or the cancel request), the
    ``REJECTED`` receipt, the member's notice and the audit event commit with the caller's transaction."""
    reason = CancelReason(reason)
    if reason is CancelReason.STAFF_CANCELLED:
        raise ValidationFailed("STAFF_CANCELLED is for returns and reserve transfers")
    w = _lock_withdrawal(tx, withdrawal_id)
    if reason is CancelReason.MEMBER_CANCELLED and actor_user_id != w.user_id:
        raise Forbidden("only the member cancels their own withdrawal")
    if reason is CancelReason.STAFF_REJECTED and not _is_active_staff(tx, actor_user_id):
        raise Forbidden("staff rejection needs an active staff member")
    if w.status is WithdrawalStatus.FINAL:
        raise WithdrawalAlreadyFinal("the withdrawal executed")
    if w.status is WithdrawalStatus.REJECTED:
        raise InvalidState("the withdrawal is already rejected")
    if w.status is WithdrawalStatus.CANCEL_PENDING_PROOF:  # already requested: idempotent, unless it executed
        pending_ob = obligations.find_for_withdrawal(tx, w.id)
        if pending_ob is not None and obligations.exec_state(tx, pending_ob.id) is ObligationExecState.EXECUTED:
            raise WithdrawalAlreadyFinal("the withdrawal executed; it is being finalised")
        return CancelResult(w, released=False)
    if w.status in (WithdrawalStatus.REQUESTED, WithdrawalStatus.COOLING_OFF):
        tx.execute(
            "UPDATE withdrawal SET status = 'REJECTED', reject_reason = %s, rejected_at = yb_now() WHERE id = %s",
            (reason, w.id),
        )
        _release(tx, w)
        _audit(tx, "WITHDRAWAL_CANCELLED", actor_user_id, w, reason)
        return _released(tx, w.id, receipts, reason)
    ob = obligations.find_for_withdrawal(tx, w.id)
    if ob is None:  # APPROVED and SENT always have one (approval creates it)
        raise InvalidState(f"withdrawal {w.id} has no obligation")
    failpoints.hit("withdrawal.cancel.before_obligation_lock")
    outcome = obligations.cancel(tx, ob.id, reason, actor_user_id)
    failpoints.hit("withdrawal.cancel.after_obligation_lock")
    if outcome is CancelOutcome.EXECUTED:
        raise WithdrawalAlreadyFinal("the withdrawal executed; it is being finalised")
    if outcome is CancelOutcome.CANCELLED:
        tx.execute(
            "UPDATE withdrawal SET status = 'REJECTED', reject_reason = %s, rejected_at = yb_now() WHERE id = %s",
            (reason, w.id),
        )
        _release(tx, w)
        _audit(tx, "WITHDRAWAL_CANCELLED", actor_user_id, w, reason)
        return _released(tx, w.id, receipts, reason)
    tx.execute(
        """UPDATE withdrawal SET status = 'CANCEL_PENDING_PROOF', cancel_reason = %s,
                  cancel_requested_at = yb_now() WHERE id = %s""",
        (reason, w.id),
    )
    _audit(tx, "WITHDRAWAL_CANCEL_REQUESTED", actor_user_id, w, reason)
    return CancelResult(get(tx, w.id), released=False)


def _released(tx: Tx, withdrawal_id: UUID, receipts: ReceiptIssuer | None, reason: str) -> CancelResult:
    """After a ``WITHDRAWAL_REJECT``: the ``REJECTED`` receipt and the member's notice (category only)."""
    w = get(tx, withdrawal_id)
    account_receipts.withdrawal_stage(tx, receipts, w, "REJECTED")
    notices.withdrawal(tx, w, "withdrawal_rejected", end_reason=str(reason))
    return CancelResult(w, released=True)


def cancel(pool: ConnectionPool, withdrawal_id: UUID, *, reason: CancelReason, actor_user_id: UUID | None,
           strict: bool = False, receipts: ReceiptIssuer | None = None) -> CancelResult:  # fmt: skip
    """Member cancellation, staff rejection, address revocation or ``FEE_INCREASED`` (WD-4).

    Releases at once when nothing was signed (``REQUESTED``, ``COOLING_OFF``, obligation ``NEVER_SIGNED``) or every
    attempt is proven not executed; otherwise ``CANCEL_PENDING_PROOF`` (no signing, no broadcast, funds stay pending
    until the proof or the execution). After execution: ``WITHDRAWAL_ALREADY_FINAL``."""
    with _tx(pool, strict) as tx:
        return cancel_tx(tx, withdrawal_id, reason=reason, actor_user_id=actor_user_id, receipts=receipts)
