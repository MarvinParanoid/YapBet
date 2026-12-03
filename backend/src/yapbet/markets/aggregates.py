"""The ``hidden_aggregates`` batch of names-hidden markets (stream C of M1.6; M1.6 integration contracts §2.1, §5.1,
§7.2; privacy PRV-A2…A7, PRV-ZF2/ZF3, PRV-API3, D64): at every ``:00``/``:30`` UTC boundary and at close, computed from
the facts with ``t <`` the boundary (never from "now"), rounded (PRV-A4) and stored replace-by-key in
``market_published_aggregate`` (revision 0009 d), which holds only showable values. Views read the stored batch only
(PE-6); ``quotePrediction`` (stream B, ``PUBLISHED_BATCH``) reads the same row.

Publication design (what members can and cannot learn; residuals in :data:`RESIDUALS`):

* **cadence independent of hidden facts** — the job publishes a batch for *every* open names-hidden market at every
  boundary, whether or not anything happened, so the existence or time of a publication says nothing; ``as_of`` is the
  boundary, never a prediction time (TM-5), and ``computed_at`` is never shown;
* **thresholds** — pool figures only with ≥ 3 distinct *staking* predictors in the batch (PRV-A2, PRV-ZF2; a withheld
  batch carries no count at all); the community probability only when the pool figures are shown and ≥ 3 members
  (zero-stake forecasters included) have a current forecast (PRV-ZF3);
* **rounding** — YES share to 5 % (NO = 100 − YES), multipliers ``100 / share`` from the *rounded* share, probability
  to 5 %, pool total to 5 YAP below 100 YAP and to 10 YAP from 100 YAP, all half up on integers (PRV-A4, D74);
  predictor counts only as ranges ``3–4``/``5–9``/``10+`` (PRV-A5);
* **boundary exactness** (T-CONC-48) — the batch is computed under the market row lock, which every names-hidden
  write holds while it records its ``t`` (TIME-2: ``t = max(yb_now(), last_event_at)``): a write that recorded
  ``t < as_of`` has committed before the batch reads, and a write after the batch gets ``t ≥ now ≥ as_of``;
* **freeze** — the close batch (``final``) is never replaced, not by the job, not by a membership change, not by
  settlement (PRV-A6/A7); a batch never replaces a newer one (worker lag or a retry recomputes the same boundary from
  the same facts, so it is deterministic).
* **no influence declarations** (D76) — participant declarations never enter a batch (no count, share or flag).

:func:`publish_batch` is a **frozen signature** called by ``core.close`` (final batch at close) and by the worker job
(:func:`run_once`, wired by the integrator every 30 minutes).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.errors import InternalError, YapbetError
from yapbet.logging import log_event
from yapbet.resolution.common import Ctx, Executor, fmt, lock_community, policy, rational

if TYPE_CHECKING:
    from yapbet.markets.core import Market

logger = logging.getLogger(__name__)

BATCH = timedelta(minutes=30)
MIN_PREDICTORS = 3  # PRV-A2 / PRV-ZF2: distinct staking predictors
MIN_FORECASTERS = 3  # PRV-ZF3: distinct members with a current forecast (zero-stake included)
YAP = 1_000_000

# Residual risks of the publication design (documented, never claimed solved; privacy §9, D70, contracts §8).
RESIDUALS = (
    "Differencing two successive shown batches reveals the rounded net change of the YES share and pool total in that "
    "30-minute window; when exactly one member predicted in the window, members who know who was active then learn "
    "that member's side and a rounded stake (batching lowers the resolution, it does not remove the signal).",
    "Crossing the 3-predictor threshold (withheld -> shown) tells every member that the third distinct staker arrived "
    "in that window; the range boundaries 3-4 / 5-9 / 10+ do the same at 5 and 10.",
    "In a small community k-1 colluding members learn the k-th member's side and rounded stake from the shown "
    "figures; resolver/subject disclosure (PRV-API3) names one position by policy.",
    "Rounding hides small changes only: a single large stake can move the rounded share or pool total by itself.",
    "The final close batch and a participant's own payout line let that participant derive the exact winning-pool "
    "ratio (PRV-A8).",
    "Timing outside the application (database latency under load, network timing) is not normalised (PE-6).",
)


def boundary_at_or_before(t: datetime) -> datetime:
    """The latest ``:00``/``:30`` UTC boundary ``<= t``."""
    u = t.astimezone(UTC)
    return u.replace(minute=0 if u.minute < 30 else 30, second=0, microsecond=0)


def first_boundary_after(t: datetime) -> datetime:
    """The first ``:00``/``:30`` UTC boundary ``> t`` (the names-hidden creator-cancel bound, contracts §7.2)."""
    return boundary_at_or_before(t) + BATCH


# --- pure rounding (PRV-A4, integer arithmetic, half up) ----------------------------------------------------------


def round_half_up(num: int, den: int, step: int) -> int:
    """``num/den`` rounded to the nearest multiple of ``step``, ties up (all non-negative integers)."""
    if den <= 0 or num < 0 or step <= 0:
        raise ValueError("non-negative numerator, positive denominator and step")
    return ((2 * num + step * den) // (2 * step * den)) * step


def yes_share_pct(yes: int, total: int) -> int:
    return round_half_up(100 * yes, total, 5)


def pool_total_rounded(total: int) -> int:
    """5 YAP steps below 100 YAP, 10 YAP steps from 100 YAP (D74; the threshold applies to the exact total)."""
    return round_half_up(total, 1, 5 * YAP if total < 100 * YAP else 10 * YAP)


def probability_pct(total: int, count: int) -> int:
    return round_half_up(total, count, 5)


def predictor_range(n: int) -> str:
    if n < MIN_PREDICTORS:
        raise ValueError("a range exists only from 3 predictors")
    return "RANGE_3_4" if n <= 4 else "RANGE_5_9" if n <= 9 else "RANGE_10_PLUS"


@dataclass(frozen=True, slots=True)
class Facts:
    """The hidden facts a batch is computed from (never shown; only :class:`Batch` is stored)."""

    stakes: dict[UUID, tuple[str, int]]  # staking member -> (side, total stake) with t < as_of
    forecasts: dict[UUID, int]  # member -> current probability (latest revision with t < as_of, not withdrawn)


@dataclass(frozen=True, slots=True)
class Batch:
    shown: bool
    predictors: str | None
    yes_share_pct: int | None
    pool_total_rounded: int | None
    community_probability_pct: int | None


def compute(facts: Facts) -> Batch:
    """The showable batch of PRV-A2…A5 / PRV-ZF2…ZF3 from the facts (pure)."""
    if len(facts.stakes) < MIN_PREDICTORS:
        return Batch(False, None, None, None, None)
    yes = sum(s for side, s in facts.stakes.values() if side == "YES")
    total = sum(s for _, s in facts.stakes.values())
    prob = None
    if len(facts.forecasts) >= MIN_FORECASTERS:
        prob = probability_pct(sum(facts.forecasts.values()), len(facts.forecasts))
    return Batch(True, predictor_range(len(facts.stakes)), yes_share_pct(yes, total), pool_total_rounded(total), prob)


def read_facts(db: Executor, market_id: UUID, as_of: datetime) -> Facts:
    """Predictions and forecast revisions of the market with ``t < as_of``."""
    stakes: dict[UUID, tuple[str, int]] = {}
    for user, side, total in db.execute(
        """SELECT user_id, min(side::text), sum(stake) FROM prediction WHERE market_id = %s AND t < %s
            GROUP BY user_id""",
        (market_id, as_of),
    ).fetchall():
        stakes[UUID(str(user))] = (str(side), int(total))
    forecasts: dict[UUID, int] = {}
    for user, prob in db.execute(
        """SELECT DISTINCT ON (user_id) user_id, probability FROM forecast_revision
            WHERE market_id = %s AND t < %s ORDER BY user_id, seq DESC""",
        (market_id, as_of),
    ).fetchall():
        if prob is not None:
            forecasts[UUID(str(user))] = int(prob)
    return Facts(stakes, forecasts)


def publish_batch(tx: Tx, m: Market, *, as_of: datetime, final: bool) -> None:
    """Compute and store the batch of ``m`` as of the boundary ``as_of`` (``final`` from close through settlement:
    never recomputed afterwards, PRV-A6). Called under the market row lock (``core.close`` and :func:`run_once`).

    A stored final batch is never replaced; a batch never replaces one with a later ``as_of``."""
    if not m.names_hidden:
        raise InternalError(f"market {m.id}: hidden aggregates requested for an Open market")
    facts = read_facts(tx, m.id, as_of)
    b = compute(facts)
    pol = policy(tx, m.community_id, m.policy_version)
    resolver_pos = (m.resolver_id in facts.stakes) if pol.resolver_may_predict else None
    subject_pos = (m.subject_id in facts.stakes) if m.subject_id is not None and pol.subject_may_predict else None
    tx.execute(
        """INSERT INTO market_published_aggregate (market_id, as_of, final, shown, predictors, yes_share_pct,
                  pool_total_rounded, community_probability_pct, resolver_has_position, subject_has_position,
                  computed_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, yb_now())
           ON CONFLICT (market_id) DO UPDATE SET as_of = EXCLUDED.as_of, final = EXCLUDED.final,
                  shown = EXCLUDED.shown, predictors = EXCLUDED.predictors, yes_share_pct = EXCLUDED.yes_share_pct,
                  pool_total_rounded = EXCLUDED.pool_total_rounded,
                  community_probability_pct = EXCLUDED.community_probability_pct,
                  resolver_has_position = EXCLUDED.resolver_has_position,
                  subject_has_position = EXCLUDED.subject_has_position, computed_at = EXCLUDED.computed_at
            WHERE NOT market_published_aggregate.final AND market_published_aggregate.as_of <= EXCLUDED.as_of""",
        (
            m.id,
            as_of,
            final,
            b.shown,
            b.predictors,
            b.yes_share_pct,
            b.pool_total_rounded,
            b.community_probability_pct,
            resolver_pos,
            subject_pos,
        ),
    )


# --- the stored batch as the API shows it ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Published:
    aggregates: dict[str, Any]  # OpenAPI HiddenAggregates
    resolver_has_position: bool | None
    subject_has_position: bool | None


def published(db: Executor, m: Market, now: datetime) -> Published:
    """``HiddenAggregates`` from the stored batch only (PE-6). Before the first batch the market shows
    ``AggregatesWithheld`` as of the latest boundary (or ``close_at``); nothing hidden is read."""
    row = db.execute(
        """SELECT as_of, final, shown, predictors, yes_share_pct, pool_total_rounded, community_probability_pct,
                  resolver_has_position, subject_has_position
             FROM market_published_aggregate WHERE market_id = %s""",
        (m.id,),
    ).fetchone()
    if row is None:
        as_of = m.close_at if now >= m.close_at else boundary_at_or_before(now)
        return Published({"shown": False, "as_of": fmt(as_of), "final": False}, None, None)
    as_of, final, shown, predictors, yes, pool, prob, rpos, spos = row
    if not shown:
        agg: dict[str, Any] = {"shown": False, "as_of": fmt(as_of), "final": bool(final)}
    else:
        agg = {
            "shown": True,
            "predictors": predictors,
            "yes_share_pct": int(yes),
            "no_share_pct": 100 - int(yes),
            "yes_multiplier": rational(100, int(yes)) if int(yes) else None,
            "no_multiplier": rational(100, 100 - int(yes)) if int(yes) < 100 else None,
            "pool_total_rounded": str(int(pool)),
            "community_probability_pct": None if prob is None else int(prob),
            "as_of": fmt(as_of),
            "final": bool(final),
        }
    return Published(agg, None if rpos is None else bool(rpos), None if spos is None else bool(spos))


# --- the worker job (wired by the integrator: every 30 minutes) ------------------------------------------------------


def run_once(pool: ConnectionPool, ctx: Ctx, *, strict_lock_order: bool, limit: int = 200) -> int:
    """Publish the batch of the latest boundary for every open names-hidden market that does not have it yet.

    Candidates are chosen from public state only (visibility, status, the stored batch's boundary), never from
    predictions. Each market in its own transaction: community ``FOR SHARE``, the market ``FOR NO KEY UPDATE``
    (``core.lock_market``; waiting for in-flight writes, see the module doc), ``core.advance`` (a due close publishes
    the final batch through ``core.close``), then the boundary batch if the market is still open, opened before the
    boundary and the boundary precedes ``close_at``. Returns the number of boundary batches written."""
    from yapbet.markets import core  # noqa: PLC0415 - core imports this module lazily at its hook

    with pool.connection() as conn:
        now_row = conn.execute("SELECT yb_now()").fetchone()
        assert now_row is not None
        boundary = boundary_at_or_before(now_row[0])
        rows = conn.execute(
            """SELECT m.id FROM market m LEFT JOIN market_published_aggregate a ON a.market_id = m.id
                WHERE m.visibility = 'NAMES_HIDDEN' AND m.status = 'OPEN'
                  AND (a.market_id IS NULL OR (NOT a.final AND a.as_of < %s))
                ORDER BY m.id LIMIT %s""",
            (boundary, limit),
        ).fetchall()
        conn.rollback()
    written = 0
    for (market_id,) in rows:
        try:
            with translate_db_errors(), transaction(pool, strict_lock_order=strict_lock_order) as tx:
                m = core.get(tx, UUID(str(market_id)))
                if m is None:
                    continue
                lock_community(tx, m.community_id)
                m = core.advance(tx, ctx, core.lock_market(tx, m.id), frozen=core.Frozen.SKIP)
                if m.status == "OPEN" and m.opened_at is not None and m.opened_at < boundary < m.close_at:
                    publish_batch(tx, m, as_of=boundary, final=False)
                    written += 1
        except YapbetError as exc:
            log_event(logger, logging.ERROR, "hidden_aggregates.failed", code=exc.code)
    return written
