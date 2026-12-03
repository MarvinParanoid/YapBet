"""Settlement rows and lines (state machines §7, accounting §5, §6; M1.3 contracts §7) — the writer of
``settlement`` and ``settlement_line``.

**One settlement engine.** Pool amounts come only from ``yapbet_canonical.compute_settlement`` (the canonical port of
the M0.2 reference, accounting §5.2); this module adds no arithmetic of its own for pools. YAP moves only through
``ledger.escrow.settle_escrow`` (``SETTLEMENT`` for ``WINNER``, ``REFUND`` otherwise), which locks the escrow and the
members' accounts in one call, refuses while ``settlement_frozen`` is active and re-checks conservation (Σ payouts =
escrow balance under the lock). The database backstops (``posting_check``, ``item_terminal_check``,
``entry_escrow_terminal``, ACC-6/7/8) stay in force.

:func:`settle_names_hidden_market` (M1.6 stream B, granted exception, D63) is the names-hidden variant of
:func:`settle_market`: the same computation, payout lines with ``pmid`` and no ``first_seq``, each line's salt stored in
``settlement_line.salt`` (0009 c), and the padded output tree (``evidence.private_leaves``) as output commitment.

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

from yapbet_canonical import SettlementSummary, build_record, compute_settlement, merkle_root, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.evidence import private_leaves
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
    output_tree_size: int = 0  # M1.6: Open = line count; names hidden = the padded size (only when created)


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
    settlement_id, posting_id = _write_pool_settlement(
        tx,
        community_id=community_id,
        market_id=market_id,
        summary=summary,
        computed=computed,
        users=users,
        salts=None,
        outcome=outcome,
        event_time=event_time,
        void_cause=void_cause,
        resolution_id=resolution_id,
        dispute_id=dispute_id,
        input_commitment=input_commitment,
        output_commitment=output_root,
        t=t,
    )
    return SettlementResult(
        True,
        settlement_id,
        summary.kind,
        summary.reason,
        total=int(summary.total),
        posting_id=posting_id,
        summary=asdict(summary),
        lines=lines,
        output_root=output_root.hex(),
        output_tree_size=len(lines),
    )


def _write_pool_settlement(
    tx: Tx,
    *,
    community_id: UUID,
    market_id: UUID,
    summary: SettlementSummary,
    computed: Sequence[Mapping[str, str]],
    users: Mapping[str, UUID],
    salts: Sequence[bytes] | None,
    outcome: str,
    event_time: str | None,
    void_cause: str | None,
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    input_commitment: bytes,
    output_commitment: bytes,
    t: datetime,
) -> tuple[UUID, UUID | None]:
    """The ledger half shared by both visibilities: escrow conservation, one ``SETTLEMENT``/``REFUND`` posting, the
    ``settlement`` row and one ``settlement_line`` per participant (``salts`` = the names-hidden line salts, 0009 c)."""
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
            output_commitment,
            t,
        ),
    )
    for i, ln in enumerate(computed):
        tx.execute(
            """INSERT INTO settlement_line (settlement_id, user_id, side, stake_total, eligible_stake, payout,
                                            residual_share, late_refund, amount, salt)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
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
                None if salts is None else salts[i],
            ),
        )
    return settlement_id, posting_id


@dataclass(frozen=True, slots=True)
class HiddenStake:
    """One names-hidden prediction as the operator holds it: internal ``seq`` (never in a record), the member and
    their ``pmid``, side, stake and recorded time."""

    seq: int
    user_id: UUID
    pmid: str
    side: str
    stake: int
    accepted_at: str


def names_hidden_line(*, community_id: UUID, market_id: UUID, line: Mapping[str, Any], salt: bytes) -> dict[str, Any]:
    """A names-hidden ``yapbet.payout-line/1`` (canonical formats §5.6, D46): ``participant`` = pmid, ``first_seq``
    null, the stored salt. Rebuilt identically from a ``settlement_line`` row for the member's own line."""
    return build_record(
        "yapbet.payout-line/1",
        community_id=str(community_id),
        market_id=str(market_id),
        visibility="NAMES_HIDDEN",
        participant=line["participant"],
        side=line["side"],
        stake_total=str(line["stake_total"]),
        eligible_stake=str(line["eligible_stake"]),
        late_refund=str(line["late_refund"]),
        payout=str(line["payout"]),
        residual_share=str(line["residual_share"]),
        amount=str(line["amount"]),
        first_seq=None,
        salt=salt.hex(),
    )


def settle_names_hidden_market(
    tx: Tx,
    *,
    community_id: UUID,
    market_id: UUID,
    stakes: Sequence[HiddenStake],
    outcome: str,
    event_time: str | None,
    void_cause: str | None,
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    input_commitment: bytes,
    secret: private_leaves.CommitmentSecret,
    t: datetime,
) -> SettlementResult:
    """Settle a names-hidden pool market (D63, granted M1.6 exception): the same canonical computation as
    :func:`settle_market` over the predictions in the operator's internal ``seq`` order (ACC-10 re-runs it on the
    ``prediction`` rows), payout lines with ``participant`` = pmid and ``first_seq`` null, each line's fresh salt
    stored in ``settlement_line.salt`` (0009 c), and the padded, hash-sorted output tree of the ``PAYOUT_LINES``
    secret as the output commitment (canonical §7.1). Idempotent like :func:`settle_market`. The lines are returned
    to the caller for the totals commitment only; they never enter a log entry (``MARKET_SETTLED.lines = []``)."""
    found = _existing(tx, market_id=market_id)
    if found is not None:
        return found
    refuse_if_frozen(tx)
    users: dict[str, UUID] = {}
    for s in stakes:
        if users.setdefault(s.pmid, s.user_id) != s.user_id:
            raise InternalError("one pmid for two users")
    leaves = [
        {"seq": str(s.seq), "kind": "PREDICTION", "participant": s.pmid, "side": s.side, "stake": str(s.stake),
         "accepted_at": s.accepted_at}
        for s in sorted(stakes, key=lambda x: x.seq)
    ]  # fmt: skip
    summary, computed = compute_settlement(leaves, outcome, event_time)
    salts = [secrets.token_bytes(32) for _ in computed]
    lines = [
        names_hidden_line(community_id=community_id, market_id=market_id, line=ln, salt=salt)
        for ln, salt in zip(computed, salts, strict=True)
    ]
    padded = private_leaves.padded_tree([record_hash(ln) for ln in lines], secret)
    settlement_id, posting_id = _write_pool_settlement(
        tx,
        community_id=community_id,
        market_id=market_id,
        summary=summary,
        computed=computed,
        users=users,
        salts=salts,
        outcome=outcome,
        event_time=event_time,
        void_cause=void_cause,
        resolution_id=resolution_id,
        dispute_id=dispute_id,
        input_commitment=input_commitment,
        output_commitment=padded.root,
        t=t,
    )
    return SettlementResult(
        True,
        settlement_id,
        summary.kind,
        summary.reason,
        total=int(summary.total),
        posting_id=posting_id,
        summary=asdict(summary),
        lines=lines,
        output_root=padded.root.hex(),
        output_tree_size=padded.tree_size,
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


def void_open_challenge(
    tx: Tx,
    *,
    challenge_id: UUID,
    community_id: UUID,
    proposer_id: UUID,
    proposer_side: str,
    amount: int,
    void_cause: str,
    input_commitment: bytes,
    output_commitment: bytes,
    t: datetime,
) -> SettlementResult:
    """Void an ``OPEN`` challenge (moderation removal or community closure; M1.8 contracts §2.4, §4.1; vector
    ``CH-E12``): the proposer's locked ``a`` goes back in one ``REFUND``-kind posting through the settlement engine and
    one ``settlement`` row records it (``EVENT_VOID``, ``CANCELLED``, never scored) with the proposer's line only — the
    opponent had not staked. Idempotent like :func:`settle_challenge`; refused while ``settlement_frozen``."""
    found = _existing(tx, challenge_id=challenge_id)
    if found is not None:
        return found
    refuse_if_frozen(tx)
    posting = settle_escrow(
        tx, PostingKind.REFUND, community_id=community_id, challenge_id=challenge_id, payouts={proposer_id: amount}
    )
    settlement_id = uuid7()
    tx.execute(
        """INSERT INTO settlement (id, community_id, challenge_id, settlement_kind, settlement_reason, outcome,
                                   void_cause, event_time, resolution_id, dispute_id, scored, total, eligible_total,
                                   late_refund_total, winning_pool, losing_pool, residual, posting_id,
                                   input_commitment, output_commitment, t)
           VALUES (%s, %s, %s, 'EVENT_VOID', 'CANCELLED', 'CANCELLED', %s, NULL, NULL, NULL, false, %s, %s, 0, NULL,
                   NULL, 0, %s, %s, %s, %s)""",
        (settlement_id, community_id, challenge_id, void_cause, amount, amount, posting.id, input_commitment,
         output_commitment, t),
    )  # fmt: skip
    tx.execute(
        """INSERT INTO settlement_line (settlement_id, user_id, side, stake_total, eligible_stake, payout,
                                        residual_share, late_refund, amount)
           VALUES (%s, %s, %s, 0, 0, %s, 0, 0, %s)""",
        (settlement_id, proposer_id, proposer_side, amount, amount),
    )
    return SettlementResult(True, settlement_id, "EVENT_VOID", "CANCELLED", amount, posting.id)
