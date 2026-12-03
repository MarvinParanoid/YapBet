"""The market core (M1.6 integration contracts §2.1, §5.1) — **frozen, owned by the integrator**. Split out of the
M1.3 ``markets/service.py`` without a behaviour change: the market row, its reads and locks, the time transitions of
:func:`advance` and the visibility dispatch of closure and settlement.

Every state change is one transaction that takes the locks in the order of state machines §8.1 — community
``FOR SHARE``, the market ``FOR NO KEY UPDATE``, the membership rows needed for eligibility ``FOR SHARE``, the ledger
accounts (one call), the community-log head — then calls :func:`advance` before validating anything. Membership
rows are locked before ``advance`` so that a transition applied by ``advance`` (which may lock ledger accounts and
the log head) never forces a lock out of order; whenever ``advance`` moves YAP the request is refused afterwards.

Money moves only through ``ledger.escrow`` (``stake``) and ``ledger.settlement`` (``compute_settlement`` →
``settle_escrow``). Log entries are appended with ``evidence.log.append`` (application log-signing key) and carry
only ids, cmids, enums, amounts, times and hashes. Times are ``yb_now()`` read after the item lock; the recorded
time of an action is ``t = greatest(yb_now(), last_event_at)`` (TIME-2).

**Stream hooks.** The Open paths are implemented here (M1.3 behaviour). The paths that belong to an M1.6 stream are
dispatched to that stream's module through a frozen signature, imported at the call (the only import cycle of the
package; stream modules import ``core``, never the reverse at module level):

* ``PENDING_CONSENT`` past its consent deadline → :func:`yapbet.markets.lifecycle.expire_consent` (stream A);
* closure of a ``NAMES_HIDDEN`` market → :func:`yapbet.markets.commitments.close_names_hidden` (stream B), then the
  final names-hidden batch :func:`yapbet.markets.aggregates.publish_batch` (stream C);
* settlement of a ``NAMES_HIDDEN`` market → :func:`yapbet.markets.commitments.settle_names_hidden` (stream B);
* forecast scores in every settlement transaction → :func:`yapbet.markets.forecasts.record_scores` (stream B, D73).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from yapbet_canonical import build_record, merkle_root, parse_canonical_value, record_hash, settlement_input_commitment

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError, InvalidState, NotFound, SettlementFrozen
from yapbet.evidence import log
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.ledger.settlement import refuse_if_frozen, settle_market
from yapbet.platform.errors import validation_failed
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, fmt, lock_community, lock_members

MIN_CLOSE_AHEAD = timedelta(minutes=15)
MAX_CLOSE_AHEAD = timedelta(days=365)
MAX_RESOLVE_AFTER_CLOSE = timedelta(days=30)
TERMINAL = ("SETTLED", "REJECTED")


class Frozen(StrEnum):
    """What :func:`advance` does at a settling step while ``settlement_frozen`` is active (contracts §8.1)."""

    RAISE = "RAISE"  # the operation documents SETTLEMENT_FROZEN: refuse (503), nothing committed
    SKIP = "SKIP"  # every other request and the worker: stop before settling, continue on the unsettled item


@dataclass(frozen=True, slots=True)
class Market:
    id: UUID
    community_id: UUID
    policy_version: int
    creator_id: UUID
    resolver_id: UUID
    reviewer_id: UUID | None
    visibility: str
    ambiguity_rule: str
    status: str
    close_at: datetime
    resolve_by: datetime
    opened_at: datetime | None
    ended_at: datetime | None
    last_event_at: datetime
    last_seq: int
    next_due_at: datetime | None
    created_at: datetime
    subject_id: UUID | None = None  # M1.6: REQ-M3 subject (D6, D69)
    consent_deadline: datetime | None = None  # M1.6: min(created + 72 h, close - 15 min) (D69)

    @property
    def names_hidden(self) -> bool:
        return self.visibility == "NAMES_HIDDEN"


def _market(r: tuple[Any, ...]) -> Market:
    return Market(
        UUID(str(r[0])),
        UUID(str(r[1])),
        int(r[2]),
        UUID(str(r[3])),
        UUID(str(r[4])),
        None if r[5] is None else UUID(str(r[5])),
        str(r[6]),
        str(r[7]),
        str(r[8]),
        r[9],
        r[10],
        r[11],
        r[12],
        r[13],
        int(r[14]),
        r[15],
        r[16],
        None if r[17] is None else UUID(str(r[17])),
        r[18],
    )


def get(db: Executor, market_id: UUID) -> Market | None:
    row = db.execute(
        """SELECT id, community_id, policy_version, created_by_user_id, resolver_user_id, reviewer_user_id,
                  visibility, ambiguity_rule, status, close_at, resolve_by, opened_at, ended_at, last_event_at,
                  last_seq, next_due_at, created_at, subject_user_id, consent_deadline FROM market WHERE id = %s""",
        (market_id,),
    ).fetchone()
    return None if row is None else _market(row)


def lock_market(tx: Tx, market_id: UUID) -> Market:
    """Lock order step 2: the market row ``FOR NO KEY UPDATE`` (``NotFound`` for an unknown id).

    ``NO KEY UPDATE`` (M1.6 integration CR-C1, finding F-1): it conflicts with itself and with every ``UPDATE market``,
    so every market writer still serialises on the row, but not with the ``FOR KEY SHARE`` that the foreign-key checks
    of ``market_comment``/``market_pseudonym`` inserts take — a comment never waits behind a names-hidden prediction
    (R6, T-PRV-29). The market's key columns never change (``market_immutable``)."""
    row = tx.lock(
        LockLevel.ITEM,
        """SELECT id, community_id, policy_version, created_by_user_id, resolver_user_id, reviewer_user_id,
                  visibility, ambiguity_rule, status, close_at, resolve_by, opened_at, ended_at, last_event_at,
                  last_seq, next_due_at, created_at, subject_user_id, consent_deadline
             FROM market WHERE id = %s FOR NO KEY UPDATE""",
        (market_id,),
        key=f"market:{market_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return _market(row)


def begin(tx: Tx, market_id: UUID, *, members: set[UUID] | None = None) -> tuple[Market, set[UUID]]:
    """Lock order steps 1–3 for an existing market: community ``FOR SHARE``, market ``FOR NO KEY UPDATE`` and the
    membership rows of ``members`` plus the market's roles. Returns the market and the active members among them."""
    m = get(tx, market_id)
    if m is None:
        raise NotFound("No such resource.")
    lock_community(tx, m.community_id)
    m = lock_market(tx, market_id)
    wanted = set(members or set()) | {m.resolver_id} | ({m.reviewer_id} if m.reviewer_id else set())
    active = lock_members(tx, m.community_id, wanted)
    return m, active


def action_time(tx: Tx, m: Market) -> datetime:
    """TIME-2: the recorded time of an action on ``m`` (after its lock)."""
    now: datetime = tx.now()
    return max(now, m.last_event_at)


def append(tx: Tx, ctx: Ctx, m: Market, entry_type: str, source_id: UUID, payload: dict[str, Any]) -> log.LogAppend:  # noqa: PLR0917
    return log.append(
        tx, ctx.signer, community_id=m.community_id, entry_type=entry_type, source_id=source_id, payload=payload
    )


def entry(db: Executor, community_id: UUID, entry_type: str, source_id: UUID) -> tuple[dict[str, str], dict[str, Any]]:
    """Position ``{index, entry_hash}`` and payload of the log entry of ``(entry_type, source_id)``."""
    row = db.execute(
        """SELECT idx, entry_hash, payload FROM log_entry
            WHERE community_id = %s AND entry_type = %s AND source_id = %s""",
        (community_id, entry_type, source_id),
    ).fetchone()
    if row is None:
        raise InternalError(f"missing log entry {entry_type} for {source_id}")
    payload = parse_canonical_value(bytes(row[2]))
    assert isinstance(payload, dict)
    return {"index": str(row[0]), "entry_hash": bytes(row[1]).hex()}, payload


def rules_hash(db: Executor, market_id: UUID) -> str:
    """The current rules hash (C1; the latest version: rules v1 or the latest clarification)."""
    row = db.execute(
        "SELECT commitment_hash FROM market_rules WHERE market_id = %s ORDER BY version DESC LIMIT 1", (market_id,)
    ).fetchone()
    if row is None:
        raise InternalError(f"market {market_id} has no rules")
    return bytes(row[0]).hex()


def leaves(db: Executor, m: Market) -> list[tuple[dict[str, Any], UUID]]:
    """The C2 leaves of an **Open** market in ``seq`` order — predictions (``PREDICTION_ACCEPTED``) **and** forecast
    revisions given without a prediction (``FORECAST_REVISED``), as canonical formats §5.4/§10.4 require (C3 over every
    leaf, contiguous ``seq``, ``leaf_index = seq − 1``) — read from their log entries (the salts live only there and in
    the receipts), each with the user it belongs to. The count must equal ``m.last_seq`` (every leaf is logged).

    M1.6 integration CR-B1: before, only predictions were read, so an Open C3 with revisions did not verify."""
    if m.names_hidden:
        raise InternalError(f"market {m.id}: Open leaves requested for a names-hidden market")
    rows = db.execute(
        """SELECT x.user_id, l.payload FROM (
               SELECT p.user_id, p.seq, p.id AS source_id, 'PREDICTION_ACCEPTED' AS entry_type
                 FROM prediction p WHERE p.market_id = %s
               UNION ALL
               SELECT r.user_id, r.seq, r.id, 'FORECAST_REVISED'
                 FROM forecast_revision r WHERE r.market_id = %s AND r.prediction_id IS NULL) x
             JOIN log_entry l ON l.community_id = %s AND l.entry_type = x.entry_type AND l.source_id = x.source_id
            ORDER BY x.seq""",
        (m.id, m.id, m.community_id),
    ).fetchall()
    out: list[tuple[dict[str, Any], UUID]] = []
    for user, payload in rows:
        body = parse_canonical_value(bytes(payload))
        assert isinstance(body, dict) and isinstance(body["leaf"], dict)
        out.append((body["leaf"], UUID(str(user))))
    if len(out) != m.last_seq:
        raise InternalError(f"market {m.id}: {len(out)} logged leaves for last_seq {m.last_seq}")
    return out


def field_error(pointer: str, code: str, message: str) -> Exception:
    return validation_failed([{"pointer": pointer, "code": code, "message": message}])


def position(db: Executor, market_id: UUID, user_id: UUID) -> tuple[str, int] | None:
    """The member's side and total stake, or ``None`` without a position (a zero-stake forecast is no position)."""
    row = db.execute(
        """SELECT mp.side, coalesce((SELECT sum(stake) FROM prediction p WHERE p.market_id = mp.market_id
                                       AND p.user_id = mp.user_id), 0)
             FROM market_position mp WHERE mp.market_id = %s AND mp.user_id = %s""",
        (market_id, user_id),
    ).fetchone()
    return None if row is None else (str(row[0]), int(row[1]))


# --- advance: consent expiry (A), M5 close, M12 window end -----------------------------------------------------------


def advance(tx: Tx, ctx: Ctx, m: Market, *, frozen: Frozen) -> Market:
    """Apply every time transition that became due (state machines §1.2): ``PENDING_CONSENT → REJECTED`` at the
    consent deadline (stream A), ``OPEN → CLOSED`` at ``close_at`` (C3, ``MARKET_CLOSED``) and ``PROPOSED → SETTLED``
    at ``window_ends_at`` without a dispute (M12). Call after the market lock. A settling step while
    ``settlement_frozen`` is active raises (``Frozen.RAISE``) or stops (``Frozen.SKIP``)."""
    now: datetime = tx.now()
    if m.status == "PENDING_CONSENT" and m.consent_deadline is not None and now >= m.consent_deadline:
        from yapbet.markets import lifecycle  # noqa: PLC0415 - stream hook (module docstring)

        m = lifecycle.expire_consent(tx, ctx, m, max(now, m.last_event_at))
    if m.status == "OPEN" and now >= m.close_at:
        m = close(tx, ctx, m, max(now, m.last_event_at))
    if m.status == "PROPOSED":
        res = proposals.resolution_of(tx, market_id=m.id)
        if res is None:
            raise InternalError(f"market {m.id} is PROPOSED without a resolution")
        if now >= res.window_ends_at:
            try:
                refuse_if_frozen(tx)
            except SettlementFrozen:
                if frozen is Frozen.RAISE:
                    raise
                return m
            m = settle(
                tx,
                ctx,
                m,
                outcome=res.outcome,
                basis="PROPOSAL_UNDISPUTED",
                resolution=res,
                dispute_id=None,
                decision_entry=None,
                t=max(now, m.last_event_at),
            )
    return m


def close(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M5: the prediction-set checkpoint C3 logged by ``MARKET_CLOSED``; names-hidden markets through stream B's
    padded commitment and stream C's final batch (same transaction)."""
    if m.names_hidden:
        from yapbet.markets import aggregates, commitments  # noqa: PLC0415 - stream hooks (module docstring)

        closed = commitments.close_names_hidden(tx, ctx, m, t)
        aggregates.publish_batch(tx, closed, as_of=m.close_at, final=True)
        return closed
    items = [leaf for leaf, _ in leaves(tx, m)]
    yes = sum(int(x["stake"]) for x in items if x["kind"] == "PREDICTION" and x["side"] == "YES")
    no = sum(int(x["stake"]) for x in items if x["kind"] == "PREDICTION" and x["side"] == "NO")
    checkpoint = build_record(
        "yapbet.prediction-set/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        visibility="OPEN",
        rules_hash=rules_hash(tx, m.id),
        closed_at=fmt(m.close_at),
        root=merkle_root([record_hash(x) for x in items]).hex(),
        tree_size=str(len(items)),
        leaf_count=str(len(items)),
        total_yes=str(yes),
        total_no=str(no),
        totals_commitment=None,
    )
    tx.execute("UPDATE market SET status = 'CLOSED', last_event_at = %s, next_due_at = NULL WHERE id = %s", (t, m.id))
    append(tx, ctx, m, "MARKET_CLOSED", m.id, {"checkpoint": checkpoint})
    return replace(m, status="CLOSED", last_event_at=t, next_due_at=None)


def settle(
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
) -> Market:
    """State machines §7 / M1.3 contracts §7.1: C4, ``ledger.settlement.settle_market`` (canonical computation +
    one escrow posting), the forecast scores (stream B hook), C5, status ``SETTLED`` and ``MARKET_SETTLED`` with
    every payout line (Open). Names-hidden markets settle through stream B (D63)."""
    if m.names_hidden:
        from yapbet.markets import commitments  # noqa: PLC0415 - stream hook (module docstring)

        return commitments.settle_names_hidden(
            tx,
            ctx,
            m,
            outcome=outcome,
            basis=basis,
            resolution=resolution,
            dispute_id=dispute_id,
            decision_entry=decision_entry,
            t=t,
        )
    from yapbet.markets import forecasts  # noqa: PLC0415 - stream hook (module docstring)

    _, closed = entry(tx, m.community_id, "MARKET_CLOSED", m.id)
    checkpoint = closed["checkpoint"]
    proposal_pos, proposed = entry(tx, m.community_id, "RESOLUTION_PROPOSED", resolution.id)
    cp_hash = record_hash(checkpoint)
    c4 = build_record(
        "yapbet.resolution/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        checkpoint_hash=cp_hash.hex(),
        outcome=outcome,
        event_time=None,
        basis=basis,
        void_cause=None,
        proposal_entry=proposal_pos,
        decision_entry=decision_entry,
        evidence_hashes=list(proposed["evidence_hashes"]),
        finalized_at=fmt(t),
    )
    res_hash = record_hash(c4)
    result = settle_market(
        tx,
        community_id=m.community_id,
        market_id=m.id,
        leaves=leaves(tx, m),
        outcome=outcome,
        event_time=None,
        void_cause=None,
        resolution_id=resolution.id,
        dispute_id=dispute_id,
        input_commitment=settlement_input_commitment(cp_hash, res_hash),
        t=t,
    )
    if not result.created:
        raise InvalidState("The market is already settled.")
    forecasts.record_scores(tx, m, settlement_id=result.settlement_id, outcome=outcome, t=t)
    s = result.summary
    c5 = build_record(
        "yapbet.settlement/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        visibility="OPEN",
        checkpoint_hash=cp_hash.hex(),
        resolution_hash=res_hash.hex(),
        outcome=outcome,
        event_time=None,
        kind=s["kind"],
        reason=s["reason"],
        void_cause=None,
        scored=s["scored"],
        rake_bps="0",
        residual_policy="LARGEST_REMAINDER",
        total=s["total"],
        eligible_total=s["eligible_total"],
        late_refund_total=s["late_refund_total"],
        winning_pool=s["winning_pool"],
        losing_pool=s["losing_pool"],
        residual=s["residual"],
        line_count=str(len(result.lines)),
        totals_commitment=None,
        output_root=result.output_root,
        output_tree_size=str(len(result.lines)),
        settled_at=fmt(t),
    )
    tx.execute(
        """UPDATE market SET status = 'SETTLED', ended_at = %s, last_event_at = %s, next_due_at = NULL
            WHERE id = %s""",
        (t, t, m.id),
    )
    append(
        tx,
        ctx,
        m,
        "MARKET_SETTLED",
        m.id,
        {"resolution": c4, "settlement": c5, "checkpoint": None, "lines": result.lines},
    )
    return replace(m, status="SETTLED", ended_at=t, last_event_at=t, next_due_at=None)


def lock_settlement_accounts(tx: Tx, m: Market) -> None:
    """The escrow and every participant's account in one ``lock_accounts`` call; ``settle_escrow`` later re-reads a
    subset without a new acquisition (lock order: ledger accounts before the log head). Zero-stake forecasters have
    no position and no account here (D64)."""
    users = [
        UUID(str(r[0]))
        for r in tx.execute("SELECT user_id FROM market_position WHERE market_id = %s", (m.id,)).fetchall()
    ]
    accounts = [find_account(tx, AccountKind.MEMBER, u) for u in users]
    accounts.append(find_account(tx, AccountKind.MARKET_ESCROW, m.id))
    if any(a is None for a in accounts):
        raise InternalError(f"market {m.id}: settlement accounts missing")
    lock_accounts(tx, [a for a in accounts if a is not None])


def advance_by_id(tx: Tx, ctx: Ctx, market_id: UUID, *, frozen: Frozen) -> Market | None:
    """One ``advance`` in its own transaction (a request's time transitions commit even when the request is then
    refused: ``DISPUTE_WINDOW_CLOSED`` "settled by this very request", state machines §8.2)."""
    m = get(tx, market_id)
    if m is None or m.status in TERMINAL:
        return m
    lock_community(tx, m.community_id)
    return advance(tx, ctx, lock_market(tx, market_id), frozen=frozen)
