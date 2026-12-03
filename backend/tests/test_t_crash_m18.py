"""T-CRASH, kill-and-restart variants of the M1.8 settling paths (M1.8 integration contracts §5.2, §10.1 stream D): the real
``yapbet-worker`` process is killed with SIGKILL at the failpoint between the posting and the status of the settlement
(``market.settle.after_settlement``, ``market.vote.before_settle``, ``challenge.settle.after_settlement``) while M10, M15, CC
and H15 items are due. A kill leaves **nothing** (no posting, no settlement row, no status change, no log entry, no
receipt); the restarted worker then ends every item in **exactly one** terminal posting with the independent figures, and a
duplicate worker run afterwards changes nothing. Expected amounts are computed here from the stakes, never from production."""

from __future__ import annotations

import signal
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from tests.challenges.b8_support import STATES, close_community
from tests.challenges.support import pair
from tests.markets.a18_support import dispute, propose, vote
from tests.markets.s0_support import YAP, cast, close_market, make_market, place
from tests.markets.world import World, make_world
from tests.support import procs
from tests.support.testdb import TestDatabase

pytestmark = [pytest.mark.db, pytest.mark.slow]

FAST_WORKER = {
    "YAPBET_WORKER_POLL_SECONDS": "0.1",
    "YAPBET_WORKER_HEARTBEAT_SECONDS": "0.2",
    "YAPBET_OUTBOX_POLL_SECONDS": "0.1",
    "YAPBET_JOB_LEASE_SECONDS": "2",
    "YAPBET_OUTBOX_LEASE_SECONDS": "2",
}
A_M = (1_000_000 * 250_000) // 600_000  # independent: floor(a·F/c) = 416 666 (CH-E02)
assert A_M == 416_666


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


@pytest.fixture
def started() -> Iterator[list[procs.Proc]]:
    running: list[procs.Proc] = []
    yield running
    for p in running:
        procs.stop(p)


@dataclass
class Item:
    """A due item and what every member must hold in the end (independent figures)."""

    kind: str  # market | challenge
    ident: UUID
    expected: dict[UUID, int]  # net change of each member's balance caused by this item's settlement
    path: str


def _market(w: World, ident: Any) -> str:
    return str(w.scalar("SELECT status FROM market WHERE id = %s", ident))


def build_m10() -> Callable[[World], Item]:
    def build(w: World) -> Item:
        c = cast(w)
        m = make_market(w, c.alice, c.cid)
        place(m, c.bob, "YES", 30 * YAP)
        place(m, c.carol, "NO", 20 * YAP)
        return Item("market", m.id, {c.bob.user_id: 30 * YAP, c.carol.user_id: 20 * YAP}, "M10")

    return build


def build_m15() -> Callable[[World], Item]:
    def build(w: World) -> Item:
        c = cast(w)
        m = make_market(w, c.alice, c.cid)
        place(m, c.bob, "YES", 30 * YAP)
        place(m, c.carol, "NO", 20 * YAP)
        m = close_market(w, m)
        assert propose(c.alice, m, "NO").status_code == 201
        assert dispute(c.bob, m).status_code == 201  # no reviewer: the vote opens (Dave, Erin, Frank)
        assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
        for who, choice in ((c.dave, "YES"), (c.erin, "YES"), (c.frank, "NO")):
            assert vote(who, m, choice).status_code == 201
        # strict plurality YES (2 : 1): Bob's YES 30 wins the whole 50
        return Item("market", m.id, {c.bob.user_id: 50 * YAP, c.carol.user_id: 0}, "M15")

    return build


def build_cc_market() -> Callable[[World], Item]:
    def build(w: World) -> Item:
        c = cast(w)
        m = make_market(w, c.alice, c.cid)
        place(m, c.bob, "YES", 12 * YAP)
        place(m, c.carol, "NO", 8 * YAP)
        close_community(w, c.cid)
        return Item("market", m.id, {c.bob.user_id: 12 * YAP, c.carol.user_id: 8 * YAP}, "CC")

    return build


def build_cc_challenge() -> Callable[[World], Item]:
    def build(w: World) -> Item:
        p = pair(w)
        chid = STATES["ACCEPTED"][0](w, p)
        close_community(w, p.cid)
        return Item("challenge", UUID(chid), {p.proposer.user_id: A_M, p.opponent.user_id: 250_000}, "CC")

    return build


def build_h15() -> Callable[[World], Item]:
    def build(w: World) -> Item:
        p = pair(w)
        chid = STATES["DISPUTED_NO_DECIDER"][0](w, p)
        return Item("challenge", UUID(chid), {p.proposer.user_id: A_M, p.opponent.user_id: 250_000}, "H15")

    return build


PATHS = {
    "M10": (build_m10, "market.settle.after_settlement"),
    "M15": (build_m15, "market.vote.before_settle"),
    "CC-market": (build_cc_market, "market.settle.after_settlement"),
    "CC-challenge": (build_cc_challenge, "challenge.settle.after_settlement"),
    "H15": (build_h15, "challenge.settle.after_settlement"),
}


def snapshot(w: World, items: list[Item]) -> dict[str, Any]:
    """Everything a settlement writes, for the items and globally: a kill must leave all of it unchanged."""
    return {
        "status": [w.scalar(f"SELECT status FROM {i.kind} WHERE id = %s", i.ident) for i in items],
        "postings": w.scalar("SELECT count(*) FROM posting"),
        "entries": w.scalar("SELECT count(*) FROM entry"),
        "settlements": w.scalar("SELECT count(*) FROM settlement"),
        "lines": w.scalar("SELECT count(*) FROM settlement_line"),
        "log": w.scalar("SELECT count(*) FROM log_entry"),
        "receipts": w.scalar("SELECT count(*) FROM receipt"),
        "balances": w.rows("SELECT id, balance FROM ledger_account ORDER BY id"),
    }


def terminal_postings(w: World, item: Item) -> list[tuple[Any, ...]]:
    col = "market_id" if item.kind == "market" else "challenge_id"
    return w.rows(f"SELECT kind FROM posting WHERE {col} = %s AND kind IN ('SETTLEMENT', 'REFUND')", item.ident)


def kill_worker(db: TestDatabase, logdir: Path, started: list[procs.Proc], failpoint: str, name: str) -> None:
    w = procs.spawn(
        "yapbet-worker",
        db.env(**FAST_WORKER, YAPBET_WORKER_ID=name, YAPBET_FAILPOINTS=f"{failpoint}=kill"),
        logdir / f"{name}.log",
    )
    started.append(w)
    assert w.popen.wait(timeout=30) == -signal.SIGKILL, w.logs()[-2000:]  # the power cut at the failpoint


def restart_until_done(w: World, db: TestDatabase, logdir: Path, started: list[procs.Proc], items: list[Item]) -> None:
    worker = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-restarted"), logdir / "r.log")
    started.append(worker)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:  # polling the database, no fixed sleep: the worker's own poll is 0.1 s
        if all(w.scalar(f"SELECT status FROM {i.kind} WHERE id = %s", i.ident) == "SETTLED" for i in items):
            break
        time.sleep(0.1)
    else:
        raise AssertionError(f"items not settled by the restarted worker:\n{worker.logs()[-3000:]}")
    assert worker.popen.poll() is None  # it survived: nothing crashed in the restart
    procs.stop(worker)


def assert_settled_once(w: World, items: list[Item], before: dict[UUID, int]) -> None:
    for item in items:
        assert len(terminal_postings(w, item)) == 1, (item.path, terminal_postings(w, item))  # exactly one
        col = "market_id" if item.kind == "market" else "challenge_id"
        assert w.scalar(f"SELECT count(*) FROM settlement WHERE {col} = %s", item.ident) == 1, item.path
        kind = "MARKET_ESCROW" if item.kind == "market" else "CHALLENGE_ESCROW"
        assert w.scalar(f"SELECT balance FROM ledger_account WHERE kind = '{kind}' AND {col} = %s", item.ident) == 0
        for user, delta in item.expected.items():
            got = int(w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", user))
            assert got == before[user] + delta, (item.path, user)
    w.assert_invariants()
    assert w.run_worker() == 0  # a duplicate run after the restart changes nothing
    assert all(len(terminal_postings(w, i)) == 1 for i in items)


def balances(w: World, items: list[Item]) -> dict[UUID, int]:
    users = {u for i in items for u in i.expected}
    return {
        u: int(w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", u)) for u in users
    }


@pytest.mark.parametrize("path", list(PATHS))
def test_a_sigkilled_worker_leaves_nothing_and_the_restart_settles_exactly_once(
    world: World, db: TestDatabase, logdir: Path, started: list[procs.Proc], path: str
) -> None:
    w = world
    build, failpoint = PATHS[path]
    item = build()(w)
    items = [item]
    w.advance_clock(40 * 86400)  # the item is due (M10, M15 end, H15 agreement deadline) or its community is closed
    before_balances = balances(w, items)
    snap = snapshot(w, items)
    assert snap["status"] != ["SETTLED"]
    kill_worker(db, logdir, started, failpoint, "w-killed")
    assert snapshot(w, items) == snap  # the transaction never committed: nothing at all
    assert terminal_postings(w, item) == []
    restart_until_done(w, db, logdir, started, items)
    assert_settled_once(w, items, before_balances)


def test_every_due_path_pending_at_once_survives_a_kill_per_failpoint(
    world: World, db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    """M10, M15, CC (market and challenge) and H15 are all due when the worker is killed; one kill per failpoint family,
    then one clean restart settles every item exactly once and conserves every yip."""
    w = world
    order = ("H15", "M10", "M15", "CC-challenge", "CC-market")  # the builders of H15 and M15 run the worker: CC last
    items = [PATHS[p][0]()(w) for p in order]
    w.advance_clock(40 * 86400)
    before_balances = balances(w, items)
    total_before = w.scalar("SELECT coalesce(sum(balance), 0) FROM ledger_account")
    m15 = items[order.index("M15")]
    for k, failpoint in enumerate(
        ("market.vote.before_settle", "market.settle.after_settlement", "challenge.settle.after_settlement")
    ):
        kill_worker(db, logdir, started, failpoint, f"w-killed-{k}")
        # items the killed worker reached before the failpoint may be settled (their own complete transactions); the one
        # it died in is not, and no item is ever half done: status, settlement row and terminal posting agree
        for i in items:
            settled = w.scalar(f"SELECT status FROM {i.kind} WHERE id = %s", i.ident) == "SETTLED"
            assert len(terminal_postings(w, i)) == (1 if settled else 0), (failpoint, i.path)
            col = "market_id" if i.kind == "market" else "challenge_id"
            assert w.scalar(f"SELECT count(*) FROM settlement WHERE {col} = %s", i.ident) == (1 if settled else 0)
        if k == 0:  # the first kill is in the tally of M15, which therefore is not settled
            assert w.scalar("SELECT status FROM market WHERE id = %s", m15.ident) != "SETTLED"
    assert any(
        w.scalar(f"SELECT status FROM {i.kind} WHERE id = %s", i.ident) != "SETTLED" for i in items
    )  # the kills cut real work
    restart_until_done(w, db, logdir, started, items)
    assert_settled_once(w, items, before_balances)
    assert w.scalar("SELECT coalesce(sum(balance), 0) FROM ledger_account") == total_before  # conservation
    assert len({i.ident for i in items}) == 5
