"""Test harness of the gateway service (M1.2, Agent B).

* :class:`Backend` — the application side, run as the REAL backend code in a subprocess
  (``python -m yapbet.transfers.withdrawals.testing``; the gateway never imports the application, REQ-B8).
* :func:`seed` — what the deployment bootstrap and Agent C's ingestion would have written (owner role): the network,
  the reserve addresses, the singleton accounts, users, staff and credited member deposits.
* :class:`ChainWatcher` — Agent C's real watcher over the test's chain: records the executed reserve transactions of
  the final blocks (``chain_tx``) and sets own intents ``FINAL`` in the block's transaction, as the gateway role.
* :class:`RemoteChain` / :func:`serve_chain` — a :class:`FakeChain` hosted by the test process and used by a gateway
  child process over a ``multiprocessing`` manager, so the child can be ``SIGKILL``ed without losing the chain.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from multiprocessing.managers import BaseManager
from pathlib import Path
from typing import Any

import psycopg

from tests.pgharness import REPO, GatewayTestDb, _url
from yapbet_gateway import db as gwdb
from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.decoder import decode_signed_tx
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.fees import FeePolicy
from yapbet_gateway.journal import Journal
from yapbet_gateway.lifecycle import ExpectedNetwork
from yapbet_gateway.model import (
    AccountState,
    Block,
    ChainParams,
    CometTxResult,
    Execution,
    NetworkIdentity,
    SubmitOutcome,
    TxInclusions,
)
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.service.engine import GatewayService
from yapbet_gateway.service.restore import export_missing, reimport_journal
from yapbet_gateway.signing import AdapterBroadcaster, Broadcaster, Signer
from yapbet_gateway.testing.fake_signer import FakeSigner

CHAIN_ID = "yapbet-localnet-1"
BACKEND_PY = REPO / "backend" / ".venv" / "bin" / "python"
APP = "yapbet_app_login"
OWNER = "yapbet_migrator"
YAP = 1_000_000

SINGLETONS = ("SUSPENSE_DEPOSIT", "OPERATOR_EQUITY", "GRANT_BUDGET", "UNCLAIMED", "OPERATOR_FEES", "NETWORK_FEES",
              "CHAIN_RESERVE")  # fmt: skip


class BackendError(Exception):
    def __init__(self, err: dict[str, Any]) -> None:
        super().__init__(f"{err.get('class')}: {err.get('detail')}")
        self.err = err

    @property
    def cls(self) -> str:
        return str(self.err.get("class"))


# --- the application (real backend code, subprocess) --------------------------------------------------------------


@dataclass
class Backend:
    db: GatewayTestDb

    def env(self, failpoints: str = "") -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_") and k != "VIRTUAL_ENV"}
        env.update(
            YAPBET_ENVIRONMENT="test",
            YAPBET_LOG_LEVEL="WARNING",
            YAPBET_APP_DATABASE_URL=_url(self.db.cluster.admin_url, self.db.name, APP),
            YAPBET_APP_DATABASE_PASSWORD_FILE=str(self.db.cluster.password_file(APP)),
        )
        if failpoints:
            env["YAPBET_FAILPOINTS"] = failpoints
        return env

    def argv(self, ops: list[dict[str, Any]]) -> list[str]:
        if not BACKEND_PY.exists():
            raise RuntimeError("backend venv missing: cd backend && uv sync --locked")
        return [str(BACKEND_PY), "-m", "yapbet.transfers.withdrawals.testing", json.dumps(ops)]

    def run(self, *ops: dict[str, Any], failpoints: str = "") -> list[Any]:
        r = subprocess.run(self.argv(list(ops)), env=self.env(failpoints), capture_output=True, text=True,
                           timeout=120, check=False)  # fmt: skip
        if r.returncode == -9:
            raise BackendKilled(r.stderr)
        try:
            out = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError) as e:
            raise RuntimeError(f"backend driver failed ({r.returncode}): {r.stdout}\n{r.stderr}") from e
        if "error" in out:
            raise BackendError(out["error"])
        results: list[Any] = out["results"]
        return results

    def start(self, *ops: dict[str, Any], failpoints: str = "") -> subprocess.Popen[str]:
        return subprocess.Popen(self.argv(list(ops)), env=self.env(failpoints), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)  # fmt: skip

    @staticmethod
    def result(p: subprocess.Popen[str], timeout: float = 60) -> list[Any]:
        stdout, _ = p.communicate(timeout=timeout)
        out = json.loads(stdout.strip().splitlines()[-1])
        if "error" in out:
            raise BackendError(out["error"])
        res: list[Any] = out["results"]
        return res

    # convenience
    def one(self, op: str, **args: Any) -> Any:
        return self.run({"op": op, **args})[0]

    def request(self, user: uuid.UUID, address_id: str, gross: int, *, exists: bool, **kw: Any) -> dict[str, Any]:
        w: dict[str, Any] = self.one("request", user_id=str(user), address_id=address_id, gross=gross,
                                     address_exists=exists, **kw)  # fmt: skip
        return w

    def approve(self, wid: str) -> dict[str, Any]:
        w: dict[str, Any] = self.one("approve", withdrawal_id=wid)
        return w

    def cancel(self, wid: str, actor: uuid.UUID, reason: str = "MEMBER_CANCELLED") -> dict[str, Any]:
        r: dict[str, Any] = self.one("cancel", withdrawal_id=wid, reason=reason, actor_user_id=str(actor))
        return r

    def run_once(self) -> dict[str, Any]:
        r: dict[str, Any] = self.one("run_once")
        return r

    def get(self, wid: str) -> dict[str, Any]:
        w: dict[str, Any] = self.one("get", withdrawal_id=wid)
        return w


class BackendKilled(Exception):
    pass


# --- seed (owner stands in for the deployment bootstrap and for Agent C's ingestion) ------------------------------


@dataclass
class Seeded:
    db: GatewayTestDb
    hot: str
    cold: str
    accounts: dict[str, uuid.UUID] = field(default_factory=dict)
    users: list[uuid.UUID] = field(default_factory=list)
    staff: uuid.UUID | None = None

    def owner(self) -> psycopg.Connection[Any]:
        return self.db.connect(OWNER)


def seed(db: GatewayTestDb, *, genesis_hash: str, hot: str, cold: str, hot_nonce: int = 0, cold_nonce: int = 0,
         params: ChainParams, cursor_height: int = 0) -> Seeded:  # fmt: skip
    s = Seeded(db, hot, cold)
    with db.connect(OWNER) as o:
        o.execute(
            """INSERT INTO chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee,
                      account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
               VALUES (%s, %s, 2, 'tyap', %s, %s, %s, %s, 1000000000000000, %s)""",
            (CHAIN_ID, bytes.fromhex(genesis_hash), params.min_fee, params.account_creation_fee, params.max_memo_bytes,
             params.max_tx_ttl_ms, cursor_height),
        )  # fmt: skip
        for role, addr, n in (("HOT", hot, hot_nonce), ("COLD", cold, cold_nonce)):
            o.execute(
                "INSERT INTO reserve_address (address, role, nonce_baseline, next_nonce) VALUES (%s, %s, %s, %s)",
                (addr, role, n, n),
            )
        for kind in SINGLETONS:
            aid = uuid.uuid4()
            o.execute("INSERT INTO ledger_account (id, kind) VALUES (%s, %s)", (aid, kind))
            s.accounts[kind] = aid
    return s


def create_user(s: Seeded, *, staff: bool = False) -> uuid.UUID:
    uid = uuid.uuid4()
    with s.owner() as o:
        o.execute(
            """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                     terms_version, terms_accepted_at)
               VALUES (%s, %s, %s, 'en', 'ACTIVE', now(), 18, 'test-1', now())""",
            (uid, f"{uid}@test.invalid", f"user {str(uid)[:8]}"),
        )
        if staff:
            o.execute("INSERT INTO staff_grant (user_id, role) VALUES (%s, 'OPERATOR')", (uid,))
        else:
            o.execute("INSERT INTO ledger_account (id, kind, user_id) VALUES (%s, 'MEMBER', %s)", (uuid.uuid4(), uid))
    return uid


def _inbound(o: psycopg.Connection[Any], s: Seeded, amount: int) -> bytes:
    """A chain_tx of an inbound transfer to the hot address (the owner stands in for the watcher)."""
    txid = secrets.token_bytes(32)
    h = int(o.execute("SELECT coalesce(max(height), 0) + 1 FROM chain_tx").fetchone()[0])  # type: ignore[index]
    o.execute(
        """INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient,
                  amount, fee, nonce) VALUES (%s, %s, %s, 0, %s, 'TRANSFER', %s, %s, %s, 1000, 0)""",
        (txid, secrets.token_bytes(32), 10_000_000 + h, 1_700_000_000_000 + h, _random_address(), s.hot, amount),
    )
    return txid


def fund_member(s: Seeded, user: uuid.UUID, amount: int) -> bytes:
    """P1: an inbound transfer credited to the member (DEPOSIT_CREDIT on arrival)."""
    with s.owner() as o, o.transaction():
        txid = _inbound(o, s, amount)
        dep = uuid.uuid4()
        o.execute("INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) "
                  "VALUES (%s, %s, 'MEMBER', 'CREDITED', %s)",
                  (dep, txid, user))  # fmt: skip
        member = o.execute("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (user,)).fetchone()
        assert member is not None
        entries = [(s.accounts["CHAIN_RESERVE"], -amount), (member[0], amount)]
        _post(o, "DEPOSIT_CREDIT", f"deposit:{txid.hex()}", entries,
              user_id=user, deposit_id=dep, yap_tx_id=txid)  # fmt: skip
    return txid


def fund_operator_fees(s: Seeded, amount: int) -> None:
    with s.owner() as o, o.transaction():
        txid = _inbound(o, s, amount)
        dep = uuid.uuid4()
        o.execute("INSERT INTO deposit (id, yap_tx_id, purpose, status) VALUES (%s, %s, 'OPERATOR_FEES', 'CREDITED')",
                  (dep, txid))  # fmt: skip
        _post(o, "OPERATOR_FUNDING", f"deposit:{txid.hex()}",
              [(s.accounts["CHAIN_RESERVE"], -amount), (s.accounts["OPERATOR_FEES"], amount)], deposit_id=dep,
              yap_tx_id=txid)  # fmt: skip


def _post(o: psycopg.Connection[Any], kind: str, key: str, entries: list[tuple[Any, int]], **refs: Any) -> None:
    pid = uuid.uuid4()
    cols = ", ".join(refs)
    marks = ", ".join(["%s"] * len(refs))
    o.execute(
        f"INSERT INTO posting (id, kind, idempotency_key, t, {cols}) VALUES (%s, %s, %s, now(), {marks})",  # type: ignore[arg-type]  # noqa: S608
        (pid, kind, key, *refs.values()),
    )
    for acct, amount in entries:
        o.execute("INSERT INTO entry (posting_id, account_id, amount) VALUES (%s, %s, %s)", (pid, acct, amount))


def verify_address(s: Seeded, address_id: str, txid: bytes) -> None:
    """Agent C's address verification by a credited deposit from it (owner stand-in)."""
    with s.owner() as o:
        o.execute(
            """UPDATE withdrawal_address SET status = 'VERIFIED', verified_at = now(), verified_by_yap_tx_id = %s
               WHERE id = %s""",
            (txid, uuid.UUID(address_id)),
        )


def _random_address() -> str:
    from yapbet_gateway.bech32m import encode_address

    return encode_address("tyap", secrets.token_bytes(32))


def random_address() -> str:
    return _random_address()


def balance(s: Seeded, kind: str, owner_id: uuid.UUID | str | None = None) -> int:
    with s.owner() as o:
        if owner_id is None:
            row = o.execute("SELECT balance FROM ledger_account WHERE kind = %s", (kind,)).fetchone()
        else:
            col = "user_id" if kind == "MEMBER" else "withdrawal_id"
            row = o.execute(f"SELECT balance FROM ledger_account WHERE kind = %s AND {col} = %s",  # type: ignore[arg-type]  # noqa: S608
                            (kind, uuid.UUID(str(owner_id)))).fetchone()  # fmt: skip
        return 0 if row is None else int(row[0])


def q(s: Seeded, sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with s.owner() as o:
        return o.execute(sql, params).fetchall()  # type: ignore[arg-type]


def ledger_invariants(s: Seeded) -> None:
    """ACC-1 (Σ = 0), ACC-4 (signs), ACC-9 (cache = Σ entries)."""
    assert q(s, "SELECT coalesce(sum(balance), 0) FROM ledger_account") == [(0,)]
    assert q(
        s,
        """SELECT count(*) FROM ledger_account WHERE (kind <> 'CHAIN_RESERVE' AND balance < 0)
                   OR (kind = 'CHAIN_RESERVE' AND balance > 0)""",
    ) == [(0,)]
    assert q(
        s,
        """SELECT count(*) FROM ledger_account a WHERE a.balance <>
                   (SELECT coalesce(sum(e.amount), 0) FROM entry e WHERE e.account_id = a.id)""",
    ) == [(0,)]


# --- watcher stand-in ---------------------------------------------------------------------------------------------


class ChainWatcher:
    """Agent C's REAL watcher (:class:`yapbet_gateway.watcher.Watcher`, gateway role) over the test's chain: records
    every executed reserve transaction of the final blocks after the cursor and sets own intents ``FINAL``.
    :meth:`run` returns how many intents became (or already were) ``FINAL`` in the blocks it read."""

    def __init__(self, db: GatewayTestDb, adapter: ChainAdapter, hrp: str = "tyap") -> None:
        self.db = db
        self.adapter = adapter
        self.hrp = hrp

    def run(self) -> int:
        from yapbet_gateway.watcher import Watcher

        with gwdb.connect(self.db.gateway_config()) as conn:
            report = Watcher(conn, self.adapter).run_once()
        return sum(len(b.finalised) for b in report.blocks)


# --- the fake chain across processes ------------------------------------------------------------------------------


class ChainManager(BaseManager):
    pass


@contextmanager
def serve_chain(chain: Any) -> Iterator[tuple[tuple[str, int], bytes]]:
    """Host ``chain`` for gateway child processes; yields ``(address, authkey)``."""
    ChainManager.register("chain", callable=lambda: chain)
    key = secrets.token_bytes(16)
    mgr = ChainManager(address=("127.0.0.1", 0), authkey=key)
    server = mgr.get_server()

    def serve() -> None:
        with contextlib.suppress(SystemExit):  # serve_forever ends with sys.exit(0) when stopped
            server.serve_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        yield server.address, key
    finally:
        server.stop_event.set()  # type: ignore[attr-defined]


class RemoteChain:
    """A :class:`ChainAdapter` (and broadcaster) forwarding to a :class:`FakeChain` in the test process."""

    def __init__(self, address: tuple[str, int], authkey: bytes) -> None:
        ChainManager.register("chain")
        m = ChainManager(address=address, authkey=authkey)
        m.connect()
        self._c: Any = m.chain()  # type: ignore[attr-defined]

    @property
    def name(self) -> str:
        return "fake-remote"

    @property
    def is_real(self) -> bool:
        return False

    def network_identity(self) -> NetworkIdentity:
        r: NetworkIdentity = self._c.network_identity()
        return r

    def params(self) -> ChainParams:
        r: ChainParams = self._c.params()
        return r

    def account(self, address: str) -> AccountState:
        r: AccountState = self._c.account(address)
        return r

    def block(self, height: int) -> Block | None:
        r: Block | None = self._c.block(height)
        return r

    def executed(self, sender: str, nonce: int) -> Execution:
        r: Execution = self._c.executed(sender, nonce)
        return r

    def tx_inclusions(self, yap_tx_id: str) -> TxInclusions:
        r: TxInclusions = self._c.tx_inclusions(yap_tx_id)
        return r

    def tx_by_cometbft_hash(self, cometbft_tx_hash: str) -> CometTxResult | None:
        r: CometTxResult | None = self._c.tx_by_cometbft_hash(cometbft_tx_hash)
        return r

    def submit(self, tx_bytes: bytes) -> SubmitOutcome:
        r: SubmitOutcome = self._c.submit(tx_bytes)
        return r


# --- building a service -------------------------------------------------------------------------------------------


@dataclass
class ServiceParts:
    db: GatewayTestDb
    adapter: ChainAdapter
    signer: Signer
    journal_path: Path
    workdir: Path
    expected: ExpectedNetwork
    pin: YapChainPin
    hot_key: str
    ttl_ms: int = 600_000
    broadcaster: Broadcaster | None = None
    with_reimporter: bool = True

    def build(self) -> GatewayService:
        reimporter = None
        if self.with_reimporter:
            db = self.db

            def reimporter(journal: Journal) -> int:
                # the restore procedure: export (gateway role) -> application rows (backend, app role) -> re-import
                with gwdb.connect(db.gateway_config()) as gw:
                    export = export_missing(gw, journal)
                if export["records"]:
                    Backend(db).one("restore_obligations", export=export)
                with db.connect(OWNER) as owner:
                    return reimport_journal(owner, journal)

        return GatewayService(
            conn=gwdb.connect(self.db.gateway_config()),
            adapter=self.adapter,
            signer=self.signer,
            broadcaster=self.broadcaster or AdapterBroadcaster(self.adapter),
            journal=Journal(self.journal_path, cut_torn_tail=True),
            pin_params=self.pin.params,
            expected=self.expected,
            fee_policy=FeePolicy.from_params(self.pin.params),
            hrp=self.pin.address_hrp,
            workdir=self.workdir,
            hot_key_name=self.hot_key,
            ttl_ms=self.ttl_ms,
            rebroadcast_s=0.0,
            reimporter=reimporter,
        )


def fake_world_chain(pin: YapChainPin, signer: FakeSigner, funded: dict[str, int]) -> FakeChain:
    return FakeChain(chain_id=CHAIN_ID, chain_params=pin.params, hrp=pin.address_hrp,
                     genesis_accounts={signer.address(k): v for k, v in funded.items()})  # fmt: skip


def wait_until(pred: Any, timeout: float = 30.0, interval: float = 0.05) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(interval)
    raise AssertionError("condition not reached within the timeout")


class JournalCheckingChain:
    """Hosted in front of a :class:`FakeChain`: records, for every submit, whether the bytes were already in the
    gateway's journal FILE (durable, re-read from disk) — the G4-before-G5 rule across a crash."""

    def __init__(self, chain: FakeChain, journal_path: Path) -> None:
        self.chain = chain
        self.journal_path = journal_path
        self.submits: list[tuple[str, bool]] = []

    def network_identity(self) -> NetworkIdentity:
        return self.chain.network_identity()

    def params(self) -> ChainParams:
        return self.chain.params()

    def account(self, address: str) -> AccountState:
        return self.chain.account(address)

    def block(self, height: int) -> Block | None:
        return self.chain.block(height)

    def executed(self, sender: str, nonce: int) -> Execution:
        return self.chain.executed(sender, nonce)

    def tx_inclusions(self, yap_tx_id: str) -> TxInclusions:
        return self.chain.tx_inclusions(yap_tx_id)

    def tx_by_cometbft_hash(self, cometbft_tx_hash: str) -> CometTxResult | None:
        return self.chain.tx_by_cometbft_hash(cometbft_tx_hash)

    def submit(self, tx_bytes: bytes) -> SubmitOutcome:
        txid = decode_signed_tx(tx_bytes).ids.yap_tx_id
        journaled = (
            self.journal_path.exists()
            and Journal(self.journal_path, cut_torn_tail=False).attempt_bytes(txid) == tx_bytes
        )
        self.submits.append((txid, journaled))
        return self.chain.submit(tx_bytes)


def run_child(db: GatewayTestDb, address: tuple[str, int], authkey: bytes, *, genesis_hash: str, journal: Path,
              workdir: Path, ticks: int = 1, failpoints: str = "",
              ttl_ms: int = 600_000) -> subprocess.CompletedProcess[str]:  # fmt: skip
    """The gateway service in a separate process (``tests/service/child.py``) against the hosted chain."""
    cfg = {"address": list(address), "authkey": authkey.hex(), "db_url": db.gateway_config().url,
           "db_password_file": str(db.gateway_config().password_file), "journal": str(journal),
           "workdir": str(workdir), "genesis_hash": genesis_hash, "ticks": ticks, "ttl_ms": ttl_ms}  # fmt: skip
    env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_GATEWAY_")}
    env["YAPBET_GATEWAY_ENVIRONMENT"] = "test"
    if failpoints:
        env["YAPBET_GATEWAY_FAILPOINTS"] = failpoints
    import sys

    return subprocess.run([sys.executable, "-m", "tests.service.child", json.dumps(cfg)], cwd=REPO / "gateway",
                          env=env, capture_output=True, text=True, timeout=120, check=False)  # fmt: skip
