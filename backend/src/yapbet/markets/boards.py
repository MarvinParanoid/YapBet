"""Basic leaderboards (M1.9 A5; reputation.md §2, §4–§6; OpenAPI ``leaderboards``): read-only, computed on read from
the append-only facts (``settlement_line``, ``forecast_score``, ``correction``); no table, no migration.

* **Seasons** (D15): calendar quarters in UTC, ``YYYY-Qn``, from the quarter of the community's creation to the
  current one. ``CURRENT`` until the quarter ends, ``ENDED`` for the next 24 h, then ``FINALISED``.
* **Names-hidden markets** (D37, REP-H2/H3): their settlement lines, forecast scores and item corrections enter a
  board **only when the season is finalised**, and then only inside the member's season totals (never itemised).
  A live board therefore never changes because of a names-hidden settlement. (Computing on read instead of the
  stored ``season_board`` of §8.3 is a documented simplification; the residual risk REP-H5 is unchanged.)
* **Results**: ``net = Σ amount − Σ stake_total`` over the member's settlement lines of items settled in the season;
  ``items`` counts those lines; ``corrections`` are the operator corrections of the community and season shown
  separately (never part of ``net``). Ordered by ``net`` descending, equal ``net`` shares the rank (competition
  ranking), displayed by ``cmid``. Active members without an item are ``unlisted``.
* **Forecasting**: exact mean Brier ``Σ brier_e4 / (10 000·n)`` as a lowest-terms rational; status ``UNLISTED``
  (< 10 scored forecasts), ``PROVISIONAL`` (10–19), ``ESTABLISHED`` (≥ 20); tier by integer test; ``vs_group``
  (§2.8) for listed rows. Ordered by mean ascending, then ``n`` descending; equal mean and ``n`` share the rank.
* Only members whose membership is ``ACTIVE`` when the board is read appear; the caller must be an active member
  (``NotFound`` otherwise, before anything else).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any
from uuid import UUID

from yapbet.errors import NotFound
from yapbet.resolution.common import Executor, fmt, member_refs, visible_community

FINALISE_AFTER = timedelta(hours=24)
THRESHOLD_LISTED, THRESHOLD_ESTABLISHED = 10, 20


@dataclass(frozen=True, slots=True)
class SeasonSpan:
    year: int
    quarter: int

    @property
    def id(self) -> str:
        return f"{self.year}-Q{self.quarter}"

    @property
    def starts(self) -> datetime:
        return datetime(self.year, 3 * (self.quarter - 1) + 1, 1, tzinfo=UTC)

    @property
    def ends(self) -> datetime:
        year, month = (self.year + 1, 1) if self.quarter == 4 else (self.year, 3 * self.quarter + 1)
        return datetime(year, month, 1, tzinfo=UTC)

    def status(self, now: datetime) -> str:
        if now < self.ends:
            return "CURRENT"
        return "FINALISED" if now >= self.ends + FINALISE_AFTER else "ENDED"

    def view(self, now: datetime) -> dict[str, Any]:
        return {"season_id": self.id, "starts_at": fmt(self.starts), "ends_at": fmt(self.ends),
                "status": self.status(now)}  # fmt: skip

    def previous(self) -> SeasonSpan:
        return SeasonSpan(self.year - 1, 4) if self.quarter == 1 else SeasonSpan(self.year, self.quarter - 1)


def span_of(t: datetime) -> SeasonSpan:
    t = t.astimezone(UTC)
    return SeasonSpan(t.year, (t.month - 1) // 3 + 1)


def parse_season(text: str) -> SeasonSpan:
    year, _, q = text.partition("-Q")
    return SeasonSpan(int(year), int(q))


def _created(db: Executor, community_id: UUID) -> datetime:
    row = db.execute("SELECT created_at FROM community WHERE id = %s", (community_id,)).fetchone()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def list_seasons(db: Executor, community_id: UUID, user_id: UUID, *, limit: int, after: list[str] | None,
                 now: datetime) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``listSeasons``: newest first; the keyset position is the last season id of the page."""
    visible_community(db, community_id, user_id)
    first, current = span_of(_created(db, community_id)), span_of(now)
    cursor = current if after is None else parse_season(after[0]).previous()
    out: list[dict[str, Any]] = []
    while (cursor.year, cursor.quarter) >= (first.year, first.quarter) and len(out) < limit:
        out.append(cursor.view(now))
        cursor = cursor.previous()
    more = (cursor.year, cursor.quarter) >= (first.year, first.quarter)
    return out, [out[-1]["season_id"]] if more and out else None


def resolve_season(db: Executor, community_id: UUID, now: datetime, season: str | None) -> SeasonSpan:
    first, current = span_of(_created(db, community_id)), span_of(now)
    chosen = current if season is None else parse_season(season)
    key = (chosen.year, chosen.quarter)
    if not (first.year, first.quarter) <= key <= (current.year, current.quarter):
        raise NotFound("No such resource.")
    return chosen


def _active(db: Executor, community_id: UUID) -> set[UUID]:
    rows = db.execute("SELECT user_id FROM membership WHERE community_id = %s AND status = 'ACTIVE'",
                      (community_id,)).fetchall()  # fmt: skip
    return {UUID(str(r[0])) for r in rows}


def _rank[T](rows: list[T], key: Any) -> list[tuple[int, bool, T]]:
    """Competition ranking over ``rows`` already sorted by ``key``: ``(rank, shared, row)``."""
    out: list[tuple[int, bool, T]] = []
    for i, row in enumerate(rows):
        same_prev = i > 0 and key(rows[i - 1]) == key(row)
        rank = out[-1][0] if same_prev else i + 1
        out.append((rank, same_prev or (i + 1 < len(rows) and key(rows[i + 1]) == key(row)), row))
    return out


def results_board(db: Executor, k_member: bytes, community_id: UUID, user_id: UUID, now: datetime,
                  *, season: str | None) -> dict[str, Any]:  # fmt: skip
    visible_community(db, community_id, user_id)
    span = resolve_season(db, community_id, now, season)
    finalised = span.status(now) == "FINALISED"
    active = _active(db, community_id)
    lines = db.execute(
        """SELECT l.user_id, count(*), sum(l.amount), sum(l.stake_total)
             FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id
             LEFT JOIN market mk ON mk.id = s.market_id
            WHERE s.community_id = %s AND s.t >= %s AND s.t < %s
              AND (%s OR mk.visibility IS DISTINCT FROM 'NAMES_HIDDEN')
            GROUP BY l.user_id""",
        (community_id, span.starts, span.ends, finalised),
    ).fetchall()
    corr = {
        UUID(str(r[0])): int(r[1])
        for r in db.execute(
            """SELECT c.user_id, sum(c.amount) FROM correction c LEFT JOIN market mk ON mk.id = c.market_id
                WHERE c.community_id = %s AND c.t >= %s AND c.t < %s
                  AND (%s OR mk.visibility IS DISTINCT FROM 'NAMES_HIDDEN') GROUP BY c.user_id""",
            (community_id, span.starts, span.ends, finalised),
        ).fetchall()
    }
    figures = {
        UUID(str(r[0])): (int(r[1]), int(r[2]) - int(r[3]), int(r[3])) for r in lines if UUID(str(r[0])) in active
    }
    refs = member_refs(db, k_member, community_id, active, user_id)
    listed = sorted(figures.items(), key=lambda kv: (-kv[1][1], refs[kv[0]]["cmid"]))
    rows = [
        {
            "rank": rank,
            "shared_rank": shared,
            "member": refs[u],
            "figures": {"net": str(f[1]), "items": f[0], "staked": str(f[2]), "corrections": str(corr.get(u, 0))},
        }
        for rank, shared, (u, f) in _rank(listed, lambda kv: kv[1][1])
    ]
    unlisted = sorted((refs[u] for u in active if u not in figures), key=lambda r: str(r["cmid"]))
    return {"season": span.view(now), "finalised": finalised, "rows": rows, "unlisted": unlisted}


def _tier(total: int, n: int) -> str:
    if total < 1200 * n:
        return "SHARP"
    if total < 2000 * n:
        return "SOLID"
    if total < 2700 * n:
        return "COINFLIP"
    return "OFF_TARGET"


def _display(mean: Fraction) -> str:
    k = (1000 * mean.numerator * 2 + mean.denominator) // (2 * mean.denominator)  # floor(1000·B + 1/2), exact
    return f"{k // 1000}.{k % 1000:03d}"


def _rational(value: Fraction) -> dict[str, int]:
    return {"num": value.numerator, "den": value.denominator}


def forecasting_board(db: Executor, k_member: bytes, community_id: UUID, user_id: UUID, now: datetime,
                      *, season: str | None) -> dict[str, Any]:  # fmt: skip
    visible_community(db, community_id, user_id)
    span = resolve_season(db, community_id, now, season)
    finalised = span.status(now) == "FINALISED"
    active = _active(db, community_id)
    scores = db.execute(
        """SELECT market_id, user_id, brier_e4, stake_free FROM forecast_score
            WHERE community_id = %s AND season = %s AND (%s OR NOT names_hidden)""",
        (community_id, span.id, finalised),
    ).fetchall()
    per_market: dict[UUID, dict[UUID, int]] = {}
    mine: dict[UUID, list[tuple[int, bool]]] = {}
    for market, user, brier, free in scores:
        per_market.setdefault(UUID(str(market)), {})[UUID(str(user))] = int(brier)
        mine.setdefault(UUID(str(user)), []).append((int(brier), bool(free)))
    refs = member_refs(db, k_member, community_id, active, user_id)

    def vs_group(u: UUID) -> tuple[Fraction, int] | None:
        diffs = []
        for by_user in per_market.values():
            others = [b for v, b in by_user.items() if v != u]
            if u in by_user and len(others) >= 2:
                diffs.append(Fraction(sum(others), len(others)) - by_user[u])
        return (sum(diffs, Fraction(0)) / len(diffs) / 10000, len(diffs)) if diffs else None

    listed, unlisted = [], []
    for u in active:
        entries = mine.get(u, [])
        n, total = len(entries), sum(b for b, _ in entries)
        if n < THRESHOLD_LISTED:
            unlisted.append((u, n))
        else:
            listed.append((u, n, total, Fraction(total, 10000 * n), sum(1 for _, f in entries if f)))
    listed.sort(key=lambda r: (r[3], -r[1], refs[r[0]]["cmid"]))
    rows = []
    for rank, shared, (u, n, total, mean, free_n) in _rank(listed, lambda r: (r[3], r[1])):
        fig: dict[str, Any] = {
            "n": n,
            "status": "ESTABLISHED" if n >= THRESHOLD_ESTABLISHED else "PROVISIONAL",
            "stake_free_n": free_n,
            "mean": _rational(mean),
            "mean_display": _display(mean),
            "tier": _tier(total, n),
        }
        vs = vs_group(u)
        fig["vs_group"] = None if vs is None else {"num": vs[0].numerator, "den": vs[0].denominator}
        if vs is not None:
            fig["vs_group_n"] = vs[1]
        rows.append({"rank": rank, "shared_rank": shared, "member": refs[u], "figures": fig})
    unlisted.sort(key=lambda r: (-r[1], refs[r[0]]["cmid"]))
    return {
        "season": span.view(now),
        "finalised": finalised,
        "rows": rows,
        "unlisted": [{"member": refs[u], "n": n} for u, n in unlisted],
    }
