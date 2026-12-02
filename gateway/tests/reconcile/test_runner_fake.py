"""``yapbet-gateway serve``'s loop (:class:`~yapbet_gateway.service.runner.GatewayRunner`) on the FAKE chain (C1, not
real-chain evidence; the real-chain run is ``tests/integration/test_m12_e2e.py``): the watcher records first and
stores the block hash with the cursor; a scheduled reconciliation runs at start; an event run waits until the
application has ingested up to the cursor, then passes; a node whose block at the cursor has another hash stops the
watcher (fail closed) while the other loops go on."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from tests.pgharness import GatewayTestDb
from tests.watcher.harness import FakeWorld, Stack, fake_stack
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.model import Block
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.reconcile import Reconciler, ReconcileSettings
from yapbet_gateway.service.engine import TickReport
from yapbet_gateway.service.runner import GatewayRunner
from yapbet_gateway.watcher import Watcher

pytestmark = pytest.mark.db


@pytest.fixture
def fake(gateway_db: GatewayTestDb, pin: YapChainPin) -> Iterator[tuple[Stack, FakeWorld]]:
    with fake_stack(gateway_db, pin) as sw:
        yield sw


class _NoService:
    """The service tick is B's (tested in tests/service); here only its place in the loop matters."""

    def __init__(self) -> None:
        self.ticks = 0

    def tick(self) -> TickReport:
        self.ticks += 1
        return TickReport()


class _OtherHashAt:
    """The fake chain, except that the block at ``height`` has another hash (a node that is not the recorded one)."""

    def __init__(self, inner: FakeChain, height: int) -> None:
        self.inner = inner
        self.height = height

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def block(self, height: int) -> Block | None:
        b = self.inner.block(height)
        return None if b is None else (replace(b, hash="00" * 32) if height == self.height else b)


def _runner(s: Stack, w: FakeWorld, adapter: Any = None) -> tuple[GatewayRunner, _NoService]:
    svc = _NoService()
    chain = adapter or w.chain
    settings = ReconcileSettings(ingest_wait_s=0)
    now = {"t": 0.0}

    def wall() -> int:
        return w.chain.last_block_time_ms

    runner = GatewayRunner(
        svc,  # type: ignore[arg-type]
        watcher=Watcher(s.gateway(), chain, funding_addresses=s.funding),
        scheduled=Reconciler(s.gateway(), chain, settings, wall_ms=wall),
        event=Reconciler(s.gateway(), chain, settings, wall_ms=wall),
        interval_s=600,
        monotonic=lambda: now["t"],
    )
    return runner, svc


def test_runner_records_then_reconciles_scheduled_and_event_runs(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    runner, svc = _runner(s, w)
    first = runner.step()  # nothing on chain yet: a scheduled run at start
    assert first.reconcile is not None and first.reconcile["trigger"] == "SCHEDULED"
    assert first.reconcile["result"] == "PASS" and svc.ticks == 1
    user = s.user()
    tx = w.send("alice", w.addr["hot"], 7_000_000, memo=s.deposit_code(user).encode())
    rep = runner.step()
    assert rep.recorded == 1 and runner.event_pending and rep.reconcile is None  # not ingested yet: no run
    cursor = s.one("SELECT cursor_height, encode(cursor_block_hash, 'hex') FROM chain_network")
    block = w.chain.block(int(cursor[0]))
    assert block is not None and cursor[1] == block.hash  # the block hash is recorded with the cursor
    s.ingest()
    rep = runner.step()
    assert rep.reconcile is not None and rep.reconcile["trigger"] == "EVENT" and rep.reconcile["result"] == "PASS"
    assert not runner.event_pending
    runs = s.q("SELECT run_trigger, result FROM invariant_check_run ORDER BY finished_at")
    assert runs == [("SCHEDULED", "PASS"), ("EVENT", "PASS")]
    assert s.one("SELECT count(*) FROM chain_tx WHERE yap_tx_id = %s", bytes.fromhex(tx)) == 1
    assert s.balance("MEMBER", user) == 7_000_000


def test_watcher_stops_when_the_node_has_another_block_at_the_cursor(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    w.send("alice", w.addr["hot"], 3_000_000, memo=s.deposit_code(s.user()).encode())
    s.watch()
    cursor = int(s.one("SELECT cursor_height FROM chain_network"))
    w.chain.produce_block()
    runner, svc = _runner(s, w, adapter=_OtherHashAt(w.chain, cursor))
    rep = runner.step()
    assert rep.watcher.startswith("stopped: ") and "CURSOR_BLOCK_MISMATCH" in rep.watcher
    assert int(s.one("SELECT cursor_height FROM chain_network")) == cursor  # fail closed: the cursor stays
    assert svc.ticks == 1  # the service loop goes on
