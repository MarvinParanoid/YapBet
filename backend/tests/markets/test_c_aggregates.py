"""Stream C (M1.6): the ``hidden_aggregates`` batch of names-hidden markets on real PostgreSQL 18 — rounding
(PRV-A4, D74), thresholds (PRV-A2, PRV-ZF2/ZF3), coarse counts (PRV-A5), boundaries and batching (PRV-A3, TM-5),
the final close batch (PRV-A6/A7) and the boundary race (T-PRV-03, T-PRV-09, T-CONC-48). Test clock only."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.markets.world import YAP, World
from tests.privacy import scenario as s
from yapbet.markets import aggregates as agg
from yapbet.markets import core, predictions

# --- pure rounding (PRV-A4) -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("yes", "total", "pct"),
    [(1, 3, 35), (1, 40, 5), (1, 41, 0), (39, 40, 100), (1, 2, 50), (13, 20, 65), (0, 7, 0), (7, 7, 100)],
)
def test_yes_share_rounds_half_up_to_5_percent(yes: int, total: int, pct: int) -> None:
    assert agg.yes_share_pct(yes, total) == pct


@pytest.mark.parametrize(
    ("total", "rounded"),
    [
        (2_499_999, 0),
        (2_500_000, 5 * YAP),
        (97_499_999, 95 * YAP),
        (97_500_000, 100 * YAP),  # below 100 YAP: 5-YAP steps (the result may reach 100)
        (99_999_999, 100 * YAP),
        (100_000_000, 100 * YAP),
        (104_999_999, 100 * YAP),  # from 100 YAP: 10-YAP steps
        (105_000_000, 110 * YAP),
        (1_234_000_000, 1230 * YAP),
    ],
)
def test_pool_total_rounds_to_5_yap_below_100_and_10_yap_from_100(total: int, rounded: int) -> None:
    assert agg.pool_total_rounded(total) == rounded


@pytest.mark.parametrize(("n", "rng"), [(3, "RANGE_3_4"), (4, "RANGE_3_4"), (5, "RANGE_5_9"), (9, "RANGE_5_9"),
                                        (10, "RANGE_10_PLUS"), (250, "RANGE_10_PLUS")])  # fmt: skip
def test_predictor_counts_are_coarse_ranges(n: int, rng: str) -> None:
    assert agg.predictor_range(n) == rng
    with pytest.raises(ValueError, match="3 predictors"):
        agg.predictor_range(2)


@given(st.integers(0, 10**12), st.integers(1, 10**12))
def test_rounded_share_is_a_5_step_within_half_a_step_of_the_exact_share(yes: int, extra: int) -> None:
    total = yes + extra
    pct = agg.yes_share_pct(yes, total)
    assert pct % 5 == 0 and 0 <= pct <= 100
    assert abs(Fraction(100 * yes, total) - pct) <= Fraction(5, 2)


@given(st.integers(0, 10**13))
def test_rounded_pool_is_a_valid_column_value_within_half_a_step(total: int) -> None:
    r = agg.pool_total_rounded(total)
    step = 5 * YAP if total < 100 * YAP else 10 * YAP
    assert r % step == 0 and abs(r - total) * 2 <= step
    assert r % 5_000_000 == 0 and (r < 100 * YAP or r % 10_000_000 == 0)  # the DDL check of 0009 d


def test_threshold_and_probability_rules_on_facts() -> None:
    """PRV-A2/ZF2/ZF3: pool figures need 3 stakers; zero-stake forecasters never count for them; the probability
    needs the pool figures and 3 current forecasts (forecasters included)."""
    u = [UUID(int=i) for i in range(1, 8)]
    two = agg.Facts({u[0]: ("YES", YAP), u[1]: ("NO", YAP)}, {u[i]: 50 for i in range(6)})
    assert agg.compute(two) == agg.Batch(False, None, None, None, None)
    three = agg.Facts({u[0]: ("YES", YAP), u[1]: ("NO", YAP), u[2]: ("YES", 2 * YAP)}, {u[0]: 70, u[3]: 30})
    assert agg.compute(three) == agg.Batch(True, "RANGE_3_4", 75, 5 * YAP, None)
    forecasts = agg.Facts(three.stakes, {u[0]: 70, u[3]: 30, u[4]: 61})
    assert agg.compute(forecasts).community_probability_pct == 55  # (70+30+61)/3 = 53.67 -> 55


def test_boundaries_are_half_hours_utc() -> None:
    t = datetime(2026, 12, 2, 10, 29, 59, 999999, tzinfo=UTC)
    assert agg.boundary_at_or_before(t) == datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    assert agg.boundary_at_or_before(t + timedelta(microseconds=1)) == datetime(2026, 12, 2, 10, 30, tzinfo=UTC)
    assert agg.first_boundary_after(datetime(2026, 12, 2, 10, 30, tzinfo=UTC)) == datetime(2026, 12, 2, 11, 0,
                                                                                            tzinfo=UTC)  # fmt: skip


# --- the batch on PostgreSQL -------------------------------------------------------------------------------------------


def _aggregates(member: Any, mid: UUID) -> dict[str, Any]:
    resp = member.get(f"/api/v1/markets/{mid}")
    assert resp.status_code == 200, resp.text
    return dict(resp.json()["data"]["aggregates"])


def _market(world: World, *, close_in: float = 6 * 3600) -> tuple[s.Cast, UUID]:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, close_in=close_in)
    return c, mid


@pytest.mark.db
def test_t_prv_03_withheld_below_3_stakers_whatever_the_forecasters(world: World) -> None:
    c, mid = _market(world)
    for who, side in ((c.x, "YES"), (c.z, "NO")):
        assert s.predict(who, mid, side, 3 * YAP, probability=60).status_code == 201
    for who in (c.y, c.plain, c.admin):
        assert s.forecast(who, mid, 30).status_code == 201  # three zero-stake forecasters: never toward the pool
    s.to_next_boundary(world)
    assert s.run_aggregates(world) == 1
    withheld = _aggregates(c.plain, mid)
    assert withheld["shown"] is False and set(withheld) == {"shown", "as_of", "final"}  # no count at all
    assert s.predict(c.v, mid, "YES", 4 * YAP).status_code == 201
    assert _aggregates(c.plain, mid) == withheld  # nothing changes before the next boundary (PRV-A3)
    s.to_next_boundary(world)
    assert s.run_aggregates(world) == 1
    shown = _aggregates(c.plain, mid)
    assert shown["shown"] is True and shown["predictors"] == "RANGE_3_4"
    assert shown["yes_share_pct"] == 70 and shown["no_share_pct"] == 30  # 7 of 10 YAP
    assert shown["pool_total_rounded"] == str(10 * YAP)
    assert shown["community_probability_pct"] == 40  # (60+60+30+30+30)/5 = 42 -> 40: forecasters count here


@pytest.mark.db
def test_t_prv_03_consecutive_reads_within_a_batch_are_identical_and_the_job_is_idempotent(world: World) -> None:
    c, mid = _market(world)
    for who, side in ((c.x, "YES"), (c.z, "NO"), (c.v, "YES")):
        assert s.predict(who, mid, side, 2 * YAP).status_code == 201
    s.to_next_boundary(world)
    assert s.run_aggregates(world) == 1
    first = [_aggregates(m, mid) for m in c.members()]
    assert all(a == first[0] for a in first)  # every member sees the same batch
    assert s.predict(c.x, mid, "YES", 30 * YAP).status_code == 201
    assert s.forecast(c.y, mid, 90).status_code == 201
    world.advance_clock(60)
    assert s.run_aggregates(world) == 0  # the boundary already has its batch
    assert [_aggregates(m, mid) for m in c.members()] == first
    as_of = datetime.fromisoformat(first[0]["as_of"].replace("Z", "+00:00"))
    assert as_of.minute in (0, 30) and as_of.second == 0 and as_of.microsecond == 0  # TM-5: a boundary
    s.to_next_boundary(world)
    assert s.run_aggregates(world) == 1
    assert _aggregates(c.plain, mid)["yes_share_pct"] == 95  # 34 of 36 YAP (94.4 -> 95)


@pytest.mark.db
def test_t_prv_09_multipliers_from_rounded_shares(world: World) -> None:
    c, mid = _market(world)
    for who, side, stake in ((c.x, "YES", 2 * YAP), (c.z, "NO", 2 * YAP), (c.v, "YES", 3 * YAP)):
        assert s.predict(who, mid, side, stake).status_code == 201  # exact share 5/7 = 71.4 % -> 70 %
    s.to_next_boundary(world)
    s.run_aggregates(world)
    a = _aggregates(c.plain, mid)
    assert a["yes_share_pct"] == 70
    assert a["yes_multiplier"] == {"num": 10, "den": 7} and a["no_multiplier"] == {"num": 10, "den": 3}
    assert Fraction(7, 5) != Fraction(10, 7)  # the exact multiplier 7/5 would have revealed the exact pool


@pytest.mark.db
def test_t_prv_09_close_batch_is_final_through_settlement_and_membership_changes(world: World) -> None:
    c, mid = _market(world, close_in=40 * 60)
    for who, side in ((c.x, "YES"), (c.z, "NO"), (c.v, "YES")):
        assert s.predict(who, mid, side, 2 * YAP).status_code == 201
    world.advance_clock(41 * 60)
    assert world.run_worker() >= 1
    final = _aggregates(c.plain, mid)
    with world.pool.connection() as conn:
        m = core.get(conn, mid)
    assert m is not None and final["final"] is True and final["as_of"] == s.iso(m.close_at)
    s.leave(c)  # membership changes never trigger a recomputation (PRV-A7)
    world.join(c.cid, world.member("late"))
    s.to_next_boundary(world)
    assert s.run_aggregates(world) == 0
    with world.tx() as tx:  # even a direct recomputation attempt cannot replace the final batch
        agg.publish_batch(tx, m, as_of=m.close_at + timedelta(hours=1), final=False)
    assert _aggregates(c.plain, mid) == final
    assert s.propose(c.resolver, mid, "YES").status_code in (200, 201)
    world.advance_clock(2 * 86400)
    world.run_worker()
    assert world.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
    assert _aggregates(c.plain, mid) == final
    settled = c.x.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert settled["aggregates"] == final and settled["my_line"]["staked"] == str(2 * YAP)


@pytest.mark.db
def test_publication_cadence_does_not_depend_on_activity(world: World) -> None:
    """Every open names-hidden market gets a batch at every boundary, with or without predictions, so the existence
    or time of a publication is no signal; the batch of a quiet market is withheld like any other."""
    c, busy = _market(world)
    quiet, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, close_in=6 * 3600)
    assert s.predict(c.x, busy, "YES", 2 * YAP).status_code == 201
    s.to_next_boundary(world)
    assert s.run_aggregates(world) == 2
    a, b = _aggregates(c.plain, busy), _aggregates(c.plain, quiet)
    assert a == b and a["shown"] is False
    rows = world.rows("SELECT as_of FROM market_published_aggregate WHERE market_id = ANY(%s)", [busy, quiet])
    assert len({r[0] for r in rows}) == 1


@pytest.mark.db
def test_t_conc_48_batch_includes_exactly_the_facts_before_the_boundary(world: World) -> None:
    """A prediction recorded at ``t <`` boundary whose transaction is still open when the job starts is included
    (the job waits for the market lock); a prediction after the job has ``t ≥`` boundary and is not."""
    c, mid = _market(world)
    for who, side in ((c.z, "NO"), (c.v, "YES")):
        assert s.predict(who, mid, side, 2 * YAP).status_code == 201
    now = world.now()
    boundary = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0) + timedelta(minutes=30)
    world.advance_clock((boundary - now).total_seconds() - 2)  # 2 s before the boundary
    placed, release, done = threading.Event(), threading.Event(), threading.Event()
    recorded: dict[str, Any] = {}

    def in_flight() -> None:
        with world.tx() as tx:
            out = predictions.place_prediction(
                tx, world.ctx, market_id=mid, user_id=c.x.user_id, side="YES", stake=3 * YAP, declaration="NO"
            )
            recorded["t"] = out.t
            placed.set()
            release.wait(10)
        done.set()

    worker = threading.Thread(target=in_flight)
    worker.start()
    assert placed.wait(10)
    assert recorded["t"] < boundary
    world.advance_clock(3)  # now past the boundary; the prediction's transaction is still open
    job: dict[str, int] = {}
    job_thread = threading.Thread(target=lambda: job.setdefault("n", s.run_aggregates(world)))
    job_thread.start()
    job_thread.join(0.5)
    assert job_thread.is_alive()  # waiting for the market lock held by the in-flight prediction
    release.set()
    worker.join(10)
    job_thread.join(10)
    assert done.is_set() and job["n"] == 1
    assert s.predict(c.y, mid, "NO", 5 * YAP).status_code == 201  # after the batch: t >= boundary
    a = _aggregates(c.plain, mid)
    assert a["as_of"] == s.iso(boundary) and a["shown"] is True
    assert a["yes_share_pct"] == 70 and a["pool_total_rounded"] == str(5 * YAP)  # 5 of 7 YAP; not y's 5 YAP
