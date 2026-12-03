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

**M1.8 (D107, D114; M1.8 integration contracts §3).** Every non-terminal market has a time exit: :func:`next_due` is the
single place that knows which deadline each state waits for (``PENDING_CONSENT`` → ``consent_deadline``; ``OPEN`` →
``close_at``; ``CLOSED`` → ``resolve_by + 144 h``; ``PROPOSED`` → ``window_ends_at``; ``DISPUTED`` → the dispute's
current deadline; terminal → ``NULL``), enforced by the DDL ``market_next_due_check`` (revision 0011).
:func:`advance` loops until nothing is due, so a long outage replays ``OPEN → CLOSED → M10`` in one pass:

=======  ==============================  ===============================================  ==========================
M4       ``PENDING_CONSENT``             ``consent_deadline``                              ``REJECTED``
M5       ``OPEN``                        ``close_at``                                      ``CLOSED``
M10      ``CLOSED``                      ``resolve_by + 144 h`` (no proposal)              ``SETTLED`` (void)
M12      ``PROPOSED``                    ``window_ends_at`` (silence)                      ``SETTLED``
M14a     ``DISPUTED`` (reviewer step)    ``decider_deadline``                              vote opens / ``SETTLED`` void
M15      ``DISPUTED`` (``VOTING``)       ``vote_ends_at``                                  ``SETTLED`` (tally)
M16      ``DISPUTED`` (no decider)       immediately                                       ``SETTLED`` (void)
CC       any non-terminal                ``community.closed_at`` set                       ``SETTLED`` (void)
=======  ==============================  ===============================================  ==========================

The decider chain (M14a, M15, M16) is :mod:`yapbet.markets.decider`; the settling steps (M10, M12, M15, M16, CC) wait
while ``settlement_frozen`` is active and stay due; opening a vote moves no YAP and continues.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from yapbet_canonical import build_record, merkle_root, parse_canonical_value, record_hash, settlement_input_commitment

from yapbet import failpoints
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
FALLBACK_AFTER_RESOLVE_BY = timedelta(hours=72)  # M9b (stream A): an eligible OWNER/ADMIN may propose from here
VOID_AFTER_RESOLVE_BY = timedelta(hours=144)  # M10: no proposal by ``resolve_by + 144 h`` → void (REQ-R2)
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

    @property
    def void_at(self) -> datetime:
        """M10: ``resolve_by + 144 h`` — a fixed instant of the creator's input, not of the moment ``advance``
        closed."""
        return self.resolve_by + VOID_AFTER_RESOLVE_BY

    @property
    def fallback_at(self) -> datetime:
        """M9b: from here an eligible OWNER/ADMIN may propose (stream A)."""
        return self.resolve_by + FALLBACK_AFTER_RESOLVE_BY

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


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


# --- next_due and advance ---------------------------------------------------------------------------------------------


def dispute_deadline(d: proposals.Dispute) -> datetime:
    """The one time exit of a ``DISPUTED`` market: ``vote_ends_at`` while ``VOTING``, ``decider_deadline`` at the named
    reviewer's step, else (no decider step: no reviewer and fewer than two eligible voters) the opening time — the next
    ``advance`` voids it (M16)."""
    if d.status == "VOTING":
        if d.vote_ends_at is None:
            raise InternalError(f"dispute {d.id} is VOTING without a deadline")
        return d.vote_ends_at
    if d.decider_step == "NAMED_REVIEWER" and d.decider_deadline is not None:
        return d.decider_deadline
    return d.opened_at


def next_due(
    m: Market, *, window_ends_at: datetime | None = None, dispute: proposals.Dispute | None = None
) -> datetime | None:
    """The ``next_due_at`` of ``m`` in its current status (M1.8 contracts §3.5): the single place that knows which
    deadline each non-terminal state waits for. Every transition writes it in the same ``UPDATE`` as the status."""
    match m.status:
        case "PENDING_CONSENT":
            if m.consent_deadline is None:
                raise InternalError(f"market {m.id} is PENDING_CONSENT without a consent deadline")
            return m.consent_deadline
        case "OPEN":
            return m.close_at
        case "CLOSED":
            return m.void_at
        case "PROPOSED":
            if window_ends_at is None:
                raise InternalError(f"market {m.id} is PROPOSED without a window")
            return window_ends_at
        case "DISPUTED":
            if dispute is None:
                raise InternalError(f"market {m.id} is DISPUTED without a dispute")
            return dispute_deadline(dispute)
        case _:
            return None


def community_closed(db: Executor, community_id: UUID) -> bool:
    """CC: the community is closed (``community.closed_at``; read under the community lock the callers hold)."""
    row = db.execute("SELECT closed_at IS NOT NULL FROM community WHERE id = %s", (community_id,)).fetchone()
    return bool(row is not None and row[0])


def advance(tx: Tx, ctx: Ctx, m: Market, *, frozen: Frozen) -> Market:
    """Apply every time transition that became due (state machines §1.2) in order, until none is left (M4, M5, M10,
    M12, M14a, M15, M16, CC). Call after the market lock; runs before any action is validated. A settling step while
    ``settlement_frozen`` is active raises (``Frozen.RAISE``) or stops (``Frozen.SKIP``): the market then stays due
    (``next_due_at`` in the past) and the step runs unchanged after the lift."""
    while True:
        step = _step(tx, ctx, m, frozen=frozen)
        if step is None or step is m:
            return m
        m = step


def frozen_stop(tx: Tx, frozen: Frozen) -> bool:
    """``True`` if the settling step must wait (``SKIP``); raises ``SETTLEMENT_FROZEN`` for ``RAISE``."""
    try:
        refuse_if_frozen(tx)
    except SettlementFrozen:
        if frozen is Frozen.RAISE:
            raise
        return True
    return False


def _step(tx: Tx, ctx: Ctx, m: Market, *, frozen: Frozen) -> Market | None:  # noqa: PLR0911
    """One due transition, or ``None`` if nothing is due; the unchanged ``m`` if a due settling step is frozen."""
    if m.terminal:
        return None
    now: datetime = tx.now()
    t = max(now, m.last_event_at)
    if community_closed(tx, m.community_id):  # CC wins over every other due transition (closure never locks items)
        if m.status == "PENDING_CONSENT":
            from yapbet.markets import lifecycle  # noqa: PLC0415 - stream hook (module docstring)

            return lifecycle.expire_consent(tx, ctx, m, t)  # no stake is possible: REJECTED, nothing to refund
        if frozen_stop(tx, frozen):
            return m
        return void(tx, ctx, m, void_cause="COMMUNITY_CLOSED", t=t)
    if m.status == "PENDING_CONSENT" and m.consent_deadline is not None and now >= m.consent_deadline:
        from yapbet.markets import lifecycle  # noqa: PLC0415 - stream hook (module docstring)

        return lifecycle.expire_consent(tx, ctx, m, t)
    if m.status == "OPEN" and now >= m.close_at:
        if now >= m.void_at:  # a long outage: M10 follows in this pass; accounts before the log head (§8.1)
            lock_settlement_accounts(tx, m)
        return close(tx, ctx, m, t)
    if m.status == "CLOSED" and now >= m.void_at:
        if frozen_stop(tx, frozen):
            return m
        return void(tx, ctx, m, void_cause="RESOLVER_UNAVAILABLE", t=t)
    if m.status == "PROPOSED":
        res = proposals.resolution_of(tx, market_id=m.id)
        if res is None:
            raise InternalError(f"market {m.id} is PROPOSED without a resolution")
        if now >= res.window_ends_at:
            if frozen_stop(tx, frozen):
                return m
            return settle(
                tx,
                ctx,
                m,
                outcome=res.outcome,
                basis="PROPOSAL_UNDISPUTED",
                resolution=res,
                dispute_id=None,
                decision_entry=None,
                event_time=res.event_time,
                t=t,
            )
    if m.status == "DISPUTED":
        from yapbet.markets import decider  # noqa: PLC0415 - stream hook (module docstring)

        d = proposals.dispute_of_market(tx, m.id)
        res = proposals.resolution_of(tx, market_id=m.id)
        if d is None or res is None:
            raise InternalError(f"market {m.id} is DISPUTED without a dispute or a resolution")
        if now >= dispute_deadline(d):
            return decider.on_deadline(tx, ctx, m, d, res, t=t, frozen=frozen)
    return None


def close(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M5: the prediction-set checkpoint C3 logged by ``MARKET_CLOSED``; names-hidden markets through stream B's
    padded commitment and stream C's final batch (same transaction). ``next_due_at = resolve_by + 144 h`` (M10).
    The resolver is notified in the same transaction (M1.8 integration)."""
    from yapbet.markets import notify  # noqa: PLC0415 - integration hook (module docstring)

    if m.names_hidden:
        from yapbet.markets import aggregates, commitments  # noqa: PLC0415 - stream hooks (module docstring)

        closed = commitments.close_names_hidden(tx, ctx, m, t)
        aggregates.publish_batch(tx, closed, as_of=m.close_at, final=True)
        notify.closed(tx, m.id)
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
    closed = replace(m, status="CLOSED", last_event_at=t)
    due = next_due(closed)
    tx.execute(
        "UPDATE market SET status = 'CLOSED', last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, m.id)
    )
    append(tx, ctx, m, "MARKET_CLOSED", m.id, {"checkpoint": checkpoint})
    notify.closed(tx, m.id)
    return replace(closed, next_due_at=due)


def void(tx: Tx, ctx: Ctx, m: Market, *, void_cause: str, t: datetime) -> Market:
    """Event void of a funded, non-terminal market with the exact refund of every stake (M6, M7, M8, M10, M16, CC):
    :func:`yapbet.markets.commitments.void_settlement`, the one function every void uses (stream hook)."""
    from yapbet.markets import commitments  # noqa: PLC0415 - stream hook (module docstring)

    return commitments.void_settlement(tx, ctx, m, void_cause=void_cause, t=t)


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
    event_time: datetime | None = None,
) -> Market:
    """State machines §7 / M1.3 contracts §7.1: C4, ``ledger.settlement.settle_market`` (canonical computation +
    one escrow posting), the forecast scores (stream B hook), C5, status ``SETTLED`` and ``MARKET_SETTLED`` with
    every payout line (Open). Names-hidden markets settle through stream B (D63)."""
    from yapbet.markets import notify  # noqa: PLC0415 - integration hook (module docstring)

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
            event_time=event_time,
        )
    from yapbet.markets import forecasts  # noqa: PLC0415 - stream hook (module docstring)

    _, closed = entry(tx, m.community_id, "MARKET_CLOSED", m.id)
    checkpoint = closed["checkpoint"]
    proposal_pos, proposed = entry(tx, m.community_id, "RESOLUTION_PROPOSED", resolution.id)
    cp_hash = record_hash(checkpoint)
    event = (
        None if event_time is None else fmt(event_time)
    )  # A5/C2: the proposal's cutoff, kept while its outcome stands
    c4 = build_record(
        "yapbet.resolution/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        checkpoint_hash=cp_hash.hex(),
        outcome=outcome,
        event_time=event,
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
        event_time=event,
        void_cause=None,
        resolution_id=resolution.id,
        dispute_id=dispute_id,
        input_commitment=settlement_input_commitment(cp_hash, res_hash),
        t=t,
    )
    if not result.created:
        raise InvalidState("The market is already settled.")
    failpoints.hit("market.settle.after_settlement")  # crash test (T-CRASH): posting and settlement row, no status/log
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
        event_time=event,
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
    notify.settled(tx, m.id)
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
