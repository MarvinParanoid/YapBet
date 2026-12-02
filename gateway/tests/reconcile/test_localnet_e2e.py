"""Stream C on the REAL pinned localnet (C2): watcher, the backend's chain_ingest (subprocess), reconciliation and
freezes against YapChain 093927a (4 validators + the own full node).

Needs ``YAPBET_LOCALNET=1``, ``YAPBET_LOCALNET_CONFIG=<dir>/yapbet-localnet.json`` (``localnet/yapchain_localnet.py
create``) and PostgreSQL (``YAPBET_TEST_PG_URL``). Keys of the localnet's dev wallet: ``alice`` = the faucet stand-in,
``bob`` and ``carol`` = members' wallets, ``dave`` = a hot reserve key for the out-of-band cases (drained to balance 0
before it is registered, so it has no opening balance). Other tests use a fresh, never-used hot address.

A failed inclusion (F5) cannot be produced here: honest proposers drop failing transactions at PrepareProposal; it
is covered on the fake chain's byzantine proposer (tests/watcher/test_watcher_fake.py).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.pgharness import GatewayTestDb
from tests.watcher.harness import EQUITY_MEMO, GRANT_MEMO, Stack
from yapbet_gateway import db as gwdb
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig
from yapbet_gateway.errors import ChainUnavailable
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.localnet import LocalnetAdapter
from yapbet_gateway.model import AccountState
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.reconcile import Cause, Reconciler, ReconcileSettings, Trigger
from yapbet_gateway.signing import SignRequest
from yapbet_gateway.watcher import Watcher, confirm_large_deposits

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface]
LOCALNET_SCRIPT = Path(__file__).resolve().parents[2] / "localnet" / "yapchain_localnet.py"
ALL = {"withdrawals_frozen", "settlement_frozen", "exposure_frozen"}
EVIDENCE: list[dict[str, Any]] = []


def evidence(**kw: Any) -> None:
    EVIDENCE.append(kw)
    print("EVIDENCE " + json.dumps(kw, default=str), flush=True)


@dataclass
class Localnet:
    cfg: dict[str, Any]
    adapter: LocalnetAdapter
    bridge: CliBridge
    work: Path

    @property
    def addr(self) -> dict[str, str]:
        return dict(self.cfg["addresses"])

    def fresh(self) -> str:
        return encode_address("tyap", secrets.token_bytes(32))

    def script(self, *args: str) -> None:
        subprocess.run([sys.executable, "-I", str(LOCALNET_SCRIPT), *args], check=True, timeout=300,
                       capture_output=True)  # fmt: skip

    def send(
        self, key: str, to: str, amount: int, *, memo: str = "", wait: bool = True, node: str | None = None
    ) -> str:
        """Sign offline with the CLI (dev wallet) and submit to the own node (or ``node``)."""
        sender = self.addr[key]
        via = LocalnetAdapter(self.cfg["nodes"][node]["rpc"]) if node else self.adapter
        for _ in range(60):
            nonce = via.account(sender).nonce
            fee = 1000 if via.account(to).exists else 1_001_000
            req = SignRequest(key, sender, to, amount, fee, nonce, via.network_identity().last_block_time_ms + 600_000,
                              memo.encode(), self.cfg["chain_id"])  # fmt: skip
            raw = self.bridge.sign_transfer(req, self.work).tx_bytes
            out = via.submit(raw)
            if out.kind.value in ("accepted", "already_known"):
                break
            if out.code_name != "ERR_NONCE":
                raise AssertionError(f"not admitted: {out}")
            time.sleep(0.5)
        else:
            raise AssertionError("nonce stayed busy")
        tx = TxIdentifiers.of(raw)
        if wait:
            self.wait_executed(tx.yap_tx_id)
        return tx.yap_tx_id

    def wait_executed(self, yap_tx_id: str, timeout: float = 60) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                inc = self.adapter.tx_inclusions(yap_tx_id)
                if inc.executed:
                    h = next(i.height for i in inc.inclusions if i.code == 0)
                    self.wait_height(h)
                    return h
            except ChainUnavailable:
                pass
            time.sleep(0.3)
        raise AssertionError(f"{yap_tx_id} not executed within {timeout}s")

    def wait_height(self, h: int, timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        while self.adapter.network_identity().height < h:
            if time.monotonic() > deadline:
                raise AssertionError(f"own node below {h}")
            time.sleep(0.2)

    def drain(self, key: str) -> None:
        """Bring a key's balance to 0 (no opening balance when it becomes a reserve address)."""
        bal = self.adapter.account(self.addr[key]).balance
        if 0 < bal <= 1000:
            self.send("alice", self.addr[key], 1_000_000)
            bal = self.adapter.account(self.addr[key]).balance
        if bal > 0:
            self.send(key, self.addr["alice"], bal - 1000)
        assert self.adapter.account(self.addr[key]).balance == 0


@pytest.fixture(scope="module")
def localnet(pin: YapChainPin, tmp_path_factory: pytest.TempPathFactory) -> Localnet:
    if os.environ.get("YAPBET_LOCALNET") != "1" or not os.environ.get("YAPBET_LOCALNET_CONFIG"):
        pytest.skip("needs YAPBET_LOCALNET=1 and YAPBET_LOCALNET_CONFIG")
    cfg = json.loads(Path(os.environ["YAPBET_LOCALNET_CONFIG"]).read_text(encoding="utf-8"))
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    bridge = CliBridge(
        CliBridgeConfig(image=pin.yapchain_image.image, rpc_url=own, chain_id=cfg["chain_id"],
                        wallet_dir=Path(cfg["wallet"]), password_file=Path(cfg["password_file"])),
        fee_policy=None, unchecked_fees_for_tests=True,
    )  # fmt: skip
    work = tmp_path_factory.mktemp("ln-sign")
    work.chmod(0o777)  # the CLI container user writes the signed file
    return Localnet(cfg, LocalnetAdapter(own), bridge, work)


@pytest.fixture
def stack(gateway_db: GatewayTestDb, localnet: Localnet) -> Iterator[Stack]:
    s = Stack(gateway_db, localnet.adapter, frozenset({localnet.addr["alice"]}))
    try:
        yield s
    finally:
        s.close()


def settings(**kw: Any) -> ReconcileSettings:
    return ReconcileSettings(**{"ingest_wait_s": 0, "stale_after_ms": 120_000, **kw})


def live(s: Stack, ln: Localnet, **kw: Any) -> Reconciler:
    """A reconciler as the service runs it next to a running watcher: while it waits for ingestion up to the cut
    (step 3) the watcher keeps recording blocks (empty heartbeat blocks included)."""
    conn = s.gateway()

    def sleep(seconds: float) -> None:
        Watcher(conn, ln.adapter).run_once()
        time.sleep(seconds)

    return Reconciler(s.gateway(), ln.adapter, settings(**{"ingest_wait_s": 20, "poll_s": 0.2, **kw}), sleep=sleep)


def bootstrap(s: Stack, ln: Localnet, *, hot: str | None = None, threshold: int = 10**15) -> str:
    hot = hot or ln.fresh()
    nonce = ln.adapter.account(hot).nonce
    s.bootstrap(hot=hot, cold=ln.fresh(), anchor=ln.fresh(), hot_nonce=nonce, threshold=threshold)
    return hot


def record_run(name: str, run: Any) -> None:
    c = run.classification
    evidence(case=name, run=run.id, trigger=run.trigger.value, result=c.result.value, cut_height=c.cut_height,
             chain_balance=c.chain_balance, mirror=c.mirror_balance, low=c.explained_low, high=c.explained_high,
             causes=[x.value for x in c.causes], raised=run.raised, lifted=run.lifted)  # fmt: skip


def test_localnet_deposits_funding_suspense_credited_once_and_pass(stack: Stack, localnet: Localnet) -> None:
    s, ln = stack, localnet
    hot = bootstrap(s, ln)
    member = s.user()
    code = s.deposit_code(member)
    dep = ln.send("bob", hot, 25_000_000, memo=code)
    grant = ln.send("alice", hot, 150_000_000, memo=GRANT_MEMO)
    sus = ln.send("carol", hot, 5_000_000, memo="no code here")
    # two watcher instances at once, then a restart re-reading: one row per transaction
    threads = [threading.Thread(target=lambda: Watcher(s.gateway(), ln.adapter).run_once()) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    s.watch()
    assert s.one("SELECT count(*) FROM chain_tx") == 3
    s.ingest(repeat=2)
    assert s.one("SELECT count(*) FROM posting") == 3
    kinds = dict(s.q("SELECT encode(yap_tx_id, 'hex'), kind FROM posting"))
    assert kinds == {dep: "DEPOSIT_CREDIT", grant: "GRANT_BUDGET_FUNDING", sus: "DEPOSIT_SUSPENSE"}
    onchain = ln.adapter.account(hot)
    run = live(s, ln).run()
    record_run("deposits", run)
    assert run.result == "PASS" and run.classification.chain_balance == onchain.balance == 180_000_000
    assert s.balance("MEMBER", member) == 25_000_000 and s.balance("GRANT_BUDGET") == 150_000_000
    assert s.balance("SUSPENSE_DEPOSIT") == 5_000_000 and s.balance("CHAIN_RESERVE") == -180_000_000
    for tid in (dep, grant, sus):
        row = s.one("SELECT encode(cometbft_tx_hash, 'hex'), height, tx_index, sender, amount, fee FROM chain_tx "
                    "WHERE yap_tx_id = %s", bytes.fromhex(tid))  # fmt: skip
        comet = ln.adapter.tx_by_cometbft_hash(row[0])
        assert comet is not None and (comet.height, comet.index, comet.code) == (row[1], row[2], 0)
        evidence(case="deposits", yap_tx_id=tid, cometbft_tx_hash=row[0].upper(), height=row[1],
                 index=row[2], sender=row[3], amount=row[4], fee=row[5], posting=kinds[tid])  # fmt: skip
    evidence(case="deposits", hot=hot, onchain_balance=onchain.balance, onchain_height=onchain.height,
             ledger_member=s.balance("MEMBER", member), ledger_grant_budget=s.balance("GRANT_BUDGET"),
             ledger_suspense=s.balance("SUSPENSE_DEPOSIT"),
             ledger_chain_reserve=s.balance("CHAIN_RESERVE"))  # fmt: skip


class _SlowFirstCut:
    """Waits for a new block while the first cut attempt reads the hot address: a transaction executing during the
    observation changes the height between the reads."""

    def __init__(self, inner: LocalnetAdapter, ln: Localnet, hot: str) -> None:
        self.inner, self.ln, self.hot, self.armed = inner, ln, hot, True

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def account(self, address: str) -> AccountState:
        a = self.inner.account(address)
        if self.armed and address == self.hot:
            self.armed = False
            self.ln.send("carol", self.ln.fresh(), 1, wait=True)  # another transaction executes meanwhile
            self.ln.wait_height(a.height + 1)
        return a


def test_localnet_cut_retries_when_the_height_moves(stack: Stack, localnet: Localnet) -> None:
    s, ln = stack, localnet
    hot = bootstrap(s, ln)
    ln.send("bob", hot, 1_000_000)
    s.watch()
    s.ingest()
    run = Reconciler(s.gateway(), _SlowFirstCut(ln.adapter, ln, hot), settings()).run()  # type: ignore[arg-type]
    record_run("cut_retry", run)
    attempts = [f for f in run.classification.failures if f["type"] == "cut_attempt"]
    assert len(attempts) >= 1 and attempts[0]["h0"] != attempts[0]["h1"]
    assert run.result in ("PASS", "INCONCLUSIVE")  # the watcher may be one block behind the new cut
    s.watch()
    assert live(s, ln).run().result == "PASS"


def test_localnet_delayed_ingestion_and_posting_are_inconclusive(stack: Stack, localnet: Localnet) -> None:
    s, ln = stack, localnet
    hot = bootstrap(s, ln)
    ln.send("bob", hot, 3_000_000)
    run = Reconciler(s.gateway(), ln.adapter, settings()).run()
    record_run("delayed_ingestion", run)
    assert run.result == "INCONCLUSIVE" and run.classification.explained_high is None
    assert Cause.CURSOR_BELOW_CUT in run.classification.causes
    s.watch()
    run = live(s, ln, ingest_wait_s=2).run()
    record_run("delayed_posting", run)
    assert run.result == "INCONCLUSIVE" and Cause.UNPOSTED in run.classification.causes
    assert run.classification.explained_low == run.classification.explained_high == 3_000_000
    s.ingest()
    run = live(s, ln).run()
    record_run("after_ingestion", run)
    assert run.result == "PASS" and s.flags() == {}


def test_localnet_out_of_band_transfer_from_hot_is_shortfall_then_operator_lift(
    stack: Stack, localnet: Localnet
) -> None:
    """The hot key (dave) signs a transfer outside the gateway with the CLI: SHORTFALL (unexplained nonce before
    the watcher records it, foreign transaction after), three freezes; RESERVE_LOSS (owner decision) → PASS; the
    gateway does not lift; an operator does."""
    s, ln = stack, localnet
    ln.drain("dave")
    hot = bootstrap(s, ln, hot=ln.addr["dave"])
    ln.send("bob", hot, 10_000_000)
    ln.send("alice", hot, 5_000_000, memo=EQUITY_MEMO)
    s.watch()
    s.ingest()
    assert live(s, ln).run().result == "PASS"
    theft = ln.send("dave", ln.addr["carol"], 2_000_000)
    run = Reconciler(s.gateway(), ln.adapter, settings()).run()
    record_run("oob_before_watch", run)
    assert run.result == "SHORTFALL" and Cause.UNEXPLAINED_NONCE in run.classification.causes
    assert s.flags() == dict.fromkeys(ALL, (True, "RESERVE_SHORTFALL"))
    report = s.watch()
    assert [o.yap_tx_id for o in report.foreign] == [theft]
    run = Reconciler(s.gateway(), ln.adapter, settings()).run()
    record_run("oob_after_watch", run)
    assert run.result == "SHORTFALL" and Cause.FOREIGN_TX in run.classification.causes
    operator = s.user(staff=True)
    s.reserve_loss(theft, operator, 2_000_000, 1000)
    run = live(s, ln).run()
    record_run("after_reserve_loss", run)
    assert run.result == "PASS" and run.lifted == []
    assert s.flags() == dict.fromkeys(ALL, (True, "RESERVE_SHORTFALL"))
    out = s.operator_lift(operator)
    evidence(case="operator_lift", output=out)
    assert all(not a for a, _ in s.flags().values())
    onchain = ln.adapter.account(hot)
    members = s.one("SELECT sum(balance) FROM ledger_account WHERE kind = 'MEMBER'")
    evidence(case="oob", hot=hot, theft=theft, onchain_balance=onchain.balance,
             mirror=run.classification.mirror_balance, operator_equity=s.balance("OPERATOR_EQUITY"),
             member_liabilities=members)  # fmt: skip
    assert onchain.balance == run.classification.mirror_balance == 15_000_000 - 2_001_000


def test_localnet_internal_transfer_without_obligation_is_shortfall(stack: Stack, localnet: Localnet) -> None:
    s, ln = stack, localnet
    ln.drain("dave")
    hot = bootstrap(s, ln, hot=ln.addr["dave"])
    ln.send("bob", hot, 4_000_000)
    s.watch()
    s.ingest()
    cold = s.one("SELECT address FROM reserve_address WHERE role = 'COLD'")
    ln.send("dave", cold, 1_000_000)  # creates the cold address: 1 001 000 fee
    s.watch()
    run = Reconciler(s.gateway(), ln.adapter, settings()).run()
    record_run("internal_no_obligation", run)
    assert run.result == "SHORTFALL"
    assert [f["kind"] for f in run.classification.failures if f["type"] == "foreign"] == ["INTERNAL"]
    assert run.classification.chain_balance == 4_000_000 - 1_001_000


def test_localnet_large_deposit_needs_the_second_node(stack: Stack, localnet: Localnet) -> None:
    """DEP-4 with validator0 as the second, independent node."""
    s, ln = stack, localnet
    hot = bootstrap(s, ln, threshold=10_000_000)
    member = s.user()
    big = ln.send("bob", hot, 20_000_000, memo=s.deposit_code(member))
    s.watch()
    s.ingest()
    assert s.one("SELECT status FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(big)) == "SEEN"
    run = Reconciler(s.gateway(), ln.adapter, settings()).run()
    record_run("dep4_waiting", run)
    assert run.result == "INCONCLUSIVE"
    nowhere = LocalnetAdapter("http://127.0.0.1:9", timeout_s=1)
    assert confirm_large_deposits(s.gateway(), nowhere).unavailable
    second = LocalnetAdapter(ln.cfg["nodes"]["validator0"]["rpc"], name="validator0")
    assert confirm_large_deposits(s.gateway(), second).confirmed == [big]
    s.ingest()
    assert s.balance("MEMBER", member) == 20_000_000
    run = live(s, ln).run()
    record_run("dep4_confirmed", run)
    assert run.result == "PASS"


def test_localnet_watcher_restart_and_database_outage(
    stack: Stack, localnet: Localnet, gateway_db: GatewayTestDb
) -> None:
    s, ln = stack, localnet
    hot = bootstrap(s, ln)
    first = ln.send("bob", hot, 1_000_000)
    conn = s.gateway()
    Watcher(conn, ln.adapter).run_once()
    second = ln.send("carol", hot, 2_000_000)
    # the database goes away (its container paused; YAPBET_TEST_PG_CONTAINER names it): nothing can be written
    container = os.environ.get("YAPBET_TEST_PG_CONTAINER", "")
    if container:
        subprocess.run(["docker", "pause", container], check=True, capture_output=True)
        try:
            with pytest.raises(psycopg.OperationalError):
                gwdb.connect(gateway_db.gateway_config())
        finally:
            subprocess.run(["docker", "unpause", container], check=True, capture_output=True)
    with gateway_db.admin() as admin:  # the old session is gone too (a database restart)
        admin.execute("SELECT pg_terminate_backend(%s)", (conn.info.backend_pid,))
    with pytest.raises(psycopg.OperationalError):
        Watcher(conn, ln.adapter).run_once()
    s.watch()  # a restarted watcher process resumes from the durable cursor
    ids = {bytes(r[0]).hex() for r in s.q("SELECT yap_tx_id FROM chain_tx")}
    assert ids == {first, second}
    s.ingest()
    assert live(s, ln).run().result == "PASS"


@pytest.mark.slow_localnet
def test_localnet_quorum_loss_and_recovery_then_pass(stack: Stack, localnet: Localnet) -> None:
    """T-CHAIN-07: stop 2 of 4 validators: no blocks; a deposit stays on its way; reconciliation is INCONCLUSIVE
    (stalled), never failed, and escalates; restart: the deposit executes once, the next PASS lifts the freeze."""
    s, ln = stack, localnet
    hot = bootstrap(s, ln)
    member = s.user()
    ln.send("bob", hot, 1_000_000)
    s.watch()
    s.ingest()
    assert live(s, ln).run().result == "PASS"
    ln.script("node", "--dir", ln.cfg["dir"], "--stop", "validator2", "validator3")
    try:
        stalled_at = ln.adapter.network_identity().height
        dep = ln.send("carol", hot, 4_000_000, memo=s.deposit_code(member), wait=False)
        time.sleep(12)
        assert ln.adapter.network_identity().height <= stalled_at + 1
        assert not ln.adapter.tx_inclusions(dep).executed
        s.watch()
        s.ingest()
        rec = Reconciler(s.gateway(), ln.adapter, settings(stale_after_ms=8_000, escalation_runs=2))
        runs = [rec.run(Trigger.SCHEDULED) for _ in range(2)]
        for r in runs:
            record_run("quorum_loss", r)
        assert all(r.result == "INCONCLUSIVE" and Cause.CHAIN_STALLED in r.classification.causes for r in runs)
        assert runs[1].escalated and s.flags() == dict.fromkeys(ALL, (True, "RECONCILE_STALLED"))
        assert s.balance("MEMBER", member) == 0
    finally:
        ln.script("node", "--dir", ln.cfg["dir"], "--start", "validator2", "validator3")
        ln.script("wait", "--dir", ln.cfg["dir"], "--timeout", "180")
    ln.wait_executed(dep, timeout=120)
    s.watch()
    s.ingest()
    assert s.balance("MEMBER", member) == 4_000_000
    run = live(s, ln).run(Trigger.EVENT)  # blocks again: the default staleness limit of the tests
    record_run("quorum_recovered", run)
    assert run.result == "PASS" and sorted(run.lifted) == sorted(ALL)
    assert all(not a for a, _ in s.flags().values())
