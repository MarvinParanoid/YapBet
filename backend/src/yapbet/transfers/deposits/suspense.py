"""Suspense deposits: staff attribution and returns to the sender (state machines §11.1, §11.3; accounting §4.4, §9.3).

* :func:`attribute` — ``SUSPENSE → CREDITED`` after the member proved control of the sender address: posting
  ``DEPOSIT_CREDIT`` ``suspense_deposit → member`` (key ``deposit:{yap_tx_id}:attribute``, no chain transaction).
  Refused (``INVALID_STATE``, ``AMBIGUOUS_OBLIGATION``) while a return obligation exists that is not ``CANCELLED``
  (ACC-23; ``posting_check`` is the backstop).
* :func:`request_return` — a ``DEPOSIT_RETURN`` obligation (stream B's API) paying ``amount − min_fee`` back to the
  sender with ``max_fee = min_fee`` (the sender exists on chain, so no creation surcharge). A deposit that cannot pay
  the fee (``amount ≤ min_fee``) stays in suspense (``NET_TOO_SMALL``, vector LED-03). Frozen with withdrawals.
* :func:`cancel_return` — ``CANCELLED`` at once if nothing was signed or every attempt is proven not executed,
  otherwise ``CANCEL_REQUESTED`` (attribution stays blocked until the proof, T-CONC-34, LED-24).
* :func:`finalise_returns` (worker) — a return whose intent is ``FINAL``: ``SUSPENSE → RETURNED`` and
  ``DEPOSIT_RETURN`` ``suspense_deposit → chain_reserve (net) + network_fees (fee)`` (P21), also when a cancel was
  requested too late.
* :func:`complete_return_cancellations` (worker) — a ``CANCEL_REQUESTED`` return that became ``PROVEN_NOT_EXECUTED``
  is ``CANCELLED`` (the deposit stays ``SUSPENSE``, attributable or returnable again).

Lock order (contract §7): the deposit row (``ITEM``), its obligation (``OBLIGATION``), ledger accounts, audit.

M1.5 (stream C, SEC-W12, SEC-ST9): the staff API uses the transaction-scoped variants :func:`attribute_tx` and
:func:`request_return_tx` (commit with the idempotency record), which record the staff reason and the SEC-AL2 actions
``STAFF_DEPOSIT_ATTRIBUTED`` / ``STAFF_DEPOSIT_RETURNED``; an attribution also issues the member's signed deposit
receipt (attribution ``STAFF``) and notice. :func:`list_suspense` is the staff console list (oldest first).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.audit import events as audit
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.errors import Forbidden, InvalidState, NotFound
from yapbet.evidence.log import format_timestamp
from yapbet.freeze.flags import Operation
from yapbet.freeze.flags import check as check_freeze
from yapbet.ledger import naming
from yapbet.ledger.contracts import (
    AccountKind,
    CancelReason,
    ChainOp,
    DepositStatus,
    ObligationCancelState,
    ObligationExecState,
    ObligationKind,
    PostingKind,
)
from yapbet.ledger.posting import Entry, create_account, ensure_singleton_accounts, lock_accounts, post
from yapbet.transfers import notices, obligations
from yapbet.transfers import receipts as account_receipts
from yapbet.transfers.deposits import codes
from yapbet.transfers.deposits.sealing import DepositCodeSealer
from yapbet.transfers.receipts import ReceiptIssuer


@dataclass(frozen=True, slots=True)
class SuspenseDeposit:
    id: UUID
    yap_tx_id: bytes
    status: DepositStatus
    purpose: str
    sender: str
    amount: int


@dataclass(frozen=True, slots=True)
class StaffDepositAction:
    """The outcome of a staff suspense action: the deposit, the ``seq`` of its audit event (SEC-ST5) and what it
    created (the credit posting, or the return obligation)."""

    deposit_id: UUID
    audit_seq: int
    posting_id: UUID | None = None
    obligation_id: UUID | None = None


@contextmanager
def _tx(pool: ConnectionPool, strict: bool) -> Iterator[Tx]:
    with translate_db_errors(), transaction(pool, strict_lock_order=strict) as tx:
        yield tx


def _lock_deposit(tx: Tx, deposit_id: UUID) -> SuspenseDeposit:
    r = tx.lock(
        LockLevel.ITEM,
        """SELECT d.id, d.yap_tx_id, d.status, d.purpose, t.sender, t.amount
             FROM deposit d JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id WHERE d.id = %s FOR UPDATE OF d""",
        (deposit_id,),
        key=f"deposit:{deposit_id}",
    ).fetchone()
    if r is None:
        raise NotFound(f"deposit {deposit_id} not found")
    return SuspenseDeposit(UUID(str(r[0])), bytes(r[1]), DepositStatus(r[2]), str(r[3]), str(r[4]), int(r[5]))


def _require_staff(tx: Tx, user_id: UUID) -> None:
    row = tx.execute(
        """SELECT 1 FROM staff_grant g JOIN app_user u ON u.id = g.user_id
            WHERE g.user_id = %s AND g.role = 'OPERATOR' AND g.revoked_at IS NULL AND u.status = 'ACTIVE'""",
        (user_id,),
    ).fetchone()
    if row is None:
        raise Forbidden("only an active operator handles suspense deposits")


def _open_return(tx: Tx, deposit_id: UUID) -> UUID | None:
    r = tx.execute(
        "SELECT id FROM chain_obligation WHERE deposit_id = %s AND cancel_state <> 'CANCELLED'", (deposit_id,)
    ).fetchone()
    return None if r is None else UUID(str(r[0]))


def _require_suspense(d: SuspenseDeposit) -> None:
    if d.status is not DepositStatus.SUSPENSE:
        raise InvalidState(f"deposit is {d.status}, not SUSPENSE", params={"status": d.status.value})


def attribute_tx(tx: Tx, deposit_id: UUID, *, user_id: UUID, staff_user_id: UUID, reason: str | None = None,
                 case_id: str | None = None, receipts: ReceiptIssuer | None = None) -> StaffDepositAction:  # fmt: skip
    """Transaction-scoped :func:`attribute` (M1.3 contracts §9.1 pattern): the credit, the signed deposit receipt
    (attribution ``STAFF``), the member's notice and the audit event ``STAFF_DEPOSIT_ATTRIBUTED`` (SEC-ST5: the staff
    reason in ``reason``; details hold ids only) commit together."""
    _require_staff(tx, staff_user_id)
    member_row = tx.execute(
        "SELECT status, EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = app_user.id) FROM app_user WHERE id = %s",
        (user_id,),
    ).fetchone()
    if member_row is None or member_row[1]:
        raise NotFound(f"user {user_id} not found")  # staff accounts hold no YAP (SEC-ST2)
    if member_row[0] == "DELETED":
        raise InvalidState("no credit to an executed account deletion (PRV-DL2)", params={"reason": "DELETED"})
    member = create_account(tx, AccountKind.MEMBER, user_id)
    suspense_account = ensure_singleton_accounts(tx)[AccountKind.SUSPENSE_DEPOSIT]
    d = _lock_deposit(tx, deposit_id)
    _require_suspense(d)
    if _open_return(tx, deposit_id) is not None:
        raise InvalidState(
            "a return obligation is not CANCELLED: attribution waits (ACC-23)",
            params={"reason": "AMBIGUOUS_OBLIGATION"},
        )
    tx.execute(
        """UPDATE deposit SET status = 'CREDITED', user_id = %s, attributed_by_user_id = %s,
                  updated_at = clock_timestamp() WHERE id = %s AND status = 'SUSPENSE'""",
        (user_id, staff_user_id, deposit_id),
    )
    lock_accounts(tx, [suspense_account, member])
    result = post(
        tx,
        PostingKind.DEPOSIT_CREDIT,
        naming.deposit_attribution(d.yap_tx_id),
        [Entry(suspense_account, -d.amount), Entry(member, d.amount)],
        user_id=user_id,
        deposit_id=deposit_id,
    )
    account_receipts.deposit_credited(tx, receipts, deposit_id, attribution="STAFF")
    notices.notify(tx, user_id, "deposit_credited", {"deposit_id": str(deposit_id), "amount": str(d.amount),
                    "amount_display": notices.yap(d.amount)},
                   dedupe_key=f"deposit:{deposit_id}:credited")  # fmt: skip
    seq = audit.append(
        tx,
        actor_kind="STAFF",
        actor_id=staff_user_id,
        action="STAFF_DEPOSIT_ATTRIBUTED",
        target_type="deposit",
        target_id=deposit_id,
        reason=reason,
        case_id=case_id,
        details={"user_id": str(user_id), "posting_id": str(result.id)},
    )
    return StaffDepositAction(deposit_id, seq, posting_id=result.id)


def attribute(
    pool: ConnectionPool, deposit_id: UUID, *, user_id: UUID, staff_user_id: UUID, strict: bool = False
) -> UUID:
    """Credit a suspense deposit to ``user_id`` (after proof of control of the sender address). Returns the
    posting id."""
    with _tx(pool, strict) as tx:
        done = attribute_tx(tx, deposit_id, user_id=user_id, staff_user_id=staff_user_id)
        assert done.posting_id is not None
        return done.posting_id


def request_return_tx(tx: Tx, deposit_id: UUID, *, staff_user_id: UUID, reason: str | None = None,
                      case_id: str | None = None) -> StaffDepositAction:  # fmt: skip
    """Transaction-scoped :func:`request_return`; audit ``STAFF_DEPOSIT_RETURNED`` with the staff reason."""
    _require_staff(tx, staff_user_id)
    d = _lock_deposit(tx, deposit_id)
    _require_suspense(d)
    check_freeze(tx, Operation.DEPOSIT_RETURN)  # read under the deposit lock; the signing guard re-checks
    if _open_return(tx, deposit_id) is not None:
        raise InvalidState("a return obligation is already open", params={"reason": "RETURN_OPEN"})
    net = tx.execute("SELECT min_fee FROM chain_network").fetchone()
    hot = tx.execute("SELECT address FROM reserve_address WHERE role = 'HOT' AND retired_at IS NULL").fetchone()
    if net is None or hot is None:
        raise InvalidState("the chain network or the hot reserve address is not configured")
    min_fee = int(net[0])
    if d.amount <= min_fee:
        raise InvalidState("the deposit cannot pay the network fee of a return", params={"reason": "NET_TOO_SMALL"})
    count = tx.execute("SELECT count(*) FROM chain_obligation WHERE deposit_id = %s", (deposit_id,)).fetchone()
    assert count is not None
    oid = obligations.create(
        tx,
        ObligationKind.DEPOSIT_RETURN,
        sender=str(hot[0]),
        recipient=d.sender,
        op=ChainOp.TRANSFER,
        amount=d.amount - min_fee,
        max_fee=min_fee,
        memo=obligations.EMPTY_MEMO,
        key=naming.deposit_return_obligation(d.yap_tx_id, int(count[0]) + 1),
        deposit_id=deposit_id,
        created_by_user_id=staff_user_id,
    )
    seq = audit.append(
        tx,
        actor_kind="STAFF",
        actor_id=staff_user_id,
        action="STAFF_DEPOSIT_RETURNED",
        target_type="deposit",
        target_id=deposit_id,
        reason=reason,
        case_id=case_id,
        details={"obligation_id": str(oid)},
    )
    return StaffDepositAction(deposit_id, seq, obligation_id=oid)


def request_return(pool: ConnectionPool, deposit_id: UUID, *, staff_user_id: UUID, strict: bool = False) -> UUID:
    """Create the return obligation of a suspense deposit (``obligation:DEPOSIT_RETURN:{tx}:{n}``)."""
    with _tx(pool, strict) as tx:
        done = request_return_tx(tx, deposit_id, staff_user_id=staff_user_id)
        assert done.obligation_id is not None
        return done.obligation_id


def cancel_return(
    pool: ConnectionPool, deposit_id: UUID, *, staff_user_id: UUID, strict: bool = False
) -> obligations.CancelOutcome:
    """Cancel the open return of a suspense deposit as far as the chain allows (``CANCELLED`` or
    ``CANCEL_REQUESTED``; ``EXECUTED`` = too late, the worker finalises the return)."""
    with _tx(pool, strict) as tx:
        _require_staff(tx, staff_user_id)
        d = _lock_deposit(tx, deposit_id)
        _require_suspense(d)
        oid = _open_return(tx, deposit_id)
        if oid is None:
            raise InvalidState("no open return obligation", params={"reason": "NO_RETURN"})
        outcome = obligations.cancel(tx, oid, CancelReason.STAFF_CANCELLED, staff_user_id)
        audit.append(
            tx,
            actor_kind="STAFF",
            actor_id=staff_user_id,
            action="DEPOSIT_RETURN_CANCEL",
            target_type="deposit",
            target_id=deposit_id,
            details={"obligation_id": str(oid), "outcome": outcome.value},
        )
        return outcome


def _finalise_one(tx: Tx, obligation_id: UUID, deposit_id: UUID) -> bool:
    d = _lock_deposit(tx, deposit_id)
    ob = obligations.lock(tx, obligation_id)
    r = tx.execute(
        """SELECT i.status, i.final_yap_tx_id, t.amount, t.fee FROM chain_intent i
             JOIN chain_tx t ON t.yap_tx_id = i.final_yap_tx_id WHERE i.obligation_id = %s""",
        (obligation_id,),
    ).fetchone()
    if (
        r is None
        or r[0] != "FINAL"
        or d.status is not DepositStatus.SUSPENSE
        or ob.kind is not ObligationKind.DEPOSIT_RETURN
    ):
        return False
    return_tx, amount, fee = bytes(r[1]), int(r[2]), int(r[3])
    singletons = ensure_singleton_accounts(tx)
    sus, res, nf = (
        singletons[AccountKind.SUSPENSE_DEPOSIT],
        singletons[AccountKind.CHAIN_RESERVE],
        singletons[AccountKind.NETWORK_FEES],
    )
    tx.execute(
        "UPDATE deposit SET status = 'RETURNED', updated_at = clock_timestamp() WHERE id = %s AND status = 'SUSPENSE'",
        (deposit_id,),
    )
    lock_accounts(tx, [sus, res, nf])
    post(
        tx,
        PostingKind.DEPOSIT_RETURN,
        naming.deposit_return(d.yap_tx_id),
        [Entry(sus, -d.amount), Entry(res, amount), Entry(nf, fee)],
        deposit_id=deposit_id,
        obligation_id=obligation_id,
        yap_tx_id=return_tx,
    )
    return True


def finalise_returns(pool: ConnectionPool, *, strict_lock_order: bool, limit: int = 200) -> int:
    """Post every executed return (intent ``FINAL``) that has no ``DEPOSIT_RETURN`` posting yet."""
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT o.id, o.deposit_id FROM chain_obligation o JOIN chain_intent i ON i.obligation_id = o.id
                WHERE o.kind = 'DEPOSIT_RETURN' AND i.status = 'FINAL'
                  AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.obligation_id = o.id)
                ORDER BY o.created_at LIMIT %s""",
            (limit,),
        ).fetchall()
        conn.rollback()
    done = 0
    for oid, did in rows:
        with _tx(pool, strict_lock_order) as tx:
            done += _finalise_one(tx, UUID(str(oid)), UUID(str(did)))
    return done


def complete_return_cancellations(pool: ConnectionPool, *, strict_lock_order: bool, limit: int = 200) -> int:
    """``CANCEL_REQUESTED`` returns whose every attempt is proven not executed become ``CANCELLED``."""
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT o.id, o.deposit_id FROM chain_obligation o
                WHERE o.kind = 'DEPOSIT_RETURN' AND o.cancel_state = 'CANCEL_REQUESTED'
                  AND obligation_exec_state_of(o.id) = 'PROVEN_NOT_EXECUTED'
                ORDER BY o.created_at LIMIT %s""",
            (limit,),
        ).fetchall()
        conn.rollback()
    done = 0
    for oid, did in rows:
        with _tx(pool, strict_lock_order) as tx:
            _lock_deposit(tx, UUID(str(did)))
            ob = obligations.lock(tx, UUID(str(oid)))
            if ob.cancel_state is not ObligationCancelState.CANCEL_REQUESTED:
                continue
            if obligations.exec_state(tx, ob.id) is not ObligationExecState.PROVEN_NOT_EXECUTED:
                continue
            obligations.complete_cancel(tx, ob.id, CancelReason.STAFF_CANCELLED, None)
            done += 1
    return done


# --- staff console list (staffListSuspenseDeposits, SEC-W12) ---------------------------------------------------------

_LIST_FILTER = {
    "SUSPENSE": "d.status = 'SUSPENSE'",
    "RESOLVED": "d.status IN ('CREDITED','RETURNED') AND was_suspense",
    "ALL": "(d.status = 'SUSPENSE' OR (d.status IN ('CREDITED','RETURNED') AND was_suspense))",
}


def _suspense_reason(db: Any, memo: bytes, observed_at: Any, sealer: DepositCodeSealer | None) -> str | None:
    """Why a member deposit could not be attributed, as far as the memo tells (the code itself is never shown)."""
    if codes.memo_code(memo) is None:
        return "NO_CODE"
    found = codes.find_by_memo(db, memo, sealer=sealer)
    if found is None:
        return "UNKNOWN_CODE"
    if not codes.valid_at(found, observed_at):
        return "EXPIRED_CODE"
    return None  # a valid code that could not credit (an executed deletion, or not the hot reserve)


def list_suspense(db: Any, *, status: str, limit: int, after: list[str] | None, sealer: DepositCodeSealer | None = None,
                  only: UUID | None = None) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``staffListSuspenseDeposits``: deposits that went to suspense, oldest first; keyset ``(created_at, id)``
    (``only``: just that deposit). Sender addresses and memos are public on chain (shown as hex, never interpreted,
    SEC-DC5)."""
    where = _LIST_FILTER[status]
    a_time, a_id = (after[0], after[1]) if after else ("-infinity", "00000000-0000-0000-0000-000000000000")
    rows = db.execute(
        f"""SELECT d.id, d.status, d.user_id, d.created_at, d.updated_at, t.yap_tx_id, t.cometbft_tx_hash, t.height,
                   t.block_time_ms, t.sender, t.amount, t.memo, t.observed_at,
                   (SELECT r.yap_tx_id FROM posting r WHERE r.deposit_id = d.id AND r.kind = 'DEPOSIT_RETURN')
              FROM (SELECT d.*, EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id
                                         AND p.kind = 'DEPOSIT_SUSPENSE') AS was_suspense
                      FROM deposit d WHERE d.purpose = 'MEMBER' AND (%s::uuid IS NULL OR d.id = %s::uuid)) d
              JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id
             WHERE {where} AND (d.created_at, d.id) > (%s::timestamptz, %s::uuid)
             ORDER BY d.created_at, d.id LIMIT %s""",
        (only, only, a_time, a_id, limit + 1),
    ).fetchall()
    out = []
    for r in rows[:limit]:
        memo = bytes(r[11])
        resolved = r[1] != "SUSPENSE"
        out.append(
            {
                "deposit_id": str(r[0]),
                "yap_tx_id": bytes(r[5]).hex(),
                "cometbft_tx_hash": bytes(r[6]).hex(),
                "height": int(r[7]),
                "block_time": account_receipts.block_time(int(r[8])),
                "sender_address": str(r[9]),
                "amount": str(int(r[10])),
                "memo_hex": memo.hex(),
                "status": str(r[1]),
                "suspense_reason": _suspense_reason(db, memo, r[12], sealer),
                "seen_at": format_timestamp(r[3]),
                "resolved_at": format_timestamp(r[4]) if resolved else None,
                "credited_user_id": None if r[2] is None else str(r[2]),
                "return_yap_tx_id": None if r[13] is None else bytes(r[13]).hex(),
            }
        )
    last = rows[limit - 1] if len(rows) > limit else None
    return out, (None if last is None else [last[3].isoformat(), str(last[0])])


def staff_view(db: Any, deposit_id: UUID, sealer: DepositCodeSealer | None = None) -> dict[str, Any]:
    """One suspense deposit (pending or resolved) in the ``StaffSuspenseDeposit`` shape."""
    page, _ = list_suspense(db, status="ALL", limit=1, after=None, sealer=sealer, only=deposit_id)
    if not page:
        raise NotFound(f"deposit {deposit_id} is not a suspense deposit")
    return page[0]
