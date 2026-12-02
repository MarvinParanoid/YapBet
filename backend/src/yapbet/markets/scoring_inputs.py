"""Scoring inputs of the Forecasting board (reputation.md §2.1–§2.5, §2.9; D29, D36, D47, D64, D73) — **shared M1.6
primitive, frozen** (M1.6 integration contracts §5.4). Pure functions, no database: stream B reads the facts and
writes ``forecast_score`` rows in the settlement transaction from :func:`score_inputs`.

The record shape :class:`ScoreInput` matches the ``forecast_score`` columns (revision 0003 DDL): ``probability``,
``outcome_yes``, ``brier_e4 = (p − 100·o)²``, ``stake_free`` (Z3: no prediction with ``t < c``), ``season``
(``YYYY-Qn`` of ``settled_at`` in UTC) and the qualifying revision's id. Forecasting accuracy is kept apart from
financial returns (REP-P1, REP-P2): stakes never enter the computation, only the existence of a prediction before the
cutoff (for ``stake_free``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

SCORED_KINDS = frozenset({"WINNER", "ONE_SIDED_REFUND", "NO_STAKES"})


@dataclass(frozen=True, slots=True)
class Revision:
    """One ``forecast_revision`` fact: staked or zero-stake; ``probability`` ``None`` = withdrawn."""

    id: UUID
    user_id: UUID
    seq: int
    t: datetime
    probability: int | None


@dataclass(frozen=True, slots=True)
class PredictionFact:
    """The part of a ``prediction`` fact the score needs: who and when (never the stake)."""

    user_id: UUID
    t: datetime


@dataclass(frozen=True, slots=True)
class ScoreInput:
    """One ``forecast_score`` row to write (reputation §8.1)."""

    user_id: UUID
    forecast_revision_id: UUID
    probability: int
    outcome_yes: bool
    brier_e4: int
    stake_free: bool
    names_hidden: bool
    settled_at: datetime
    season: str


def cutoff(close_at: datetime, event_time: datetime | None) -> datetime:
    """``c = close_at`` without an event time, else ``min(close_at, event_time)`` (§2.3)."""
    return close_at if event_time is None else min(close_at, event_time)


def qualifying_revision(revisions: Iterable[Revision], user_id: UUID, c: datetime) -> Revision | None:
    """The member's revision with the greatest ``seq`` among those with ``t < c`` (exclusive, TIME-3), whatever its
    probability (a ``None`` qualifying revision means the forecast was withdrawn: nothing is scored)."""
    mine = [r for r in revisions if r.user_id == user_id and r.t < c]
    return max(mine, key=lambda r: r.seq) if mine else None


def stake_free(predictions: Iterable[PredictionFact], user_id: UUID, c: datetime) -> bool:
    """Z3: ``True`` iff the member has no prediction with ``t < c`` in the market (REP-I7 recomputes the same)."""
    return not any(p.user_id == user_id and p.t < c for p in predictions)


def brier_e4(probability: int, outcome_yes: bool) -> int:
    if not 1 <= probability <= 99:
        raise ValueError("probability must be 1..99")
    d = probability - (100 if outcome_yes else 0)
    return d * d


def season_of(settled_at: datetime) -> str:
    """``YYYY-Qn`` of ``settled_at`` in UTC (the ``forecast_score.season`` check)."""
    t = settled_at.astimezone(UTC)
    return f"{t.year}-Q{(t.month - 1) // 3 + 1}"


def score_inputs(
    *,
    settlement_kind: str,
    outcome: str,
    close_at: datetime,
    event_time: datetime | None,
    settled_at: datetime,
    names_hidden: bool,
    subject_id: UUID | None,
    revisions: Sequence[Revision],
    predictions: Sequence[PredictionFact],
) -> list[ScoreInput]:
    """Every scored forecast of one settled market (§2.1): nothing for an unscored settlement kind or a void
    outcome; per member the qualifying revision, skipped when ``None`` (withdrawn), skipped for the subject (D36).
    Deterministic order (by user id)."""
    if settlement_kind not in SCORED_KINDS or outcome not in ("YES", "NO"):
        return []
    c = cutoff(close_at, event_time)
    yes = outcome == "YES"
    out: list[ScoreInput] = []
    for user in sorted({r.user_id for r in revisions}, key=lambda u: u.bytes):
        if user == subject_id:
            continue
        q = qualifying_revision(revisions, user, c)
        if q is None or q.probability is None:
            continue
        out.append(
            ScoreInput(
                user_id=user,
                forecast_revision_id=q.id,
                probability=q.probability,
                outcome_yes=yes,
                brier_e4=brier_e4(q.probability, yes),
                stake_free=stake_free(predictions, user, c),
                names_hidden=names_hidden,
                settled_at=settled_at,
                season=season_of(settled_at),
            )
        )
    return out
