"""Chain obligations: the application side of state machines §11.3 (M1.2 contract §6.3; owner: Agent B).

An obligation is one economic obligation to move YAP on chain with **immutable terms** (sender, op, recipient,
amount, ``max_fee``, memo) and one stored state, ``cancel_state`` (``NONE`` → ``CANCEL_REQUESTED`` → ``CANCELLED``,
or ``NONE`` → ``CANCELLED``). What the chain may still do with it is *derived* by the database
(``obligation_exec_state_of``) from the gateway's intent and attempts; the application never reads signed bytes.

This module is the only application writer of ``chain_obligation`` (``tests/test_ownership.py``). Every function
runs in the caller's ``Tx`` and follows the lock order of the contract §7: the item row (withdrawal or deposit,
level ``ITEM``) first, then the obligation row (level ``OBLIGATION``), then ledger accounts. The obligation row is
the lock of record shared with the gateway (``gateway_lock_obligation``): a cancellation and a new signature are
serialised by it. The database is the authority (``chain_obligation_guard``, ``chain_obligation_cancel_guard``):
``CANCELLED`` only from ``NEVER_SIGNED`` or ``PROVEN_NOT_EXECUTED``, ``CANCEL_REQUESTED`` only while an attempt may
still execute (ACC-23).

API used by Agent C for deposit returns: :func:`create`, :func:`lock`, :func:`exec_state`, :func:`request_cancel`,
:func:`complete_cancel` (and the convenience :func:`cancel`).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid7

from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError, InvalidState, NotFound, ValidationFailed
from yapbet.ledger import naming
from yapbet.ledger.contracts import (
    RELEASABLE_EXEC_STATES,
    CancelReason,
    ChainOp,
    ObligationCancelState,
    ObligationExecState,
    ObligationKind,
    ReserveRole,
    TransferPurpose,
)

_COLUMNS = (
    "id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id, deposit_id, anchor_id, "
    "transfer_purpose, signed_offline, created_by_user_id, cancel_state, cancel_reason, cancel_requested_at, "
    "cancelled_at, cancel_actor_user_id"
)
# YapBet-signed transfers carry an EMPTY memo (canonical formats §5.11: memos are public and permanent, so no
# reference and no personal data on chain); obligations are matched by their stored attempt identifiers, never by memo
# (ddl.sql revision 0005 allows 0–128 bytes; anchors, later, carry their root in the memo).
EMPTY_MEMO = b""


@dataclass(frozen=True, slots=True)
class Obligation:
    id: UUID
    key: str
    kind: ObligationKind
    sender: str
    op: ChainOp
    recipient: str | None
    amount: int
    max_fee: int
    memo: bytes
    withdrawal_id: UUID | None
    deposit_id: UUID | None
    anchor_id: UUID | None
    transfer_purpose: TransferPurpose | None
    signed_offline: bool
    created_by_user_id: UUID | None
    cancel_state: ObligationCancelState
    cancel_reason: CancelReason | None
    cancel_requested_at: Any
    cancelled_at: Any
    cancel_actor_user_id: UUID | None


class CancelOutcome(StrEnum):
    """What :func:`cancel` did."""

    CANCELLED = "CANCELLED"  # nothing can execute: released (the caller posts its release in the same transaction)
    CANCEL_REQUESTED = "CANCEL_REQUESTED"  # an attempt may still execute: wait for the proof or the execution
    ALREADY_REQUESTED = "ALREADY_REQUESTED"  # an earlier request is pending; nothing changed
    EXECUTED = "EXECUTED"  # too late: the obligation executed (the caller refuses, e.g. WITHDRAWAL_ALREADY_FINAL)


def _row(r: tuple[Any, ...]) -> Obligation:
    return Obligation(
        id=UUID(str(r[0])),
        key=r[1],
        kind=ObligationKind(r[2]),
        sender=r[3],
        op=ChainOp(r[4]),
        recipient=r[5],
        amount=int(r[6]),
        max_fee=int(r[7]),
        memo=bytes(r[8]),
        withdrawal_id=r[9],
        deposit_id=r[10],
        anchor_id=r[11],
        transfer_purpose=None if r[12] is None else TransferPurpose(r[12]),
        signed_offline=bool(r[13]),
        created_by_user_id=r[14],
        cancel_state=ObligationCancelState(r[15]),
        cancel_reason=None if r[16] is None else CancelReason(r[16]),
        cancel_requested_at=r[17],
        cancelled_at=r[18],
        cancel_actor_user_id=r[19],
    )


# --- creation -----------------------------------------------------------------------------------------------------


def create(
    tx: Tx,
    kind: ObligationKind,
    *,
    sender: str,
    recipient: str | None,
    op: ChainOp,
    amount: int,
    max_fee: int,
    memo: bytes,
    key: str,
    withdrawal_id: UUID | None = None,
    deposit_id: UUID | None = None,
    anchor_id: UUID | None = None,
    transfer_purpose: TransferPurpose | None = None,
    created_by_user_id: UUID | None = None,
    signed_offline: bool = False,
    obligation_id: UUID | None = None,
) -> UUID:
    """Insert an obligation with fixed terms (idempotent on ``key``: the same terms return the existing id, other
    terms are an internal error). ``chain_obligation_guard`` checks the terms against the withdrawal (status
    ``APPROVED``, net, address, ``fee_reserved``) or the suspense deposit, and the sender/recipient roles."""
    kind = ObligationKind(kind)
    if not key.startswith(f"obligation:{kind.value}:"):
        raise ValidationFailed(f"obligation key {key!r} does not match kind {kind}")
    if amount < 1 or max_fee < 1:
        raise ValidationFailed("obligation amount and max_fee are at least 1 yip")
    if len(memo) > 128:
        raise ValidationFailed("obligation memo is at most 128 bytes")
    oid = obligation_id or uuid7()  # an explicit id only when a restore re-creates a journaled obligation
    tx.mark(LockLevel.OBLIGATION, key)  # the new row (or the unique wait on its key)
    with translate_db_errors():
        row = tx.execute(
            """INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo,
                      withdrawal_id, deposit_id, anchor_id, transfer_purpose, signed_offline, created_by_user_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (key) DO NOTHING RETURNING id""",
            (
                oid,
                key,
                kind,
                sender,
                ChainOp(op),
                recipient,
                amount,
                max_fee,
                memo,
                withdrawal_id,
                deposit_id,
                anchor_id,
                transfer_purpose,
                signed_offline,
                created_by_user_id,
            ),
        ).fetchone()
        if row is not None:
            return UUID(str(row[0]))
        found = tx.execute(f"SELECT {_COLUMNS} FROM chain_obligation WHERE key = %s", (key,)).fetchone()
    if found is None:  # pragma: no cover - the conflicting row is committed by definition
        raise InternalError(f"obligation {key} could not be created")
    ob = _row(found)
    same = (ob.kind, ob.sender, ob.op, ob.recipient, ob.amount, ob.max_fee, ob.withdrawal_id, ob.deposit_id,
            ob.anchor_id, ob.transfer_purpose, ob.signed_offline) == (
        kind, sender, ChainOp(op), recipient, amount, max_fee, withdrawal_id, deposit_id, anchor_id,
        transfer_purpose, signed_offline)  # fmt: skip
    if not same:
        raise InternalError(f"obligation key {key!r} exists with different terms", params={"key": key})
    return ob.id


def create_reserve_transfer(
    tx: Tx,
    *,
    purpose: TransferPurpose,
    sender: str,
    recipient: str,
    amount: int,
    max_fee: int,
    staff_user_id: UUID,
    memo: bytes = EMPTY_MEMO,
) -> UUID:
    """A transfer between two reserve addresses (sweep, top-up, key migration), created by a staff member.

    A cold sender's transfer is signed offline and imported by the gateway (``signed_offline``; the gateway never
    holds the cold key). Only its fee is posted, at ``FINAL`` (``RESERVE_TRANSFER_FEE``, ACC-24)."""
    row = tx.execute("SELECT role FROM reserve_address WHERE address = %s", (sender,)).fetchone()
    if row is None:
        raise NotFound(f"{sender} is not a reserve address")
    return create(
        tx,
        ObligationKind.RESERVE_TRANSFER,
        sender=sender,
        recipient=recipient,
        op=ChainOp.TRANSFER,
        amount=amount,
        max_fee=max_fee,
        memo=memo,
        key=naming.obligation(ObligationKind.RESERVE_TRANSFER, str(uuid7())),
        transfer_purpose=TransferPurpose(purpose),
        created_by_user_id=staff_user_id,
        signed_offline=ReserveRole(row[0]) is ReserveRole.COLD,
    )


# --- reads and the lock -------------------------------------------------------------------------------------------


def get(db: Any, obligation_id: UUID) -> Obligation:
    row = db.execute(f"SELECT {_COLUMNS} FROM chain_obligation WHERE id = %s", (obligation_id,)).fetchone()
    if row is None:
        raise NotFound(f"obligation {obligation_id} not found")
    return _row(row)


def find_for_withdrawal(db: Any, withdrawal_id: UUID) -> Obligation | None:
    row = db.execute(f"SELECT {_COLUMNS} FROM chain_obligation WHERE withdrawal_id = %s", (withdrawal_id,)).fetchone()
    return None if row is None else _row(row)


def lock(tx: Tx, obligation_id: UUID) -> Obligation:
    """``SELECT … FOR UPDATE`` of the obligation row (level ``OBLIGATION``): the gateway's lock of record."""
    with translate_db_errors():
        row = tx.lock(
            LockLevel.OBLIGATION,
            f"SELECT {_COLUMNS} FROM chain_obligation WHERE id = %s FOR UPDATE",
            (obligation_id,),
            key=str(obligation_id),
        ).fetchone()
    if row is None:
        raise NotFound(f"obligation {obligation_id} not found")
    return _row(row)


def exec_state(tx: Any, obligation_id: UUID) -> ObligationExecState:
    """The derived execution state (``obligation_exec_state_of``). Stable while the caller holds :func:`lock`
    against new signatures; the gateway's proofs and the watcher's ``FINAL`` may still move it forward."""
    row = tx.execute("SELECT obligation_exec_state_of(%s)", (obligation_id,)).fetchone()
    assert row is not None
    return ObligationExecState(row[0])


# --- cancellation -------------------------------------------------------------------------------------------------


def request_cancel(tx: Tx, obligation_id: UUID, reason: CancelReason, actor: UUID | None) -> None:
    """``NONE → CANCEL_REQUESTED``: an attempt may still execute; no new nonce, signature or broadcast from now on.
    The caller holds :func:`lock`."""
    with translate_db_errors():
        cur = tx.execute(
            """UPDATE chain_obligation SET cancel_state = 'CANCEL_REQUESTED', cancel_reason = %s,
                      cancel_requested_at = yb_now(), cancel_actor_user_id = %s
               WHERE id = %s AND cancel_state = 'NONE'""",
            (CancelReason(reason), actor, obligation_id),
        )
    if cur.rowcount != 1:
        raise InvalidState(f"obligation {obligation_id} is not live (cancel already requested or done)")


def complete_cancel(tx: Tx, obligation_id: UUID, reason: CancelReason, actor: UUID | None) -> None:
    """``NONE → CANCELLED`` or ``CANCEL_REQUESTED → CANCELLED`` (the request's reason and time are kept). The database
    refuses it unless the obligation is ``NEVER_SIGNED`` or ``PROVEN_NOT_EXECUTED`` (ACC-23). The caller holds
    :func:`lock` and writes its release (if any) in the same transaction."""
    with translate_db_errors():
        cur = tx.execute(
            """UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancelled_at = yb_now(),
                      cancel_reason = coalesce(cancel_reason, %s),
                      cancel_requested_at = coalesce(cancel_requested_at, yb_now()),
                      cancel_actor_user_id = coalesce(cancel_actor_user_id, %s)
               WHERE id = %s AND cancel_state <> 'CANCELLED'""",
            (CancelReason(reason), actor, obligation_id),
        )
    if cur.rowcount != 1:
        raise InvalidState(f"obligation {obligation_id} is already cancelled")


def cancel(tx: Tx, obligation_id: UUID, reason: CancelReason, actor: UUID | None) -> CancelOutcome:
    """Lock, read the execution state and cancel as far as the chain allows (state machines §11.2 table)."""
    ob = lock(tx, obligation_id)
    if ob.cancel_state is ObligationCancelState.CANCELLED:
        raise InvalidState(f"obligation {ob.key} is already cancelled")
    es = exec_state(tx, obligation_id)
    if es is ObligationExecState.EXECUTED:
        return CancelOutcome.EXECUTED
    if es in RELEASABLE_EXEC_STATES:
        complete_cancel(tx, obligation_id, reason, actor)
        return CancelOutcome.CANCELLED
    if ob.cancel_state is ObligationCancelState.CANCEL_REQUESTED:
        return CancelOutcome.ALREADY_REQUESTED
    request_cancel(tx, obligation_id, reason, actor)
    return CancelOutcome.CANCEL_REQUESTED
