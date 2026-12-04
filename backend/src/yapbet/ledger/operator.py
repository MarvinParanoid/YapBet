"""Operator decisions on operator funds: transfers between operator accounts and recorded reserve losses.

* :func:`operator_transfer` — ``OPERATOR_TRANSFER`` between ``operator_equity``, ``operator_equity:grant_budget``
  and ``operator_fees`` (accounting §4.2, §3.3): a staff action with ``actor_user_id`` and ``reason``; it never
  touches a member, an escrow, a pending withdrawal, suspense or ``operator_equity:unclaimed`` (L17).
* :func:`record_reserve_loss` — ``RESERVE_LOSS`` (P18): **only** by an explicit owner/staff decision after an
  incident (accounting §9.5), never automatically. It debits one operator account by exactly what the foreign
  outbound reserve transaction took (amount → ``chain_reserve`` for a transfer, fee + burn → ``network_fees``),
  read from the recorded ``chain_tx``; members are untouched. ``posting_check`` refuses anything that is not a
  foreign transaction from R (an own intent's transaction, an internal transfer, wrong amounts).

Both write an audit event (SEC-ST5) in the same transaction, after the ledger locks (lock level ``AUDIT_CHAIN``).
Neither is refused by a freeze: they are the owner's remedies (accounting §9.5, last row of the operation table).
"""

from __future__ import annotations

from uuid import UUID, uuid7

from yapbet.audit import events
from yapbet.db import deployment
from yapbet.db.tx import Tx
from yapbet.errors import InsufficientBalance, NotAvailableInMode, NotFound, ValidationFailed
from yapbet.ledger import naming
from yapbet.ledger._support import account, require_amount, require_operator, require_reason
from yapbet.ledger.contracts import AccountKind, ChainOp, PostingKind
from yapbet.ledger.posting import Entry, PostingResult, lock_accounts, post

OPERATOR_FUND_KINDS = frozenset({AccountKind.OPERATOR_EQUITY, AccountKind.GRANT_BUDGET, AccountKind.OPERATOR_FEES})


def operator_transfer(
    tx: Tx,
    *,
    source: AccountKind,
    target: AccountKind,
    amount: int,
    actor_user_id: UUID,
    reason: str,
    transfer_id: UUID | None = None,
) -> PostingResult:
    """Move ``amount`` yip from one operator account to another. ``transfer_id`` makes a retry idempotent (key
    ``operator-transfer:{transfer_id}``); a new id is drawn when omitted."""
    source, target = AccountKind(source), AccountKind(target)
    if source not in OPERATOR_FUND_KINDS or target not in OPERATOR_FUND_KINDS or source == target:
        raise ValidationFailed("an operator transfer moves YAP between two different operator accounts")
    require_amount(amount)
    require_reason(reason)
    require_operator(tx, actor_user_id)
    tid = transfer_id or uuid7()
    debit, credit = account(tx, source), account(tx, target)
    locked = lock_accounts(tx, (debit, credit))
    if locked[debit].balance < amount:
        found = tx.execute("SELECT 1 FROM posting WHERE idempotency_key = %s", (naming.operator_transfer(tid),))
        if found.fetchone() is None:
            raise InsufficientBalance(f"{source} holds {locked[debit].balance} yip, less than {amount}")
    result = post(
        tx,
        PostingKind.OPERATOR_TRANSFER,
        naming.operator_transfer(tid),
        [Entry(debit, -amount), Entry(credit, amount)],
        actor_user_id=actor_user_id,
        reason=reason,
    )
    if result.created:
        events.append(
            tx,
            actor_kind="STAFF",
            actor_id=actor_user_id,
            action="LEDGER_OPERATOR_TRANSFER",
            target_type="posting",
            target_id=result.id,
            reason=reason,
            details={"from": source.value, "to": target.value, "amount": str(amount)},
        )
    return result


def record_reserve_loss(
    tx: Tx,
    *,
    yap_tx_id: bytes,
    debit: AccountKind,
    actor_user_id: UUID,
    reason: str,
) -> PostingResult:
    """Record a foreign outbound reserve transaction as a loss of operator funds (owner decision, §9.5).

    There is no reserve in a STANDALONE deployment: refused (``NOT_AVAILABLE_IN_MODE``)."""
    record = deployment.read(tx)
    if record is not None and record.mode is deployment.Mode.STANDALONE:
        raise NotAvailableInMode(record.mode.value, deployment.Capability.RESERVE_RECONCILIATION.value)
    debit = AccountKind(debit)
    if debit not in OPERATOR_FUND_KINDS:
        raise ValidationFailed("a reserve loss is borne by an operator account, never by members")
    require_reason(reason)
    require_operator(tx, actor_user_id)
    row = tx.execute("SELECT op, amount, fee FROM chain_tx WHERE yap_tx_id = %s", (yap_tx_id,)).fetchone()
    if row is None:
        raise NotFound(f"no recorded chain transaction {naming.tx_hex(yap_tx_id)}")
    op, amount, fee = ChainOp(row[0]), int(row[1]), int(row[2])
    sent = amount if op is ChainOp.TRANSFER else 0
    to_network = fee + (amount if op is ChainOp.BURN else 0)
    funds = account(tx, debit)
    reserve, network = account(tx, AccountKind.CHAIN_RESERVE), account(tx, AccountKind.NETWORK_FEES)
    entries = [Entry(funds, -(sent + to_network))]
    if sent:
        entries.append(Entry(reserve, sent))
    if to_network:
        entries.append(Entry(network, to_network))
    locked = lock_accounts(tx, (e.account_id for e in entries))
    key = naming.reserve_loss(yap_tx_id)
    if (
        locked[funds].balance < sent + to_network
        and tx.execute("SELECT 1 FROM posting WHERE idempotency_key = %s", (key,)).fetchone() is None
    ):
        raise InsufficientBalance(
            f"{debit} holds {locked[funds].balance} yip; the loss is {sent + to_network} (insolvency: §9.5)"
        )
    result = post(tx, PostingKind.RESERVE_LOSS, key, entries, yap_tx_id=yap_tx_id, actor_user_id=actor_user_id,
                  reason=reason)  # fmt: skip
    if result.created:
        events.append(
            tx,
            actor_kind="STAFF",
            actor_id=actor_user_id,
            action="LEDGER_RESERVE_LOSS",
            target_type="posting",
            target_id=result.id,
            reason=reason,
            details={"yap_tx_id": naming.tx_hex(yap_tx_id), "debit": debit.value, "amount": str(sent + to_network)},
        )
    return result
