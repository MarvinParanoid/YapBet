"""reserve_reconcile on the C1 fake chain with a real database: cut, ingest-before-compare, bounds, outcomes, run rows,
freezes, escalation and lifts (accounting §9.4–§9.5; T-CHAIN-13, -19…-23; T-CONC-26 gateway side)."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from tests.pgharness import GatewayTestDb
from tests.watcher.harness import FakeWorld, Stack, fake_settings, fake_stack
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.model import AccountState
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.reconcile import Cause, Reconciler, ReconcileSettings, Trigger

pytestmark = pytest.mark.db
ALL = {"withdrawals_frozen", "settlement_frozen", "exposure_frozen"}


@pytest.fixture
def fake(gateway_db: GatewayTestDb, pin: YapChainPin) -> Iterator[tuple[Stack, FakeWorld]]:
    with fake_stack(gateway_db, pin) as sw:
        yield sw


def _funded(s: Stack, w: FakeWorld) -> uuid.UUID:
    """Alice deposits 30 YAP with her code; recorded and ingested (identity holds)."""
    user = s.user()
    code = s.deposit_code(user)
    w.send("alice", w.addr["hot"], 30_000_000, memo=code.encode())
    s.watch()
    s.ingest()
    return user


def _run(s: Stack, w: FakeWorld, trigger: Trigger = Trigger.SCHEDULED, **kw: Any) -> Any:
    return s.reconciler(**fake_settings(w, **kw)).run(trigger)


def test_pass_records_the_cut_in_the_run_row(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    _funded(s, w)
    run = _run(s, w)
    assert run.result == "PASS" and run.classification.cut_height == w.chain.height
    row = s.one(
        """SELECT kind, ok, result, cut_height, chain_balance, mirror_balance, explained_low, explained_high, failures,
                  run_trigger FROM invariant_check_run WHERE id = %s""",
        uuid.UUID(run.id),
    )
    assert row[:8] == ("RESERVE", True, "PASS", w.chain.height, 30_000_000, 30_000_000, 30_000_000, 30_000_000)
    cut = [f for f in row[8] if f["type"] == "cut"]
    assert {f["role"]: (f["balance"], f["height"]) for f in cut} == {
        "HOT": (30_000_000, w.chain.height), "COLD": (0, w.chain.height), "ANCHOR": (0, w.chain.height)}  # fmt: skip
    assert row[9] == "SCHEDULED" and not any(f["type"] == "run" for f in row[8])  # run_trigger column (0005)
    assert s.flags() == {}


def test_delayed_ingestion_and_delayed_posting_are_inconclusive(fake: tuple[Stack, FakeWorld]) -> None:
    """T-CHAIN-13: between execution and recording, and between recording and posting: INCONCLUSIVE, no freeze."""
    s, w = fake
    _funded(s, w)
    tx = w.send("outsider", w.addr["hot"], 2_000_000)
    run = _run(s, w)  # watcher has not seen it: the cut is above the cursor, inbound may add: high unbounded
    c = run.classification
    assert (run.result, c.explained_low, c.explained_high) == ("INCONCLUSIVE", 30_000_000, None)
    assert Cause.CURSOR_BELOW_CUT in c.causes
    s.watch()
    run = _run(s, w)  # recorded, not posted: exact effect
    c = run.classification
    assert (run.result, c.explained_low, c.explained_high, c.chain_balance) == (
        "INCONCLUSIVE", 32_000_000, 32_000_000, 32_000_000)  # fmt: skip
    assert [f["tx_id"] for f in c.failures if f["type"] == "unposted"] == [tx]
    assert s.flags() == {}
    s.ingest()
    assert _run(s, w).result == "PASS"


def test_ingest_wait_lets_a_late_posting_land_before_the_comparison(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    _funded(s, w)
    w.send("outsider", w.addr["hot"], 2_000_000)
    s.watch()
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        if len(polls) == 2:
            s.ingest()  # the application posts while the reconciliation waits (step 3)

    rec = Reconciler(s.gateway(), w.chain, ReconcileSettings(ingest_wait_s=60, poll_s=0.01), sleep=sleep,
                     wall_ms=lambda: w.chain.last_block_time_ms)  # fmt: skip
    assert rec.run().result == "PASS" and len(polls) == 2


class _MovingChain:
    """Produces ``blocks`` new blocks while the cut reads the accounts (transactions executing during the
    observation): the answers report unequal heights."""

    def __init__(self, inner: FakeChain, blocks: int, trigger: str) -> None:
        self.inner = inner
        self.blocks = blocks
        self.trigger = trigger  # one block per cut attempt: when this address is read

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def account(self, address: str) -> AccountState:
        if self.blocks > 0 and address == self.trigger:
            self.blocks -= 1
            self.inner.produce_block()
        return self.inner.account(address)


def test_heights_change_during_the_cut_retry_then_no_consistent_cut(fake: tuple[Stack, FakeWorld]) -> None:
    """T-CHAIN-19: unequal heights are retried; after 5 attempts INCONCLUSIVE (NO_CONSISTENT_CUT)."""
    s, w = fake
    _funded(s, w)
    moving = _MovingChain(w.chain, blocks=2, trigger=w.addr["hot"])
    rec = Reconciler(
        s.gateway(), moving, ReconcileSettings(ingest_wait_s=0), wall_ms=lambda: w.chain.last_block_time_ms
    )  # type: ignore[arg-type]
    s.watch()
    run = rec.run()
    attempts = [f for f in run.classification.failures if f["type"] == "cut_attempt"]
    assert len(attempts) == 2 and all(a["h0"] != a["h1"] for a in attempts)
    s.watch()
    run = Reconciler(
        s.gateway(), w.chain, ReconcileSettings(ingest_wait_s=0), wall_ms=lambda: w.chain.last_block_time_ms
    ).run()
    assert run.result == "PASS"
    always = Reconciler(
        s.gateway(), _MovingChain(w.chain, blocks=10**6, trigger=w.addr["hot"]), ReconcileSettings(ingest_wait_s=0)
    )  # type: ignore[arg-type]
    run = always.run()
    assert run.result == "INCONCLUSIVE" and run.classification.causes == [Cause.NO_CONSISTENT_CUT]
    assert len([f for f in run.classification.failures if f["type"] == "cut_attempt"]) == 5
    row = s.one("SELECT ok, cut_height, chain_balance, explained_low FROM invariant_check_run WHERE id = %s",
                uuid.UUID(run.id))  # fmt: skip
    assert row == (None, None, None, None)


def test_unrecognized_outbound_transfer_from_hot_is_a_shortfall_with_three_freezes(
    fake: tuple[Stack, FakeWorld],
) -> None:
    """LED-16 / T-CHAIN-20: a transaction signed outside the gateway; before the watcher records it (unexplained
    nonce) and after (foreign recorded transaction)."""
    s, w = fake
    _funded(s, w)
    w.send("hot", w.addr["outsider"], 2_000_000)
    run = _run(s, w)
    assert run.result == "SHORTFALL" and Cause.UNEXPLAINED_NONCE in run.classification.causes
    assert sorted(run.raised) == sorted(f"{f}:RESERVE_SHORTFALL" for f in ALL)
    assert s.flags() == dict.fromkeys(ALL, (True, "RESERVE_SHORTFALL"))
    report = s.watch()
    assert [o.recipient for o in report.foreign] == [w.addr["outsider"]]
    run = _run(s, w)
    assert run.result == "SHORTFALL" and Cause.FOREIGN_TX in run.classification.causes
    assert run.classification.chain_balance == 30_000_000 - 2_001_000 < run.classification.explained_low
    assert run.raised == []  # already frozen: cause unchanged


def test_internal_transfer_without_an_obligation_is_a_shortfall(fake: tuple[Stack, FakeWorld]) -> None:
    """A movement hot -> cold that no RESERVE_TRANSFER obligation explains (missing internal obligation)."""
    s, w = fake
    _funded(s, w)
    w.send("hot", w.addr["cold"], 10_000_000)
    s.watch()
    run = _run(s, w)
    assert run.result == "SHORTFALL"
    assert [f["kind"] for f in run.classification.failures if f["type"] == "foreign"] == ["INTERNAL"]


def test_reserve_below_the_ledger_is_a_shortfall(fake: tuple[Stack, FakeWorld]) -> None:
    """The ledger explains more than the chain holds (a fact the node does not confirm, e.g. a watcher defect)."""
    s, w = fake
    _funded(s, w)
    with s.db.connect("yapbet_migrator") as owner:  # a recorded inbound transfer that never happened on chain
        owner.execute(
            """INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                      recipient, amount, fee, nonce)
               VALUES (%s, %s, %s, 5, 1, 'TRANSFER', %s, %s, 4000000, 1000, 77)""",
            (secrets.token_bytes(32), secrets.token_bytes(32), w.chain.height, w.addr["bob"], w.addr["hot"]),
        )
    s.ingest()
    run = _run(s, w)
    c = run.classification
    assert (run.result, c.chain_balance, c.explained_low) == ("SHORTFALL", 30_000_000, 34_000_000)
    assert Cause.BELOW_EXPLAINED in c.causes and s.flags() == dict.fromkeys(ALL, (True, "RESERVE_SHORTFALL"))


def test_surplus_alerts_without_freezing_and_counts_as_no_pass(fake: tuple[Stack, FakeWorld]) -> None:
    """T-CHAIN-21: YAP in R the ledger cannot explain (here: an opening balance never ingested)."""
    s, w = fake
    _funded(s, w)
    w.chain.fund(w.addr["hot"], 2_000_000)
    w.chain.produce_block()
    s.watch()
    run = _run(s, w)
    assert run.result == "SURPLUS" and run.classification.explained_high == 30_000_000
    assert s.flags() == {}
    assert s.one("SELECT ok FROM invariant_check_run WHERE id = %s", uuid.UUID(run.id)) is False


def test_persistent_inconclusive_escalates_after_six_scheduled_runs_and_a_pass_lifts_it(
    fake: tuple[Stack, FakeWorld],
) -> None:
    """T-CHAIN-22: K = 6 scheduled runs without PASS → RECONCILE_STALLED; event runs do not advance K; the next PASS
    lifts it in its own transaction."""
    s, w = fake
    _funded(s, w)
    assert _run(s, w).result == "PASS"
    w.send("outsider", w.addr["hot"], 1_000_000)
    s.watch()  # recorded, never posted (missing posting)
    for i in range(5):
        run = _run(s, w)
        assert run.result == "INCONCLUSIVE" and not run.escalated, i
        _run(s, w, Trigger.EVENT)  # event runs do not count
    assert s.flags() == {}
    sixth = _run(s, w)
    assert sixth.escalated and sorted(sixth.raised) == sorted(f"{f}:RECONCILE_STALLED" for f in ALL)
    assert s.flags() == dict.fromkeys(ALL, (True, "RECONCILE_STALLED"))
    s.ingest()
    passed = _run(s, w, Trigger.EVENT)
    assert passed.result == "PASS" and sorted(passed.lifted) == sorted(ALL)
    assert s.flags() == dict.fromkeys(ALL, (False, "RECONCILE_STALLED"))


def test_sixty_minutes_without_a_pass_escalate(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    _funded(s, w)
    rec = s.reconciler(**fake_settings(w))
    first = rec.run()
    assert first.result == "PASS"
    with s.db.connect("yapbet_migrator") as owner:  # that PASS was 61 minutes ago (facts are immutable: owner trick)
        owner.execute("ALTER TABLE yapbet.invariant_check_run DISABLE TRIGGER USER")
        owner.execute(
            "UPDATE yapbet.invariant_check_run SET started_at = started_at - %s, finished_at = finished_at - %s",
            (timedelta(minutes=61), timedelta(minutes=61)),
        )
        owner.execute("ALTER TABLE yapbet.invariant_check_run ENABLE TRIGGER USER")
    w.send("outsider", w.addr["hot"], 1_000_000)
    s.watch()
    run = _run(s, w, Trigger.EVENT)  # even an event run escalates on time
    assert run.result == "INCONCLUSIVE" and run.escalated


def test_gateway_never_lifts_a_shortfall_freeze_and_cannot_lift_by_hand(fake: tuple[Stack, FakeWorld]) -> None:
    """A RESERVE_SHORTFALL freeze survives later PASS runs; only an operator lifts it (backend freeze.lift); the
    database refuses a lift by the gateway role (system_flag_guard)."""
    s, w = fake
    _funded(s, w)
    tx = w.send("hot", w.addr["outsider"], 2_000_000)
    s.watch()
    assert _run(s, w).result == "SHORTFALL"
    # owner decision: RESERVE_LOSS from operator equity (stream A's posting kind; equity funded first)
    w.send("faucet", w.addr["hot"], 5_000_000, memo=b"yapbet-equity")
    s.watch()
    s.ingest()
    operator = s.user(staff=True)
    s.reserve_loss(tx, operator, 2_000_000, 1000)
    passed = _run(s, w)
    assert passed.result == "PASS" and passed.lifted == []
    assert s.flags() == dict.fromkeys(ALL, (True, "RESERVE_SHORTFALL"))
    gw = s.gateway()
    with pytest.raises(psycopg.errors.InsufficientPrivilege), gw.transaction():
        gw.execute("UPDATE system_flag SET active = false WHERE name = 'withdrawals_frozen'")
    out = s.operator_lift(operator)
    assert [line.split()[1] for line in out] == ["False", "False", "False"]
    assert all(not active for active, _ in s.flags().values())


def test_shortfall_upgrades_a_stalled_freeze_and_operator_causes_are_kept(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    _funded(s, w)
    with s.db.connect("yapbet_app_login") as app:  # the invariant job froze settlement (app side, cause INVARIANT)
        app.execute(
            """INSERT INTO system_flag (name, active, reason, cause, set_by)
               VALUES ('settlement_frozen', true, 'Q9 failed', 'INVARIANT', 'invariant_check')"""
        )
    rec = s.reconciler(**fake_settings(w, escalation_runs=1))
    w.send("outsider", w.addr["hot"], 1_000_000)
    s.watch()
    stalled = rec.run()
    assert stalled.escalated
    assert s.flags() == {"settlement_frozen": (True, "INVARIANT"), "withdrawals_frozen": (True, "RECONCILE_STALLED"),
                         "exposure_frozen": (True, "RECONCILE_STALLED")}  # fmt: skip
    w.send("hot", w.addr["outsider"], 1_000)
    short = rec.run()
    assert short.result == "SHORTFALL"
    assert s.flags() == {"settlement_frozen": (True, "INVARIANT"), "withdrawals_frozen": (True, "RESERVE_SHORTFALL"),
                         "exposure_frozen": (True, "RESERVE_SHORTFALL")}  # fmt: skip


def test_withdrawals_frozen_blocks_signing_at_the_database(fake: tuple[Stack, FakeWorld]) -> None:
    """T-CONC-26 / T-CHAIN-23 gateway side: while withdrawals_frozen is active, obligation_signing_guard refuses a new
    intent for a withdrawal-like obligation; a protective SWEEP_TO_COLD is still signed."""
    s, w = fake
    _funded(s, w)
    w.send("hot", w.addr["outsider"], 1_000)  # out of band: shortfall → freeze
    assert _run(s, w).result == "SHORTFALL"
    staff = s.user(staff=True)
    gw = s.gateway()
    for purpose, allowed in (("TOP_UP_ANCHOR", False), ("SWEEP_TO_COLD", True)):
        oid = uuid.uuid4()
        to = w.anchor if purpose == "TOP_UP_ANCHOR" else w.addr["cold"]
        with s.db.connect("yapbet_app_login") as app:
            app.execute(
                """INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo,
                          transfer_purpose, created_by_user_id)
                   VALUES (%s, %s, 'RESERVE_TRANSFER', %s, 'TRANSFER', %s, 5, 1001000, 'yb-x', %s, %s)""",
                (oid, f"obligation:RESERVE_TRANSFER:{uuid.uuid4()}", w.addr["hot"], to, purpose, staff),
            )
        outcome = "signed"
        try:
            with gw.transaction():
                gw.execute("INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, 0)",
                           (uuid.uuid4(), oid, w.addr["hot"]))  # fmt: skip
                raise _Rollback
        except psycopg.errors.CheckViolation as e:
            outcome = "withdrawals_frozen" if "withdrawals_frozen" in str(e) else str(e)
        except _Rollback:
            pass
        assert outcome == ("signed" if allowed else "withdrawals_frozen"), purpose


class _Rollback(Exception):
    pass


def test_chain_unavailable_is_inconclusive_and_counts(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    _funded(s, w)
    w.chain.faults.reads_unavailable = True
    run = _run(s, w, escalation_runs=1)
    assert run.result == "INCONCLUSIVE" and run.classification.causes == [Cause.CHAIN_UNAVAILABLE]
    assert run.escalated
    w.chain.faults.reads_unavailable = False
    assert _run(s, w).result == "PASS"
    assert all(not a for a, _ in s.flags().values())


def test_stalled_chain_is_inconclusive_until_blocks_resume(fake: tuple[Stack, FakeWorld]) -> None:
    """T-CHAIN-07: no block for longer than the staleness limit: never PASS (never failed either)."""
    s, w = fake
    _funded(s, w)
    w.chain.faults.stalled = True
    late = w.chain.last_block_time_ms + 16 * 60 * 1000
    rec = Reconciler(s.gateway(), w.chain, ReconcileSettings(ingest_wait_s=0), wall_ms=lambda: late)
    run = rec.run()
    assert run.result == "INCONCLUSIVE" and Cause.CHAIN_STALLED in run.classification.causes
    w.chain.faults.stalled = False
    w.chain.produce_block(late)
    s.watch()
    assert rec.run().result == "PASS"
