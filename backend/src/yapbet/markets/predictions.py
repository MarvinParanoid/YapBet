"""Predictions (stream B of M1.6; M1.6 integration contracts §2.1, §5; state machines P1; REQ-P1–P3, REQ-P5, REQ-P6):

* :func:`place_prediction` — P1 with the full PE-2 precedence of api.md §8.4, the optional subjective probability
  (D29; one leaf and a forecast revision with the same ``seq``), escrow through ``ledger.escrow.stake`` and the
  member's signed ``PREDICTION`` receipt. **Open** markets log ``PREDICTION_ACCEPTED`` (the leaf carries ``seq`` and
  the cmid); **names-hidden** markets (D8, D46, PRV-T) record a ``private_leaf`` (``seq`` null, ``pmid``), never
  append to the community log and never lock its head; the receipt references the latest existing head;
* :func:`market_predictions` — ``listMarketPredictions``: Open rows with each member's current forecast (signed
  keyset cursor); a names-hidden market gets the same empty page for every caller in every state (router);
* :func:`my_predictions` — ``listMyPredictions``: the caller's own positions across their communities.

Pool shares, payout multipliers and the subjective probability are different quantities (D31, D64): the probability
is recorded as a forecast revision and never enters the pool, escrow or settlement; stakes never enter a score.
Influence declarations (D76) are required at the first participation through stream A's frozen
``markets.declarations.require_participant`` and never enter a receipt, leaf, commitment, settlement line or score.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import DomainError, InsufficientBalance, InternalError, NotFound
from yapbet.evidence import private_leaves, receipts
from yapbet.ledger import escrow
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.markets import declarations, exclusions, pseudonyms
from yapbet.markets.core import Frozen, Market, action_time, advance, append, begin, position, rules_hash
from yapbet.platform import limits
from yapbet.resolution.common import Ctx, Executor, Policy, cmid, fmt, member_refs, policy, yap_balance
from yapbet.resolution.errors import (
    BelowMinStake,
    MarketClosed,
    NotEligible,
    OtherSide,
    OverStakeCap,
    ResolverCannotPredict,
)
from yapbet.resolution.hidden import hidden_ids


class SubjectCannotPredict(DomainError):  # noqa: N818 - named like the API code (additive, contracts §2.4)
    """The market's subject may not predict or forecast unless the policy allows it (REQ-M3, PE-2 step 5)."""

    code = "SUBJECT_CANNOT_PREDICT"
    http_status = 403


# --- shared steps of P1, P2 and P3 ------------------------------------------------------------------------------------


def consume_prediction_limits(tx: Tx, rate_limits: limits.RateLimits | None, user_id: UUID) -> None:
    """api.md §9: 60/min and 500/day per user — first in the transaction (lock order: rate counters first)."""
    if rate_limits is None:
        return
    limits.consume(
        tx,
        [
            rate_limits.limit("prediction.user_minute", f"prediction:user-m:{user_id}"),
            rate_limits.limit("prediction.user_day", f"prediction:user-d:{user_id}"),
        ],
    )


def require_open(tx: Tx, m: Market) -> datetime:
    """PE-2 step 4 (public state): ``MARKET_CLOSED`` unless ``OPEN`` and ``t < close_at``; returns ``t`` (TIME-2)."""
    t = action_time(tx, m)
    if m.status != "OPEN" or t >= m.close_at:
        raise MarketClosed("The market does not accept predictions.")
    return t


def require_role_allowed(m: Market, pol: Policy, user_id: UUID) -> None:
    """PE-2 step 5: role conflicts from the published rules only (PRV-R1, PRV-R2, PRV-ZF5)."""
    if user_id == m.resolver_id and not pol.resolver_may_predict:
        raise ResolverCannotPredict("The resolver of this market may not predict.")
    if m.subject_id is not None and user_id == m.subject_id and not pol.subject_may_predict:
        raise SubjectCannotPredict("The subject of this market may not predict.")
    if m.names_hidden and m.reviewer_id is not None and user_id == m.reviewer_id:
        raise NotEligible("The named reviewer of this market may not predict or forecast in it.")


def require_declaration(tx: Tx, market_id: UUID, user_id: UUID, supplied: str | None) -> None:
    """D76 (PE-2 step 5d: after the role conflicts, before every own-position, stake and balance check and before
    anything is written): the member's influence declaration is required at the first prediction or forecast in the
    market (``422 INFLUENCE_DECLARATION_REQUIRED`` when none is on record and none is supplied), optional afterwards
    (a different value is recorded by stream A as a correction). Through stream A's frozen
    ``declarations.require_participant``; the value never enters a leaf, receipt, commitment, settlement line,
    score, pool, share or multiplier."""
    declarations.require_participant(tx, market_id, user_id, declarations.parse(supplied))


def leaf_and_receipt(
    tx: Tx,
    ctx: Ctx,
    m: Market,
    *,
    user_id: UUID,
    kind: str,
    source_id: UUID,
    seq: int,
    side: str | None,
    stake: int | None,
    probability: int | None,
    t: datetime,
    pmid: str,
) -> dict[str, Any]:
    """The leaf of one P1/P2/P3 (canonical §5.2) and the member's signed receipt (§5.3); returns its summary.

    Open: the leaf (``seq``, cmid) is logged by ``PREDICTION_ACCEPTED``/``FORECAST_REVISED`` and the receipt points at
    that entry. Names hidden: a ``private_leaf`` row (``seq`` null in the leaf, ``pmid``), no log entry, no head, no
    log-head lock; the receipt names the latest existing head."""
    me = cmid(ctx, m.community_id, user_id)
    rh = rules_hash(tx, m.id)
    if m.names_hidden:
        leaf = private_leaves.names_hidden_leaf(
            community_id=m.community_id,
            market_id=m.id,
            kind=kind,
            pmid=pmid,
            side=side,
            stake=stake,
            probability=probability,
            accepted_at=t,
            rules_hash=rh,
        )
        private_leaves.record_leaf(
            tx, market_id=m.id, community_id=m.community_id, seq=seq, kind=kind, source_id=source_id, leaf=leaf, t=t
        )
        return private_leaves.issue_receipt(
            tx,
            ctx.signer,
            community_id=m.community_id,
            user_id=user_id,
            recipient_cmid=me,
            market_id=m.id,
            source_id=source_id,
            leaf=leaf,
            t=t,
        )
    leaf = build_record(
        "yapbet.prediction-leaf/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        seq=str(seq),
        kind=kind,
        visibility="OPEN",
        participant=me,
        side=side,
        stake=None if stake is None else str(stake),
        probability=None if probability is None else str(probability),
        accepted_at=fmt(t),
        rules_hash=rh,
        salt=secrets.token_bytes(32).hex(),
    )
    entry_type = "PREDICTION_ACCEPTED" if kind == "PREDICTION" else "FORECAST_REVISED"
    entry = append(tx, ctx, m, entry_type, source_id, {"leaf": leaf})
    receipt_id = uuid7()
    receipts.issue(
        tx,
        ctx.signer,
        community_id=m.community_id,
        user_id=user_id,
        source_id=source_id,
        created_at=t,
        record={
            "community_id": str(m.community_id),
            "receipt_id": str(receipt_id),
            "kind": kind,
            "item_type": "MARKET",
            "item_id": str(m.id),
            "recipient": me,
            "issued_at": fmt(t),
            "leaf": leaf,
            "leaf_hash": record_hash(leaf).hex(),
            "log_entry": entry.position,
            "head": entry.position,
            "party_probability": None,
        },
    )
    return {"receipt_id": str(receipt_id), "kind": kind, "issued_at": fmt(t)}


def next_seq(tx: Tx, m: Market, t: datetime) -> int:
    """``seq := seq + 1`` (shared by predictions and revisions, ACC-11) under the market lock."""
    seq = m.last_seq + 1
    tx.execute("UPDATE market SET last_seq = %s, last_event_at = %s WHERE id = %s", (seq, t, m.id))
    return seq


# --- P1: predict ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PredictionOut:
    prediction_id: UUID
    market: Market
    side: str
    stake: int
    position_total: int
    probability: int | None
    t: datetime
    receipt: dict[str, Any]


def place_prediction(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    side: str,
    stake: int,
    probability: int | None = None,
    declaration: str | None = None,
    rate_limits: limits.RateLimits | None = None,
) -> PredictionOut:
    """P1 with the PE-2 precedence (api.md §8.4): closed → resolver / subject / names-hidden reviewer → influence
    declaration (D76) → other side → min stake → cap → balance; ``exposure_frozen`` → ``RESERVE_FROZEN`` at the stake
    posting (nothing committed)."""
    consume_prediction_limits(tx, rate_limits, user_id)
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)
    t = require_open(tx, m)
    pol = policy(tx, m.community_id, m.policy_version)
    require_role_allowed(m, pol, user_id)
    exclusions.require_not_excluded(tx, market_id, user_id)  # PF-02: stakes (before any own-position check)
    require_declaration(tx, market_id, user_id, declaration)
    held_position = position(tx, market_id, user_id)
    if held_position is not None and held_position[0] != side:
        raise OtherSide("You already hold a position on the other side.")
    lims = {"min_stake": str(pol.min_stake), "stake_cap": str(pol.stake_cap)}
    held = held_position[1] if held_position is not None else 0
    if stake < pol.min_stake:
        raise BelowMinStake("Stake below the minimum stake of this market.", params=lims)
    if held + stake > pol.stake_cap:
        raise OverStakeCap(
            "Position plus stake exceeds the stake cap of this market.",
            params={**lims, "max_additional_stake": str(max(0, pol.stake_cap - held))},
        )
    member = find_account(tx, AccountKind.MEMBER, user_id)
    market_escrow = find_account(tx, AccountKind.MARKET_ESCROW, market_id)
    if member is None or market_escrow is None:
        raise InternalError("member or market escrow account missing")
    locked = lock_accounts(tx, (member, market_escrow))
    if locked[member].balance < stake:
        raise InsufficientBalance(
            "Stake exceeds your available balance.", params={**lims, "available": str(locked[member].balance)}
        )
    seq = next_seq(tx, m, t)
    # revision 0009 a: the pseudonym (random label, pmid) first — idempotent, also for a zero-stake forecaster —
    # then the position that references it
    pseud = pseudonyms.assign(
        tx, k_member=ctx.k_member, market_id=market_id, community_id=m.community_id, user_id=user_id, t=t
    )
    if held_position is None:
        tx.execute(
            """INSERT INTO market_position (market_id, user_id, community_id, side, first_seq, created_at)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (market_id, user_id, m.community_id, side, seq, t),
        )
    prediction_id = uuid7()
    tx.execute(
        """INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (prediction_id, market_id, m.community_id, user_id, seq, t, side, stake),
    )
    if probability is not None:
        # D29: the forecast given with the prediction is a revision with the same seq (one leaf, canonical §5.2)
        tx.execute(
            """INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability,
                                              prediction_id, stake_free)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, false)""",
            (uuid7(), market_id, m.community_id, user_id, seq, t, probability, prediction_id),
        )
    escrow.stake(
        tx, market_id=market_id, community_id=m.community_id, user_id=user_id, prediction_id=prediction_id, amount=stake
    )
    summary = leaf_and_receipt(
        tx,
        ctx,
        m,
        user_id=user_id,
        kind="PREDICTION",
        source_id=prediction_id,
        seq=seq,
        side=side,
        stake=stake,
        probability=probability,
        t=t,
        pmid=pseud.pmid,
    )
    return PredictionOut(prediction_id, m, side, stake, held + stake, probability, t, summary)


def prediction_response(db: Executor, out: PredictionOut, user_id: UUID) -> dict[str, Any]:
    """``PredictionAccepted``: the caller's own data only (no pool echo, D31/OC-5)."""
    return {
        "prediction_id": str(out.prediction_id),
        "market_id": str(out.market.id),
        "side": out.side,
        "stake": str(out.stake),
        "position_total": str(out.position_total),
        "probability": out.probability,
        "accepted_at": fmt(out.t),
        "receipt": out.receipt,
        "balance": yap_balance(db, user_id),
    }


# --- reads ------------------------------------------------------------------------------------------------------------


def current_probabilities(db: Executor, market_id: UUID, user_ids: set[UUID]) -> dict[UUID, int | None]:
    """Each member's current forecast (latest revision by ``seq``; ``None`` = withdrawn or none)."""
    if not user_ids:
        return {}
    rows = db.execute(
        """SELECT DISTINCT ON (user_id) user_id, probability FROM forecast_revision
            WHERE market_id = %s AND user_id = ANY(%s) ORDER BY user_id, seq DESC""",
        (market_id, sorted(user_ids)),
    ).fetchall()
    found = {UUID(str(u)): None if p is None else int(p) for u, p in rows}
    return {u: found.get(u) for u in user_ids}


def market_predictions(
    db: Executor, ctx: Ctx, m: Market, me: UUID, *, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """``OpenPredictionRow`` page, oldest first, keyset on ``seq`` (immutable). Names-hidden markets never reach this
    function (the router answers the fixed empty page)."""
    if m.names_hidden:
        raise InternalError(f"market {m.id}: per-person predictions requested for a names-hidden market")
    after_seq = int(after[0]) if after else 0
    rows = db.execute(
        """SELECT id, user_id, side, stake, t, seq FROM prediction
            WHERE market_id = %s AND seq > %s ORDER BY seq LIMIT %s""",
        (m.id, after_seq, limit + 1),
    ).fetchall()
    page = rows[:limit]
    users = {UUID(str(r[1])) for r in page}
    refs = member_refs(db, ctx.k_member, m.community_id, users, me)
    probs = current_probabilities(db, m.id, users)
    # D76 (M1.6 integration CR-A7): the member's current declaration next to the identity this Open list already shows;
    # null for positions from before 0009 (nothing is fabricated)
    declared = declarations.open_market_declarations(db, m)
    data = [
        {
            "prediction_id": str(r[0]),
            "member": refs[UUID(str(r[1]))],
            "side": r[2],
            "stake": str(r[3]),
            "probability": probs[UUID(str(r[1]))],
            "accepted_at": fmt(r[4]),
            "influence_declaration": None if (v := declared.get(UUID(str(r[1])))) is None else v.value,
        }
        for r in page
    ]
    return data, ([str(page[-1][5])] if len(rows) > limit else None)


def _outcome(line: tuple[Any, ...] | None, kind: str | None, outcome: str | None, side: str) -> str:
    """``PredictionOutcome`` derived from the own settlement line (state machines §4)."""
    if line is None or kind is None:
        return "PENDING"
    stake_total, late = int(line[0]), int(line[1])
    if late > 0 and late == stake_total:
        return "LATE_REFUNDED"
    if kind != "WINNER":
        return "REFUNDED"
    return "WON" if side == outcome else "LOST"


def my_predictions(
    db: Executor,
    user_id: UUID,
    *,
    community_id: UUID | None,
    state: str,
    limit: int,
    after: list[str] | None,
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """``MyPredictionItem`` page: the caller's positions in communities where they are an active member (a zero-stake
    forecast is no position), newest position first; keyset ``(created_at, market_id)``."""
    a_t, a_m = (after[0], after[1]) if after else (None, None)
    rows = db.execute(
        """SELECT mp.market_id, m.community_id, r.question, m.visibility, m.status, m.close_at, mp.side,
                  (SELECT sum(stake) FROM prediction p WHERE p.market_id = mp.market_id AND p.user_id = mp.user_id),
                  mp.created_at, s.settlement_kind, s.outcome, l.stake_total, l.late_refund, l.amount
             FROM market_position mp
             JOIN market m ON m.id = mp.market_id
             JOIN membership ms ON ms.community_id = m.community_id AND ms.user_id = mp.user_id
                               AND ms.status = 'ACTIVE'
             JOIN market_rules r ON r.market_id = m.id AND r.version = 1
             LEFT JOIN settlement s ON s.market_id = m.id
             LEFT JOIN settlement_line l ON l.settlement_id = s.id AND l.user_id = mp.user_id
            WHERE mp.user_id = %s
              AND (%s::uuid IS NULL OR m.community_id = %s::uuid)
              AND (%s = 'ALL' OR (%s = 'SETTLED') = (m.status = 'SETTLED'))
              AND (%s::timestamptz IS NULL OR (mp.created_at, mp.market_id) < (%s::timestamptz, %s::uuid))
            ORDER BY mp.created_at DESC, mp.market_id DESC LIMIT %s""",
        (user_id, community_id, community_id, state, state, a_t, a_t, a_m, limit + 1),
    ).fetchall()
    page = rows[:limit]
    hidden_set = hidden_ids(db, "MARKET", [UUID(str(r[0])) for r in page])  # removed: no question text (REQ-S3)
    data: list[dict[str, Any]] = []
    for r in page:
        mid = UUID(str(r[0]))
        line = None if r[11] is None else (r[11], r[12])
        item: dict[str, Any] = {
            "market": {
                "market_id": str(mid),
                "community_id": str(r[1]),
                "question": "" if mid in hidden_set else str(r[2])[:200],
                "visibility": str(r[3]),
                "status": str(r[4]),
                "close_at": fmt(r[5]),
            },
            "side": str(r[6]),
            "total_stake": str(int(r[7])),
            "current_probability": current_probabilities(db, mid, {user_id})[user_id],
            "outcome": _outcome(line, r[9], r[10], str(r[6])),
        }
        if r[13] is not None:
            item["payout"] = str(int(r[13]))
            item["net"] = str(int(r[13]) - int(r[7]))
        data.append(item)
    nxt = [page[-1][8].isoformat(), str(page[-1][0])] if len(rows) > limit else None
    return data, nxt
