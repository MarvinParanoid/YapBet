"""Settlement rows and lines (state machines §7, accounting §5, §6; M1.3 contracts §7) — the writer of
``settlement`` and ``settlement_line``.

**One settlement engine.** Pool amounts come only from ``yapbet_canonical.compute_settlement`` (the canonical port of
the M0.2 reference, accounting §5.2); this module adds no arithmetic of its own for pools. YAP moves only through
``ledger.escrow.settle_escrow`` (``SETTLEMENT`` for ``WINNER``, ``REFUND`` otherwise), which locks the escrow and the
members' accounts in one call, refuses while ``settlement_frozen`` is active and re-checks conservation (Σ payouts =
escrow balance under the lock). The database backstops (``posting_check``, ``item_terminal_check``,
``entry_escrow_terminal``, ACC-6/7/8) stay in force.

:func:`settle_market` (pool) and :func:`settle_challenge` (accounting §6) run in the transaction that finalises the
outcome, after the item lock. Both are idempotent: an existing ``settlement`` row for the item is returned unchanged
(``created = False``, state machines §7 step 2). The caller sets the item ``SETTLED`` and appends the log entry.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, compute_settlement, merkle_root, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.freeze import flags as freeze
from yapbet.ledger.contracts import PostingKind
from yapbet.ledger.escrow import settle_escrow

VOID_OUTCOMES = ("INVALID", "CANCELLED")


@dataclass(frozen=True, slots=True)
class SettlementResult:
    created: bool
    settlement_id: UUID
    kind: str
    reason: str
    total: int
    posting_id: UUID | None
    summary: dict[str, Any] = field(default_factory=dict)  # compute_settlement summary fields (decimal strings)
    lines: list[dict[str, Any]] = field(default_factory=list)  # payout-line records (markets) — only when created
    output_root: str = ""


def _existing(tx: Tx, *, market_id: UUID | None = None, challenge_id: UUID | None = None) -> SettlementResult | None:
    if market_id is not None:
        row = tx.execute(
            "SELECT id, settlement_kind, settlement_reason, total, posting_id FROM settlement WHERE market_id = %s",
            (market_id,),
        ).fetchone()
    else:
        row = tx.execute(
            "SELECT id, settlement_kind, settlement_reason, total, posting_id FROM settlement WHERE challenge_id = %s",
            (challenge_id,),
        ).fetchone()
    if row is None:
        return None
    return SettlementResult(
        False, UUID(str(row[0])), str(row[1]), str(row[2]), int(row[3]), None if row[4] is None else UUID(str(row[4]))
    )


def refuse_if_frozen(tx: Tx) -> None:
    """``settlement_frozen`` refuses every settling step (accounting §9.5), also those that post nothing."""
    freeze.check(tx, freeze.Operation.SETTLEMENT)


def settle_market(
    tx: Tx,
    *,
    community_id: UUID,
    market_id: UUID,
    leaves: Sequence[tuple[Mapping[str, Any], UUID]],
    outcome: str,
    event_time: str | None,
    void_cause: str | None,
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    input_commitment: bytes,
    t: datetime,
) -> SettlementResult:
    """Settle an Open pool market (M1.3 contracts §7.1 steps 1–6). ``leaves`` are the market's C2 prediction leaves
    (``participant`` = cmid) with the user each belongs to; the payout lines are built from the computation with
    fresh salts and their RFC 9162 root is the output commitment."""
    found = _existing(tx, market_id=market_id)
    if found is not None:
        return found
    refuse_if_frozen(tx)
    users: dict[str, UUID] = {}
    for leaf, user in leaves:
        if users.setdefault(str(leaf["participant"]), user) != user:
            raise InternalError("one participant id for two users")
    summary, computed = compute_settlement([dict(leaf) for leaf, _ in leaves], outcome, event_time)
    lines = [
        build_record(
            "yapbet.payout-line/1",
            community_id=str(community_id),
            market_id=str(market_id),
            visibility="OPEN",
            participant=ln["participant"],
            side=ln["side"],
            stake_total=ln["stake_total"],
            eligible_stake=ln["eligible_stake"],
            late_refund=ln["late_refund"],
            payout=ln["payout"],
            residual_share=ln["residual_share"],
            amount=ln["amount"],
            first_seq=ln["first_seq"],
            salt=secrets.token_bytes(32).hex(),
        )
        for ln in computed
    ]
    output_root = merkle_root([record_hash(ln) for ln in lines])
    total = int(summary.total)
    balance = tx.execute(
        "SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", (market_id,)
    ).fetchone()
    if balance is None or int(balance[0]) != total:
        raise InternalError(f"settlement total {total} differs from the escrow balance of market {market_id}")
    posting_id: UUID | None = None
    if total > 0:
        kind = PostingKind.SETTLEMENT if summary.kind == "WINNER" else PostingKind.REFUND
        payouts: dict[UUID, int] = {}
        for ln in computed:
            payouts[users[ln["participant"]]] = payouts.get(users[ln["participant"]], 0) + int(ln["amount"])
        posting_id = settle_escrow(tx, kind, community_id=community_id, market_id=market_id, payouts=payouts).id
    settlement_id = uuid7()
    tx.execute(
        """INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome,
                                   void_cause, event_time, resolution_id, dispute_id, scored, total, eligible_total,
                                   late_refund_total, winning_pool, losing_pool, residual, posting_id,
                                   input_commitment, output_commitment, t)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            settlement_id,
            community_id,
            market_id,
            summary.kind,
            summary.reason,
            outcome,
            void_cause,
            event_time,
            resolution_id,
            dispute_id,
            summary.scored,
            total,
            int(summary.eligible_total),
            int(summary.late_refund_total),
            None if summary.winning_pool is None else int(summary.winning_pool),
            None if summary.losing_pool is None else int(summary.losing_pool),
            int(summary.residual),
            posting_id,
            input_commitment,
            output_root,
            t,
        ),
    )
    for ln in computed:
        tx.execute(
            """INSERT INTO settlement_line (settlement_id, user_id, side, stake_total, eligible_stake, payout,
                                            residual_share, late_refund, amount)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                settlement_id,
                users[ln["participant"]],
                ln["side"],
                int(ln["stake_total"]),
                int(ln["eligible_stake"]),
                int(ln["payout"]),
                int(ln["residual_share"]),
                int(ln["late_refund"]),
                int(ln["amount"]),
            ),
        )
    return SettlementResult(
        True,
        settlement_id,
        summary.kind,
        summary.reason,
        total,
        posting_id,
        summary=asdict(summary),
        lines=lines,
        output_root=output_root.hex(),
    )


@dataclass(frozen=True, slots=True)
class ChallengeTerms:
    challenge_id: UUID
    community_id: UUID
    proposer_id: UUID
    opponent_id: UUID
    proposer_side: str
    a_matched: int  # A
    f: int  # F


def challenge_payouts(terms: ChallengeTerms, outcome: str) -> tuple[int, int]:
    """Accounting §6: the winner takes ``A + F``; an event void refunds ``A`` and ``F``."""
    pot = terms.a_matched + terms.f
    if outcome in VOID_OUTCOMES:
        return terms.a_matched, terms.f
    return (pot, 0) if outcome == terms.proposer_side else (0, pot)


def settle_challenge(
    tx: Tx,
    terms: ChallengeTerms,
    *,
    outcome: str,
    void_cause: str | None,
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    input_commitment: bytes,
    output_commitment: bytes,
    t: datetime,
) -> SettlementResult:
    """Settle an accepted challenge (M1.3 contracts §7.2): one ``settlement`` row (``WINNER`` or ``EVENT_VOID``,
    never scored) with two lines and one ``SETTLEMENT``/``REFUND`` posting of the whole escrow."""
    found = _existing(tx, challenge_id=terms.challenge_id)
    if found is not None:
        return found
    refuse_if_frozen(tx)
    void = outcome in VOID_OUTCOMES
    pay_p, pay_o = challenge_payouts(terms, outcome)
    total = terms.a_matched + terms.f
    other = "NO" if terms.proposer_side == "YES" else "YES"
    payouts = {terms.proposer_id: pay_p, terms.opponent_id: pay_o}
    posting = settle_escrow(
        tx,
        PostingKind.REFUND if void else PostingKind.SETTLEMENT,
        community_id=terms.community_id,
        challenge_id=terms.challenge_id,
        payouts=payouts,
    )
    if void:
        kind, reason, winning, losing = "EVENT_VOID", outcome, None, None
    else:
        kind = reason = "WINNER"
        proposer_won = outcome == terms.proposer_side
        winning = terms.a_matched if proposer_won else terms.f
        losing = terms.f if proposer_won else terms.a_matched
    settlement_id = uuid7()
    tx.execute(
        """INSERT INTO settlement (id, community_id, challenge_id, settlement_kind, settlement_reason, outcome,
                                   void_cause, event_time, resolution_id, dispute_id, scored, total, eligible_total,
                                   late_refund_total, winning_pool, losing_pool, residual, posting_id,
                                   input_commitment, output_commitment, t)
           VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, %s, %s, false, %s, %s, 0, %s, %s, 0, %s, %s, %s, %s)""",
        (
            settlement_id,
            terms.community_id,
            terms.challenge_id,
            kind,
            reason,
            outcome,
            void_cause,
            resolution_id,
            dispute_id,
            total,
            total,
            winning,
            losing,
            posting.id,
            input_commitment,
            output_commitment,
            t,
        ),
    )
    for user, side, stake, amount in (
        (terms.proposer_id, terms.proposer_side, terms.a_matched, pay_p),
        (terms.opponent_id, other, terms.f, pay_o),
    ):
        tx.execute(
            """INSERT INTO settlement_line (settlement_id, user_id, side, stake_total, eligible_stake, payout,
                                            residual_share, late_refund, amount)
               VALUES (%s, %s, %s, %s, %s, %s, 0, 0, %s)""",
            (settlement_id, user, side, stake, stake, amount, amount),
        )
    return SettlementResult(True, settlement_id, kind, reason, total, posting.id)
