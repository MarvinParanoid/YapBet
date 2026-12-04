"""``chain_ingest`` for inbound transfers (state machines §10, §11.1; accounting §4.4; M1.2 contract §6–§7).

The gateway's watcher records executed (code 0) transactions in final blocks of YapBet's own node as ``chain_tx``
(role ``yapbet_gateway``). This module turns every **inbound** one (a transfer from outside R to a reserve address)
into exactly one ``deposit`` row and one arrival posting, in block order, one transaction each:

* member credit (``DEPOSIT_CREDIT`` ``chain_reserve → member``), suspense (``DEPOSIT_SUSPENSE``), grant-budget
  funding (``GRANT_BUDGET_FUNDING``) or operator funding (``OPERATOR_FUNDING``) by :mod:`.attribution`;
* exactly once: ``UNIQUE (deposit.yap_tx_id)`` (a second worker waits on the unique index and finds the row),
  posting key ``deposit:{yap_tx_id}`` and ``UNIQUE (posting.yap_tx_id)`` (T-CONC-23, T-CHAIN-08);
* DEP-4: an arrival of at least ``chain_network.second_node_threshold`` waits for ``second_node_confirmed_at`` (set by
  the gateway after a second, independent node confirmed it): the deposit is inserted ``SEEN`` (no posting) with its
  purpose — a member deposit or a funding arrival (revision 0005) — and attributed or funded once confirmed. Q15 and
  the reconciliation count a ``SEEN`` deposit as waiting, not as unposted.

Nothing here reads a node, an explorer or a user claim: the only input is ``chain_tx`` (DEP-1). Freezes do not stop
ingestion (accounting §9.5: it only adds backed YAP and is needed to reach a ``PASS``).

Return finalisation (``DEPOSIT_RETURN`` at the obligation's ``FINAL`` intent) lives in :mod:`.suspense` and runs in
the same pass (:func:`run_once`).

M1.5 (stream C): memos are matched against the **sealed** deposit codes (``sealer``, SEC-DC2; the worker passes
``sealing.from_settings``), a member credit issues the signed ``yapbet.deposit-receipt/1`` in the crediting
transaction (``receipts``, canonical formats §5.11), and an address verified by the credit is announced to its owner
(SEC-W3) and audited (SEC-AL2). Codes never reach a log line: only the transaction id and the outcome are logged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, LiteralString, Protocol
from uuid import UUID, uuid7

from psycopg import Cursor
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool

from yapbet.audit import events as audit
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.ledger import boundary, naming
from yapbet.ledger.contracts import AccountKind, DepositStatus, PostingKind
from yapbet.ledger.posting import Entry, create_account, ensure_singleton_accounts, lock_accounts, post
from yapbet.logging import log_event
from yapbet.transfers import notices
from yapbet.transfers import receipts as account_receipts
from yapbet.transfers.deposits import codes
from yapbet.transfers.deposits.attribution import Arrival, Candidate, Decision, FundingConfig, decide
from yapbet.transfers.deposits.sealing import DepositCodeSealer
from yapbet.transfers.receipts import ReceiptIssuer
from yapbet.transfers.withdrawals import service as withdrawals

logger = logging.getLogger(__name__)


class Outcome(StrEnum):
    CREDITED = "CREDITED"  # member credit (code or verified address)
    SUSPENSE = "SUSPENSE"
    FUNDED = "FUNDED"  # GRANT_BUDGET_FUNDING / OPERATOR_FUNDING
    SEEN = "SEEN"  # DEP-4: waiting for the second node (deposit row inserted SEEN, no posting)
    ALREADY = "ALREADY"  # another worker (or an earlier pass) did it: no effect
    NOT_INBOUND = "NOT_INBOUND"


@dataclass(frozen=True, slots=True)
class ChainTx:
    yap_tx_id: bytes
    height: int
    tx_index: int
    sender: str
    recipient: str | None
    amount: int
    fee: int
    nonce: int
    memo: bytes
    observed_at: datetime
    second_node_confirmed_at: datetime | None


@dataclass
class IngestReport:
    outcomes: dict[str, int] = field(default_factory=dict)
    returns_finalised: int = 0
    cancellations_completed: int = 0

    def add(self, outcome: Outcome) -> None:
        self.outcomes[outcome.value] = self.outcomes.get(outcome.value, 0) + 1


def _chain_tx(r: tuple[Any, ...]) -> ChainTx:
    return ChainTx(
        bytes(r[0]), int(r[1]), int(r[2]), str(r[3]), r[4], int(r[5]), int(r[6]), int(r[7]), bytes(r[8]), r[9], r[10]
    )


EXCLUDE_MIGRATION_FUNDING = True  # EXPERIMENTAL: the E5 negative test flips it


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


def pending_arrivals(db: Executor, *, limit: int = 500) -> list[bytes]:
    """Inbound ``chain_tx`` without their final deposit effect, in block order: no deposit row yet, or a ``SEEN``
    deposit whose second-node confirmation has arrived."""
    if EXCLUDE_MIGRATION_FUNDING:  # EXPERIMENTAL (standalone migration PoC, design 5.3): the marker predicate
        rows = db.execute(
            """SELECT t.yap_tx_id FROM chain_tx t
                WHERE t.op = 'TRANSFER'
                  AND t.recipient IN (SELECT address FROM reserve_address)
                  AND t.sender NOT IN (SELECT address FROM reserve_address)
                  AND NOT EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id
                                    AND (d.status <> 'SEEN' OR t.second_node_confirmed_at IS NULL))
                  AND NOT EXISTS (SELECT 1 FROM migration_funding_tx m WHERE m.yap_tx_id = t.yap_tx_id)
                ORDER BY t.height, t.tx_index LIMIT %s""",
            (limit,),
        ).fetchall()
        return [bytes(r[0]) for r in rows]
    rows = db.execute(
        """SELECT t.yap_tx_id FROM chain_tx t
            WHERE t.op = 'TRANSFER'
              AND t.recipient IN (SELECT address FROM reserve_address)
              AND t.sender NOT IN (SELECT address FROM reserve_address)
              AND NOT EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id
                                AND (d.status <> 'SEEN' OR t.second_node_confirmed_at IS NULL))
            ORDER BY t.height, t.tx_index LIMIT %s""",
        (limit,),
    ).fetchall()
    return [bytes(r[0]) for r in rows]


def _candidates(tx: Tx, t: ChainTx, sealer: DepositCodeSealer | None) -> tuple[Candidate | None, Candidate | None]:
    by_code: Candidate | None = None
    found = codes.resolve(tx, t.memo, at=t.observed_at, sealer=sealer)
    if found is not None:
        st = tx.execute("SELECT status FROM app_user WHERE id = %s", (found.user_id,)).fetchone()
        assert st is not None
        by_code = Candidate(found.user_id, str(st[0]), found.id)
    r = tx.execute(
        """SELECT a.user_id, u.status FROM withdrawal_address a JOIN app_user u ON u.id = a.user_id
            WHERE a.address = %s AND a.status = 'VERIFIED'""",
        (t.sender,),
    ).fetchone()
    by_address = None if r is None else Candidate(UUID(str(r[0])), str(r[1]))
    return by_code, by_address


def decide_for(tx: Tx, t: ChainTx, funding: FundingConfig, sealer: DepositCodeSealer | None = None) -> Decision:
    role_row = tx.execute("SELECT role FROM reserve_address WHERE address = %s", (t.recipient,)).fetchone()
    assert role_row is not None
    by_code, by_address = _candidates(tx, t, sealer)
    return decide(
        sender=t.sender,
        recipient_role=str(role_row[0]),
        memo=t.memo,
        funding=funding,
        by_code=by_code,
        by_address=by_address,
    )


def _post_arrival(tx: Tx, t: ChainTx, deposit_id: UUID, d: Decision) -> None:
    if d.purpose != "MEMBER":  # GRANT_BUDGET_FUNDING / OPERATOR_FUNDING: stream A's boundary posting
        boundary.post_deposit_funding(tx, deposit_id)
        return
    singletons = ensure_singleton_accounts(tx)
    reserve = singletons[AccountKind.CHAIN_RESERVE]
    if d.is_member_credit:
        assert d.user_id is not None
        target, kind = create_account(tx, AccountKind.MEMBER, d.user_id), PostingKind.DEPOSIT_CREDIT
    else:
        target, kind = singletons[AccountKind.SUSPENSE_DEPOSIT], PostingKind.DEPOSIT_SUSPENSE
    lock_accounts(tx, [reserve, target])
    post(
        tx,
        kind,
        naming.deposit_arrival(t.yap_tx_id),
        [Entry(reserve, -t.amount), Entry(target, t.amount)],
        user_id=d.user_id if d.is_member_credit else None,
        deposit_id=deposit_id,
        yap_tx_id=t.yap_tx_id,
    )


_FUNDING_ARRIVAL = {
    "GRANT_BUDGET": Arrival.GRANT_BUDGET,
    "OPERATOR_FEES": Arrival.OPERATOR_FEES,
    "OPERATOR_EQUITY": Arrival.OPERATOR_EQUITY,
}


def _keep_purpose(purpose: str, decision: Decision) -> Decision:
    """``deposit.purpose`` is immutable: a confirmed ``SEEN`` row keeps the purpose it was inserted with. A funding row
    is funded as recorded (even if the funding configuration changed meanwhile); a member row whose decision would
    now be funding goes to suspense (never an automatic credit)."""
    if purpose != "MEMBER":
        return Decision(_FUNDING_ARRIVAL[purpose])
    if decision.purpose != "MEMBER":
        return Decision(Arrival.SUSPENSE, suspense_reason=decision.suspense_reason)
    return decision


def _status_for(d: Decision) -> DepositStatus:
    return DepositStatus.SUSPENSE if d.arrival is Arrival.SUSPENSE else DepositStatus.CREDITED


def ingest_arrival(tx: Tx, yap_tx_id: bytes, funding: FundingConfig, *, sealer: DepositCodeSealer | None = None,
                   receipts: ReceiptIssuer | None = None) -> Outcome:  # fmt: skip
    """Apply one inbound ``chain_tx`` in the caller's transaction (idempotent)."""
    r = tx.execute(
        """SELECT t.yap_tx_id, t.height, t.tx_index, t.sender, t.recipient, t.amount, t.fee, t.nonce, t.memo,
                  t.observed_at, t.second_node_confirmed_at, n.second_node_threshold,
                   EXISTS (SELECT 1 FROM reserve_address WHERE address = t.recipient)
                   AND NOT EXISTS (SELECT 1 FROM reserve_address WHERE address = t.sender)
              FROM chain_tx t CROSS JOIN chain_network n WHERE t.yap_tx_id = %s AND t.op = 'TRANSFER'""",
        (yap_tx_id,),
    ).fetchone()
    if r is None or not r[12]:
        return Outcome.NOT_INBOUND
    t = _chain_tx(r)
    needs_second = t.amount >= int(r[11]) and t.second_node_confirmed_at is None
    hexid = naming.tx_hex(t.yap_tx_id)
    existing = tx.execute("SELECT id, status FROM deposit WHERE yap_tx_id = %s", (t.yap_tx_id,)).fetchone()
    if existing is not None and existing[1] != DepositStatus.SEEN:
        return Outcome.ALREADY
    decision = decide_for(tx, t, funding, sealer)
    if decision.is_member_credit:
        assert decision.user_id is not None
        create_account(tx, AccountKind.MEMBER, decision.user_id)
    ensure_singleton_accounts(tx)

    if existing is None:
        status = DepositStatus.SEEN if needs_second else _status_for(decision)
        member = decision.is_member_credit and status is DepositStatus.CREDITED
        tx.mark(LockLevel.ITEM, f"deposit:{hexid}")  # the insert waits on UNIQUE (yap_tx_id) of a concurrent worker
        row = tx.execute(
            """INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id, deposit_code_id)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (yap_tx_id) DO NOTHING RETURNING id""",
            (
                uuid7(),
                t.yap_tx_id,
                decision.purpose,
                status,
                decision.user_id if member else None,
                decision.deposit_code_id if member else None,
            ),
        ).fetchone()
        if row is None:
            return Outcome.ALREADY
        deposit_id = UUID(str(row[0]))
        if status is DepositStatus.SEEN:
            log_event(logger, logging.INFO, "deposit.seen_waiting_second_node", tx_id=hexid)
            return Outcome.SEEN
    else:
        locked = tx.lock(
            LockLevel.ITEM,
            "SELECT id, status, purpose FROM deposit WHERE id = %s FOR UPDATE",
            (existing[0],),
            key=f"deposit:{hexid}",
        ).fetchone()
        assert locked is not None
        if locked[1] != DepositStatus.SEEN or needs_second:
            return Outcome.ALREADY if locked[1] != DepositStatus.SEEN else Outcome.SEEN
        deposit_id = UUID(str(locked[0]))
        decision = _keep_purpose(str(locked[2]), decision)
        status = _status_for(decision)
        member = decision.is_member_credit
        tx.execute(
            """UPDATE deposit SET status = %s, user_id = %s, deposit_code_id = %s, updated_at = clock_timestamp()
                WHERE id = %s""",
            (
                status,
                decision.user_id if member else None,
                decision.deposit_code_id if member else None,
                deposit_id,
            ),
        )
    _post_arrival(tx, t, deposit_id, decision)
    if decision.is_member_credit:
        account_receipts.deposit_credited(
            tx, receipts, deposit_id,
            attribution="DEPOSIT_CODE" if decision.arrival is Arrival.MEMBER_BY_CODE else "VERIFIED_ADDRESS",
        )  # fmt: skip
    if decision.arrival is Arrival.MEMBER_BY_CODE:
        assert decision.user_id is not None
        verified = withdrawals.verify_address_by_deposit(
            tx, user_id=decision.user_id, sender=t.sender, yap_tx_id=t.yap_tx_id
        )
        for address_id in verified:
            audit.append(tx, actor_kind="SYSTEM", action="WITHDRAWAL_ADDRESS_VERIFIED", actor_id=None,
                         target_type="withdrawal_address", target_id=address_id,
                         details={"deposit_id": str(deposit_id)})  # fmt: skip
            notices.notify(tx, decision.user_id, "wallet_address_verified",
                           {"address_id": str(address_id), "address_short": notices.short_address(t.sender)},
                           dedupe_key=f"address:{address_id}:verified")  # fmt: skip
        if verified:
            log_event(logger, logging.INFO, "withdrawal_address.verified_by_deposit", tx_id=hexid)
    outcome = {
        Arrival.SUSPENSE: Outcome.SUSPENSE,
        Arrival.GRANT_BUDGET: Outcome.FUNDED,
        Arrival.OPERATOR_FEES: Outcome.FUNDED,
        Arrival.OPERATOR_EQUITY: Outcome.FUNDED,
    }.get(decision.arrival, Outcome.CREDITED)
    log_event(logger, logging.INFO, "deposit.ingested", tx_id=hexid, outcome=outcome.value)
    return outcome


def ingest_one(pool: ConnectionPool, yap_tx_id: bytes, funding: FundingConfig, *, strict_lock_order: bool,
               sealer: DepositCodeSealer | None = None, receipts: ReceiptIssuer | None = None) -> Outcome:  # fmt: skip
    """One inbound transaction in its own database transaction (commit included in the error translation)."""
    with translate_db_errors(), transaction(pool, strict_lock_order=strict_lock_order) as tx:
        return ingest_arrival(tx, yap_tx_id, funding, sealer=sealer, receipts=receipts)


def run_once(
    pool: ConnectionPool,
    funding: FundingConfig,
    *,
    strict_lock_order: bool,
    limit: int = 500,
    sealer: DepositCodeSealer | None = None,
    receipts: ReceiptIssuer | None = None,
) -> IngestReport:
    """One ``chain_ingest`` pass of stream C: arrivals in block order, then return finalisation and the completion
    of return cancellations whose obligation became ``PROVEN_NOT_EXECUTED``."""
    from yapbet.transfers.deposits import suspense  # noqa: PLC0415 - suspense imports this module

    report = IngestReport()
    with pool.connection() as conn:
        todo = pending_arrivals(conn, limit=limit)
        conn.rollback()
    for yap_tx_id in todo:
        report.add(ingest_one(pool, yap_tx_id, funding, strict_lock_order=strict_lock_order, sealer=sealer,
                              receipts=receipts))  # fmt: skip
    report.returns_finalised = suspense.finalise_returns(pool, strict_lock_order=strict_lock_order)
    report.cancellations_completed = suspense.complete_return_cancellations(pool, strict_lock_order=strict_lock_order)
    return report
