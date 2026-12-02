"""Stream C end-to-end harness: a chain (C1 fake chain or C2 localnet), a migrated test database, the gateway's
watcher and reconciliation, and the **backend's** ``chain_ingest`` run as a subprocess (the gateway never imports
the application: ``python -m yapbet.transfers.deposits`` with the backend's virtualenv, like ``yapbet-migrate``).

The test stands in for the deployment bootstrap (owner role: ``chain_network`` + reserve addresses) and for the
application's sign-up (app role: users, member accounts are created by ingestion, deposit codes, staff).
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from tests.pgharness import BACKEND, GatewayTestDb
from yapbet_gateway import db as gwdb
from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.reconcile import Reconciler, ReconcileSettings, RunRecord, Trigger
from yapbet_gateway.signing import SignRequest
from yapbet_gateway.testing.fake_signer import FakeSigner
from yapbet_gateway.watcher import Watcher, WatchReport

OWNER = "yapbet_migrator"
APP = "yapbet_app_login"
GRANT_MEMO = "yapbet-grant-budget"
FEE_FLOAT_MEMO = "yapbet-fee-float"
EQUITY_MEMO = "yapbet-equity"
FAKE_KEYS = ("faucet", "alice", "bob", "hot", "cold", "outsider")


def backend_python() -> str:
    explicit = os.environ.get("YAPBET_BACKEND_PYTHON", "").strip()
    if explicit:
        return explicit
    venv = BACKEND / ".venv" / "bin" / "python"
    if not venv.exists():
        raise RuntimeError("backend virtualenv missing: run `cd backend && uv sync --locked`")
    return str(venv)


def new_code() -> str:
    return base64.b32encode(secrets.token_bytes(10)).decode("ascii")


@dataclass
class Stack:
    """One database + one chain + the stream C processes."""

    db: GatewayTestDb
    adapter: ChainAdapter
    funding: frozenset[str]
    conns: list[psycopg.Connection[Any]] = field(default_factory=list)

    # ------------------------------------------------------------------ connections
    def gateway(self) -> gwdb.Connection:
        conn = gwdb.connect(self.db.gateway_config())
        self.conns.append(conn)
        return conn

    def close(self) -> None:
        for c in self.conns:
            c.close()

    # ------------------------------------------------------------------ bootstrap (owner)
    def bootstrap(self, *, hot: str, cold: str, anchor: str, hot_nonce: int = 0, threshold: int = 10**15) -> None:
        ident = self.adapter.network_identity()
        params = self.adapter.params()
        with self.db.connect(OWNER) as owner:
            owner.execute(
                """INSERT INTO chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee,
                          account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
                   VALUES (%s, %s, 2, 'tyap', %s, %s, %s, %s, %s, %s)""",
                (ident.chain_id, bytes.fromhex(ident.genesis_hash), params.min_fee, params.account_creation_fee,
                 params.max_memo_bytes, params.max_tx_ttl_ms, threshold, ident.height),
            )  # fmt: skip
            for address, role, nonce in ((hot, "HOT", hot_nonce), (cold, "COLD", 0), (anchor, "ANCHOR", 0)):
                owner.execute(
                    """INSERT INTO reserve_address (address, role, nonce_baseline, next_nonce)
                       VALUES (%s, %s, %s, %s)""",
                    (address, role, nonce, nonce),
                )

    # ------------------------------------------------------------------ application stand-ins (app role)
    def user(self, *, status: str = "ACTIVE", staff: bool = False) -> uuid.UUID:
        uid = uuid.uuid4()
        with self.db.connect(APP) as app:
            app.execute("SET ROLE yapbet_app")
            app.execute(
                """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                         terms_version, terms_accepted_at)
                   VALUES (%s, %s, %s, 'en', %s, now(), 18, 'test-1', now())""",
                (uid, f"{uid}@test.invalid", f"user {str(uid)[:8]}", status),
            )
            if staff:
                app.execute("INSERT INTO staff_grant (user_id, role) VALUES (%s, 'OPERATOR')", (uid,))
        return uid

    def deposit_code(self, user_id: uuid.UUID) -> str:
        code = new_code()
        with self.db.connect(APP) as app:
            app.execute("SET ROLE yapbet_app")
            app.execute(
                "INSERT INTO deposit_code (id, user_id, code) VALUES (%s, %s, %s)", (uuid.uuid4(), user_id, code)
            )
        return code

    # ------------------------------------------------------------------ the processes
    def watch(self, conn: gwdb.Connection | None = None, **kw: Any) -> WatchReport:
        return Watcher(conn or self.gateway(), self.adapter, funding_addresses=self.funding, **kw).run_once()

    def ingest(self, *, repeat: int = 1, check: bool = True) -> list[dict[str, Any]]:
        """The backend's ``chain_ingest`` (subprocess, application role)."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_") and k != "VIRTUAL_ENV"}
        env.update(
            {
                "YAPBET_ENVIRONMENT": "test",
                "YAPBET_LOG_LEVEL": "WARNING",
                "YAPBET_APP_DATABASE_URL": self.db.gateway_config().url.replace("yapbet_gateway_login", APP),
                "YAPBET_APP_DATABASE_PASSWORD_FILE": str(self.db.cluster.password_file(APP)),
                "YAPBET_FUNDING_ADDRESSES": ",".join(sorted(self.funding)),
                "YAPBET_GRANT_FUNDING_MEMO": GRANT_MEMO,
                "YAPBET_FEE_FLOAT_FUNDING_MEMO": FEE_FLOAT_MEMO,
                "YAPBET_EQUITY_FUNDING_MEMO": EQUITY_MEMO,
            }
        )
        r = subprocess.run(
            [backend_python(), "-m", "yapbet.transfers.deposits", "--repeat", str(repeat)],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if check and r.returncode != 0:
            raise AssertionError(f"chain_ingest failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
        return [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]

    def backend(self, code: str) -> str:
        """Run a snippet of backend code as the application (staff actions, operator lift) and return its stdout.
        The snippet gets ``pool`` (application role, test settings)."""
        prelude = (
            "from yapbet.config import load_settings\nfrom yapbet.db.pool import open_pool\n"
            "s = load_settings()\npool = open_pool(s.app_db, max_size=2, wait=True)\n"
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_") and k != "VIRTUAL_ENV"}
        env.update(
            {
                "YAPBET_ENVIRONMENT": "test",
                "YAPBET_LOG_LEVEL": "WARNING",
                "YAPBET_APP_DATABASE_URL": self.db.gateway_config().url.replace("yapbet_gateway_login", APP),
                "YAPBET_APP_DATABASE_PASSWORD_FILE": str(self.db.cluster.password_file(APP)),
            }
        )
        r = subprocess.run(
            [backend_python(), "-c", prelude + code], env=env, capture_output=True, text=True, timeout=120, check=False
        )
        if r.returncode != 0:
            raise AssertionError(f"backend snippet failed:\n{r.stdout}\n{r.stderr}")
        return r.stdout

    def reserve_loss(self, yap_tx_id: str, operator: uuid.UUID, amount: int, fee: int) -> None:
        """The owner decision after a foreign transaction (accounting §9.5): ``RESERVE_LOSS`` from operator equity by
        exactly the transaction's amounts (stream A's posting kind, posted through the primitive)."""
        self.backend(
            "import uuid\n"
            "from yapbet.db.tx import transaction\n"
            "from yapbet.ledger.contracts import AccountKind as K, PostingKind\n"
            "from yapbet.ledger.posting import Entry, find_account, post\n"
            f"t = bytes.fromhex('{yap_tx_id}')\n"
            "with transaction(pool, strict_lock_order=True) as tx:\n"
            "    eq, cr, nf = (find_account(tx, k) for k in (K.OPERATOR_EQUITY, K.CHAIN_RESERVE, K.NETWORK_FEES))\n"
            f"    entries = [Entry(eq, -{amount + fee}), Entry(cr, {amount}), Entry(nf, {fee})]\n"
            "    post(tx, PostingKind.RESERVE_LOSS, f'loss:{t.hex()}', entries, yap_tx_id=t,\n"
            f"         actor_user_id=uuid.UUID('{operator}'), reason='owner decision: out-of-band reserve transfer')\n"
        )

    def operator_lift(self, operator: uuid.UUID) -> list[str]:
        """``yapbet.freeze.flags.lift`` of every flag by an operator (backend); returns "flag active" lines."""
        out = self.backend(
            "import uuid\n"
            "from yapbet.db.tx import transaction\n"
            "from yapbet.freeze import flags\n"
            f"op = uuid.UUID('{operator}')\n"
            "with transaction(pool, strict_lock_order=True) as tx:\n"
            "    for f in sorted(flags.FreezeFlag):\n"
            "        print(f.value, flags.lift(tx, f, actor_user_id=op, reason='verified PASS').active)\n"
        )
        return out.strip().splitlines()

    def reconciler(self, settings: ReconcileSettings | None = None, **kw: Any) -> Reconciler:
        return Reconciler(self.gateway(), self.adapter, settings or ReconcileSettings(ingest_wait_s=0), **kw)

    def reconcile(self, trigger: Trigger = Trigger.SCHEDULED, **kw: Any) -> RunRecord:
        return self.reconciler(**kw).run(trigger)

    # ------------------------------------------------------------------ reads (owner)
    def q(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        with self.db.connect(OWNER) as owner:
            owner.execute("SET search_path = yapbet")
            return owner.execute(sql, params).fetchall()  # type: ignore[arg-type]

    def one(self, sql: str, *params: Any) -> Any:
        rows = self.q(sql, *params)
        assert len(rows) == 1, rows
        return rows[0][0] if len(rows[0]) == 1 else rows[0]

    def balance(self, kind: str, user_id: uuid.UUID | None = None) -> int:
        if user_id is None:
            rows = self.q("SELECT balance FROM ledger_account WHERE kind = %s", kind)
        else:
            rows = self.q("SELECT balance FROM ledger_account WHERE kind = %s AND user_id = %s", kind, user_id)
        return int(rows[0][0]) if rows else 0

    def flags(self) -> dict[str, tuple[bool, str]]:
        return {str(n): (bool(a), str(c)) for n, a, c in self.q("SELECT name, active, cause FROM system_flag")}


# ====================================================================== C1 fake chain


@dataclass
class FakeWorld:
    chain: FakeChain
    signer: FakeSigner
    addr: dict[str, str]
    anchor: str
    nonces: dict[str, int] = field(default_factory=dict)

    def sign(self, key: str, to: str, amount: int, *, memo: bytes = b"", fee: int | None = None,
             nonce: int | None = None, expires_in_ms: int = 600_000) -> bytes:  # fmt: skip
        n = self.chain.account(self.addr[key]).nonce if nonce is None else nonce
        if fee is None:  # the creation surcharge when the recipient does not exist yet (F11)
            fee = 1000 if self.chain.account(to).exists else 1_001_000
        req = SignRequest(key_name=key, sender=self.addr[key], recipient=to, amount=amount, fee=fee, nonce=n,
                          expires_at_ms=self.chain.last_block_time_ms + expires_in_ms, memo=memo,
                          chain_id=self.chain.chain_id)  # fmt: skip
        return self.signer.encode_signed(req)

    def send(self, key: str, to: str, amount: int, *, memo: bytes = b"", block: bool = True, **kw: Any) -> str:
        raw = self.sign(key, to, amount, memo=memo, **kw)
        out = self.chain.submit(raw)
        assert out.kind.value in ("accepted", "already_known"), out
        if block:
            self.chain.produce_block()
        return TxIdentifiers.of(raw).yap_tx_id


def fake_world(pin: YapChainPin) -> FakeWorld:
    signer = FakeSigner(pin.address_hrp, list(FAKE_KEYS))
    addr = {k: signer.address(k) for k in FAKE_KEYS}
    balances = {"faucet": 10**13, "alice": 10**10, "bob": 10**10, "outsider": 10**10}
    chain = FakeChain(
        chain_id="yapbet-fake-1",
        chain_params=pin.params,
        hrp=pin.address_hrp,
        genesis_accounts={addr[k]: v for k, v in balances.items()},
    )
    anchor = chain.address_of(secrets.token_bytes(32))
    return FakeWorld(chain, signer, addr, anchor)


@contextmanager
def fake_stack(db: GatewayTestDb, pin: YapChainPin) -> Iterator[tuple[Stack, FakeWorld]]:
    w = fake_world(pin)
    stack = Stack(db, w.chain, frozenset({w.addr["faucet"]}))
    stack.bootstrap(hot=w.addr["hot"], cold=w.addr["cold"], anchor=w.anchor)
    try:
        yield stack, w
    finally:
        stack.close()


def fake_settings(world: FakeWorld, **kw: Any) -> dict[str, Any]:
    """Reconciler kwargs for the fake chain: consensus time is the test's, so "now" is the last block's time."""
    return {"settings": ReconcileSettings(ingest_wait_s=0, **kw), "wall_ms": lambda: world.chain.last_block_time_ms}


def write_path(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path
