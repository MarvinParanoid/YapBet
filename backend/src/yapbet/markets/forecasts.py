"""Forecasts (stream B of M1.6; M1.6 integration contracts §2.1, §5.4; REQ-P4, REQ-W9, D29, D47, D64, D73): forecast
revisions (P2), zero-stake forecasts (P3 — no position, no posting, no escrow, no settlement line, never refused by
``exposure_frozen``), and the ``forecast_score`` rows written in the settlement transaction from
:mod:`yapbet.markets.scoring_inputs`.

D64: a zero-stake forecast counts for the community probability and for eligible scoring only — never for pool
totals, pool shares, payout multipliers, escrow or settlement entitlements. Nothing in this module touches the ledger.

:func:`record_scores` is a **frozen signature** called by ``core.settle`` (Open) and by stream B's names-hidden and
void settlements, inside the settlement transaction after the ``settlement`` row exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid7

from yapbet.db.tx import Tx
from yapbet.errors import InternalError, NotFound
from yapbet.markets import exclusions, pseudonyms, scoring_inputs
from yapbet.markets.core import Frozen, advance, begin, position
from yapbet.markets.predictions import (
    leaf_and_receipt,
    next_seq,
    require_declaration,
    require_open,
    require_role_allowed,
)
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx, Executor, fmt, policy

if TYPE_CHECKING:
    from yapbet.markets.core import Market


@dataclass(frozen=True, slots=True)
class ForecastOut:
    market_id: UUID
    revision_id: UUID
    probability: int | None
    t: datetime
    zero_stake: bool
    receipt: dict[str, Any]


def has_forecast(db: Executor, market_id: UUID, user_id: UUID) -> bool:
    """Whether the member has any forecast revision in the market (also a withdrawn one; PRV-ZF7)."""
    row = db.execute(
        "SELECT 1 FROM forecast_revision WHERE market_id = %s AND user_id = %s LIMIT 1", (market_id, user_id)
    ).fetchone()
    return row is not None


def revise_forecast(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    probability: int | None,
    declaration: str | None = None,
    rate_limits: limits.RateLimits | None = None,
) -> ForecastOut:
    """P2 (a position or an earlier forecast) or P3 (neither: a zero-stake forecast). Precedence (PE-2 for the
    zero-stake case, same codes): closed → resolver / subject / names-hidden reviewer → a first forecast must not be
    ``null`` (``VALIDATION_FAILED``/``REQUIRED``) → influence declaration (D76). No ledger effect at all; accepted
    while ``exposure_frozen``."""
    if rate_limits is not None:
        limits.consume(
            tx,
            [
                rate_limits.limit(
                    "forecast_revision.user_market_hour", f"forecast_revision:user-market-h:{user_id}:{market_id}"
                )
            ],
        )
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)
    t = require_open(tx, m)
    require_role_allowed(m, policy(tx, m.community_id, m.policy_version), user_id)
    exclusions.require_not_excluded(tx, market_id, user_id)  # PF-02: zero-stake forecasts and revisions too
    held = position(tx, market_id, user_id)
    first = held is None and not has_forecast(tx, market_id, user_id)
    if first and probability is None:
        raise validation_failed(
            [{"pointer": "/probability", "code": "REQUIRED", "message": "a first zero-stake forecast needs a value"}]
        )
    require_declaration(tx, market_id, user_id, declaration)
    seq = next_seq(tx, m, t)
    pseud = pseudonyms.assign(
        tx, k_member=ctx.k_member, market_id=market_id, community_id=m.community_id, user_id=user_id, t=t
    )
    zero_stake = held is None
    revision_id = uuid7()
    tx.execute(
        """INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability, stake_free)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (revision_id, market_id, m.community_id, user_id, seq, t, probability, zero_stake),
    )
    receipt = leaf_and_receipt(
        tx,
        ctx,
        m,
        user_id=user_id,
        kind="FORECAST_REVISION",
        source_id=revision_id,
        seq=seq,
        side=None,
        stake=None,
        probability=probability,
        t=t,
        pmid=pseud.pmid,
    )
    return ForecastOut(market_id, revision_id, probability, t, zero_stake, receipt)


def forecast_response(out: ForecastOut) -> dict[str, Any]:
    """``ForecastRevised`` (own data only)."""
    return {
        "market_id": str(out.market_id),
        "probability": out.probability,
        "accepted_at": fmt(out.t),
        "receipt": out.receipt,
        "zero_stake": out.zero_stake,
    }


# --- D73: forecast scores in the settlement transaction ---------------------------------------------------------------


def record_scores(tx: Tx, m: Market, *, settlement_id: UUID, outcome: str, t: datetime) -> int:
    """Write one ``forecast_score`` per eligible forecaster (reputation §2.3, §2.9; D36: the subject is never scored;
    no rows for an unscored settlement kind or an ``INVALID``/``CANCELLED`` outcome; a withdrawn qualifying revision
    scores nothing) and return how many were written. The qualifying revision is the member's last with
    ``t < cutoff`` (close, or the event time if set); stakes never enter the score (REP-P2), only whether a
    prediction preceded the cutoff (``stake_free``, REP-I7). Idempotent per ``(market_id, user_id)``: a repeated call
    writes nothing new."""
    row = tx.execute(
        "SELECT settlement_kind, event_time, market_id FROM settlement WHERE id = %s", (settlement_id,)
    ).fetchone()
    if row is None or UUID(str(row[2])) != m.id:
        raise InternalError(f"settlement {settlement_id} is not a settlement of market {m.id}")
    revisions = [
        scoring_inputs.Revision(UUID(str(r[0])), UUID(str(r[1])), int(r[2]), r[3], None if r[4] is None else int(r[4]))
        for r in tx.execute(
            "SELECT id, user_id, seq, t, probability FROM forecast_revision WHERE market_id = %s ORDER BY seq",
            (m.id,),
        ).fetchall()
    ]
    predictions = [
        scoring_inputs.PredictionFact(UUID(str(r[0])), r[1])
        for r in tx.execute("SELECT user_id, t FROM prediction WHERE market_id = %s", (m.id,)).fetchall()
    ]
    inputs = scoring_inputs.score_inputs(
        settlement_kind=str(row[0]),
        outcome=outcome,
        close_at=m.close_at,
        event_time=row[1],
        settled_at=t,
        names_hidden=m.names_hidden,
        subject_id=m.subject_id,
        revisions=revisions,
        predictions=predictions,
    )
    written = 0
    for s in inputs:
        cur = tx.execute(
            """INSERT INTO forecast_score (market_id, community_id, user_id, settlement_id, forecast_revision_id,
                                           probability, outcome_yes, brier_e4, names_hidden, settled_at, season,
                                           stake_free)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (market_id, user_id) DO NOTHING""",
            (
                m.id,
                m.community_id,
                s.user_id,
                settlement_id,
                s.forecast_revision_id,
                s.probability,
                s.outcome_yes,
                s.brier_e4,
                s.names_hidden,
                s.settled_at,
                s.season,
                s.stake_free,
            ),
        )
        written += cur.rowcount
    return written
