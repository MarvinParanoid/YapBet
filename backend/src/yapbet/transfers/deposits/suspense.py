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
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.audit import events as audit
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.errors import Forbidden, InvalidState, NotFound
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
from yapbet.transfers import obligations


@dataclass(frozen=True, slots=True)
class SuspenseDeposit:
    id: UUID
    yap_tx_id: bytes
    status: DepositStatus
    purpose: str
    sender: str
    amount: int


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


def attribute(
    pool: ConnectionPool, deposit_id: UUID, *, user_id: UUID, staff_user_id: UUID, strict: bool = False
) -> UUID:
    """Credit a suspense deposit to ``user_id`` (after proof of control of the sender address). Returns the
    posting id."""
    with _tx(pool, strict) as tx:
        _require_staff(tx, staff_user_id)
        member_row = tx.execute("SELECT status FROM app_user WHERE id = %s", (user_id,)).fetchone()
        if member_row is None:
            raise NotFound(f"user {user_id} not found")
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
        audit.append(
            tx,
            actor_kind="STAFF",
            actor_id=staff_user_id,
            action="DEPOSIT_ATTRIBUTED",
            target_type="deposit",
            target_id=deposit_id,
            details={"user_id": str(user_id)},
        )
        return result.id


def request_return(pool: ConnectionPool, deposit_id: UUID, *, staff_user_id: UUID, strict: bool = False) -> UUID:
    """Create the return obligation of a suspense deposit (``obligation:DEPOSIT_RETURN:{tx}:{n}``)."""
    with _tx(pool, strict) as tx:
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
        audit.append(
            tx,
            actor_kind="STAFF",
            actor_id=staff_user_id,
            action="DEPOSIT_RETURN_REQUESTED",
            target_type="deposit",
            target_id=deposit_id,
            details={"obligation_id": str(oid)},
        )
        return oid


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
