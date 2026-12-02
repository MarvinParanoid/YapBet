"""Open pool markets for the M1.3 slice (state machines §3, §4, §6, §7; M1.3 contracts §3.2, §7.1, §8): creation
(M1), predictions (P1), closure (M5), the resolver's proposal (M9), one dispute path (M11 + named reviewer, M14),
settlement at the window end (M12) or at the decision, and the time transitions of ``advance``.

Every state change is one transaction that takes the locks in the order of state machines §8.1 — community
``FOR SHARE``, the market ``FOR UPDATE``, the membership rows needed for eligibility ``FOR SHARE``, the ledger
accounts (one call), the community-log head — then calls :func:`advance` before validating anything. Membership
rows are locked before ``advance`` so that a transition applied by ``advance`` (which may lock ledger accounts and
the log head) never forces a lock out of order; whenever ``advance`` moves YAP the request is refused afterwards.

Money moves only through ``ledger.escrow`` (``stake``) and ``ledger.settlement`` (``compute_settlement`` →
``settle_escrow``). Log entries are appended with ``evidence.log.append`` (application log-signing key) and carry
only ids, cmids, enums, amounts, times and hashes. Times are ``yb_now()`` read after the item lock; the recorded
time of an action is ``t = greatest(yb_now(), last_event_at)`` (TIME-2).

Deferred in the slice (contracts §3.2): names-hidden markets, subjects and consent, forecasts, clarifications,
cancellation, event times, fallback proposers, dispute joining, admin claims, votes, the reviewer-deadline lapse
and the M10 resolver-unavailable void (``next_due_at`` is cleared at close until M10 arrives).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, merkle_root, parse_canonical_value, record_hash, settlement_input_commitment

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InsufficientBalance, InternalError, InvalidState, NotFound, SettlementFrozen
from yapbet.evidence import ids, log, receipts
from yapbet.ledger import escrow
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.ledger.settlement import refuse_if_frozen, settle_market
from yapbet.platform.errors import validation_failed
from yapbet.resolution import proposals
from yapbet.resolution.common import (
    Ctx,
    Executor,
    Policy,
    active_member_ids,
    cmid,
    duration,
    fmt,
    lock_community,
    lock_members,
    member_refs,
    policy,
    rational,
    user_for_member_id,
    yap_balance,
)
from yapbet.resolution.errors import (
    AlreadyClaimant,
    BelowMinStake,
    CommunityTooSmall,
    DisputeWindowClosed,
    MarketClosed,
    NotEligible,
    NotParticipant,
    OtherSide,
    OverStakeCap,
    ResolverCannotPredict,
)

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


_COLS = """id, community_id, policy_version, created_by_user_id, resolver_user_id, reviewer_user_id, visibility,
           ambiguity_rule, status, close_at, resolve_by, opened_at, ended_at, last_event_at, last_seq, next_due_at,
           created_at"""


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
    )


def get(db: Executor, market_id: UUID) -> Market | None:
    row = db.execute(
        """SELECT id, community_id, policy_version, created_by_user_id, resolver_user_id, reviewer_user_id,
                  visibility, ambiguity_rule, status, close_at, resolve_by, opened_at, ended_at, last_event_at,
                  last_seq, next_due_at, created_at FROM market WHERE id = %s""",
        (market_id,),
    ).fetchone()
    return None if row is None else _market(row)


def visible(db: Executor, market_id: UUID, user_id: UUID) -> Market:
    """The market if the caller is an active member of its community (api.md §8.2; ``NOT_FOUND`` otherwise, the
    same body as for an unknown id). Open markets only exist in the slice."""
    m = get(db, market_id)
    if m is None or m.status in ("PENDING_CONSENT", "REJECTED"):
        raise NotFound("No such resource.")
    row = db.execute(
        "SELECT 1 FROM membership WHERE community_id = %s AND user_id = %s AND status = 'ACTIVE'",
        (m.community_id, user_id),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return m


def _lock(tx: Tx, market_id: UUID) -> Market:
    row = tx.lock(
        LockLevel.ITEM,
        """SELECT id, community_id, policy_version, created_by_user_id, resolver_user_id, reviewer_user_id,
                  visibility, ambiguity_rule, status, close_at, resolve_by, opened_at, ended_at, last_event_at,
                  last_seq, next_due_at, created_at FROM market WHERE id = %s FOR UPDATE""",
        (market_id,),
        key=f"market:{market_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return _market(row)


def _begin(tx: Tx, market_id: UUID, *, members: set[UUID] | None = None) -> tuple[Market, set[UUID]]:
    """Lock order steps 1–3 for an existing market: community ``FOR SHARE``, market ``FOR UPDATE`` and the
    membership rows of ``members`` plus the market's roles. Returns the market and the active members among them."""
    m = get(tx, market_id)
    if m is None:
        raise NotFound("No such resource.")
    lock_community(tx, m.community_id)
    m = _lock(tx, market_id)
    wanted = set(members or set()) | {m.resolver_id} | ({m.reviewer_id} if m.reviewer_id else set())
    active = lock_members(tx, m.community_id, wanted)
    return m, active


def _t(tx: Tx, m: Market) -> datetime:
    """TIME-2: the recorded time of an action on ``m`` (after its lock)."""
    now: datetime = tx.now()
    return max(now, m.last_event_at)


def _append(tx: Tx, ctx: Ctx, m: Market, entry_type: str, source_id: UUID, payload: dict[str, Any]) -> log.LogAppend:  # noqa: PLR0917
    return log.append(
        tx, ctx.signer, community_id=m.community_id, entry_type=entry_type, source_id=source_id, payload=payload
    )


def _entry(db: Executor, community_id: UUID, entry_type: str, source_id: UUID) -> tuple[dict[str, str], dict[str, Any]]:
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
    """The current rules hash (C1; the latest version — only v1 exists in the slice)."""
    row = db.execute(
        "SELECT commitment_hash FROM market_rules WHERE market_id = %s ORDER BY version DESC LIMIT 1", (market_id,)
    ).fetchone()
    if row is None:
        raise InternalError(f"market {market_id} has no rules")
    return bytes(row[0]).hex()


def leaves(db: Executor, m: Market) -> list[tuple[dict[str, Any], UUID]]:
    """The market's C2 leaves in ``seq`` order, read from their ``PREDICTION_ACCEPTED`` entries (the salts live
    only there and in the receipts), each with the user it belongs to."""
    rows = db.execute(
        """SELECT p.user_id, l.payload FROM prediction p
             JOIN log_entry l ON l.community_id = p.community_id AND l.entry_type = 'PREDICTION_ACCEPTED'
                             AND l.source_id = p.id
            WHERE p.market_id = %s ORDER BY p.seq""",
        (m.id,),
    ).fetchall()
    out: list[tuple[dict[str, Any], UUID]] = []
    for user, payload in rows:
        body = parse_canonical_value(bytes(payload))
        assert isinstance(body, dict) and isinstance(body["leaf"], dict)
        out.append((body["leaf"], UUID(str(user))))
    count = db.execute("SELECT count(*) FROM prediction WHERE market_id = %s", (m.id,)).fetchone()
    if count is None or int(count[0]) != len(out):
        raise InternalError(f"market {m.id}: a prediction has no PREDICTION_ACCEPTED entry")
    return out


# --- M1: create ------------------------------------------------------------------------------------------------------


def _field_error(pointer: str, code: str, message: str) -> Exception:
    return validation_failed([{"pointer": pointer, "code": code, "message": message}])


def create(
    tx: Tx,
    ctx: Ctx,
    *,
    community_id: UUID,
    user_id: UUID,
    question: str,
    yes_criteria: str,
    source: str,
    close_at: datetime,
    resolve_by: datetime,
    ambiguity_rule: str,
    resolver_member_id: UUID | None,
    reviewer_member_id: UUID | None,
) -> tuple[Market, dict[str, Any]]:
    """M1: an ``OPEN`` market with rules v1 committed (C1), its ``MARKET_ESCROW`` account and ``MARKET_OPENED``.

    Returns the market and its rules record. The record's salt is stored in ``market_rules.salt`` (revision 0007,
    contracts §13 G-10) so the record can be re-presented to members; no operation of the slice returns it yet."""
    community = lock_community(tx, community_id, open_required=True)
    now: datetime = tx.now()
    if close_at < now + MIN_CLOSE_AHEAD:
        raise _field_error("/close_at", "TOO_EARLY", "close_at must be at least 15 minutes ahead")
    if close_at > now + MAX_CLOSE_AHEAD:
        raise _field_error("/close_at", "TOO_LATE", "close_at must be at most 365 days ahead")
    if resolve_by < close_at:
        raise _field_error("/resolve_by", "TOO_EARLY", "resolve_by must not be before close_at")
    if resolve_by > close_at + MAX_RESOLVE_AFTER_CLOSE:
        raise _field_error("/resolve_by", "TOO_LATE", "resolve_by must be within 30 days of close_at")
    resolver = user_id
    if resolver_member_id is not None:
        found = user_for_member_id(tx, ctx.k_member, community_id, resolver_member_id)
        if found is None:
            raise _field_error("/resolver_member_id", "NOT_A_MEMBER", "not an active member of this community")
        resolver = found
    reviewer = None
    if reviewer_member_id is not None:
        reviewer = user_for_member_id(tx, ctx.k_member, community_id, reviewer_member_id)
        if reviewer is None:
            raise _field_error("/reviewer_member_id", "NOT_A_MEMBER", "not an active member of this community")
        if reviewer == resolver:
            raise _field_error("/reviewer_member_id", "MUST_DIFFER", "the reviewer must differ from the resolver")
    active = lock_members(tx, community_id, {user_id, resolver} | ({reviewer} if reviewer else set()))
    if user_id not in active:
        raise NotFound("No such resource.")
    if resolver not in active:
        raise _field_error("/resolver_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if reviewer is not None and reviewer not in active:
        raise _field_error("/reviewer_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if len(active_member_ids(tx, community_id)) < 2:
        raise CommunityTooSmall("Markets need at least 2 active members.")
    pol = policy(tx, community_id, community.policy_version)
    market_id = uuid7()
    tx.execute(
        """INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id,
                               reviewer_user_id, visibility, ambiguity_rule, status, close_at, resolve_by, opened_at,
                               last_event_at, last_seq, next_due_at, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, 'OPEN', %s, 'OPEN', %s, %s, %s, %s, 0, %s, %s)""",
        (
            market_id,
            community_id,
            pol.version,
            user_id,
            resolver,
            reviewer,
            ambiguity_rule,
            close_at,
            resolve_by,
            now,
            now,
            close_at,
            now,
        ),
    )
    rules_salt = secrets.token_bytes(32)
    rules = build_record(
        "yapbet.rules/1",
        community_id=str(community_id),
        market_id=str(market_id),
        rules_version="1",
        creator=cmid(ctx, community_id, user_id),
        question=question,
        yes_means=yes_criteria,
        source=source,
        language=community.language,
        close_at=fmt(close_at),
        resolve_by=fmt(resolve_by),
        resolver=cmid(ctx, community_id, resolver),
        reviewer=None if reviewer is None else cmid(ctx, community_id, reviewer),
        ambiguity_rule=ambiguity_rule,
        visibility="OPEN",
        subject=None,
        subject_consented_at=None,
        resolver_may_predict=pol.resolver_may_predict,
        subject_may_predict=pol.subject_may_predict,
        min_stake=str(pol.min_stake),
        stake_cap=str(pol.stake_cap),
        dispute_window_seconds=str(pol.dispute_window_s),
        policy_version=str(pol.version),
        opened_at=fmt(now),
        salt=rules_salt.hex(),
    )
    commitment = record_hash(rules)
    tx.execute(
        """INSERT INTO market_rules (market_id, version, community_id, question, yes_means, source_text,
                                     author_user_id, created_at, commitment_hash, salt)
           VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (market_id, community_id, question, yes_criteria, source, user_id, now, commitment, rules_salt),
    )
    escrow.open_market_escrow(tx, market_id, community_id)
    m = get(tx, market_id)
    assert m is not None
    _append(
        tx,
        ctx,
        m,
        "MARKET_OPENED",
        market_id,
        {
            "market_id": str(market_id),
            "rules_hash": commitment.hex(),
            "visibility": "OPEN",
            "creator": cmid(ctx, community_id, user_id),
            "resolver": cmid(ctx, community_id, resolver),
            "close_at": fmt(close_at),
        },
    )
    return m, rules


# --- P1: predict -----------------------------------------------------------------------------------------------------


def _position(db: Executor, market_id: UUID, user_id: UUID) -> tuple[str, int] | None:
    row = db.execute(
        """SELECT mp.side, coalesce((SELECT sum(stake) FROM prediction p WHERE p.market_id = mp.market_id
                                       AND p.user_id = mp.user_id), 0)
             FROM market_position mp WHERE mp.market_id = %s AND mp.user_id = %s""",
        (market_id, user_id),
    ).fetchone()
    return None if row is None else (str(row[0]), int(row[1]))


def _participant_no(db: Executor, market_id: UUID) -> int:
    used = {
        int(r[0])
        for r in db.execute("SELECT participant_no FROM market_position WHERE market_id = %s", (market_id,)).fetchall()
    }
    free = [n for n in range(1, 100) if n not in used]
    return secrets.choice(free) if free else max(used) + 1


@dataclass(frozen=True, slots=True)
class PredictionOut:
    prediction_id: UUID
    market: Market
    side: str
    stake: int
    position_total: int
    t: datetime
    receipt: dict[str, Any]


def place_prediction(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, side: str, stake: int) -> PredictionOut:
    """P1 with the PE-2 precedence (api.md §8.4): closed → resolver → other side → min stake → cap → balance."""
    m, active = _begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)
    t = _t(tx, m)
    if m.status != "OPEN" or t >= m.close_at:
        raise MarketClosed("The market does not accept predictions.")
    pol = policy(tx, m.community_id, m.policy_version)
    if user_id == m.resolver_id and not pol.resolver_may_predict:
        raise ResolverCannotPredict("The resolver of this market may not predict.")
    position = _position(tx, market_id, user_id)
    if position is not None and position[0] != side:
        raise OtherSide("You already hold a position on the other side.")
    limits = {"min_stake": str(pol.min_stake), "stake_cap": str(pol.stake_cap)}
    held = position[1] if position is not None else 0
    if stake < pol.min_stake:
        raise BelowMinStake("Stake below the minimum stake of this market.", params=limits)
    if held + stake > pol.stake_cap:
        raise OverStakeCap(
            "Position plus stake exceeds the stake cap of this market.",
            params={**limits, "max_additional_stake": str(max(0, pol.stake_cap - held))},
        )
    member = find_account(tx, AccountKind.MEMBER, user_id)
    market_escrow = find_account(tx, AccountKind.MARKET_ESCROW, market_id)
    if member is None or market_escrow is None:
        raise InternalError("member or market escrow account missing")
    locked = lock_accounts(tx, (member, market_escrow))
    if locked[member].balance < stake:
        raise InsufficientBalance(
            "Stake exceeds your available balance.", params={**limits, "available": str(locked[member].balance)}
        )
    seq = m.last_seq + 1
    if position is None:
        tx.execute(
            """INSERT INTO market_position (market_id, user_id, community_id, side, participant_no, first_seq, pmid,
                                            created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                market_id,
                user_id,
                m.community_id,
                side,
                _participant_no(tx, market_id),
                seq,
                ids.pmid(ctx.k_member, market_id, user_id),
                t,
            ),
        )
    prediction_id = uuid7()
    tx.execute(
        """INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (prediction_id, market_id, m.community_id, user_id, seq, t, side, stake),
    )
    tx.execute("UPDATE market SET last_seq = %s, last_event_at = %s WHERE id = %s", (seq, t, market_id))
    escrow.stake(
        tx, market_id=market_id, community_id=m.community_id, user_id=user_id, prediction_id=prediction_id, amount=stake
    )
    me = cmid(ctx, m.community_id, user_id)
    leaf = build_record(
        "yapbet.prediction-leaf/1",
        community_id=str(m.community_id),
        market_id=str(market_id),
        seq=str(seq),
        kind="PREDICTION",
        visibility="OPEN",
        participant=me,
        side=side,
        stake=str(stake),
        probability=None,
        accepted_at=fmt(t),
        rules_hash=rules_hash(tx, market_id),
        salt=secrets.token_bytes(32).hex(),
    )
    entry = _append(tx, ctx, m, "PREDICTION_ACCEPTED", prediction_id, {"leaf": leaf})
    receipt_id = uuid7()
    receipts.issue(
        tx,
        ctx.signer,
        community_id=m.community_id,
        user_id=user_id,
        source_id=prediction_id,
        created_at=t,
        record={
            "community_id": str(m.community_id),
            "receipt_id": str(receipt_id),
            "kind": "PREDICTION",
            "item_type": "MARKET",
            "item_id": str(market_id),
            "recipient": me,
            "issued_at": fmt(t),
            "leaf": leaf,
            "leaf_hash": record_hash(leaf).hex(),
            "log_entry": entry.position,
            "head": entry.position,
            "party_probability": None,
        },
    )
    summary = {"receipt_id": str(receipt_id), "kind": "PREDICTION", "issued_at": fmt(t)}
    return PredictionOut(prediction_id, m, side, stake, held + stake, t, summary)


def prediction_response(db: Executor, out: PredictionOut, user_id: UUID) -> dict[str, Any]:
    return {
        "prediction_id": str(out.prediction_id),
        "market_id": str(out.market.id),
        "side": out.side,
        "stake": str(out.stake),
        "position_total": str(out.position_total),
        "probability": None,
        "accepted_at": fmt(out.t),
        "receipt": out.receipt,
        "balance": yap_balance(db, user_id),
    }


# --- advance: M5 close, M12 window end -------------------------------------------------------------------------------


def advance(tx: Tx, ctx: Ctx, m: Market, *, frozen: Frozen) -> Market:
    """Apply every time transition that became due (state machines §1.2): ``OPEN → CLOSED`` at ``close_at`` (C3,
    ``MARKET_CLOSED``) and ``PROPOSED → SETTLED`` at ``window_ends_at`` without a dispute (M12). Call after the
    market lock. A settling step while ``settlement_frozen`` is active raises (``Frozen.RAISE``) or stops
    (``Frozen.SKIP``)."""
    now: datetime = tx.now()
    if m.status == "OPEN" and now >= m.close_at:
        m = _close(tx, ctx, m, max(now, m.last_event_at))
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
            m = _settle(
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


def _close(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M5: the prediction-set checkpoint C3 over the Open leaves in ``seq`` order, logged by ``MARKET_CLOSED``."""
    items = [leaf for leaf, _ in leaves(tx, m)]
    yes = sum(int(x["stake"]) for x in items if x["side"] == "YES")
    no = sum(int(x["stake"]) for x in items if x["side"] == "NO")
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
    _append(tx, ctx, m, "MARKET_CLOSED", m.id, {"checkpoint": checkpoint})
    return replace(m, status="CLOSED", last_event_at=t, next_due_at=None)


def _settle(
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
    """State machines §7 / contracts §7.1: C4, ``ledger.settlement.settle_market`` (canonical computation + one
    escrow posting), C5, status ``SETTLED`` and ``MARKET_SETTLED`` with every payout line."""
    _, closed = _entry(tx, m.community_id, "MARKET_CLOSED", m.id)
    checkpoint = closed["checkpoint"]
    proposal_pos, proposed = _entry(tx, m.community_id, "RESOLUTION_PROPOSED", resolution.id)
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
    _append(
        tx,
        ctx,
        m,
        "MARKET_SETTLED",
        m.id,
        {"resolution": c4, "settlement": c5, "checkpoint": None, "lines": result.lines},
    )
    return replace(m, status="SETTLED", ended_at=t, last_event_at=t, next_due_at=None)


def _lock_settlement_accounts(tx: Tx, m: Market) -> None:
    """The escrow and every participant's account in one ``lock_accounts`` call; ``settle_escrow`` later re-reads a
    subset without a new acquisition (lock order: ledger accounts before the log head)."""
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
    return advance(tx, ctx, _lock(tx, market_id), frozen=frozen)


# --- M9: propose -----------------------------------------------------------------------------------------------------


def propose(
    tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, outcome: str, evidence: list[proposals.EvidenceIn]
) -> Market:
    """M9 by the named resolver (eligibility §6.1), ``CLOSED`` only; ``window_ends_at = t + dispute_window``."""
    m, active = _begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)
    pol = policy(tx, m.community_id, m.policy_version)
    if user_id != m.resolver_id or (_position(tx, m.id, user_id) is not None and not pol.resolver_may_predict):
        raise NotEligible("Only the eligible resolver of this market may propose its outcome.")
    if m.status != "CLOSED":
        raise InvalidState("The market is not closed or already has a proposal.")
    t = _t(tx, m)
    window_ends_at = t + timedelta(seconds=pol.dispute_window_s)
    resolution_id = proposals.insert_resolution(
        tx,
        community_id=m.community_id,
        proposer_id=user_id,
        outcome=outcome,
        t=t,
        window_ends_at=window_ends_at,
        market_id=m.id,
    )
    me = cmid(ctx, m.community_id, user_id)
    hashes = proposals.add_evidence(
        tx,
        evidence,
        community_id=m.community_id,
        item_type="MARKET",
        item_id=m.id,
        user_id=user_id,
        added_by=me,
        t=t,
        resolution_id=resolution_id,
    )
    tx.execute(
        "UPDATE market SET status = 'PROPOSED', last_event_at = %s, next_due_at = %s WHERE id = %s",
        (t, window_ends_at, m.id),
    )
    _append(
        tx,
        ctx,
        m,
        "RESOLUTION_PROPOSED",
        resolution_id,
        {
            "market_id": str(m.id),
            "proposer": me,
            "proposer_role": "RESOLVER",
            "outcome": outcome,
            "event_time": None,
            "evidence_hashes": hashes,
            "window_ends_at": fmt(window_ends_at),
        },
    )
    return replace(m, status="PROPOSED", last_event_at=t, next_due_at=window_ends_at)


# --- M11: dispute (named reviewer) -----------------------------------------------------------------------------------


def _reviewer_eligible(
    db: Executor, m: Market, reviewer: UUID | None, active: set[UUID], *, proposer: UUID, claimants: set[UUID]
) -> bool:
    """§6.1 reviewer: active member, no position (or forecast), not resolver, proposer, subject or claimant."""
    return (
        reviewer is not None
        and reviewer in active
        and reviewer not in (m.resolver_id, proposer)
        and reviewer not in claimants
        and _position(db, m.id, reviewer) is None
    )


def open_dispute(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    ground: str,
    reason: str,
    evidence: list[proposals.EvidenceIn],
) -> Market:
    """M11 with decider step ``NAMED_REVIEWER`` (contracts §8.3). Without an eligible named reviewer the request is
    outside the slice: ``409 INVALID_STATE`` (``NO_DECIDER_IN_SLICE``), nothing written."""
    m, active = _begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.RAISE)
    res = proposals.resolution_of(tx, market_id=m.id)
    if res is not None and user_id == res.proposer_id:
        raise NotEligible("The proposer cannot dispute the proposal.")
    if _position(tx, m.id, user_id) is None:
        raise NotParticipant("Only participants can dispute.")
    t = _t(tx, m)
    if m.status == "DISPUTED":
        d = proposals.dispute_of_market(tx, m.id)
        if d is not None and user_id in proposals.claimants(tx, d.id):
            raise AlreadyClaimant("You already joined this dispute.")
        raise InvalidState("Joining an open dispute is not available yet.")
    if m.status == "SETTLED" and res is not None:
        raise DisputeWindowClosed("The dispute window has closed.")
    if m.status != "PROPOSED" or res is None:
        raise InvalidState("The market has no proposal to dispute.")
    if t >= res.window_ends_at:
        raise DisputeWindowClosed("The dispute window has closed.")
    if not _reviewer_eligible(tx, m, m.reviewer_id, active, proposer=res.proposer_id, claimants={user_id}):
        raise InvalidState(
            "No eligible named reviewer can decide this dispute.", params={"reason": "NO_DECIDER_IN_SLICE"}
        )
    assert m.reviewer_id is not None
    claim_salt = proposals.new_salt()
    dispute_id, claim_id, deadline = proposals.open_market_dispute(
        tx,
        community_id=m.community_id,
        market_id=m.id,
        resolution_id=res.id,
        reviewer_id=m.reviewer_id,
        claimant_id=user_id,
        ground=ground,
        reason=reason,
        t=t,
        claim_salt=claim_salt,
    )
    me = cmid(ctx, m.community_id, user_id)
    proposals.add_evidence(
        tx,
        evidence,
        community_id=m.community_id,
        item_type="MARKET",
        item_id=m.id,
        user_id=user_id,
        added_by=me,
        t=t,
        claim_id=claim_id,
    )
    claim_hash = proposals.descriptor_hash(
        community_id=m.community_id,
        item_type="MARKET",
        item_id=m.id,
        kind="CLAIM",
        content=reason,
        added_by=me,
        added_at=t,
        salt=claim_salt,
    )
    tx.execute("UPDATE market SET status = 'DISPUTED', last_event_at = %s, next_due_at = NULL WHERE id = %s", (t, m.id))
    _append(
        tx,
        ctx,
        m,
        "DISPUTE_OPENED",
        dispute_id,
        {"market_id": str(m.id), "dispute_id": str(dispute_id), "claimant": me, "claim_hash": claim_hash},
    )
    # the assignment shares the dispute's source id: unique per (community, entry type, source)
    _append(
        tx,
        ctx,
        m,
        "DISPUTE_DECIDER_ASSIGNED",
        dispute_id,
        {
            "market_id": str(m.id),
            "dispute_id": str(dispute_id),
            "step": "REVIEWER",
            "decider": cmid(ctx, m.community_id, m.reviewer_id),
            "deadline": fmt(deadline),
        },
    )
    return replace(m, status="DISPUTED", last_event_at=t, next_due_at=None)


# --- M14: decide -----------------------------------------------------------------------------------------------------


def decide(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    decision: str,
    outcome: str | None,
    reason: str,
) -> Market:
    """M14 by the named reviewer, eligible at decision time and before the deadline; settles in this transaction
    with the decided outcome (``CONFIRM`` → proposed, ``CHANGE`` → ``outcome``, ``INVALID`` → event void)."""
    m, active = _begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.RAISE)
    d = proposals.dispute_of_market(tx, m.id)
    res = proposals.resolution_of(tx, market_id=m.id)
    if (
        d is None
        or res is None
        or d.decider_id != user_id
        or not _reviewer_eligible(
            tx, m, user_id, active, proposer=res.proposer_id, claimants=set(proposals.claimants(tx, d.id))
        )
    ):
        raise NotEligible("Only the eligible named reviewer may decide this dispute.")
    t = _t(tx, m)
    if m.status != "DISPUTED" or d.status != "OPEN" or (d.decider_deadline is not None and t >= d.decider_deadline):
        raise InvalidState("The dispute cannot be decided now.")
    if decision == "CHANGE":
        if outcome is None:
            raise _field_error("/outcome", "REQUIRED", "outcome is required for CHANGE")
        if outcome == "INVALID":
            raise _field_error("/outcome", "NOT_ALLOWED", "use decision INVALID")
        if outcome == res.outcome:
            raise _field_error("/outcome", "MUST_DIFFER", "outcome must differ from the proposed outcome")
        final = outcome
    else:
        if outcome is not None:
            raise _field_error("/outcome", "NOT_ALLOWED", "outcome is given only with CHANGE")
        final = res.outcome if decision == "CONFIRM" else "INVALID"
    refuse_if_frozen(tx)  # SETTLEMENT_FROZEN before anything is written
    _lock_settlement_accounts(tx, m)  # step 4 before DISPUTE_DECIDED (step 5), whose position C4 names
    proposals.decide(
        tx,
        community_id=m.community_id,
        dispute_id=d.id,
        decider_id=user_id,
        decision=decision,
        outcome=final,
        reason=reason,
        t=t,
    )
    entry = _append(
        tx,
        ctx,
        m,
        "DISPUTE_DECIDED",
        d.id,
        {
            "market_id": str(m.id),
            "dispute_id": str(d.id),
            "decided_by": "REVIEWER",
            "decider": cmid(ctx, m.community_id, user_id),
            "decision": decision,
            "outcome": final,
            "event_time": None,
            "votes": [],
            "tally": None,
            "votes_root": None,
            "reason_hash": None,
        },
    )
    return _settle(
        tx,
        ctx,
        m,
        outcome=final,
        basis="DISPUTE_DECISION",
        resolution=res,
        dispute_id=d.id,
        decision_entry=entry.position,
        t=t,
    )


# --- views -----------------------------------------------------------------------------------------------------------


def _pool(db: Executor, m: Market, now: datetime) -> dict[str, Any]:
    rows = db.execute(
        """SELECT side, coalesce(sum(stake), 0), count(DISTINCT user_id) FROM prediction
            WHERE market_id = %s GROUP BY side""",
        (m.id,),
    ).fetchall()
    by = {str(r[0]): (int(r[1]), int(r[2])) for r in rows}
    yes, yes_n = by.get("YES", (0, 0))
    no, no_n = by.get("NO", (0, 0))
    total = yes + no
    return {
        "yes_total": str(yes),
        "no_total": str(no),
        "total": str(total),
        "yes_predictors": yes_n,
        "no_predictors": no_n,
        "yes_multiplier": rational(total, yes) if yes else None,
        "no_multiplier": rational(total, no) if no else None,
        "community_probability": None,
        "forecast_count": 0,
        "as_of": fmt(now),
    }


def _settlement_row(db: Executor, m: Market) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT id, settlement_kind, settlement_reason, outcome, void_cause, scored, event_time, t, total, residual
             FROM settlement WHERE market_id = %s""",
        (m.id,),
    ).fetchone()


def _summary(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "kind": row[1],
        "reason": row[2],
        "outcome": row[3],
        "void_cause": row[4],
        "scored": bool(row[5]),
        "event_time": None if row[6] is None else fmt(row[6]),
        "settled_at": fmt(row[7]),
    }


def _line_outcome(kind: str, side: str, outcome: str, amount: int) -> str:
    if kind != "WINNER":
        return "REFUNDED"
    return "WON" if side == outcome and amount > 0 else "LOST"


def _my_position(db: Executor, m: Market, me: UUID, settlement: tuple[Any, ...] | None) -> dict[str, Any] | None:
    pos = _position(db, m.id, me)
    if pos is None:
        return None
    preds = db.execute(
        """SELECT p.id, p.stake, p.t, r.id FROM prediction p
             LEFT JOIN receipt r ON r.source_id = p.id AND r.user_id = p.user_id AND r.receipt_type = 'PREDICTION'
            WHERE p.market_id = %s AND p.user_id = %s ORDER BY p.seq""",
        (m.id, me),
    ).fetchall()
    out: dict[str, Any] = {
        "side": pos[0],
        "total_stake": str(pos[1]),
        "current_probability": None,
        "outcome": "PENDING",
        "predictions": [
            {"prediction_id": str(p[0]), "stake": str(p[1]), "accepted_at": fmt(p[2]), "receipt_id": str(p[3])}
            for p in preds
        ],
    }
    if settlement is not None:
        line = db.execute(
            "SELECT amount FROM settlement_line WHERE settlement_id = %s AND user_id = %s", (settlement[0], me)
        ).fetchone()
        amount = int(line[0]) if line is not None else 0
        out["outcome"] = _line_outcome(str(settlement[1]), pos[0], str(settlement[3]), amount)
        out["payout"] = str(amount)
        out["net"] = str(amount - pos[1])
    return out


def _actions(db: Executor, m: Market, me: UUID, res: proposals.Resolution | None, now: datetime) -> list[str]:
    actions: list[str] = []
    if m.status == "OPEN" and now < m.close_at:
        actions.append("PREDICT")
    if m.status == "CLOSED" and me == m.resolver_id:
        actions.append("PROPOSE")
    if m.status == "PROPOSED" and res is not None and me != res.proposer_id and _position(db, m.id, me):
        actions.append("DISPUTE")
    if m.status == "DISPUTED":
        d = proposals.dispute_of_market(db, m.id)
        if d is not None and d.decider_id == me and d.status == "OPEN":
            actions.append("DECIDE")
    return actions


def resolution_view(db: Executor, ctx: Ctx, m: Market, res: proposals.Resolution, me: UUID) -> dict[str, Any]:
    rows = proposals.evidence_rows(db, resolution_id=res.id)
    refs = member_refs(db, ctx.k_member, m.community_id, {res.proposer_id} | {r["user_id"] for r in rows}, me)
    _, payload = _entry(db, m.community_id, "RESOLUTION_PROPOSED", res.id)
    return {
        "proposed_outcome": res.outcome,
        "proposed_at": fmt(res.t),
        "proposed_by": refs[res.proposer_id],
        "proposer_role": "RESOLVER",
        "event_time": None,
        "evidence": proposals.evidence_view(rows, refs, "RESOLUTION", list(payload["evidence_hashes"])),
        "window_ends_at": fmt(res.window_ends_at),
    }


def view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``OpenMarket`` (OpenAPI) as seen by ``me``."""
    now_row = db.execute("SELECT yb_now()").fetchone()
    assert now_row is not None
    now: datetime = now_row[0]
    pol: Policy = policy(db, m.community_id, m.policy_version)
    rules = db.execute(
        """SELECT question, yes_means, source_text, commitment_hash FROM market_rules
            WHERE market_id = %s AND version = 1""",
        (m.id,),
    ).fetchone()
    if rules is None:
        raise InternalError(f"market {m.id} has no rules")
    users = {m.creator_id, m.resolver_id} | ({m.reviewer_id} if m.reviewer_id else set())
    refs = member_refs(db, ctx.k_member, m.community_id, users, me)
    res = proposals.resolution_of(db, market_id=m.id)
    d = proposals.dispute_of_market(db, m.id)
    settlement = _settlement_row(db, m)
    out: dict[str, Any] = {
        "visibility": "OPEN",
        "market_id": str(m.id),
        "community_id": str(m.community_id),
        "status": m.status,
        "question": rules[0],
        "rules": {
            "version": 1,
            "rules_hash": bytes(rules[3]).hex(),
            "yes_criteria": rules[1],
            "source": rules[2],
            "ambiguity_rule": m.ambiguity_rule,
            "close_at": fmt(m.close_at),
            "resolve_by": fmt(m.resolve_by),
            "policy_version": m.policy_version,
            "min_stake": str(pol.min_stake),
            "stake_cap": str(pol.stake_cap),
            "dispute_window": duration(pol.dispute_window_s),
            "resolver_may_predict": pol.resolver_may_predict,
            "subject_may_predict": pol.subject_may_predict,
        },
        "creator": refs[m.creator_id],
        "resolver": refs[m.resolver_id],
        "reviewer": refs[m.reviewer_id] if m.reviewer_id else None,
        "subject": None,
        "created_at": fmt(m.created_at),
        "opened_at": None if m.opened_at is None else fmt(m.opened_at),
        "consent_deadline": None,
        "clarifications": [],
        "resolution": None if res is None else resolution_view(db, ctx, m, res, me),
        "dispute_status": None if d is None else d.status,
        "settlement_summary": None if settlement is None else _summary(settlement),
        "my_position": _my_position(db, m, me, settlement),
        "my_zero_stake_forecast": None,
        "actions": _actions(db, m, me, res, now),
        "pool": _pool(db, m, now),
    }
    if pol.resolver_may_predict:
        out["resolver_has_position"] = _position(db, m.id, m.resolver_id) is not None
    return out


FEED_VIEWS = ("OPEN", "CLOSING_SOON", "BEING_RESOLVED", "RESOLVED", "MINE", "PENDING_CONSENT")


def list_view(db: Executor, ctx: Ctx, *, community_id: UUID, me: UUID, feed: str, limit: int) -> list[dict[str, Any]]:
    """``listMarkets`` first page (contracts §3.2): fixed order per view (api.md PG-5)."""
    if feed == "PENDING_CONSENT":
        return []
    rows = db.execute(
        """SELECT m.id FROM market m LEFT JOIN settlement s ON s.market_id = m.id
            WHERE m.community_id = %(c)s AND (
                  (%(v)s = 'OPEN' AND m.status = 'OPEN')
               OR (%(v)s = 'CLOSING_SOON' AND m.status = 'OPEN' AND m.close_at <= yb_now() + interval '24 hours')
               OR (%(v)s = 'BEING_RESOLVED' AND m.status IN ('CLOSED','PROPOSED','DISPUTED'))
               OR (%(v)s = 'RESOLVED' AND m.status = 'SETTLED')
               OR (%(v)s = 'MINE' AND (%(me)s IN (m.created_by_user_id, m.resolver_user_id, m.reviewer_user_id)
                    OR EXISTS (SELECT 1 FROM prediction p WHERE p.market_id = m.id AND p.user_id = %(me)s))))
            ORDER BY CASE WHEN %(v)s IN ('OPEN','CLOSING_SOON') THEN extract(epoch FROM m.close_at) END ASC,
                     CASE WHEN %(v)s = 'BEING_RESOLVED' THEN extract(epoch FROM m.close_at) END DESC,
                     CASE WHEN %(v)s = 'RESOLVED' THEN extract(epoch FROM s.t) END DESC,
                     CASE WHEN %(v)s = 'MINE' THEN extract(epoch FROM m.created_at) END DESC,
                     m.id
            LIMIT %(n)s""",
        {"c": community_id, "v": feed, "me": me, "n": limit},
    ).fetchall()
    out = []
    for (mid,) in rows:
        m = get(db, UUID(str(mid)))
        assert m is not None
        out.append(view(db, ctx, m, me))
    return out


def predictions_view(db: Executor, ctx: Ctx, m: Market, me: UUID, limit: int) -> list[dict[str, Any]]:
    """``OpenPredictionRow`` list, oldest first (first page)."""
    rows = db.execute(
        "SELECT id, user_id, side, stake, t FROM prediction WHERE market_id = %s ORDER BY seq LIMIT %s",
        (m.id, limit),
    ).fetchall()
    refs = member_refs(db, ctx.k_member, m.community_id, {UUID(str(r[1])) for r in rows}, me)
    return [
        {
            "prediction_id": str(r[0]),
            "member": refs[UUID(str(r[1]))],
            "side": r[2],
            "stake": str(r[3]),
            "probability": None,
            "accepted_at": fmt(r[4]),
        }
        for r in rows
    ]


def settlement_view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``MarketSettlementResult``: ``NOT_SETTLED`` or the Open settlement with every line."""
    row = _settlement_row(db, m)
    if row is None:
        return {"state": "NOT_SETTLED", "item_status": m.status}
    lines = db.execute(
        """SELECT l.user_id, l.side, l.stake_total, l.amount, l.late_refund FROM settlement_line l
             JOIN market_position mp ON mp.market_id = %s AND mp.user_id = l.user_id
            WHERE l.settlement_id = %s ORDER BY mp.first_seq""",
        (m.id, row[0]),
    ).fetchall()
    refs = member_refs(db, ctx.k_member, m.community_id, {UUID(str(r[0])) for r in lines}, me)
    pos, _ = _entry(db, m.community_id, "MARKET_SETTLED", m.id)
    return {
        "state": "SETTLED",
        "visibility": "OPEN",
        "summary": _summary(row),
        "totals": {
            "pool_total": str(row[8]),
            "payout_total": str(sum(int(r[3]) for r in lines)),
            "residual": str(row[9]),
        },
        "lines": [
            {
                "member": refs[UUID(str(r[0]))],
                "side": r[1],
                "staked": str(r[2]),
                "payout": str(r[3]),
                "late_refund": str(r[4]),
                "net": str(int(r[3]) - int(r[2])),
                "outcome": _line_outcome(str(row[1]), str(r[1]), str(row[3]), int(r[3])),
                "scored": bool(row[5]),
            }
            for r in lines
        ],
        "log_index": int(pos["index"]),
    }


def dispute_view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``OpenMarketDispute``; ``NotFound`` when the market has no dispute."""
    d = proposals.dispute_of_market(db, m.id)
    res = proposals.resolution_of(db, market_id=m.id)
    if d is None or res is None:
        raise NotFound("No such resource.")
    claims = db.execute(
        "SELECT id, user_id, criterion, reason, t FROM dispute_claim WHERE dispute_id = %s ORDER BY t, id", (d.id,)
    ).fetchall()
    evidence = {UUID(str(c[0])): proposals.evidence_rows(db, claim_id=UUID(str(c[0]))) for c in claims}
    verdict = proposals.verdict(db, d.id)
    users = {UUID(str(c[1])) for c in claims} | {r["user_id"] for rows in evidence.values() for r in rows}
    users |= {d.decider_id} if d.decider_id else set()
    refs = member_refs(db, ctx.k_member, m.community_id, users, me)
    active = set(active_member_ids(db, m.community_id))
    eligible = (
        d.status == "OPEN"
        and d.decider_id == me
        and _reviewer_eligible(db, m, me, active, proposer=res.proposer_id, claimants={UUID(str(c[1])) for c in claims})
    )
    decision = None
    if verdict is not None:
        decision = {
            "decision": verdict["decision"],
            "outcome": verdict["outcome"],
            "decided_at": fmt(verdict["t"]),
            "decided_by_kind": "REVIEWER",
            "decided_by": None if verdict["decider"] is None else refs.get(verdict["decider"]),
        }
        if verdict["reason"] is not None:
            decision["reason"] = verdict["reason"]
    return {
        "visibility": "OPEN",
        "market_id": str(m.id),
        "status": d.status,
        "opened_at": fmt(d.opened_at),
        "window_ends_at": fmt(res.window_ends_at),
        "decider": {
            "step": "NAMED_REVIEWER",
            "reviewer": refs.get(d.decider_id) if d.decider_id else None,
            "step_deadline": None if d.decider_deadline is None else fmt(d.decider_deadline),
            "i_am_eligible": eligible,
        },
        "claims": [
            {
                "claimant": {"author_kind": "MEMBER", "member": refs[UUID(str(c[1]))]},
                "ground": c[2],
                "reason": c[3] or "",
                "claimed_at": fmt(c[4]),
                "is_mine": UUID(str(c[1])) == me,
                "evidence": proposals.evidence_view(evidence[UUID(str(c[0]))], refs, "DISPUTE_CLAIM", None),
            }
            for c in claims
        ],
        "my_vote": None,
        "decision": decision,
    }
