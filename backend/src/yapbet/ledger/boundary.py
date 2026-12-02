"""Postings that cross the reserve boundary on behalf of the wallet streams (contract §4.2), computed from facts.

Every amount is read from the chain fact the gateway recorded (``chain_tx``) — never passed in by the caller — so
the posting equals the executed transaction (ACC-2, ACC-15) by construction; ``posting_check`` re-checks it at
commit. The caller owns the fact rows and their locks:

* :func:`post_deposit_funding` — ``GRANT_BUDGET_FUNDING`` / ``OPERATOR_FUNDING`` (P2, P19) for a deposit row of
  purpose ``GRANT_BUDGET``, ``OPERATOR_FEES`` or ``OPERATOR_EQUITY`` that stream C's ingestion inserted (status
  ``CREDITED``, under its ``UNIQUE (yap_tx_id)`` wait). Key ``deposit:{yap_tx_id}``.
* :func:`post_obligation_fee` — ``RESERVE_TRANSFER_FEE`` (P15–P17) or ``ANCHOR_FEE`` (P14) for an obligation of
  kind ``RESERVE_TRANSFER`` / ``ANCHOR`` whose intent is ``FINAL`` (stream B's finalisation job, under the
  obligation lock). Key: the obligation key. Only the fee (and the anchor's burned yip) leaves R; a transfer's
  amount stays inside R (ACC-24).

Both run in the caller's transaction, lock only the two accounts they post to, and are idempotent on the key.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import InvalidState, NotFound
from yapbet.ledger import naming
from yapbet.ledger._support import account
from yapbet.ledger.contracts import AccountKind, ChainOp, DepositPurpose, DepositStatus, ObligationKind, PostingKind
from yapbet.ledger.posting import Entry, PostingResult, lock_accounts, post

_FUNDING: dict[DepositPurpose, tuple[PostingKind, AccountKind]] = {
    DepositPurpose.GRANT_BUDGET: (PostingKind.GRANT_BUDGET_FUNDING, AccountKind.GRANT_BUDGET),
    DepositPurpose.OPERATOR_FEES: (PostingKind.OPERATOR_FUNDING, AccountKind.OPERATOR_FEES),
    DepositPurpose.OPERATOR_EQUITY: (PostingKind.OPERATOR_FUNDING, AccountKind.OPERATOR_EQUITY),
}


def post_deposit_funding(tx: Tx, deposit_id: UUID) -> PostingResult:
    """``chain_reserve → grant_budget | operator_fees | operator_equity`` by the executed amount of the deposit."""
    row = tx.execute(
        """SELECT d.purpose, d.status, d.yap_tx_id, t.amount
             FROM deposit d JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id WHERE d.id = %s""",
        (deposit_id,),
    ).fetchone()
    if row is None:
        raise NotFound(f"deposit {deposit_id} not found")
    purpose, status, yap_tx_id, amount = DepositPurpose(row[0]), DepositStatus(row[1]), bytes(row[2]), int(row[3])
    if purpose not in _FUNDING or status is not DepositStatus.CREDITED:
        raise InvalidState(f"deposit {deposit_id} is {purpose}/{status}: not an operator funding arrival")
    kind, target = _FUNDING[purpose]
    reserve, credit = account(tx, AccountKind.CHAIN_RESERVE), account(tx, target)
    lock_accounts(tx, (reserve, credit))
    return post(
        tx,
        kind,
        naming.deposit_arrival(yap_tx_id),
        [Entry(reserve, -amount), Entry(credit, amount)],
        deposit_id=deposit_id,
        yap_tx_id=yap_tx_id,
    )


@dataclass(frozen=True, slots=True)
class FeeFacts:
    obligation_kind: ObligationKind
    key: str
    yap_tx_id: bytes
    op: ChainOp
    amount: int
    fee: int


def _fee_facts(tx: Tx, obligation_id: UUID) -> FeeFacts:
    row = tx.execute(
        """SELECT o.kind, o.key, i.status, i.final_yap_tx_id, t.op, t.amount, t.fee
             FROM chain_obligation o
             LEFT JOIN chain_intent i ON i.obligation_id = o.id
             LEFT JOIN chain_tx t ON t.yap_tx_id = i.final_yap_tx_id
            WHERE o.id = %s""",
        (obligation_id,),
    ).fetchone()
    if row is None:
        raise NotFound(f"obligation {obligation_id} not found")
    if row[2] != "FINAL" or row[3] is None:
        raise InvalidState(f"obligation {row[1]} is not executed (intent {row[2]})")
    return FeeFacts(ObligationKind(row[0]), str(row[1]), bytes(row[3]), ChainOp(row[4]), int(row[5]), int(row[6]))


def post_obligation_fee(tx: Tx, obligation_id: UUID) -> PostingResult:
    """``operator_fees → network_fees``: the executed fee of a reserve transfer (incl. a creation surcharge), or the
    fee plus the burned amount of an anchor."""
    facts = _fee_facts(tx, obligation_id)
    if facts.obligation_kind is ObligationKind.RESERVE_TRANSFER:
        kind, amount = PostingKind.RESERVE_TRANSFER_FEE, facts.fee
    elif facts.obligation_kind is ObligationKind.ANCHOR:
        kind, amount = PostingKind.ANCHOR_FEE, facts.fee + (facts.amount if facts.op is ChainOp.BURN else 0)
    else:
        raise InvalidState(f"obligation {facts.key} pays no operator fee ({facts.obligation_kind})")
    fees, network = account(tx, AccountKind.OPERATOR_FEES), account(tx, AccountKind.NETWORK_FEES)
    lock_accounts(tx, (fees, network))
    return post(
        tx,
        kind,
        facts.key,
        [Entry(fees, -amount), Entry(network, amount)],
        obligation_id=obligation_id,
        yap_tx_id=facts.yap_tx_id,
    )
