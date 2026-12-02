"""M1.2 integrated acceptance on the REAL pinned localnet (C2): every M1.2 process as it runs in a deployment.

Real processes: the backend worker (``yapbet-worker``: ``chain_ingest``, withdrawal steps, ``invariant_check``) and
the chain gateway (``yapbet-gateway serve``: watcher, second node, service, reconciliation) as subprocesses; the
deployment bootstrap through ``yapbet-admin``; PostgreSQL 18 (``YAPBET_TEST_PG_URL``); YapChain 093927a (4
validators + the own full node, ``YAPBET_LOCALNET_CONFIG``). The test process only plays the outside world (faucet
stand-in, members' wallets, operators) and observes: it reads chain state from the nodes and the database as the
owner, and runs reconciliations next to the gateway (gateway role, ``MANUAL``).

Keys of the localnet dev wallet: ``alice`` = the faucet stand-in (deposits with the member's code), ``carol`` = the
operator funding address (grant budget), ``bob`` = the member's own wallet. The hot reserve is a NEW key created in
the dev wallet for each test (no opening balance, nonce 0); cold and anchor are new addresses.

A machine-readable evidence summary is printed (``M12_EVIDENCE {...}``) and written to ``$YAPBET_E2E_EVIDENCE`` (or
the test's tmp dir). A failed inclusion (pinned interface F5) cannot be produced on an honest localnet (honest
proposers drop failing transactions at PrepareProposal): this acceptance does NOT exercise it; its only evidence is
the fake chain's byzantine proposer (tests/watcher/test_watcher_fake.py; deployment-and-operations.md §3b.3).
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest

from tests.pgharness import REPO, GatewayTestDb, _url
from yapbet_gateway import db as gwdb
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig
from yapbet_gateway.config import DEV_SIGNING_ENV
from yapbet_gateway.errors import ChainUnavailable
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.localnet import LocalnetAdapter
from yapbet_gateway.model import SubmitKind
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.reconcile import Reconciler, ReconcileSettings, Trigger
from yapbet_gateway.signing import SignRequest
from yapbet_gateway.watcher import Watcher

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]

YAP = 1_000_000
MIN_FEE, CREATION_FEE = 1_000, 1_000_000
GRANT_MEMO = "yapbet:fund:grants"
FEE_FLOAT_MEMO = "yapbet:fund:fees"
BACKEND_BIN = REPO / "backend" / ".venv" / "bin"
GATEWAY_BIN = Path(sys.executable).parent
LOCALNET_SCRIPT = REPO / "gateway" / "localnet" / "yapchain_localnet.py"
APP, OWNER = "yapbet_app_login", "yapbet_migrator"


def _last_json(out: str) -> Any:
    return json.loads(out.strip().splitlines()[-1])


@dataclass
class E2E:
    cfg: dict[str, Any]
    pin: YapChainPin
    db: GatewayTestDb
    tmp: Path
    adapter: LocalnetAdapter
    bridge: CliBridge
    hot_key: str
    hot: str
    cold: str
    anchor: str
    sink: str
    people: dict[str, str] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)
    worker: subprocess.Popen[bytes] | None = None
    gateway: subprocess.Popen[bytes] | None = None
    gateway_runs: int = 0

    # ------------------------------------------------------------------ environment and processes

    @property
    def addr(self) -> dict[str, str]:
        return dict(self.cfg["addresses"])

    def rpc(self, node: str) -> str:
        return str(self.cfg["nodes"][node]["rpc"])

    def deposit_code_key_file(self) -> Path:
        """M1.5 (SEC-DC2): deposit codes are sealed, so every backend process needs ``k_deposit`` — generated at test
        time (version 1, mode 0600) in the test's own directory, never committed."""
        path = self.tmp / "k_deposit.keys"
        if not path.exists():
            path.write_text(f"v1:{secrets.token_hex(32)}\n", encoding="utf-8")
            path.chmod(0o600)
        return path

    def backend_env(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_") and k != "VIRTUAL_ENV"}
        env.update(
            YAPBET_DEPOSIT_CODE_KEY_FILE=str(self.deposit_code_key_file()),
            YAPBET_ENVIRONMENT="test",
            YAPBET_LOG_LEVEL="INFO",
            YAPBET_APP_DATABASE_URL=_url(self.db.cluster.admin_url, self.db.name, APP),
            YAPBET_APP_DATABASE_PASSWORD_FILE=str(self.db.cluster.password_file(APP)),
            YAPBET_MIGRATE_DATABASE_URL=_url(self.db.cluster.admin_url, self.db.name, OWNER),
            YAPBET_MIGRATE_DATABASE_PASSWORD_FILE=str(self.db.cluster.password_file(OWNER)),
            YAPBET_FUNDING_ADDRESSES=self.addr["carol"],
            YAPBET_GRANT_FUNDING_MEMO=GRANT_MEMO,
            YAPBET_FEE_FLOAT_FUNDING_MEMO=FEE_FLOAT_MEMO,
            **extra,
        )
        return env

    def gateway_env(self, failpoints: str = "") -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_GATEWAY")}
        gw = self.db.gateway_config()
        env.update({DEV_SIGNING_ENV: "1", "YAPBET_GATEWAY_DATABASE_URL": gw.url,
                    "YAPBET_GATEWAY_DATABASE_PASSWORD_FILE": str(gw.password_file)})  # fmt: skip
        if failpoints:
            env.update({"YAPBET_GATEWAY_ENVIRONMENT": "test", "YAPBET_GATEWAY_FAILPOINTS": failpoints})
        return env

    def admin(self, *args: str) -> Any:
        r = subprocess.run([str(BACKEND_BIN / "yapbet-admin"), *args], env=self.backend_env(), capture_output=True,
                           text=True, timeout=120, check=False)  # fmt: skip
        assert r.returncode == 0, f"yapbet-admin {args}: {r.stdout[-2000:]} {r.stderr[-2000:]}"
        return _last_json(r.stdout)

    def _module(self, module: str, ops: list[dict[str, Any]]) -> list[Any]:
        r = subprocess.run([str(BACKEND_BIN / "python"), "-m", module, json.dumps(ops)], env=self.backend_env(),
                           capture_output=True, text=True, timeout=120, check=False)  # fmt: skip
        out: dict[str, Any] = _last_json(r.stdout) if r.stdout.strip() else {"error": r.stderr[-3000:]}
        assert r.returncode == 0 and "error" not in out, f"{module} {ops}: {out}"
        results: list[Any] = out["results"]
        return results

    def driver(self, *ops: dict[str, Any]) -> list[Any]:
        return self._module("yapbet.cli.e2e_driver", list(ops))

    def wd(self, *ops: dict[str, Any]) -> list[Any]:
        """The backend's withdrawal services (``yapbet.transfers.withdrawals.testing``, test mode)."""
        return self._module("yapbet.transfers.withdrawals.testing", list(ops))

    def q(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        with self.db.connect(OWNER) as o:
            o.execute("SET search_path = yapbet")
            return o.execute(sql, params).fetchall()

    def one(self, sql: str, *params: Any) -> Any:
        rows = self.q(sql, *params)
        assert len(rows) == 1, (sql, rows)
        return rows[0][0] if len(rows[0]) == 1 else rows[0]

    def start_worker(self) -> None:
        log = (self.tmp / "worker.log").open("ab")
        env = self.backend_env(YAPBET_WORKER_ID="worker-e2e", YAPBET_WORKER_POLL_SECONDS="0.5",
                               YAPBET_WORKER_HEARTBEAT_SECONDS="1", YAPBET_CHAIN_POLL_SECONDS="0.5",
                               YAPBET_INVARIANT_INTERVAL_SECONDS="3600")  # fmt: skip
        self.worker = subprocess.Popen([str(BACKEND_BIN / "yapbet-worker")], env=env, stdout=log, stderr=log)

    def stop_worker(self) -> None:
        if self.worker is not None and self.worker.poll() is None:
            self.worker.send_signal(signal.SIGTERM)
            self.worker.wait(timeout=30)
        self.worker = None

    def gw_toml(self, *, ttl_ms: int = 600_000) -> Path:
        own = self.rpc(self.cfg["own_node"])
        owner_url = _url(self.db.cluster.admin_url, self.db.name, OWNER)
        path = self.tmp / f"gateway-{ttl_ms}.toml"
        path.write_text(
            f'[network]\nchain_id = "{self.cfg["chain_id"]}"\ngenesis_hash = "{self.cfg["genesis_hash"]}"\n'
            f'rpc_url = "{own}"\n[pin]\nlock = "{REPO / "ops" / "yapchain.lock"}"\n'
            f'[cli]\nimage = "{self.pin.yapchain_image.image}"\n[journal]\npath = "{self.tmp / "journal.jsonl"}"\n'
            f'[signing]\nmode = "dev-test-wallet"\nwallet_dir = "{self.cfg["wallet"]}"\n'
            f'password_file = "{self.cfg["password_file"]}"\nkey_name = "{self.hot_key}"\n'
            f"[service]\npoll_seconds = 0.5\nttl_ms = {ttl_ms}\nrebroadcast_seconds = 3\n"
            f'workdir = "{self.tmp / "signing-tmp"}"\nworker_id = "gateway-e2e"\n'
            f'[funding]\naddresses = ["{self.addr["carol"]}"]\n'
            f'[watcher]\nsecond_node_rpc_url = "{self.rpc("validator0")}"\n'
            f"[reconcile]\ninterval_seconds = 600\nevent_runs = true\ningest_wait_seconds = 10\n"
            f"event_ingest_wait_seconds = 5\nstale_after_ms = 600000\n"
            f'[restore]\nowner_url = "{owner_url}"\nowner_password_file = "{self.db.cluster.password_file(OWNER)}"\n',
            encoding="utf-8",
        )
        return path

    def start_gateway(self, *, failpoints: str = "", ttl_ms: int = 600_000) -> None:
        self.gateway_runs += 1
        log = (self.tmp / f"gateway-{self.gateway_runs}.log").open("ab")
        argv = [str(GATEWAY_BIN / "yapbet-gateway"), "serve", "--config", str(self.gw_toml(ttl_ms=ttl_ms))]
        self.gateway = subprocess.Popen(argv, env=self.gateway_env(failpoints), stdout=log, stderr=log)

    def wait_gateway_exit(self, timeout: float = 120) -> int:
        """The gateway process exits by itself (a failpoint ``kill``); returns its exit code."""
        assert self.gateway is not None
        rc = self.gateway.wait(timeout=timeout)
        self.gateway = None
        return rc

    def stop_gateway(self, *, kill: bool = False) -> int | None:
        if self.gateway is None:
            return None
        if self.gateway.poll() is None:
            self.gateway.send_signal(signal.SIGKILL if kill else signal.SIGTERM)
        rc = self.gateway.wait(timeout=60)
        self.gateway = None
        return rc

    def gateway_cli(self, *args: str) -> Any:
        r = subprocess.run([str(GATEWAY_BIN / "yapbet-gateway"), *args], env=self.gateway_env(), capture_output=True,
                           text=True, timeout=180, check=False)  # fmt: skip
        assert r.returncode == 0, f"yapbet-gateway {args}: {r.stdout[-2000:]} {r.stderr[-3000:]}"
        return _last_json(r.stdout)

    def gateway_log(self) -> str:
        return "".join(p.read_text(errors="replace") for p in sorted(self.tmp.glob("gateway-*.log")))

    def localnet(self, *args: str) -> None:
        subprocess.run([sys.executable, "-I", str(LOCALNET_SCRIPT), *args], check=True, timeout=300,
                       capture_output=True)  # fmt: skip

    def nodes(self, action: str, *names: str) -> None:
        self.localnet("node", "--dir", self.cfg["dir"], f"--{action}", *names)

    # ------------------------------------------------------------------ the outside world

    def send(self, key: str, to: str, amount: int, *, memo: str = "", via: str | None = None) -> str:
        """Sign offline with the CLI (dev wallet) and submit to the own node (or ``via``); returns the yap_tx_id."""
        sender = self.addr.get(key) or self.hot
        node = LocalnetAdapter(self.rpc(via)) if via else self.adapter
        for _ in range(80):
            try:
                nonce = node.account(sender).nonce
                fee = MIN_FEE if node.account(to).exists else MIN_FEE + CREATION_FEE
                ident = node.network_identity()
            except ChainUnavailable:
                time.sleep(0.5)
                continue
            req = SignRequest(key, sender, to, amount, fee, nonce, ident.last_block_time_ms + 600_000, memo.encode(),
                              self.cfg["chain_id"])  # fmt: skip
            art = self.bridge.sign_transfer(req, self.tmp / "world-sign")
            art.path.unlink(missing_ok=True)
            out = node.submit(art.tx_bytes)
            if out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN):
                return TxIdentifiers.of(art.tx_bytes).yap_tx_id
            if out.code_name not in ("ERR_NONCE", None):
                raise AssertionError(f"not admitted: {out}")
            time.sleep(0.5)
        raise AssertionError("the sender's nonce stayed busy")

    def executed(self, yap_tx_id: str, timeout: float = 90) -> int:
        def done() -> int | None:
            try:
                inc = self.adapter.tx_inclusions(yap_tx_id)
            except ChainUnavailable:
                return None
            return next((i.height for i in inc.inclusions if i.code == 0), None) if inc.executed else None

        return int(wait(done, timeout, f"{yap_tx_id} executed"))

    def tick(self, via: str | None = None) -> str:
        """A block on demand: alice sends 1 yip to a sink outside R."""
        return self.send("alice", self.sink, 1, via=via)

    def block_after(self, t_ms: int, via: str | None = None) -> int:
        """Produce blocks until the own node's latest block time is past ``t_ms`` (BFT time: after idling, the first
        new block carries its predecessor's commit time, so up to two blocks are needed; pinned interface F3)."""
        for _ in range(8):
            ident = self.adapter.network_identity()
            if ident.last_block_time_ms > t_ms:
                return ident.height
            self.executed(self.tick(via))
            time.sleep(1.1)
        raise AssertionError(f"no block after {t_ms}")

    # ------------------------------------------------------------------ observations

    def chain(self) -> dict[str, Any]:
        out = {}
        for name, a in (("hot", self.hot), ("cold", self.cold), ("anchor", self.anchor), ("bob", self.addr["bob"])):
            s = self.adapter.account(a)
            out[name] = {"address": a, "balance": s.balance, "nonce": s.nonce, "exists": s.exists, "height": s.height}
        return out

    def ledger(self) -> dict[str, Any]:
        out: dict[str, Any] = self.driver({"op": "balances", "user_id": self.people["member"]})[0]
        return out

    def reconcile(self) -> dict[str, Any]:
        """A MANUAL run next to the running gateway (gateway role); the gateway's own watcher keeps recording."""
        with gwdb.connect(self.db.gateway_config()) as conn:
            r = Reconciler(conn, self.adapter, ReconcileSettings(ingest_wait_s=60, poll_s=0.5, stale_after_ms=600_000))
            run = r.run(Trigger.MANUAL)
        c = run.classification
        return {"run": run.id, "result": c.result.value, "cut_height": c.cut_height, "chain_balance": c.chain_balance,
                "mirror_balance": c.mirror_balance, "explained": [c.explained_low, c.explained_high],
                "causes": [str(x) for x in c.causes], "raised": run.raised}  # fmt: skip

    def pass_now(self, label: str) -> dict[str, Any]:
        """Wait for quiescence (nothing in flight, everything ingested), then a reconciliation that must PASS."""
        self.executed(self.tick())  # a fresh block: the cut is never stale
        wait(lambda: self.one("""SELECT count(*) FROM chain_intent WHERE status IN ('SIGNED','BROADCAST','UNKNOWN')""")
             == 0, 120, "no open intents")  # fmt: skip
        wait(lambda: self.one("""SELECT count(*) FROM chain_tx t WHERE NOT EXISTS
                                   (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)""") == 0
             and self.one("SELECT cursor_height FROM chain_network") >= self.adapter.network_identity().height - 1,
             120, "everything recorded and posted")  # fmt: skip
        rec = self.reconcile()
        assert rec["result"] == "PASS", rec
        self.evidence.setdefault("reconciliations", []).append({"at": label, **rec})
        return rec

    def withdrawal(self, gross: int, address_id: str, *, exists: bool = True, **kw: Any) -> str:
        w = self.wd({"op": "request", "user_id": self.people["member"], "address_id": address_id, "gross": gross,
                     "address_exists": exists, **kw})[0]  # fmt: skip
        return str(w["id"])

    def withdrawal_row(self, wid: str) -> tuple[Any, ...]:
        row: tuple[Any, ...] = self.one(
            "SELECT status, gross, fee_reserved, net, reject_reason FROM withdrawal WHERE id = %s", uuid.UUID(wid)
        )
        return row

    def wait_status(self, wid: str, status: str, timeout: float = 120) -> None:
        wait(lambda: self.withdrawal_row(wid)[0] == status, timeout, f"withdrawal {wid} {status}")

    def attempts(self, wid: str) -> list[dict[str, Any]]:
        rows = self.q(
            """SELECT a.attempt_no, encode(a.yap_tx_id, 'hex'), encode(a.cometbft_tx_hash, 'hex'), a.fee,
                      a.expires_at_ms, a.tx_nonce, a.proof_height, a.proof_block_time_ms, a.proof_nonce, i.status
                 FROM chain_intent_attempt a JOIN chain_intent i ON i.id = a.intent_id
                 JOIN chain_obligation o ON o.id = i.obligation_id WHERE o.withdrawal_id = %s ORDER BY a.attempt_no""",
            uuid.UUID(wid),
        )
        keys = ("attempt_no", "yap_tx_id", "cometbft_tx_hash", "fee", "expires_at_ms", "nonce", "proof_height",
                "proof_block_time_ms", "proof_nonce", "intent_status")  # fmt: skip
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def final_facts(self, wid: str) -> dict[str, Any]:
        """The executed transaction of a FINAL withdrawal: both identifiers, height, fee, and its one posting."""
        row = self.one(
            """SELECT encode(t.yap_tx_id, 'hex'), encode(t.cometbft_tx_hash, 'hex'), t.height, t.tx_index, t.fee,
                      t.amount, t.recipient, t.nonce, encode(t.memo, 'hex')
                 FROM chain_obligation o JOIN chain_intent i ON i.obligation_id = o.id
                 JOIN chain_tx t ON t.yap_tx_id = i.final_yap_tx_id WHERE o.withdrawal_id = %s""",
            uuid.UUID(wid),
        )
        postings = self.q("SELECT kind FROM posting WHERE withdrawal_id = %s ORDER BY t", uuid.UUID(wid))
        node = self.adapter.executed(self.hot, int(row[7]))
        comet = self.adapter.tx_by_cometbft_hash(row[1])
        assert node.yap_tx_id == row[0] and comet is not None and comet.height == row[2]
        return {"yap_tx_id": row[0], "cometbft_tx_hash": row[1], "height": row[2], "index": row[3], "fee": row[4],
                "net": row[5], "recipient": row[6], "nonce": row[7], "memo_hex": row[8],
                "postings": [p[0] for p in postings]}  # fmt: skip


def wait(pred: Callable[[], Any], timeout: float, what: str, interval: float = 0.4) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            v = pred()
        except ChainUnavailable, psycopg.OperationalError:
            v = None
        if v:
            return v
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def new_key(cfg: dict[str, Any], image: str, name: str) -> str:
    """A new key in the localnet's dev wallet (the YapChain CLI, as yapnode.py creates the wallet's keys)."""
    r = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "-u", f"{cfg['uid']}:{cfg['gid']}",
         "-v", f"{cfg['wallet']}:/wallet:rw", "-v", f"{cfg['password_file']}:/wallet.password:ro",
         "--entrypoint", "/usr/local/bin/yap", image, "--home", "/wallet", "--password-file", "/wallet.password",
         "keys", "create", name],
        capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    return next(line.split(":", 1)[1].strip() for line in r.stdout.splitlines() if line.startswith("address:"))


def pg(cmd: str, db: GatewayTestDb, *args: str, data: bytes | None = None) -> bytes:
    """``pg_dump`` / ``pg_restore`` of the postgres:18.1 image against the test cluster (host network)."""
    u = urlsplit(db.cluster.admin_url)
    conn = ["-h", u.hostname or "127.0.0.1", "-p", str(u.port or 5432), "-U", u.username or "postgres"]
    r = subprocess.run(["docker", "run", "--rm", "-i", "--network", "host", "-e", "PGPASSWORD", "postgres:18.1", cmd,
                        *conn, *args], input=data, env={**os.environ, "PGPASSWORD": u.password or ""},
                       capture_output=True, timeout=300, check=True)  # fmt: skip
    return r.stdout


@pytest.fixture
def e2e(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[E2E]:
    if os.environ.get("YAPBET_LOCALNET") != "1" or not os.environ.get("YAPBET_LOCALNET_CONFIG"):
        pytest.skip("needs YAPBET_LOCALNET=1 and YAPBET_LOCALNET_CONFIG=<dir>/yapbet-localnet.json")
    if not (BACKEND_BIN / "yapbet-worker").exists():
        pytest.fail("the backend environment is missing: cd backend && uv sync --locked")
    cfg = json.loads(Path(os.environ["YAPBET_LOCALNET_CONFIG"]).read_text(encoding="utf-8"))
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    adapter = LocalnetAdapter(own)
    bridge = CliBridge(
        CliBridgeConfig(pin.yapchain_image.image, own, cfg["chain_id"], Path(cfg["wallet"]),
                        Path(cfg["password_file"])),
        fee_policy=None, unchecked_fees_for_tests=True,
    )  # fmt: skip
    for d in ("world-sign", "signing-tmp"):
        (tmp_path / d).mkdir()
        (tmp_path / d).chmod(0o777)  # the CLI container user writes the signed file
    hot_key = f"m12hot{secrets.token_hex(4)}"
    hot = new_key(cfg, pin.yapchain_image.image, hot_key)
    w = E2E(cfg, pin, gateway_db, tmp_path, adapter, bridge, hot_key, hot,
            cold=encode_address("tyap", secrets.token_bytes(32)),
            anchor=encode_address("tyap", secrets.token_bytes(32)),
            sink=encode_address("tyap", secrets.token_bytes(32)))  # fmt: skip
    try:
        yield w
    finally:
        w.stop_gateway(kill=True)
        w.stop_worker()
        try:  # a failed phase may leave nodes stopped: the localnet is shared by the session
            w.nodes("start", *cfg["nodes"])
            w.localnet("wait", "--dir", cfg["dir"], "--timeout", "240")
        except subprocess.SubprocessError as e:  # pragma: no cover - reported, not hidden
            print(f"localnet restart after the test failed: {e}", flush=True)
        path = Path(os.environ.get("YAPBET_E2E_EVIDENCE", tmp_path / "m12-evidence.json"))
        path.write_text(json.dumps(w.evidence, indent=2, default=str), encoding="utf-8")
        print("M12_EVIDENCE " + json.dumps(w.evidence, default=str), flush=True)


def bootstrap(w: E2E) -> None:
    """Deployment bootstrap through ``yapbet-admin`` (as an operator would run it), then the people."""
    ident = w.adapter.network_identity()
    p = w.pin.params
    w.evidence["bootstrap"] = {
        "ledger": w.admin("bootstrap-ledger"),
        "network": w.admin("register-network", "--chain-id", ident.chain_id, "--genesis-hash", ident.genesis_hash,
                           "--min-fee", str(p.min_fee), "--account-creation-fee", str(p.account_creation_fee),
                           "--max-memo-bytes", str(p.max_memo_bytes), "--max-tx-ttl-ms", str(p.max_tx_ttl_ms),
                           "--second-node-threshold", str(100 * YAP), "--start-height", str(ident.height)),
        "reserve": [w.admin("register-reserve", "--address", a, "--role", r)
                    for a, r in ((w.hot, "HOT"), (w.cold, "COLD"), (w.anchor, "ANCHOR"))],
        "hot_key": w.hot_key,
        "start_height": ident.height,
    }  # fmt: skip
    w.people = w.driver({"op": "people"})[0]
    w.evidence["people"] = {k: v for k, v in w.people.items() if k != "code"}


def test_m12_integrated_lifecycle_on_the_real_localnet(e2e: E2E) -> None:
    w = e2e
    ev = w.evidence
    bootstrap(w)
    member = w.people["member"]
    w.start_worker()
    w.start_gateway()
    chain0 = w.chain()

    # 1. YAP arrives in the hot reserve: operator funding (carol, grant memo), the member's own wallet (bob) and the
    #    faucet stand-in (alice) with the member's deposit code; alice's 300 YAP is above the second-node threshold
    bob_aid = str(w.wd({"op": "register_address", "user_id": member, "address": w.addr["bob"]})[0]["address_id"])
    fund = w.send("carol", w.hot, 5 * YAP, memo=GRANT_MEMO)
    from_bob = w.send("bob", w.hot, 20 * YAP, memo=w.people["code"])
    from_alice = w.send("alice", w.hot, 300 * YAP, memo=w.people["code"])
    heights = {k: w.executed(t) for k, t in (("fund", fund), ("bob", from_bob), ("alice", from_alice))}

    # 2. detected (watcher, own node) and verified (second node for DEP-4); 3. credited exactly once
    def deposit(tx: str) -> Any:
        rows = w.q("SELECT status, purpose FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(tx))
        return rows[0] if rows else None

    wait(lambda: deposit(fund) == ("CREDITED", "GRANT_BUDGET") and deposit(from_bob) == ("CREDITED", "MEMBER"), 90,
         "funding and bob's deposit")  # fmt: skip
    wait(lambda: deposit(from_alice) == ("CREDITED", "MEMBER"), 120, "alice's deposit after the second node")
    confirmed = w.one("SELECT second_node_confirmed_at IS NOT NULL FROM chain_tx WHERE yap_tx_id = %s",
                      bytes.fromhex(from_alice))  # fmt: skip
    assert confirmed is True
    assert w.one("SELECT status FROM withdrawal_address WHERE id = %s", uuid.UUID(bob_aid)) == "VERIFIED"
    # duplicate observation: a second watcher instance on the same blocks records nothing; ingestion again: nothing
    with gwdb.connect(w.db.gateway_config()) as conn:
        again = Watcher(conn, w.adapter)
        block = w.adapter.block(heights["alice"])
        assert block is not None
        roles = {str(a): str(r) for a, r in w.q("SELECT address, role FROM reserve_address")}
        dup = again.record_block(again.classify_block(block, roles, "tyap"))
        assert dup.skipped and from_alice in {o.yap_tx_id for o in dup.recorded}
    rerun = subprocess.run([str(BACKEND_BIN / "python"), "-m", "yapbet.transfers.deposits", "--repeat", "2"],
                           env=w.backend_env(), capture_output=True, text=True, timeout=60, check=True)  # fmt: skip
    passes = [json.loads(x) for x in rerun.stdout.splitlines() if x.startswith('{"outcomes"')]
    assert [p["outcomes"] for p in passes] == [{}, {}], rerun.stdout
    once = w.q("SELECT encode(yap_tx_id, 'hex'), count(*) FROM posting WHERE yap_tx_id = ANY(%s) GROUP BY 1",
               [bytes.fromhex(t) for t in (fund, from_bob, from_alice)])  # fmt: skip
    assert sorted(n for _, n in once) == [1, 1, 1]
    ev["deposits"] = {"heights": heights, "yap_tx_ids": {"fund": fund, "bob": from_bob, "alice": from_alice},
                      "cometbft_tx_hashes": {k: w.one("SELECT encode(cometbft_tx_hash, 'hex') FROM chain_tx "
                                                      "WHERE yap_tx_id = %s", bytes.fromhex(t))
                                             for k, t in (("fund", fund), ("bob", from_bob), ("alice", from_alice))},
                      "alice_second_node_confirmed": confirmed, "duplicate_observation": "skipped, nothing inserted",
                      "ingest_rerun_outcomes": [{}, {}], "ledger": w.ledger()}  # fmt: skip
    ev["pass_after_deposits"] = w.pass_now("after deposits")

    # 4. reserve and release through the ledger: a pending withdrawal (review) cancelled; escrow lock/release
    w0 = w.withdrawal(7 * YAP, bob_aid, review_required=True)
    held = w.ledger()["member"]
    w.wd({"op": "cancel", "withdrawal_id": w0, "reason": "MEMBER_CANCELLED", "actor_user_id": member})
    released = w.ledger()["member"]
    assert held["withdrawals_in_progress"] == 7 * YAP and released["withdrawals_in_progress"] == 0
    assert released["available"] == held["available"] + 7 * YAP and w.withdrawal_row(w0)[0] == "REJECTED"
    demo = w.driver({"op": "escrow_demo", "member": member, "opponent": w.people["opponent"], "stake": 1 * YAP,
                     "lock": 2 * YAP})[0]  # fmt: skip
    assert demo["during"]["locked"] == 3 * YAP and demo["after"]["locked"] == 1 * YAP
    ev["ledger_reserve_release"] = {"withdrawal": w0, "held": held, "released": released, "escrow": demo}

    # 5–8. withdrawal to an existing account (bob) and to a NEW account (creation surcharge)
    fresh = encode_address("tyap", secrets.token_bytes(32))
    fresh_aid = str(w.wd({"op": "register_address", "user_id": member, "address": fresh})[0]["address_id"])
    w1 = w.withdrawal(10 * YAP, bob_aid)
    w2 = w.withdrawal(5 * YAP, fresh_aid, exists=False)
    # an unverified address waits 24 h (SEC-W4): time moves only through the test clock (M1.3 contracts §10); the
    # worker approves once yb_now() is past cooling_off_until. The gateway reads no deadline from yb_now() (its own
    # timestamps and the reconciliation's staleness use clock_timestamp() and chain time), so it is unaffected.
    assert w.withdrawal_row(w2)[0] == "COOLING_OFF"
    ev["cooling_off_clock_offset_s"] = w.db.advance_clock(24 * 3600 + 1)
    for wid in (w1, w2):
        w.wait_status(wid, "FINAL", 180)
    f1, f2 = w.final_facts(w1), w.final_facts(w2)
    assert f1["fee"] == MIN_FEE and f2["fee"] == MIN_FEE + CREATION_FEE and f1["memo_hex"] == f2["memo_hex"] == ""
    assert f1["postings"] == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL"] == f2["postings"]
    assert w.adapter.account(fresh).balance == 5 * YAP - MIN_FEE - CREATION_FEE
    ev["withdrawals"] = {"existing_account": {"id": w1, "row": w.withdrawal_row(w1), **f1},
                         "new_account": {"id": w2, "row": w.withdrawal_row(w2), **f2,
                                         "recipient_balance": w.adapter.account(fresh).balance}}  # fmt: skip
    # identical-byte resubmission of an executed attempt: finalized, nothing changes (F8)
    raw = bytes(w.one("SELECT signed_bytes FROM chain_intent_attempt WHERE yap_tx_id = %s",
                      bytes.fromhex(f1["yap_tx_id"])))  # fmt: skip
    before = w.adapter.account(w.hot)
    resend = w.adapter.submit(raw)
    after = w.adapter.account(w.hot)
    assert resend.kind in (SubmitKind.ALREADY_KNOWN, SubmitKind.REJECTED) and after.nonce == before.nonce
    assert after.balance == before.balance
    ev["identical_byte_resubmission"] = {"outcome": str(resend.kind), "code": resend.code_name,
                                         "hot_nonce": after.nonce}  # fmt: skip
    ev["pass_after_withdrawals"] = w.pass_now("after withdrawals")

    # 10a. kill the gateway after the journal append, before the broadcast; restart: identical bytes, once
    w.stop_gateway()
    w.start_gateway(failpoints="gateway.after_journal=kill")
    w3 = w.withdrawal(2 * YAP, bob_aid)
    rc = w.wait_gateway_exit()
    a3 = w.attempts(w3)
    assert rc == -9 and len(a3) == 1 and not w.adapter.tx_inclusions(a3[0]["yap_tx_id"]).inclusions
    w.start_gateway()
    w.wait_status(w3, "FINAL", 120)
    assert [a["yap_tx_id"] for a in w.attempts(w3)] == [a3[0]["yap_tx_id"]]
    ev["crash_after_journal"] = {"killed_rc": rc, "attempts": w.attempts(w3), **w.final_facts(w3)}

    # 10b. the gateway dies right after sending and the own node stops: ambiguous; refused start while the own node
    #      is down; recovery by identifiers and identical-byte resubmission, one execution
    w.stop_gateway()
    w.start_gateway(failpoints="gateway.after_broadcast=kill")
    w4 = w.withdrawal(2 * YAP, bob_aid)
    rc = w.wait_gateway_exit()
    w.nodes("stop", w.cfg["own_node"])
    a4 = w.attempts(w4)
    down = subprocess.run([str(GATEWAY_BIN / "yapbet-gateway"), "serve", "--config", str(w.gw_toml()), "--once"],
                          env=w.gateway_env(), capture_output=True, text=True, timeout=120, check=False)  # fmt: skip
    w.nodes("start", w.cfg["own_node"])
    w.localnet("wait", "--dir", w.cfg["dir"], "--timeout", "180")
    w.start_gateway()
    w.wait_status(w4, "FINAL", 180)
    assert [a["yap_tx_id"] for a in w.attempts(w4)] == [a4[0]["yap_tx_id"]] and a4[0]["intent_status"] == "SIGNED"
    ev["own_node_down_ambiguous"] = {"killed_rc": rc, "status_when_killed": a4[0]["intent_status"],
                                     "start_while_own_node_down_rc": down.returncode,
                                     "start_while_own_node_down": down.stderr.strip().splitlines()[-1:],
                                     **w.final_facts(w4)}  # fmt: skip
    assert rc == -9 and down.returncode != 0

    # 10c. the watcher restarts with the gateway: it resumes at its cursor (block hash recorded), records nothing twice
    cursor = w.one("SELECT cursor_height, encode(cursor_block_hash, 'hex') FROM chain_network")
    node_block = w.adapter.block(int(cursor[0]))
    assert node_block is not None and node_block.hash == cursor[1]
    dupes = w.one("SELECT count(*) - count(DISTINCT cometbft_tx_hash) FROM chain_tx")
    assert dupes == 0
    ev["watcher_restart"] = {"cursor_height": cursor[0], "cursor_block_hash": cursor[1], "duplicate_chain_tx": dupes,
                             "gateway_restarts": w.gateway_runs}  # fmt: skip
    ev["pass_after_crashes"] = w.pass_now("after crashes")

    # 10d. quorum loss: 2 of 4 validators stop; the attempt is signed and broadcast but nothing executes; recovery
    w.nodes("stop", "validator2", "validator3")
    stalled_at = w.adapter.network_identity().height
    w5 = w.withdrawal(2 * YAP, bob_aid)
    wait(lambda: w.attempts(w5) and w.attempts(w5)[0]["intent_status"] in ("BROADCAST", "UNKNOWN"), 120,
         "broadcast during quorum loss")  # fmt: skip
    time.sleep(8)
    during = {"height_before": stalled_at, "height_after_8s": w.adapter.network_identity().height,
              "status": w.withdrawal_row(w5)[0], "attempt": w.attempts(w5)[0]}  # fmt: skip
    with gwdb.connect(w.db.gateway_config()) as conn:
        r = Reconciler(conn, w.adapter, ReconcileSettings(ingest_wait_s=5, poll_s=0.5, stale_after_ms=600_000))
        during["reconcile"] = r.run(Trigger.MANUAL).result.value
    # the stalled chain is consistent with the ledger (nothing executed, nothing posted): never a shortfall/surplus
    assert during["height_after_8s"] == stalled_at and during["reconcile"] in ("PASS", "INCONCLUSIVE")
    w.nodes("start", "validator2", "validator3")
    w.localnet("wait", "--dir", w.cfg["dir"], "--timeout", "240")
    w.wait_status(w5, "FINAL", 240)
    ev["quorum_loss"] = {**during, **w.final_facts(w5)}
    ev["pass_after_quorum_loss"] = w.pass_now("after quorum loss")

    # 10e. consensus-time expiry → proof → same-nonce replacement: attempt 1 (5 s window) is signed and journaled but
    #      the gateway dies before sending it; it is proven NOT_EXECUTED straight from SIGNED (revision 0005) only once
    #      a final block is later than its expiry; attempt 2 has the SAME nonce and executes
    w.stop_gateway()
    w.start_gateway(failpoints="gateway.before_broadcast=kill", ttl_ms=5_000)
    w6 = w.withdrawal(2 * YAP, bob_aid)
    rc = w.wait_gateway_exit()
    first = w.attempts(w6)[0]
    assert rc == -9 and first["intent_status"] == "SIGNED"
    wait(lambda: time.time() * 1000 > first["expires_at_ms"] + 500, 30, "wall clock past the expiry")
    proof_block = w.block_after(int(first["expires_at_ms"]))
    w.start_gateway()
    w.wait_status(w6, "FINAL", 180)
    a6 = w.attempts(w6)
    assert len(a6) == 2 and a6[0]["nonce"] == a6[1]["nonce"] and a6[0]["proof_height"] is not None
    assert a6[0]["proof_block_time_ms"] > a6[0]["expires_at_ms"] and a6[0]["proof_nonce"] == a6[0]["nonce"]
    assert not w.adapter.tx_inclusions(a6[0]["yap_tx_id"]).executed
    ev["expiry_proof_replacement"] = {"killed_rc": rc, "attempts": a6, "proof_block_at_least": proof_block,
                                      **w.final_facts(w6)}  # fmt: skip
    assert ev["expiry_proof_replacement"]["yap_tx_id"] == a6[1]["yap_tx_id"]

    # 10f. backup/restore: a pg_dump BEFORE the request; the gateway then signs, journals and broadcasts it and the
    #      chain executes it; the dump is restored; restore-export → yapbet-admin restore-obligations → reimport;
    #      no duplicate execution, no forgotten obligation
    w.pass_now("before backup")
    w.stop_gateway()
    dump = pg("pg_dump", w.db, "-Fc", "-d", w.db.name)
    hot_before = w.adapter.account(w.hot)
    w7 = w.withdrawal(3 * YAP, bob_aid)
    w.start_gateway()
    w.wait_status(w7, "FINAL", 180)
    executed7 = w.final_facts(w7)
    w.stop_gateway()
    w.stop_worker()
    w.db.cluster.drop_database(w.db.name)
    w.db.cluster.create_database(w.db.name)
    pg("pg_restore", w.db, "--exit-on-error", "-d", w.db.name, data=dump)
    assert w.q("SELECT count(*) FROM withdrawal WHERE id = %s", uuid.UUID(w7)) == [(0,)]
    export_file = w.tmp / "restore-export.json"
    exported = w.gateway_cli("restore-export", "--config", str(w.gw_toml()), "--out", str(export_file))
    restored = w.admin("restore-obligations", "--input", str(export_file))
    reimported = w.gateway_cli("reimport-journal", "--config", str(w.gw_toml()))
    assert exported["records"] == 1 and restored["withdrawals_created"] == [w7] and reimported["reimported"] == 1
    assert w.one("SELECT i.status FROM chain_intent i JOIN chain_obligation o ON o.id = i.obligation_id "
                 "WHERE o.withdrawal_id = %s", uuid.UUID(w7)) == "UNKNOWN"  # fmt: skip
    w.start_worker()
    w.start_gateway()
    w.wait_status(w7, "FINAL", 180)
    after7 = w.final_facts(w7)
    hot_after = w.adapter.account(w.hot)
    assert after7["yap_tx_id"] == executed7["yap_tx_id"] and len(w.attempts(w7)) == 1
    assert hot_after.nonce == hot_before.nonce + 1
    assert hot_before.balance - hot_after.balance == 3 * YAP  # net + fee: executed once
    ev["backup_restore"] = {"export": exported, "restore_obligations": restored, "reimport": reimported,
                            "executed": executed7, "after_restore": after7,
                            "hot_nonce": [hot_before.nonce, hot_after.nonce],
                            "hot_balance": [hot_before.balance, hot_after.balance]}  # fmt: skip

    # 9 (final). reconciliation PASS, invariants hold, nothing frozen
    final = w.pass_now("final")
    inv = w.driver({"op": "invariant_check"})[0]
    assert inv["ok"] is True, inv
    assert w.q("SELECT name FROM system_flag WHERE active") == []
    runs = w.q("SELECT kind, run_trigger, result, ok FROM invariant_check_run ORDER BY finished_at")
    ev["final"] = {
        "reconcile": final,
        "invariant_check": inv,
        "chain_before": chain0,
        "chain_after": w.chain(),
        "ledger": w.ledger(),
        "network_fees": w.driver({"op": "singleton", "kind": "NETWORK_FEES"})[0],
        "runs_by_trigger": sorted({f"{k}:{t}:{r or ok}" for k, t, r, ok in runs}),
        "gateway_runs": w.gateway_runs,
    }
    assert any(t == "EVENT" and r == "PASS" for _k, t, r, _ok in runs), "the gateway's own EVENT runs PASS too"
    assert any(k == "INVARIANT" and t == "SCHEDULED" for k, t, _r, _ok in runs), "the worker's run at start"
