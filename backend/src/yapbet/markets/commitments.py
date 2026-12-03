"""Names-hidden commitments and settlement records (stream B of M1.6; M1.6 integration contracts §2.1, §5.1; D46,
D63): the padded prediction-set checkpoint C3 with its ``yapbet.set-totals/1`` commitment, the padded payout-line
tree C5 with ``yapbet.settlement-totals/1``, ``MARKET_SETTLED`` with ``lines = []``, the member's own payout line and
proof, the member's own leaf proofs, and the void settlement of a creator cancel (both visibilities). Built on
:mod:`yapbet.evidence.private_leaves` (secrets in ``market_commitment_secret``; never returned, logged or exported).

Names hidden = concealment from other participants, not anonymity from the operator (D63): ``settlement_line`` keeps
the user ids and line salts for the operator, every member-visible output (log, responses) carries only commitments,
padded sizes and the member's own data.

The three hooks are **frozen signatures** called by ``core`` (:func:`close_names_hidden`, :func:`settle_names_hidden`)
and by stream A's creator cancel (:func:`void_settlement`). Read helpers for other streams: :func:`own_settlement_line`
(stream C's ``getMarketSettlement``) and :func:`leaf_proofs` (``listMyInclusionProofs``).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from yapbet_canonical import Record, build_record, merkle_root, parse_canonical_value, record_hash
from yapbet_canonical import settlement_input_commitment as input_commitment

from yapbet import failpoints
from yapbet.db.tx import Tx
from yapbet.errors import InternalError, InvalidState
from yapbet.evidence import private_leaves
from yapbet.ledger.settlement import (
    HiddenStake,
    SettlementResult,
    names_hidden_line,
    refuse_if_frozen,
    settle_market,
    settle_names_hidden_market,
)
from yapbet.markets import core, notify
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, fmt

if TYPE_CHECKING:
    from yapbet.markets.core import Market

VOID_CAUSES = (
    "CREATOR_CANCELLED",
    "ADMIN_CANCELLED",
    "MODERATION_REMOVED",
    "RESOLVER_UNAVAILABLE",
    "NO_ELIGIBLE_REVIEWER",
    "COMMUNITY_CLOSED",
)
# The states each cause may void (state machines §3.2: M6, M7, M8, M10, M16, closure cascade). Moderation removal and
# closure void any funded non-terminal state; the rest are specific.
VOIDABLE: dict[str, tuple[str, ...]] = {
    "CREATOR_CANCELLED": ("OPEN",),
    "ADMIN_CANCELLED": ("OPEN", "CLOSED"),
    "MODERATION_REMOVED": ("OPEN", "CLOSED", "PROPOSED", "DISPUTED"),
    "RESOLVER_UNAVAILABLE": ("CLOSED",),
    "NO_ELIGIBLE_REVIEWER": ("DISPUTED",),
    "COMMUNITY_CLOSED": ("OPEN", "CLOSED", "PROPOSED", "DISPUTED"),
}


# --- C3 ---------------------------------------------------------------------------------------------------------------


def _totals(db: Executor, market_id: UUID) -> tuple[int, int]:
    row = db.execute(
        """SELECT coalesce(sum(stake) FILTER (WHERE side = 'YES'), 0),
                  coalesce(sum(stake) FILTER (WHERE side = 'NO'), 0)
             FROM prediction WHERE market_id = %s""",
        (market_id,),
    ).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def names_hidden_checkpoint(tx: Tx, m: Market, *, closed_at: datetime, t: datetime) -> Record:
    """The padded C3 (canonical §5.4, §7.1): root over every ``private_leaf`` hash plus dummies of the market's
    ``PREDICTION_SET`` pad salt; only the padded size is published; the real count and totals only inside the salted
    ``yapbet.set-totals/1`` commitment."""
    items = private_leaves.market_leaf_hashes(tx, m.id)
    secret = private_leaves.commitment_secret(
        tx, market_id=m.id, community_id=m.community_id, tree="PREDICTION_SET", t=t
    )
    padded = private_leaves.padded_tree(items, secret)
    yes, no = _totals(tx, m.id)
    totals = private_leaves.set_totals(
        community_id=m.community_id, market_id=m.id, leaf_count=len(items), total_yes=yes, total_no=no, secret=secret
    )
    return build_record(
        "yapbet.prediction-set/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        visibility="NAMES_HIDDEN",
        rules_hash=core.rules_hash(tx, m.id),
        closed_at=fmt(closed_at),
        root=padded.root.hex(),
        tree_size=str(padded.tree_size),
        leaf_count=None,
        total_yes=None,
        total_no=None,
        totals_commitment=record_hash(totals).hex(),
    )


def open_leaves(db: Executor, m: Market) -> list[tuple[dict[str, Any], UUID]]:
    """Every C2 leaf of an **Open** market in ``seq`` order (predictions and forecast revisions): ``core.leaves``
    since the integration applied change request CR-B1 (this was B's marked local adapter)."""
    return core.leaves(db, m)


def open_checkpoint(tx: Tx, m: Market, *, closed_at: datetime) -> tuple[Record, list[tuple[dict[str, Any], UUID]]]:
    """The Open C3 over every leaf (predictions and revisions) and the leaves themselves."""
    found = open_leaves(tx, m)
    items = [leaf for leaf, _ in found]
    yes = sum(int(x["stake"]) for x in items if x["kind"] == "PREDICTION" and x["side"] == "YES")
    no = sum(int(x["stake"]) for x in items if x["kind"] == "PREDICTION" and x["side"] == "NO")
    record = build_record(
        "yapbet.prediction-set/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        visibility="OPEN",
        rules_hash=core.rules_hash(tx, m.id),
        closed_at=fmt(closed_at),
        root=merkle_root([record_hash(x) for x in items]).hex(),
        tree_size=str(len(items)),
        leaf_count=str(len(items)),
        total_yes=str(yes),
        total_no=str(no),
        totals_commitment=None,
    )
    return record, found


def close_names_hidden(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M5 for a ``NAMES_HIDDEN`` market, in ``core.advance``'s transaction under the market lock: the padded C3,
    ``status = 'CLOSED'`` and ``MARKET_CLOSED`` (``leaf_count``/``total_yes``/``total_no`` null, ``totals_commitment``
    set). The final aggregate batch follows in the same transaction (``core.close``, stream C)."""
    if not m.names_hidden:
        raise InternalError(f"market {m.id}: names-hidden closure of an Open market")
    checkpoint = names_hidden_checkpoint(tx, m, closed_at=m.close_at, t=t)
    closed = replace(m, status="CLOSED", last_event_at=t)
    due = core.next_due(closed)  # resolve_by + 144 h (M10; D114: never NULL)
    tx.execute(
        "UPDATE market SET status = 'CLOSED', last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, m.id)
    )
    core.append(tx, ctx, m, "MARKET_CLOSED", m.id, {"checkpoint": checkpoint})
    return replace(closed, next_due_at=due)


# --- C4 / C5 ----------------------------------------------------------------------------------------------------------


def hidden_stakes(db: Executor, m: Market) -> list[HiddenStake]:
    """The market's predictions in the internal ``seq`` order with each member's stored ``pmid``."""
    return [
        HiddenStake(int(seq), UUID(str(user)), str(pmid), str(side), int(stake), fmt(t))
        for seq, user, pmid, side, stake, t in db.execute(
            """SELECT p.seq, p.user_id, ps.pmid, p.side, p.stake, p.t FROM prediction p
                 JOIN market_pseudonym ps ON ps.market_id = p.market_id AND ps.user_id = p.user_id
                WHERE p.market_id = %s ORDER BY p.seq""",
            (m.id,),
        ).fetchall()
    ]


def _resolution(
    m: Market,
    *,
    checkpoint_hash: bytes,
    outcome: str,
    basis: str,
    void_cause: str | None,
    proposal_entry: dict[str, str] | None,
    decision_entry: dict[str, str] | None,
    evidence_hashes: list[str],
    t: datetime,
    event_time: datetime | None = None,
) -> Record:
    return build_record(
        "yapbet.resolution/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        checkpoint_hash=checkpoint_hash.hex(),
        outcome=outcome,
        event_time=None if event_time is None else fmt(event_time),
        basis=basis,
        void_cause=void_cause,
        proposal_entry=proposal_entry,
        decision_entry=decision_entry,
        evidence_hashes=evidence_hashes,
        finalized_at=fmt(t),
    )


def _settlement_record(
    tx: Tx,
    m: Market,
    *,
    cp_hash: bytes,
    res_hash: bytes,
    outcome: str,
    void_cause: str | None,
    result: SettlementResult,
    t: datetime,
    event_time: datetime | None = None,
) -> Record:
    """C5 (canonical §5.6): Open with every total inline; names hidden with the totals only inside the salted
    ``yapbet.settlement-totals/1`` commitment and the padded output tree size."""
    s = result.summary
    hidden = m.names_hidden
    commitment = None
    if hidden:
        secret = private_leaves.read_secret(tx, m.id, "PAYOUT_LINES")
        if secret is None:
            raise InternalError(f"market {m.id}: payout-line secret missing")
        totals = private_leaves.settlement_totals(
            community_id=m.community_id, market_id=m.id, summary=s, line_count=len(result.lines), secret=secret
        )
        commitment = record_hash(totals).hex()
    return build_record(
        "yapbet.settlement/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        visibility=m.visibility,
        checkpoint_hash=cp_hash.hex(),
        resolution_hash=res_hash.hex(),
        outcome=outcome,
        event_time=None if event_time is None else fmt(event_time),
        kind=s["kind"],
        reason=s["reason"],
        void_cause=void_cause,
        scored=s["scored"],
        rake_bps="0",
        residual_policy="LARGEST_REMAINDER",
        total=None if hidden else s["total"],
        eligible_total=None if hidden else s["eligible_total"],
        late_refund_total=None if hidden else s["late_refund_total"],
        winning_pool=None if hidden else s["winning_pool"],
        losing_pool=None if hidden else s["losing_pool"],
        residual=None if hidden else s["residual"],
        line_count=None if hidden else str(len(result.lines)),
        totals_commitment=commitment,
        output_root=result.output_root,
        output_tree_size=str(result.output_tree_size),
        settled_at=fmt(t),
    )


def _settle_rows(
    tx: Tx,
    m: Market,
    *,
    cp_hash: bytes,
    res_hash: bytes,
    outcome: str,
    void_cause: str | None,
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    open_found: list[tuple[dict[str, Any], UUID]] | None,
    t: datetime,
    event_time: datetime | None = None,
) -> SettlementResult:
    commitment = input_commitment(cp_hash, res_hash)
    event = None if event_time is None else fmt(event_time)
    if m.names_hidden:
        secret = private_leaves.commitment_secret(
            tx, market_id=m.id, community_id=m.community_id, tree="PAYOUT_LINES", t=t
        )
        result = settle_names_hidden_market(
            tx,
            community_id=m.community_id,
            market_id=m.id,
            stakes=hidden_stakes(tx, m),
            outcome=outcome,
            event_time=event,
            void_cause=void_cause,
            resolution_id=resolution_id,
            dispute_id=dispute_id,
            input_commitment=commitment,
            secret=secret,
            t=t,
        )
    else:
        result = settle_market(
            tx,
            community_id=m.community_id,
            market_id=m.id,
            leaves=open_found if open_found is not None else open_leaves(tx, m),
            outcome=outcome,
            event_time=event,
            void_cause=void_cause,
            resolution_id=resolution_id,
            dispute_id=dispute_id,
            input_commitment=commitment,
            t=t,
        )
    if not result.created:
        raise InvalidState("The market is already settled.")
    failpoints.hit("market.settle.after_settlement")  # crash test (T-CRASH): posting and settlement row, no status/log
    return result


def _finish(
    tx: Tx,
    ctx: Ctx,
    m: Market,
    *,
    c4: Record,
    c5: Record,
    checkpoint: Record | None,
    result: SettlementResult,
    t: datetime,
) -> Market:
    tx.execute(
        """UPDATE market SET status = 'SETTLED', ended_at = %s, last_event_at = %s, next_due_at = NULL
            WHERE id = %s""",
        (t, t, m.id),
    )
    lines: list[dict[str, Any]] = [] if m.names_hidden else result.lines  # PRV-S2: no lines for names hidden
    core.append(
        tx,
        ctx,
        m,
        "MARKET_SETTLED",
        m.id,
        {"resolution": c4, "settlement": c5, "checkpoint": checkpoint, "lines": lines},
    )
    notify.settled(tx, m.id)
    return replace(m, status="SETTLED", ended_at=t, last_event_at=t, next_due_at=None)


def settle_names_hidden(
    tx: Tx,
    ctx: Ctx,
    m: Market,
    *,
    outcome: str,
    basis: str,
    resolution: proposals.Resolution,
    dispute_id: UUID | None,
    decision_entry: dict[str, str] | None,
    t: datetime,
    event_time: datetime | None = None,
) -> Market:
    """M12/M14/M15 for a ``NAMES_HIDDEN`` market (D63): C4 over the closed C3, the canonical computation over the
    predictions in internal order, one escrow posting, ``settlement_line`` rows with their salts (0009 c), the padded
    C5, the forecast scores, ``SETTLED`` and ``MARKET_SETTLED`` with ``lines = []``. No participant identity or
    individual line in any member-visible surface."""
    from yapbet.markets import forecasts  # noqa: PLC0415 - forecasts imports predictions, which imports core

    if not m.names_hidden:
        raise InternalError(f"market {m.id}: names-hidden settlement of an Open market")
    _, closed = core.entry(tx, m.community_id, "MARKET_CLOSED", m.id)
    checkpoint = closed["checkpoint"]
    proposal_pos, proposed = core.entry(tx, m.community_id, "RESOLUTION_PROPOSED", resolution.id)
    cp_hash = record_hash(checkpoint)
    c4 = _resolution(
        m,
        checkpoint_hash=cp_hash,
        outcome=outcome,
        basis=basis,
        void_cause=None,
        proposal_entry=proposal_pos,
        decision_entry=decision_entry,
        evidence_hashes=list(proposed["evidence_hashes"]),
        t=t,
        event_time=event_time,
    )
    res_hash = record_hash(c4)
    result = _settle_rows(
        tx,
        m,
        cp_hash=cp_hash,
        res_hash=res_hash,
        outcome=outcome,
        void_cause=None,
        resolution_id=resolution.id,
        dispute_id=dispute_id,
        open_found=None,
        t=t,
        event_time=event_time,
    )
    forecasts.record_scores(tx, m, settlement_id=result.settlement_id, outcome=outcome, t=t)
    c5 = _settlement_record(
        tx,
        m,
        cp_hash=cp_hash,
        res_hash=res_hash,
        outcome=outcome,
        void_cause=None,
        result=result,
        t=t,
        event_time=event_time,
    )
    return _finish(tx, ctx, m, c4=c4, c5=c5, checkpoint=None, result=result, t=t)


def void_settlement(tx: Tx, ctx: Ctx, m: Market, *, void_cause: str, t: datetime) -> Market:
    """Event void of a funded, non-terminal market, both visibilities, in the caller's transaction under the market lock
    (after the caller's guards): the one function of every void (creator cancel M6, admin cancel M7, moderation M8,
    no proposal M10, no eligible decider M16, community closure; M1.8 contracts §4).

    ``settlement_frozen`` refuses before anything is written; the ledger accounts are locked before the log head; every
    stake is refunded exactly through the one settlement engine (one ``REFUND`` posting, none without stakes); no
    forecast scores. C4 is ``CANCELLED``/``EVENT_VOID`` with the cause, ``proposal_entry`` when a proposal exists, no
    ``decision_entry``, no evidence hashes. The checkpoint C3: in ``OPEN`` it is computed now and carried inside
    ``MARKET_SETTLED`` (canonical §5.4); in every later state the C3 already logged by ``MARKET_CLOSED`` is used and
    ``MARKET_SETTLED.checkpoint`` is ``null``. A dispute that existed is closed ``DECIDED`` without a verdict row (as
    H15 does for challenges). Names hidden: padded C3/C5 and ``lines = []``."""
    from yapbet.markets import forecasts  # noqa: PLC0415 - forecasts imports predictions, which imports core

    if void_cause not in VOID_CAUSES:
        raise InternalError(f"unknown void cause {void_cause}")
    if m.status not in VOIDABLE[void_cause]:
        raise InvalidState("The market cannot be voided now.")
    refuse_if_frozen(tx)
    core.lock_settlement_accounts(tx, m)  # ledger accounts before the log head (state machines §8.1)
    open_found: list[tuple[dict[str, Any], UUID]] | None = None
    embedded: Record | None
    if m.status == "OPEN":
        if m.names_hidden:
            embedded = names_hidden_checkpoint(tx, m, closed_at=t, t=t)
        else:
            embedded, open_found = open_checkpoint(tx, m, closed_at=t)
        checkpoint = embedded
    else:
        embedded = None
        _, closed = core.entry(tx, m.community_id, "MARKET_CLOSED", m.id)
        checkpoint = closed["checkpoint"]
    cp_hash = record_hash(checkpoint)
    res = proposals.resolution_of(tx, market_id=m.id)
    proposal_pos = None if res is None else core.entry(tx, m.community_id, "RESOLUTION_PROPOSED", res.id)[0]
    dispute = proposals.dispute_of_market(tx, m.id) if m.status == "DISPUTED" else None
    c4 = _resolution(
        m,
        checkpoint_hash=cp_hash,
        outcome="CANCELLED",
        basis="EVENT_VOID",
        void_cause=void_cause,
        proposal_entry=proposal_pos,
        decision_entry=None,
        evidence_hashes=[],
        t=t,
    )
    res_hash = record_hash(c4)
    result = _settle_rows(
        tx,
        m,
        cp_hash=cp_hash,
        res_hash=res_hash,
        outcome="CANCELLED",
        void_cause=void_cause,
        resolution_id=None if res is None else res.id,
        dispute_id=None if dispute is None else dispute.id,
        open_found=open_found,
        t=t,
    )
    forecasts.record_scores(tx, m, settlement_id=result.settlement_id, outcome="CANCELLED", t=t)
    c5 = _settlement_record(
        tx, m, cp_hash=cp_hash, res_hash=res_hash, outcome="CANCELLED", void_cause=void_cause, result=result, t=t
    )
    if dispute is not None:
        proposals.close_without_verdict(tx, dispute.id, t)
    return _finish(tx, ctx, m, c4=c4, c5=c5, checkpoint=embedded, result=result, t=t)


# --- own data: lines and proofs (members see only their own, PRV-S1/S2, PRV-T3) ---------------------------------------


def _payout_lines(db: Executor, m: Market) -> list[tuple[UUID, Record]]:
    """Every names-hidden payout line of a settled market, rebuilt from ``settlement_line`` (stored salts) and the
    stored ``pmid`` — server side only (the caller returns only the member's own)."""
    rows = db.execute(
        """SELECT l.user_id, ps.pmid, l.side, l.stake_total, l.eligible_stake, l.late_refund, l.payout,
                  l.residual_share, l.amount, l.salt
             FROM settlement s JOIN settlement_line l ON l.settlement_id = s.id
             JOIN market_pseudonym ps ON ps.market_id = s.market_id AND ps.user_id = l.user_id
            WHERE s.market_id = %s""",
        (m.id,),
    ).fetchall()
    out: list[tuple[UUID, Record]] = []
    for user, pmid, side, st, el, late, payout, res, amount, salt in rows:
        if salt is None:
            raise InternalError(f"market {m.id}: names-hidden settlement line without a salt")
        line = {
            "participant": str(pmid),
            "side": str(side),
            "stake_total": int(st),
            "eligible_stake": int(el),
            "late_refund": int(late),
            "payout": int(payout),
            "residual_share": int(res),
            "amount": int(amount),
        }
        out.append(
            (
                UUID(str(user)),
                names_hidden_line(community_id=m.community_id, market_id=m.id, line=line, salt=bytes(salt)),
            )
        )
    return out


def own_settlement_line(db: Executor, m: Market, user_id: UUID) -> dict[str, Record] | None:
    """The caller's own names-hidden payout line and its ``yapbet.inclusion-proof/1`` under the C5 ``output_root``
    (``{"line": …, "proof": …}``), or ``None`` (no line: no stake, not settled, or an Open market, whose lines are in
    the log). For stream C's ``getMarketSettlement`` (``NamesHiddenMarketSettlement``)."""
    if not m.names_hidden or m.status != "SETTLED":
        return None
    lines = _payout_lines(db, m)
    mine = [line for user, line in lines if user == user_id]
    if not mine:
        return None
    secret = private_leaves.read_secret(db, m.id, "PAYOUT_LINES")
    if secret is None:
        raise InternalError(f"market {m.id}: payout-line secret missing")
    padded = private_leaves.padded_tree([record_hash(line) for _, line in lines], secret)
    proof = private_leaves.inclusion_proof(
        tree="PAYOUT_LINES", community_id=m.community_id, market_id=m.id, padded=padded, item=mine[0]
    )
    return {"line": mine[0], "proof": proof}


def checkpoint_entry_index(db: Executor, m: Market) -> int | None:
    """Index of the entry carrying the market's C3: ``MARKET_CLOSED``, or ``MARKET_SETTLED`` of a void in ``OPEN``."""
    row = db.execute(
        """SELECT idx FROM log_entry WHERE community_id = %s AND source_id = %s
              AND entry_type IN ('MARKET_CLOSED', 'MARKET_SETTLED') ORDER BY idx LIMIT 1""",
        (m.community_id, m.id),
    ).fetchone()
    return None if row is None else int(row[0])


def leaf_proofs(
    db: Executor, m: Market, user_id: UUID, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """``InclusionProof`` page for the caller's own names-hidden leaves against the C3 root (after close; the caller
    checks the state). Oldest receipt first; keyset ``(created_at, receipt_id)``. Open markets: empty."""
    if not m.names_hidden:
        return [], None
    index = checkpoint_entry_index(db, m)
    secret = private_leaves.read_secret(db, m.id, "PREDICTION_SET")
    if index is None or secret is None:
        raise InvalidState("Proofs are available once the market is closed.")
    padded = private_leaves.padded_tree(private_leaves.market_leaf_hashes(db, m.id), secret)
    a_t, a_id = (after[0], after[1]) if after else (None, None)
    rows = db.execute(
        """SELECT r.id, r.body, r.created_at FROM receipt r JOIN private_leaf p ON p.source_id = r.source_id
            WHERE p.market_id = %s AND r.user_id = %s
              AND (%s::timestamptz IS NULL OR (r.created_at, r.id) > (%s::timestamptz, %s::uuid))
            ORDER BY r.created_at, r.id LIMIT %s""",
        (m.id, user_id, a_t, a_t, a_id, limit + 1),
    ).fetchall()
    page = rows[:limit]
    data: list[dict[str, Any]] = []
    for rid, body, _ in page:
        record = parse_canonical_value(bytes(body))
        assert isinstance(record, dict) and isinstance(record["leaf"], dict)
        proof = private_leaves.inclusion_proof(
            tree="PREDICTION_SET", community_id=m.community_id, market_id=m.id, padded=padded, item=record["leaf"]
        )
        data.append({"receipt_id": str(rid), "market_id": str(m.id), "closed_entry_index": index, "record": proof})
    nxt = [page[-1][2].isoformat(), str(page[-1][0])] if len(rows) > limit else None
    return data, nxt
