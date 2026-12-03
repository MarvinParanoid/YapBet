"""M1.8 S0 — the stranded-escrow corrections for markets (D114; M1.8 contracts §3, §8): a ``CLOSED`` market without a
proposal voids at ``resolve_by + 144 h`` (M10); the closure cascade (CC) voids every funded state; the time engine is
clock-driven, replays after a worker outage in one pass, is idempotent under repeated and duplicate runs, waits for a
``settlement_frozen`` lift and then settles **unchanged**, and the paged worker never lets frozen rows starve others.

Expected amounts are computed in the tests from independent figures (the stakes), never from production code; the
commitments are recomputed with ``yapbet_canonical`` (``tests/markets/s0_support.py``).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from tests.markets.s0_support import (
    YAP,
    advance_to,
    cast,
    close_market,
    due,
    entries,
    freeze_settlement,
    lift_settlement,
    make_market,
    place,
    refresh,
    settlement,
    status,
    verify_settled,
)
from tests.markets.world import World
from yapbet.markets import jobs as market_jobs
from yapbet.markets.core import FALLBACK_AFTER_RESOLVE_BY, VOID_AFTER_RESOLVE_BY

pytestmark = pytest.mark.db


def postings(w: World, mid: Any) -> list[tuple[str, dict[str, int]]]:
    return w.postings(market_id=mid)


def test_constants_are_the_specified_grace_periods() -> None:
    """State machines M9/M10: the fallback proposer from ``resolve_by + 72 h``, the void at ``resolve_by + 144 h``."""
    assert timedelta(hours=72) == FALLBACK_AFTER_RESOLVE_BY and timedelta(hours=144) == VOID_AFTER_RESOLVE_BY


def test_closed_market_exposes_its_time_exit_and_voids_at_resolve_by_plus_144h(world: World) -> None:
    """The funds-retention defect: the published code cleared ``next_due_at`` at closure, so an absent resolver kept
    every stake in escrow forever. Now the market is due at exactly ``resolve_by + 144 h``: not a microsecond earlier,
    refunded exactly at it, never twice."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    closed = close_market(w, m)
    assert due(w, m) == m.resolve_by + timedelta(hours=144) == closed.void_at  # never NULL (D114)
    advance_to(w, closed.void_at, -5)  # just before the deadline: nothing is due
    assert w.run_worker() == 0 and status(w, m) == "CLOSED" and w.scalar("SELECT count(*) FROM settlement") == 0
    advance_to(w, closed.void_at, 1)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    # independent figures: both stakes come back, nobody wins, nothing is scored
    assert postings(w, m.id)[-1] == ("REFUND", {"escrow": -50 * YAP, "Bob": 30 * YAP, "Carol": 20 * YAP})
    assert (
        w.balance(c.bob) == w.balance(c.carol) == 100 * YAP
        and w.scalar("SELECT balance FROM ledger_account WHERE market_id = %s AND kind = 'MARKET_ESCROW'", m.id) == 0
    )
    row = settlement(w, m)
    assert (row["kind"], row["reason"], row["outcome"], row["void_cause"], row["scored"]) == (
        "EVENT_VOID", "CANCELLED", "CANCELLED", "RESOLVER_UNAVAILABLE", False,
    )  # fmt: skip
    assert w.scalar("SELECT count(*) FROM forecast_score WHERE market_id = %s", m.id) == 0
    verify_settled(
        w, m, outcome="CANCELLED", void_cause="RESOLVER_UNAVAILABLE", amounts={"Bob": 30 * YAP, "Carol": 20 * YAP}
    )
    assert w.run_worker() == 0 and len(postings(w, m.id)) == 3  # repeated runs change nothing
    assert w.scalar("SELECT next_due_at FROM market WHERE id = %s", m.id) is None


def test_the_proposal_is_refused_at_the_void_instant_even_while_the_void_waits_for_a_freeze(world: World) -> None:
    """M10 wins at ``void_at`` (TIME-3): a late proposal gets ``INVALID_STATE`` — also when ``settlement_frozen`` makes
    the void wait and the market is still ``CLOSED`` (D114; contracts §3.4)."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 10 * YAP)
    closed = close_market(w, m)
    body = {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "Too late."}]}
    advance_to(w, closed.void_at, -10)
    freeze_settlement(w)
    advance_to(w, closed.void_at, 1)
    late = c.alice.post(f"/api/v1/markets/{m.id}/resolution", body)
    assert late.status_code == 409 and late.json()["code"] == "INVALID_STATE", late.text
    assert status(w, m) == "CLOSED" and w.scalar("SELECT count(*) FROM resolution") == 0
    lift_settlement(w)
    assert c.alice.post(f"/api/v1/markets/{m.id}/resolution", body).status_code == 409  # now void (advance ran first)
    assert status(w, m) == "SETTLED" and w.balance(c.bob) == 100 * YAP


def test_worker_outage_replays_open_closed_void_in_one_pass_with_the_lock_order(world: World) -> None:
    """The worker was down from before ``close_at`` to after ``void_at``: one pass closes and voids (accounts locked
    before the log head: the strict tracker of ``World.tx``/``run_worker`` would raise); one settlement, one refund."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "NO", 7 * YAP)
    place(m, c.carol, "YES", 3 * YAP)
    advance_to(w, m.resolve_by + timedelta(hours=144), 60)
    assert status(w, m) == "OPEN"  # nobody advanced it
    assert w.run_worker() == 1
    assert status(w, m) == "SETTLED"
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", c.cid)]
    assert types[-2:] == ["MARKET_CLOSED", "MARKET_SETTLED"]
    assert [k for k, _ in postings(w, m.id)] == ["STAKE", "STAKE", "REFUND"]
    verify_settled(
        w, m, outcome="CANCELLED", void_cause="RESOLVER_UNAVAILABLE", amounts={"Bob": 7 * YAP, "Carol": 3 * YAP}
    )
    assert w.run_worker() == 0 and w.scalar("SELECT count(*) FROM settlement") == 1


def test_names_hidden_market_voids_with_padded_commitments_and_own_exact_refunds(world: World) -> None:
    """Both visibilities (PRV-S1/S2): ``MARKET_SETTLED`` carries no line, the padded C5 and the salted totals; every
    member still gets exactly their stake back, and can prove their own line."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, visibility="NAMES_HIDDEN")
    place(m, c.bob, "YES", 12 * YAP)
    place(m, c.carol, "NO", 8 * YAP)
    place(m, c.dave, "NO", 5 * YAP)
    closed = close_market(w, m)
    advance_to(w, closed.void_at, 1)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    assert postings(w, m.id)[-1] == (
        "REFUND",
        {"escrow": -25 * YAP, "Bob": 12 * YAP, "Carol": 8 * YAP, "Dave": 5 * YAP},
    )
    payload = entries(w, c.cid)["MARKET_SETTLED"][-1]
    assert payload["lines"] == [] and payload["checkpoint"] is None  # lines are never published (D63)
    assert payload["settlement"]["totals_commitment"] is not None and payload["settlement"]["total"] is None
    assert (
        payload["resolution"]["void_cause"] == "RESOLVER_UNAVAILABLE"
        and payload["resolution"]["proposal_entry"] is None
    )
    assert [w.balance(x) for x in (c.bob, c.carol, c.dave)] == [100 * YAP] * 3
    mine = c.bob.get(f"/api/v1/markets/{m.id}/settlement").json()["data"]
    assert mine["summary"]["kind"] == "EVENT_VOID" and mine["my_line"]["net"] == "0"  # the stake came back, no more
    assert c.erin.get(f"/api/v1/markets/{m.id}/settlement").json()["data"]["my_line"] is None  # no position


def test_frozen_void_waits_and_then_settles_identically_to_an_unfrozen_run(world: World) -> None:
    """``settlement_frozen`` holds M10 (the market stays ``CLOSED`` and due, nothing moves); after the lift one worker
    cycle produces exactly the refund an unfrozen run produces — same postings, same commitments, once."""
    w = world
    c = cast(w)
    frozen_m = make_market(w, c.alice, c.cid)
    twin = make_market(w, c.alice, c.cid)  # the unfrozen control, identical stakes
    for m in (frozen_m, twin):
        place(m, c.bob, "YES", 4 * YAP)
        place(m, c.carol, "NO", 6 * YAP)
    closed = close_market(w, frozen_m)
    close_market(w, twin)
    advance_to(w, closed.void_at, -3)
    freeze_settlement(w)
    advance_to(w, closed.void_at, 3)
    for _ in range(3):  # repeated cycles while frozen: still nothing
        w.run_worker()
    assert status(w, frozen_m) == status(w, twin) == "CLOSED"
    assert due(w, frozen_m) < w.now() and w.scalar("SELECT count(*) FROM settlement") == 0
    lift_settlement(w)
    w.run_worker()
    assert status(w, frozen_m) == status(w, twin) == "SETTLED"
    assert (
        postings(w, frozen_m.id)[-1]
        == postings(w, twin.id)[-1]
        == (
            "REFUND",
            {"escrow": -10 * YAP, "Bob": 4 * YAP, "Carol": 6 * YAP},
        )
    )
    for m in (frozen_m, twin):
        verify_settled(
            w, m, outcome="CANCELLED", void_cause="RESOLVER_UNAVAILABLE", amounts={"Bob": 4 * YAP, "Carol": 6 * YAP}
        )
    assert w.run_worker() == 0 and len([p for p in postings(w, frozen_m.id) if p[0] == "REFUND"]) == 1


def test_a_crash_at_the_settlement_failpoint_leaves_nothing_and_the_retry_settles_once(world: World) -> None:
    """T-CRASH in process: the failpoint after the settlement rows raises; the transaction rolls back completely (no
    posting, no settlement, no status change, no log entry); the next run settles exactly once."""
    from yapbet import failpoints  # noqa: PLC0415

    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 5 * YAP)
    closed = close_market(w, m)
    advance_to(w, closed.void_at, 1)
    before = (w.scalar("SELECT count(*) FROM posting"), w.scalar("SELECT count(*) FROM log_entry"))
    failpoints.configure("market.settle.after_settlement=raise", enabled=True)
    try:
        with pytest.raises(failpoints.FailpointError):  # the worker process would die here (kill in the real test)
            w.run_worker()
    finally:
        failpoints.configure("", enabled=True)
    assert status(w, m) == "CLOSED" and w.scalar("SELECT count(*) FROM settlement") == 0
    assert (w.scalar("SELECT count(*) FROM posting"), w.scalar("SELECT count(*) FROM log_entry")) == before
    assert w.run_worker() == 1 and w.run_worker() == 0
    assert w.balance(c.bob) == 100 * YAP and w.scalar("SELECT count(*) FROM settlement") == 1


def test_frozen_rows_never_starve_a_releasing_transition_behind_them(world: World) -> None:
    """D114 paging: three due-but-frozen voids come first in ``(next_due_at, id)`` order; with a page size of two the old
    unpaged ``LIMIT`` would never reach the market that merely has to close. The keyset pages do."""
    w = world
    c = cast(w)
    stuck = [make_market(w, c.alice, c.cid) for _ in range(3)]
    for m in stuck:
        place(m, c.bob, "YES", YAP)
    later = make_market(w, c.alice, c.cid, close_in=9 * 86400)  # closes after the others' void_at
    closed = [close_market(w, m) for m in stuck]
    freeze_settlement(w)
    advance_to(w, max(x.void_at for x in closed), 5)
    advance_to(w, later.close_at, 5)
    changed = market_jobs.run_once(w.pool, w.ctx, strict_lock_order=True, limit=2)
    assert changed == 1 and status(w, later) == "CLOSED"  # the closing transition ran behind three frozen rows
    assert [status(w, m) for m in stuck] == ["CLOSED"] * 3
    lift_settlement(w)
    assert market_jobs.run_once(w.pool, w.ctx, strict_lock_order=True, limit=2) == 3
    assert [status(w, m) for m in stuck] == ["SETTLED"] * 3 and w.balance(c.bob) == 100 * YAP


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_community_closure_voids_every_funded_state_one_item_per_transaction(world: World, visibility: str) -> None:
    """CC: ``community.closed_at`` set (staff closure is stream B's; the cascade is the time engine's): every funded,
    non-terminal market is voided ``COMMUNITY_CLOSED`` with exact refunds — also ``OPEN`` and ``PROPOSED`` ones — one
    transaction each, replayed idempotently; the pending-consent market is rejected."""
    w = world
    c = cast(w)
    opened = make_market(w, c.alice, c.cid, visibility=visibility, close_in=30 * 86400)
    place(opened, c.bob, "YES", 9 * YAP)
    proposed = make_market(w, c.alice, c.cid, visibility=visibility)
    place(proposed, c.bob, "NO", 4 * YAP)
    place(proposed, c.carol, "YES", 2 * YAP)
    close_market(w, proposed)
    assert (
        c.alice.post(
            f"/api/v1/markets/{proposed.id}/resolution",
            {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "Announced."}]},
        ).status_code
        == 201
    )
    w.advance_clock(5)
    freeze_settlement(w)
    with w.owner.transaction():  # the closure itself (stream B) is one short owner-side change here
        w.owner.execute("UPDATE yapbet.community SET closed_at = yb_now() WHERE id = %s", (c.cid,))
    w.run_worker()
    assert [status(w, opened), status(w, proposed)] == ["OPEN", "PROPOSED"]  # frozen: waiting, nothing moved
    lift_settlement(w)
    assert w.run_worker() == 2
    assert [status(w, opened), status(w, proposed)] == ["SETTLED", "SETTLED"]
    assert w.balance(c.bob) == 100 * YAP and w.balance(c.carol) == 100 * YAP
    for m, wanted in ((opened, {"Bob": 9 * YAP}), (proposed, {"Bob": 4 * YAP, "Carol": 2 * YAP})):
        assert settlement(w, m)["void_cause"] == "COMMUNITY_CLOSED" and settlement(w, m)["kind"] == "EVENT_VOID"
        if visibility == "OPEN":
            verify_settled(w, m, outcome="CANCELLED", void_cause="COMMUNITY_CLOSED", amounts=wanted)
    assert w.run_worker() == 0 and w.scalar("SELECT count(*) FROM settlement") == 2
    assert refresh(w, opened).status == "SETTLED"


def test_closure_rejects_a_market_still_waiting_for_the_subjects_consent(world: World) -> None:
    """CC for ``PENDING_CONSENT``: no stake is possible and nothing was logged, so the market is rejected (no void, no
    settlement, no log entry), idempotently; its ``next_due_at`` was the consent deadline all along (D114)."""
    from tests.markets.a_support import subject_market  # noqa: PLC0415

    w = world
    c = cast(w)
    pending = subject_market(w, c.cid, c.alice, c.bob)
    assert w.scalar("SELECT next_due_at FROM market WHERE id = %s", pending["market_id"]) == w.scalar(
        "SELECT consent_deadline FROM market WHERE id = %s", pending["market_id"]
    )
    log_before = w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid)
    with w.owner.transaction():
        w.owner.execute("UPDATE yapbet.community SET closed_at = yb_now() WHERE id = %s", (c.cid,))
    assert w.run_worker() == 1
    assert w.scalar("SELECT status FROM market WHERE id = %s", pending["market_id"]) == "REJECTED"
    assert w.scalar("SELECT count(*) FROM settlement") == 0
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid) == log_before
    assert w.run_worker() == 0


def test_duplicate_workers_settle_each_due_market_exactly_once(world: World) -> None:
    """T-CRASH-05 / T-CONC-04 in process: two workers on the same due markets at the same time (``SKIP LOCKED`` + the
    unique settlement row): every market is voided once and every stake comes back once."""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    w = world
    c = cast(w)
    markets = [make_market(w, c.alice, c.cid) for _ in range(4)]
    for m in markets:
        place(m, c.bob, "YES", 2 * YAP)
        place(m, c.carol, "NO", 3 * YAP)
    closed = [close_market(w, m) for m in markets]
    advance_to(w, max(x.void_at for x in closed), 2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(lambda _: w.run_worker(), range(2)))
    assert sum(counts) == 4  # each market changed once, by exactly one of the two workers
    assert w.scalar("SELECT count(*) FROM settlement") == 4
    assert [len([p for p in postings(w, m.id) if p[0] == "REFUND"]) for m in markets] == [1] * 4
    assert w.balance(c.bob) == w.balance(c.carol) == 100 * YAP


def test_names_hidden_outage_replays_close_and_void_in_one_pass(world: World) -> None:
    """The same outage for a names-hidden market: closing publishes the final aggregate batch and the void follows in the
    same pass; the lock order (accounts before the log head) and the padded commitments hold, the refunds are exact."""
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, visibility="NAMES_HIDDEN")
    place(m, c.bob, "YES", 6 * YAP)
    place(m, c.carol, "NO", 4 * YAP)
    advance_to(w, m.resolve_by + timedelta(hours=144), 60)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", c.cid)]
    assert types[-2:] == ["MARKET_CLOSED", "MARKET_SETTLED"]
    assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -10 * YAP, "Bob": 6 * YAP, "Carol": 4 * YAP})
    assert w.scalar("SELECT count(*) FROM settlement") == 1 and w.run_worker() == 0
