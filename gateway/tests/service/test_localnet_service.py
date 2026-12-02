"""The gateway service and the withdrawal lifecycle on the REAL pinned localnet (C2) — M1.2, Agent B.

Needs ``YAPBET_LOCALNET=1``, ``YAPBET_LOCALNET_CONFIG=<dir>/yapbet-localnet.json`` (``gateway/localnet``), Docker
(the pinned CLI image), PostgreSQL (``YAPBET_TEST_PG_URL``) and the backend venv. The hot reserve address is the
localnet's ``alice`` (dev wallet, signed OFFLINE through the CLI bridge), the cold one ``dave`` (signed offline by
the test, never by the gateway), blocks on demand come from ``carol`` → ``bob`` transfers. Evidence (identifiers,
balances, fees) is appended as JSON lines to ``$YAPBET_EVIDENCE`` when set.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tests.conformance.envs import _DropResponseProxy, localnet_config
from tests.pgharness import GatewayTestDb
from tests.service.harness import (
    YAP,
    Backend,
    ChainWatcher,
    Seeded,
    ServiceParts,
    create_user,
    fund_member,
    fund_operator_fees,
    ledger_invariants,
    q,
    random_address,
    seed,
    verify_address,
    wait_until,
)
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig
from yapbet_gateway.config import DEV_SIGNING_ENV
from yapbet_gateway.errors import ChainUnavailable
from yapbet_gateway.fees import FeePolicy
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.lifecycle import ExpectedNetwork
from yapbet_gateway.localnet import LocalnetAdapter
from yapbet_gateway.model import SubmitKind, SubmitOutcome
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.service import failpoints
from yapbet_gateway.service.engine import GatewayService, ImportRejected
from yapbet_gateway.signing import SignRequest

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.slow_localnet]
SCRIPT = Path(__file__).resolve().parents[2] / "localnet" / "yapchain_localnet.py"


def evidence(name: str, **data: Any) -> None:
    path = os.environ.get("YAPBET_EVIDENCE")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"case": name, **data}, default=str) + "\n")


@dataclass
class Localnet:
    cfg: dict[str, Any]
    db: GatewayTestDb
    pin: YapChainPin
    adapter: LocalnetAdapter
    bridge: CliBridge
    seeded: Seeded
    backend: Backend
    watcher: ChainWatcher
    member: uuid.UUID
    staff: uuid.UUID
    tmp: Path
    bob_address_id: str = ""
    services: list[GatewayService] = field(default_factory=list)

    @property
    def addresses(self) -> dict[str, str]:
        a: dict[str, str] = self.cfg["addresses"]
        return a

    @property
    def hot(self) -> str:
        return self.addresses["alice"]

    def parts(self, **over: Any) -> ServiceParts:
        base: dict[str, Any] = {
            "db": self.db, "adapter": self.adapter, "signer": self.bridge, "journal_path": self.tmp / "journal.jsonl",
            "workdir": self.tmp / "signing-tmp",
            "expected": ExpectedNetwork(self.cfg["chain_id"], self.cfg["genesis_hash"]),
            "pin": self.pin, "hot_key": "alice", "broadcaster": self.bridge,
        }  # fmt: skip
        base.update(over)
        return ServiceParts(**base)

    def service(self, **over: Any) -> GatewayService:
        svc = self.parts(**over).build()
        self.services.append(svc)
        return svc

    def script(self, *args: str) -> None:
        subprocess.run([sys.executable, "-I", str(SCRIPT), *args], check=True, timeout=300, capture_output=True)

    def node(self, action: str) -> None:
        self.script("node", "--dir", self.cfg["dir"], f"--{action}", self.cfg["own_node"])
        if action == "start":
            self.script("wait", "--dir", self.cfg["dir"], "--timeout", "180")

    def block(self) -> int:
        """A block on demand: carol sends 1 yip to bob through the own node; returns its height."""
        carol, bob = self.addresses["carol"], self.addresses["bob"]
        for _ in range(50):
            n = self.adapter.account(carol).nonce
            ident = self.adapter.network_identity()
            req = SignRequest(
                "carol", carol, bob, 1, 1000, n, ident.last_block_time_ms + 600_000, b"tick", self.cfg["chain_id"]
            )
            art = self.bridge.sign_transfer(req, self.tmp)
            art.path.unlink(missing_ok=True)
            out = self.adapter.submit(art.tx_bytes)
            if out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN):
                break
            time.sleep(0.3)
        wait_until(lambda: self.adapter.executed(carol, n).exists, 60, 0.2)
        h = self.adapter.executed(carol, n).height
        assert h is not None
        wait_until(lambda: self.adapter.network_identity().height >= h, 60, 0.2)
        return h

    def wait_executed(self, sender: str, nonce: int, timeout: float = 90) -> str:
        wait_until(lambda: self.adapter.executed(sender, nonce).exists, timeout, 0.3)
        txid = self.adapter.executed(sender, nonce).yap_tx_id
        assert txid is not None
        return txid

    def withdrawal(self, gross: int, *, address: str | None = None, exists: bool = True) -> tuple[str, str]:
        if address is None:
            aid = self.bob_address_id
        else:
            aid = str(self.backend.one("register_address", user_id=str(self.member), address=address)["address_id"])
            txid = q(self.seeded, "SELECT verified_by_yap_tx_id FROM withdrawal_address WHERE id = %s",
                     uuid.UUID(self.bob_address_id))[0][0]  # fmt: skip
            verify_address(self.seeded, aid, bytes(txid))
        w = self.backend.request(self.member, aid, gross, exists=exists)
        self.backend.approve(w["id"])
        return str(w["id"]), aid

    def finish(self, wid: str) -> dict[str, Any]:
        def final() -> bool:
            self.watcher.run()
            return int(q(self.seeded, "SELECT count(*) FROM chain_intent WHERE status = 'FINAL'")[0][0]) > 0

        wait_until(final, 30, 0.5)
        self.backend.run_once()
        w = self.backend.get(wid)
        assert w["status"] == "FINAL", w
        return w


@pytest.fixture
def ln(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[Localnet]:
    path = localnet_config()
    if path is None:
        pytest.skip("needs YAPBET_LOCALNET=1 and YAPBET_LOCALNET_CONFIG=<dir>/yapbet-localnet.json")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    adapter = LocalnetAdapter(own)
    bridge = CliBridge(
        CliBridgeConfig(
            pin.yapchain_image.image, own, cfg["chain_id"], Path(cfg["wallet"]), Path(cfg["password_file"])
        ),
        fee_policy=FeePolicy.from_params(pin.params),
    )
    alice, dave = cfg["addresses"]["alice"], cfg["addresses"]["dave"]
    s = seed(gateway_db, genesis_hash=cfg["genesis_hash"], hot=alice, cold=dave, hot_nonce=adapter.account(alice).nonce,
             cold_nonce=adapter.account(dave).nonce, params=pin.params,
             cursor_height=adapter.network_identity().height)  # fmt: skip  # the real watcher starts here
    member = create_user(s)
    staff = create_user(s, staff=True)
    dep = fund_member(s, member, 100 * YAP)
    fund_operator_fees(s, 3 * YAP)
    backend = Backend(gateway_db)
    bob_aid = str(backend.one("register_address", user_id=str(member), address=cfg["addresses"]["bob"])["address_id"])
    verify_address(s, bob_aid, dep)
    world = Localnet(cfg, gateway_db, pin, adapter, bridge, s, backend, ChainWatcher(gateway_db, adapter), member,
                     staff, tmp_path, bob_aid)  # fmt: skip
    try:
        yield world
    finally:
        failpoints.clear()
        for svc in world.services:
            svc.conn.close()


def test_l01_withdrawals_execute_with_both_identifiers_and_fees(ln: Localnet) -> None:
    """Real chain: a withdrawal to an existing address (fee 1 000) and one to a never-funded address (fee 1 001 000,
    the account-creation surcharge); the recipients receive exactly net; both identifiers resolve (ABCI /tx by
    yap_tx_id, CometBFT /tx and `yap network tx` by cometbft_tx_hash; `network tx` given the yap_tx_id: not found);
    identical-byte resubmission after execution is `finalized`, never a second execution (F8)."""
    bob = ln.addresses["bob"]
    fresh = random_address()
    bob_before = ln.adapter.account(bob).balance
    hot_before = ln.adapter.account(ln.hot)
    w1, _ = ln.withdrawal(10 * YAP)
    w2, _ = ln.withdrawal(5 * YAP, address=fresh, exists=False)
    svc = ln.service()
    rep = svc.tick()
    assert len(rep.signed) == 2, rep
    ln.wait_executed(ln.hot, hot_before.nonce + 1)
    ln.watcher.run()
    ln.backend.run_once()
    a, b = ln.backend.get(w1), ln.backend.get(w2)
    assert (a["status"], b["status"]) == ("FINAL", "FINAL")
    assert ln.adapter.account(bob).balance == bob_before + a["net"]
    assert ln.adapter.account(fresh).balance == b["net"] == 3_999_000
    rows = q(ln.seeded, """SELECT encode(a.yap_tx_id, 'hex'), encode(a.cometbft_tx_hash, 'hex'), a.fee, a.tx_recipient,
                                  a.tx_nonce, t.height FROM chain_intent_attempt a
                           JOIN chain_tx t ON t.yap_tx_id = a.yap_tx_id
                           ORDER BY a.tx_nonce""")  # fmt: skip
    assert [r[2] for r in rows] == [1000, 1_001_000]
    for yap_tx_id, comet, _fee, _to, _n, height in rows:
        bytes_ = bytes(q(ln.seeded, "SELECT signed_bytes FROM chain_intent_attempt WHERE yap_tx_id = decode(%s, 'hex')",
                         yap_tx_id)[0][0])  # fmt: skip
        ids = TxIdentifiers.of(bytes_)
        assert (ids.yap_tx_id, ids.cometbft_tx_hash) == (yap_tx_id, comet)
        assert ln.adapter.tx_inclusions(yap_tx_id).executed
        c = ln.adapter.tx_by_cometbft_hash(comet)
        assert c is not None and (c.height, c.code) == (height, 0)
        assert ln.bridge.network_tx(comet.upper()).exit_code == 0
        assert ln.bridge.network_tx(yap_tx_id).exit_code == 7  # R-6a: never a result for the other identifier
        again = ln.bridge.send(bytes_)
        assert again.kind is SubmitKind.ALREADY_KNOWN, again
    hot_after = ln.adapter.account(ln.hot)
    assert hot_after.nonce == hot_before.nonce + 2
    assert hot_before.balance - hot_after.balance == (a["net"] + 1000) + (b["net"] + 1_001_000)
    nf = int(q(ln.seeded, "SELECT balance FROM ledger_account WHERE kind = 'NETWORK_FEES'")[0][0])
    assert nf == 1_002_000
    ledger_invariants(ln.seeded)
    evidence("L01", withdrawals=[a, b], attempts=rows, bob_before=bob_before, bob_after=ln.adapter.account(bob).balance,
             fresh=fresh, fresh_after=ln.adapter.account(fresh).balance, hot_before=hot_before.balance,
             hot_after=hot_after.balance, network_fees=nf)  # fmt: skip


def test_l02_ambiguous_broadcast_then_executed(ln: Localnet) -> None:
    """T-CHAIN-04 on the real node: the broadcast's answer is lost (proxy closes after forwarding; CLI exit 8 →
    UNKNOWN, never failed); the transaction executes anyway; the service confirms it by yap_tx_id, the watcher sets
    FINAL; one payout."""
    w1, _ = ln.withdrawal(2 * YAP)
    host, port = ln.cfg["nodes"][ln.cfg["own_node"]]["rpc"].removeprefix("http://").split(":")
    proxy = _DropResponseProxy(host, int(port))
    bridge = ln.bridge

    class Lost:
        def send(self, tx_bytes: bytes) -> SubmitOutcome:
            return bridge.send_to(tx_bytes, f"http://127.0.0.1:{proxy.port}")

    try:
        n0 = ln.adapter.account(ln.hot).nonce
        svc = ln.service(broadcaster=Lost())
        rep = svc.tick()
        assert next(iter(rep.broadcasts.values())).startswith("unknown"), rep.broadcasts
        assert q(ln.seeded, "SELECT status FROM chain_intent") == [("UNKNOWN",)]
        ln.wait_executed(ln.hot, n0)
        assert "executed" in svc.tick().confirmed.values()
        ln.finish(w1)
        evidence("L02", broadcast=rep.broadcasts, dropped=proxy.dropped)
    finally:
        proxy.close()


def test_l03_own_node_stopped_during_broadcast_then_restarted(ln: Localnet) -> None:
    """Node restart: the own node stops between the G5 check and the send (failpoint): `send` exits 6 (definitely
    not sent), the intent stays SIGNED, nothing is decided while the node is down; after the restart the identical
    bytes are sent and execute once."""
    w1, _ = ln.withdrawal(2 * YAP)
    n0 = ln.adapter.account(ln.hot).nonce
    svc = ln.service()
    failpoints.set_hook("gateway.before_broadcast", lambda: ln.node("stop"))
    try:
        rep = svc.tick()
    finally:
        failpoints.clear()
    assert list(rep.broadcasts.values()) == ["definitely_not_sent"], rep.broadcasts
    assert q(ln.seeded, "SELECT status FROM chain_intent") == [("SIGNED",)]
    with pytest.raises(ChainUnavailable):
        ln.adapter.network_identity()
    rep_down = svc.tick()  # own node down: no decision
    assert set(rep_down.confirmed.values()) <= {"own node unavailable"}
    ln.node("start")
    rep2 = svc.tick()
    assert list(rep2.broadcasts.values()) == ["accepted OK"], rep2.broadcasts
    ln.wait_executed(ln.hot, n0)
    ln.finish(w1)
    assert q(ln.seeded, "SELECT count(*) FROM chain_intent_attempt") == [(1,)]
    evidence("L03", first=rep.broadcasts, after_restart=rep2.broadcasts)


def test_l04_consensus_time_expiry_proof_and_same_nonce_replacement(ln: Localnet) -> None:
    """T-CHAIN-05 on the real chain: attempt 1 (5 s window) never reaches a node; only after a final block whose
    consensus time is past its expiry (and nonce(hot) = n) is it proven NOT_EXECUTED; attempt 2 is signed with the
    SAME nonce and a fresh window and executes; the ledger moves once."""

    class Hole:
        def send(self, tx_bytes: bytes) -> SubmitOutcome:
            return SubmitOutcome(SubmitKind.UNKNOWN, detail="never sent (test)")

    w1, _ = ln.withdrawal(3 * YAP)
    n0 = ln.adapter.account(ln.hot).nonce
    svc = ln.service(broadcaster=Hole(), ttl_ms=5_000)
    svc.tick()
    exp = int(q(ln.seeded, "SELECT expires_at_ms FROM chain_intent_attempt")[0][0])
    if ln.adapter.network_identity().last_block_time_ms <= exp:
        assert list(svc.tick().confirmed.values()) == ["pending"]  # before the expiry by consensus time
    while time.time() * 1000 <= exp + 200:
        time.sleep(0.2)
    if ln.adapter.network_identity().last_block_time_ms <= exp:  # no block after the expiry yet (shared chain)
        assert list(svc.tick().confirmed.values()) == ["pending"]  # the wall clock is past the expiry: not a proof
    blocks = []
    for _ in range(4):  # BFT time: a block's time is its predecessor's commit time — after idling, the 2nd counts
        blocks.append(ln.block())
        if ln.adapter.network_identity().last_block_time_ms > exp:
            break
    assert ln.adapter.network_identity().last_block_time_ms > exp
    svc.broadcaster = ln.bridge
    svc.ttl_ms = 600_000
    rep = svc.tick()
    assert list(rep.confirmed.values()) == ["NOT_EXECUTED"] and len(rep.resigned) == 1
    rows = q(ln.seeded, """SELECT attempt_no, tx_nonce, expires_at_ms, proof_height, proof_block_time_ms, proof_nonce,
                                  encode(yap_tx_id, 'hex')
                           FROM chain_intent_attempt ORDER BY attempt_no""")  # fmt: skip
    assert [r[1] for r in rows] == [n0, n0] and rows[0][3] is not None and rows[0][4] > exp and rows[0][5] == n0
    assert ln.wait_executed(ln.hot, n0) == rows[1][6]
    w = ln.finish(w1)
    evidence("L04", attempts=rows, blocks_used=blocks, withdrawal=w)


def test_l05_gateway_sigkill_and_restart(ln: Localnet) -> None:
    """Gateway restart: `yapbet-gateway serve` (the real process) is SIGKILLed after the journal append and before
    the broadcast; the restarted process journals nothing twice, signs nothing new and broadcasts the identical
    committed bytes; one execution."""
    w1, _ = ln.withdrawal(2 * YAP)
    n0 = ln.adapter.account(ln.hot).nonce
    conf = ln.tmp / "gw.toml"
    own = ln.cfg["nodes"][ln.cfg["own_node"]]["rpc"]
    conf.write_text(
        f'[network]\nchain_id = "{ln.cfg["chain_id"]}"\ngenesis_hash = "{ln.cfg["genesis_hash"]}"\nrpc_url = "{own}"\n'
        f'[cli]\nimage = "{ln.pin.yapchain_image.image}"\n[journal]\npath = "{ln.tmp / "journal.jsonl"}"\n'
        f'[signing]\nmode = "dev-test-wallet"\nwallet_dir = "{ln.cfg["wallet"]}"\n'
        f'password_file = "{ln.cfg["password_file"]}"\nkey_name = "alice"\n'
        f'[service]\npoll_seconds = 0.5\nworkdir = "{ln.tmp / "signing-tmp"}"\n'
        # this world's hot reserve (alice) has an opening balance the stand-in ledger does not model: no reconciliation
        "[reconcile]\nenabled = false\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_GATEWAY")}
    gw = ln.db.gateway_config()
    env.update({DEV_SIGNING_ENV: "1", "YAPBET_GATEWAY_DATABASE_URL": gw.url,
                "YAPBET_GATEWAY_DATABASE_PASSWORD_FILE": str(gw.password_file)})  # fmt: skip
    exe = Path(sys.executable).parent / "yapbet-gateway"
    killed = subprocess.run([str(exe), "serve", "--config", str(conf), "--max-ticks", "1"], capture_output=True,
                            text=True, timeout=180, check=False,
                            env={**env, "YAPBET_GATEWAY_ENVIRONMENT": "test",
                                 "YAPBET_GATEWAY_FAILPOINTS": "gateway.after_journal=kill"})  # fmt: skip
    assert killed.returncode == -9, killed.stderr[-2000:]
    txid = q(ln.seeded, "SELECT encode(yap_tx_id, 'hex') FROM chain_intent_attempt")[0][0]
    time.sleep(3)
    assert not ln.adapter.tx_inclusions(txid).executed and ln.adapter.account(ln.hot).nonce == n0
    again = subprocess.run([str(exe), "serve", "--config", str(conf), "--max-ticks", "2"], capture_output=True,
                           text=True, timeout=180, check=False, env=env)  # fmt: skip
    assert again.returncode == 0, again.stderr[-3000:]
    assert ln.wait_executed(ln.hot, n0) == txid
    ln.finish(w1)
    assert q(ln.seeded, "SELECT count(*) FROM chain_intent_attempt") == [(1,)]
    evidence("L05", killed_rc=killed.returncode, restart_ticks=again.stdout.strip().splitlines(), yap_tx_id=txid)


def test_l06_cold_transfer_signed_offline_and_imported(ln: Localnet) -> None:
    """Cold → hot top-up (P16, LED-23): a staff obligation, signed OFFLINE with the cold key (dave) outside the
    gateway, imported as pre-signed bytes (verified against the obligation; wrong amount or nonce refused), broadcast,
    executed; RESERVE_TRANSFER_FEE posted at FINAL; member liabilities unchanged."""
    cold, hot = ln.addresses["dave"], ln.hot
    if ln.adapter.account(cold).balance < 6 * YAP:  # top up the test cold key from carol (outside the reserve flows)
        carol = ln.addresses["carol"]
        n_c = ln.adapter.account(carol).nonce
        req = SignRequest(
            "carol",
            carol,
            cold,
            10 * YAP,
            1000,
            n_c,
            ln.adapter.network_identity().last_block_time_ms + 600_000,
            b"fund",
            ln.cfg["chain_id"],
        )
        art = ln.bridge.sign_transfer(req, ln.tmp)
        art.path.unlink(missing_ok=True)
        assert ln.adapter.submit(art.tx_bytes).kind is SubmitKind.ACCEPTED
        ln.wait_executed(carol, n_c)
    ob_id = ln.backend.one("create_reserve_transfer", purpose="TOP_UP_HOT", sender=cold, recipient=hot,
                           amount=5 * YAP, max_fee=1000, staff_user_id=str(ln.staff))["obligation_id"]  # fmt: skip
    memo = bytes(q(ln.seeded, "SELECT memo FROM chain_obligation WHERE id = %s", uuid.UUID(ob_id))[0][0])
    n = int(q(ln.seeded, "SELECT next_nonce FROM reserve_address WHERE role = 'COLD'")[0][0])
    assert n == ln.adapter.account(cold).nonce
    ident = ln.adapter.network_identity()

    def offline(amount: int, nonce: int) -> bytes:  # the offline machine: the cold key never reaches the gateway
        req = SignRequest("dave", cold, hot, amount, 1000, nonce, ident.last_block_time_ms + 600_000, memo,
                          ln.cfg["chain_id"])  # fmt: skip
        art = ln.bridge.sign_transfer(req, ln.tmp)
        art.path.unlink(missing_ok=True)
        return art.tx_bytes

    svc = ln.service()
    svc.startup()
    assert "dave" not in svc.keys.values()
    with pytest.raises(ImportRejected, match="amount"):
        svc.import_presigned(uuid.UUID(ob_id), offline(5 * YAP + 1, n))
    with pytest.raises(ImportRejected, match="nonce"):
        svc.import_presigned(uuid.UUID(ob_id), offline(5 * YAP, n + 1))
    assert q(ln.seeded, "SELECT count(*) FROM chain_intent") == [(0,)]
    hot_before, cold_before = ln.adapter.account(hot).balance, ln.adapter.account(cold).balance
    members_before = int(
        q(ln.seeded, "SELECT sum(balance) FROM ledger_account WHERE kind IN ('MEMBER','PENDING_WITHDRAWAL')")[0][0]
    )
    txid = svc.import_presigned(uuid.UUID(ob_id), offline(5 * YAP, n))
    rep = svc.tick()
    assert rep.broadcasts == {txid: "accepted OK"}
    assert ln.wait_executed(cold, n) == txid
    ln.watcher.run()
    assert ln.backend.run_once()["transfer_fees"] == 1
    fee = q(ln.seeded, "SELECT p.kind, e.amount FROM posting p JOIN entry e ON e.posting_id = p.id "
                       "WHERE p.obligation_id = %s ORDER BY e.amount", uuid.UUID(ob_id))  # fmt: skip
    assert fee == [("RESERVE_TRANSFER_FEE", -1000), ("RESERVE_TRANSFER_FEE", 1000)]
    members_after = int(
        q(ln.seeded, "SELECT sum(balance) FROM ledger_account WHERE kind IN ('MEMBER','PENDING_WITHDRAWAL')")[0][0]
    )
    assert members_after == members_before
    assert ln.adapter.account(hot).balance == hot_before + 5 * YAP
    assert ln.adapter.account(cold).balance == cold_before - 5 * YAP - 1000
    ledger_invariants(ln.seeded)
    evidence("L06", yap_tx_id=txid, hot=(hot_before, ln.adapter.account(hot).balance),
             cold=(cold_before, ln.adapter.account(cold).balance), fee_posting=fee)  # fmt: skip
