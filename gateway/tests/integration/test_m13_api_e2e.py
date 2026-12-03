"""M1.3 integrated real-chain API scenario (M1.3 integration contracts §11; T-E2E-YAP) on the REAL pinned localnet.

Real processes (separate OS processes, as deployed): PostgreSQL 18, ``yapbet-migrate`` (the template), ``yapbet-api``
(uvicorn), ``yapbet-worker`` (chain ingest, withdrawals, ``advance_due``, outbox with the development **file** mail
sink), ``yapbet-gateway serve`` (watcher, second node, signing through the CLI bridge, reconciliation) against the
pinned 4-validator + full-node YapChain localnet. Every member and staff action goes through the public HTTP API with
a session cookie, ``X-CSRF-Token``, ``Origin`` and an ``Idempotency-Key`` (the client sends the ``__Host-`` cookie
explicitly: no TLS on localhost, §11.5). Operator steps run through ``yapbet-admin`` (CLI), chain steps through the
YapChain CLI (``yap``, signing offline in the localnet dev wallet) and the node RPC.

What is FAKE here (stated in the evidence): email delivery (the development file sink ``outbox.jsonl``), the test
clock (``yb_now()`` offset, advanced only through the owner-role test clock — never a timestamp ``UPDATE``),
test-generated keys and secrets, fictional users, the genesis-funded localnet key ``alice`` as the faucet stand-in.
Nothing else: no fake chain (C1), no SQL write to a domain table, no ``e2e_driver``. The test process reads the
database only to OBSERVE (the accounting trace, commitments, the stored rules salt) and labels those reads.

Localnet keys: ``alice`` = faucet stand-in (grant budget, ``GRANT_FUNDING_MEMO``), ``carol`` = operator funding
(fee float, ``FEE_FLOAT_FUNDING_MEMO``), ``bob`` = Bob's own CLI wallet (deposit with his code); a NEW key created in
the dev wallet receives Bob's withdrawal (an independently controlled wallet, unknown to the chain before).

The honest-localnet limitation F5 (a transaction included but failed cannot be produced by honest validators;
deployment-and-operations.md §3b.3) applies: this scenario has no failed-inclusion case; it is covered only by the
fake chain's byzantine proposer (C1, not real-chain evidence).

Evidence: ``$YAPBET_M13_EVIDENCE`` (default: the test's tmp dir) — a machine-readable JSON with the request
sequence, chain identifiers (yap_tx_id and CometBFT hash), heights, balances on chain and in the ledger, the
integer-yip accounting trace (every posting with kind, key and entries; balances after each step), expected vs
actual settlements, the canonical verification results and every negative case.
"""

from __future__ import annotations

import http.client
import json
import os
import secrets
import signal
import socket
import subprocess
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.integration.test_m12_e2e import (
    APP,
    BACKEND_BIN,
    E2E,
    FEE_FLOAT_MEMO,
    GRANT_MEMO,
    YAP,
    new_key,
    wait,
)
from tests.pgharness import REPO, GatewayTestDb, _url
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig
from yapbet_gateway.localnet import LocalnetAdapter
from yapbet_gateway.pin import YapChainPin

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]

ORIGIN = "https://yapbet.test"
OPERATOR_ID = "yapbet-m13-scenario"
DAY = 86_400
MIN_FEE, CREATION_FEE = 1_000, 1_000_000
VERIFY_SCRIPT = REPO / "backend" / "tests" / "support" / "canonical_verify.py"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# --- the HTTP client: one "browser" per person ----------------------------------------------------------------------


@dataclass
class Resp:
    status: int
    body: Any
    raw: bytes
    headers: dict[str, str]

    @property
    def data(self) -> Any:
        return self.body["data"]

    @property
    def code(self) -> str | None:
        return self.body.get("code") if isinstance(self.body, dict) else None

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.body.get("params") or {}) if isinstance(self.body, dict) else {}


@dataclass
class Browser:
    """A person's browser: the session cookie (sent explicitly, §11.5), the CSRF token, the login handle cookie."""

    name: str
    port: int
    log: list[dict[str, Any]]
    cookies: dict[str, str] = field(default_factory=dict)
    csrf: str | None = None
    email: str = ""
    user_id: str = ""

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        key: str | bool | None = None,
        origin: str | None = ORIGIN,
        csrf: bool = True,
        query: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Resp:
        if query:
            path += "?" + "&".join(f"{k}={v}" for k, v in query.items())
        headers = {"Accept": "application/json", **(extra_headers or {})}
        if origin:
            headers["Origin"] = origin
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if method != "GET" and csrf and self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        if key is True:
            key = str(uuid.uuid4())
        if isinstance(key, str):
            headers["Idempotency-Key"] = key
        raw = b""
        if body is not None:
            raw = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            conn.request(method, path, body=raw if body is not None else None, headers=headers)
            r = conn.getresponse()
            data = r.read()
            hdrs = {k.lower(): v for k, v in r.getheaders()}
            for k, v in r.getheaders():
                if k.lower() == "set-cookie":
                    name, _, rest = v.partition("=")
                    value = rest.split(";", 1)[0]
                    if "max-age=0" in v.lower() or not value:
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = value
        finally:
            conn.close()
        parsed = json.loads(data) if data else None
        code = parsed.get("code") if isinstance(parsed, dict) else None
        self.log.append(
            {
                "who": self.name,
                "method": method,
                "path": path.split("?")[0],
                "status": r.status,
                **({"code": code} if code else {}),
                **({"replayed": True} if hdrs.get("idempotent-replayed") == "true" else {}),
            }
        )
        return Resp(r.status, parsed, data, hdrs)

    def get(self, path: str, **query: Any) -> Resp:
        return self.request("GET", path, query=query or None)

    def post(self, path: str, body: Any = None, *, key: str | bool | None = True, **kw: Any) -> Resp:
        return self.request("POST", path, body, key=key, **kw)


def ok(r: Resp, status: int = 200) -> Any:
    assert r.status == status, f"{r.status} {r.body}"
    return r.data if r.body is not None else None


def problem(r: Resp, status: int, code: str) -> Resp:
    assert (r.status, r.code) == (status, code), f"expected {status} {code}, got {r.status} {r.body}"
    return r


# --- the scenario world ------------------------------------------------------------------------------------------


@dataclass
class M13(E2E):
    """The M1.2 harness (deployment bootstrap, worker, gateway, node control) plus the API process and M1.3 secrets."""

    secrets_dir: Path = Path()
    sink_dir: Path = Path()
    api_port: int = 0
    api: subprocess.Popen[bytes] | None = None
    api_runs: int = 0
    worker_runs: int = 0
    requests: list[dict[str, Any]] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # user_id -> name
    trace: list[dict[str, Any]] = field(default_factory=list)
    seen_postings: set[str] = field(default_factory=set)
    browsers: dict[str, Browser] = field(default_factory=dict)
    mail_seen: dict[str, int] = field(default_factory=dict)

    def backend_env(self, **extra: str) -> dict[str, str]:
        env = super().backend_env(**extra)
        env.update(
            YAPBET_FUNDING_ADDRESSES=f"{self.addr['alice']},{self.addr['carol']}",
            YAPBET_SESSION_KEY_FILE=str(self.secrets_dir / "k_session.hex"),
            YAPBET_MEMBER_ID_KEY_FILE=str(self.secrets_dir / "k_member.hex"),
            YAPBET_LOG_SIGNING_KEY_FILE=str(self.secrets_dir / "log-signing.key"),
            YAPBET_APP_ORIGIN=ORIGIN,
            YAPBET_OPERATOR_ID=OPERATOR_ID,
            YAPBET_OUTBOX_SINK="file",
            YAPBET_OUTBOX_SINK_DIR=str(self.sink_dir),
            YAPBET_OUTBOX_POLL_SECONDS="0.3",
            YAPBET_API_HOST="127.0.0.1",
            YAPBET_API_PORT=str(self.api_port),
        )
        env.update(extra)
        return env

    def gw_toml(self, *, ttl_ms: int = 600_000) -> Path:
        path = super().gw_toml(ttl_ms=ttl_ms)
        text = path.read_text(encoding="utf-8").replace(
            f'[funding]\naddresses = ["{self.addr["carol"]}"]',
            f'[funding]\naddresses = ["{self.addr["alice"]}", "{self.addr["carol"]}"]',
        )
        path.write_text(text, encoding="utf-8")
        return path

    # processes ---------------------------------------------------------------------------------------------------

    def start_api(self) -> None:
        self.api_runs += 1
        log = (self.tmp / f"api-{self.api_runs}.log").open("ab")
        self.api = subprocess.Popen([str(BACKEND_BIN / "yapbet-api")], env=self.backend_env(), stdout=log, stderr=log)

        def ready() -> bool:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.api_port, timeout=2)
                conn.request("GET", "/readyz")
                status = conn.getresponse().status
                conn.close()
            except OSError:
                return False
            return status == 200

        wait(ready, 60, "the API is ready")

    def stop_api(self) -> int | None:
        if self.api is None:
            return None
        self.api.send_signal(signal.SIGTERM)
        rc = self.api.wait(timeout=30)
        self.api = None
        return rc

    def start_worker(self) -> None:
        self.worker_runs += 1
        log = (self.tmp / "worker.log").open("ab")
        env = self.backend_env(
            YAPBET_WORKER_ID=f"worker-m13-{self.worker_runs}",
            YAPBET_WORKER_POLL_SECONDS="0.5",
            YAPBET_WORKER_HEARTBEAT_SECONDS="1",
            YAPBET_CHAIN_POLL_SECONDS="0.5",
            YAPBET_INVARIANT_INTERVAL_SECONDS="3600",
        )
        self.worker = subprocess.Popen([str(BACKEND_BIN / "yapbet-worker")], env=env, stdout=log, stderr=log)

    def advance(self, seconds: float, why: str) -> None:
        """The test clock (owner role, offsets only grow; §10) — never a timestamp UPDATE."""
        offset = self.db.advance_clock(seconds)
        self.evidence.setdefault("clock", []).append({"advance_s": seconds, "offset_s": offset, "why": why})

    def now(self) -> datetime:
        value: datetime = self.one("SELECT yb_now()")
        return value

    # mail (development file sink) --------------------------------------------------------------------------------

    def mails(self, to: str) -> list[dict[str, Any]]:
        path = self.sink_dir / "outbox.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if item.get("channel") == "EMAIL" and str(item["payload"].get("to", "")).lower() == to.lower():
                out.append({"template": item["template"], **item["payload"]})
        return out

    def code(self, to: str, template: str) -> str:
        """The newest code email of ``template`` to ``to`` that arrived after the last one read (the worker delivers
        it from the transactional outbox to ``outbox.jsonl``; at-least-once, so duplicates are skipped)."""
        seen = self.mail_seen.get(to, 0)

        def fresh() -> list[dict[str, Any]]:
            return [m for m in self.mails(to)[seen:] if m["template"] == template and "code" in m]

        found = wait(fresh, 60, f"a {template} email to {to}")
        self.mail_seen[to] = len(self.mails(to))
        return str(found[-1]["code"])

    # people ------------------------------------------------------------------------------------------------------

    def browser(self, name: str) -> Browser:
        b = Browser(name, self.api_port, self.requests)
        self.browsers[name] = b
        return b

    def sign_up(self, name: str) -> Browser:
        b = self.browser(name)
        b.email = f"{name.lower()}.{secrets.token_hex(3)}@example.test"
        ok(b.post("/api/v1/auth/login-requests", {"email": b.email, "locale": "en"}, key=None), 202)
        v = ok(b.post("/api/v1/auth/login-requests/verify", {"code": self.code(b.email, "signup_code")}, key=None))
        assert v["status"] == "SIGNUP_REQUIRED", v
        s = ok(
            b.post(
                "/api/v1/auth/signup",
                {
                    "signup_ticket": v["signup_ticket"],
                    "display_name": name,
                    "locale": "en",
                    "age_confirmed": True,
                    "terms_version": "2026-12",
                },
                key=None,
            ),
            201,
        )
        b.csrf, b.user_id = s["csrf_token"], s["user"]["user_id"]
        self.names[b.user_id] = name
        return b

    def log_in(self, b: Browser) -> None:
        ok(b.post("/api/v1/auth/login-requests", {"email": b.email}, key=None), 202)
        v = ok(b.post("/api/v1/auth/login-requests/verify", {"code": self.code(b.email, "login_code")}, key=None))
        assert v["status"] == "SIGNED_IN", v
        b.csrf, b.user_id = v["session"]["csrf_token"], v["session"]["user"]["user_id"]
        self.names[b.user_id] = b.name

    def step_up(self, b: Browser) -> None:
        ok(b.post("/api/v1/auth/step-up/email-code", key=None), 202)
        ok(b.post("/api/v1/auth/step-up/email-code/verify", {"code": self.code(b.email, "step_up_code")}, key=None))
        b.csrf = ok(b.get("/api/v1/auth/session"))["csrf_token"]  # rotated with the session (SEC-SE5)

    # observation (owner reads; labelled in the evidence) ---------------------------------------------------------

    def label(self, kind: str, user_id: Any, market_id: Any, challenge_id: Any) -> str:
        if kind == "MEMBER":
            return f"member:{self.names.get(str(user_id), str(user_id))}"
        if kind in ("MARKET_ESCROW", "CHALLENGE_ESCROW"):
            item = market_id or challenge_id
            return f"{kind.lower()}:{self.evidence.get('aliases', {}).get(str(item), str(item))}"
        return kind.lower()

    def snapshot(self, step: str) -> dict[str, Any]:
        """New postings since the last snapshot (kind, key, entries in yip) and the balances after the step: member
        balances **from the API** (getYapBalance), ledger singletons observed in the database."""
        rows = self.q(
            """SELECT p.id::text, p.kind::text, p.idempotency_key, a.kind::text, a.user_id, a.market_id, a.challenge_id,
                      e.amount, encode(p.yap_tx_id, 'hex')
                 FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                ORDER BY p.created_txid, p.t, p.id, e.amount"""
        )
        postings: dict[str, dict[str, Any]] = {}
        for pid, kind, key, akind, uid, mid, chid, amount, txid in rows:
            if pid in self.seen_postings:
                continue
            p = postings.setdefault(
                pid, {"kind": kind, "key": key, "entries": {}, **({"yap_tx_id": txid} if txid else {})}
            )
            p["entries"][self.label(akind, uid, mid, chid)] = int(amount)
        for pid, p in postings.items():
            assert sum(p["entries"].values()) == 0, p  # every posting balances (ACC-2)
            self.seen_postings.add(pid)
        members = {}
        for name, b in self.browsers.items():
            if b.user_id and name != "Operator":
                r = b.get("/api/v1/users/me/wallet")
                if r.status == 200:
                    members[name] = {k: int(v) for k, v in r.data["balance"].items()}
        singletons = {
            k.lower(): int(v)
            for k, v in self.q(
                """SELECT kind::text, sum(balance) FROM ledger_account WHERE kind NOT IN ('MEMBER','MARKET_ESCROW',
                      'CHALLENGE_ESCROW') GROUP BY kind ORDER BY kind"""
            )
        }
        escrows = {
            self.label(k, None, m, c): int(bal)
            for k, m, c, bal in self.q(
                """SELECT kind::text, market_id, challenge_id, balance FROM ledger_account
                WHERE kind IN ('MARKET_ESCROW','CHALLENGE_ESCROW') AND balance <> 0"""
            )
        }
        snap = {
            "step": step,
            "postings": list(postings.values()),
            "balances_after": {"members_api": members, "ledger_singletons_db": singletons, "open_escrows_db": escrows},
        }
        total = self.one("SELECT sum(balance) FROM ledger_account")
        assert total == 0, f"ACC-1: the ledger sums to {total}"
        self.trace.append(snap)
        return snap

    def rules_fields(self, cid: str, mid: str) -> dict[str, Any]:
        """The rules record re-presented from the stored rows and the salt of revision 0007 (an owner read, labelled
        "observed"); the verifier checks that it hashes to the rules_hash the log and the API carry."""
        row = self.one(
            """SELECT r.question, r.yes_means, r.source_text, r.created_at, r.salt, m.close_at, m.resolve_by,
                      m.ambiguity_rule::text, m.policy_version, m.created_by_user_id, m.resolver_user_id,
                      m.reviewer_user_id,
                      c.language, p.min_stake, p.stake_cap, p.dispute_window_s, p.resolver_may_predict,
                      p.subject_may_predict
                 FROM market_rules r JOIN market m ON m.id = r.market_id JOIN community c ON c.id = m.community_id
                 JOIN community_policy p ON p.community_id = m.community_id AND p.version = m.policy_version
                WHERE r.market_id = %s AND r.version = 1""",
            uuid.UUID(mid),
        )
        cmids = {
            str(u): str(cm)
            for u, cm in self.q("SELECT user_id, cmid FROM membership_cmid WHERE community_id = %s", uuid.UUID(cid))
        }
        return {
            "community_id": cid,
            "market_id": mid,
            "rules_version": "1",
            "creator": cmids[str(row[9])],
            "question": row[0],
            "yes_means": row[1],
            "source": row[2],
            "language": row[12],
            "close_at": _fmt(row[5]),
            "resolve_by": _fmt(row[6]),
            "resolver": cmids[str(row[10])],
            "reviewer": None if row[11] is None else cmids[str(row[11])],
            "ambiguity_rule": row[7],
            "visibility": "OPEN",
            "subject": None,
            "subject_consented_at": None,
            "resolver_may_predict": row[16],
            "subject_may_predict": row[17],
            "min_stake": str(row[13]),
            "stake_cap": str(row[14]),
            "dispute_window_seconds": str(row[15]),
            "policy_version": str(row[8]),
            "opened_at": _fmt(row[3]),
            "salt": bytes(row[4]).hex(),
        }


def _yip(value: Any) -> int:
    """A ``yap --json`` amount: decimal yip, or the display form ``"38.999000 YAP (38999000 yip)"``."""
    text = str(value)
    return int(text.rsplit("(", 1)[1].split(" ", 1)[0]) if "(" in text else int(text)


def _yap_cli(cfg: dict[str, Any], image: str, *args: str) -> dict[str, Any]:
    """The YapChain CLI (``yap network … --json``) against the own node, from the host network."""
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    r = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "host",
            "--entrypoint",
            "/usr/local/bin/yap",
            image,
            "network",
            "--rpc",
            own,
            "--chain-id",
            cfg["chain_id"],
            "--json",
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, f"yap network {args}: {r.stdout} {r.stderr}"
    out: dict[str, Any] = json.loads(r.stdout)
    return out


@pytest.fixture
def m13(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[M13]:
    with scenario_world(M13, gateway_db, pin, tmp_path, evidence_var="YAPBET_M13_EVIDENCE",
                        evidence_name="m13-evidence.json") as w:  # fmt: skip
        yield w


@contextmanager
def scenario_world[T: M13](cls: type[T], gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path, *,
                           evidence_var: str, evidence_name: str,
                           finish: Callable[[T], None] | None = None) -> Iterator[T]:  # fmt: skip
    """The integrated scenario world (shared by the M1.3 and the M1.5 scenario): the localnet configuration, the
    gateway's hot key, test-generated application secrets; at the end every process stops, stopped nodes restart
    and the evidence is written (``finish`` may post-process it first)."""
    if os.environ.get("YAPBET_LOCALNET") != "1" or not os.environ.get("YAPBET_LOCALNET_CONFIG"):
        pytest.skip("needs YAPBET_LOCALNET=1 and YAPBET_LOCALNET_CONFIG=<dir>/yapbet-localnet.json")
    for tool in ("yapbet-worker", "yapbet-api", "yapbet-admin"):
        if not (BACKEND_BIN / tool).exists():
            pytest.fail("the backend environment is missing: cd backend && uv sync --locked")
    cfg = json.loads(Path(os.environ["YAPBET_LOCALNET_CONFIG"]).read_text(encoding="utf-8"))
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    bridge = CliBridge(
        CliBridgeConfig(
            pin.yapchain_image.image, own, cfg["chain_id"], Path(cfg["wallet"]), Path(cfg["password_file"])
        ),
        fee_policy=None,
        unchecked_fees_for_tests=True,
    )
    for d in ("world-sign", "signing-tmp"):
        (tmp_path / d).mkdir()
        (tmp_path / d).chmod(0o777)
    hot_key = f"m13hot{secrets.token_hex(4)}"
    hot = new_key(cfg, pin.yapchain_image.image, hot_key)
    secrets_dir, sink_dir = tmp_path / "app-secrets", tmp_path / "mail-sink"
    secrets_dir.mkdir(mode=0o700)
    sink_dir.mkdir()
    for name in ("k_session.hex", "k_member.hex"):  # generated at test time, never committed (contracts §5.3)
        (secrets_dir / name).write_text(secrets.token_hex(32) + "\n", encoding="utf-8")
        (secrets_dir / name).chmod(0o600)
    w = cls(
        cfg,
        pin,
        gateway_db,
        tmp_path,
        LocalnetAdapter(own),
        bridge,
        hot_key,
        hot,
        cold=encode_address("tyap", secrets.token_bytes(32)),
        anchor=encode_address("tyap", secrets.token_bytes(32)),
        sink=encode_address("tyap", secrets.token_bytes(32)),
        secrets_dir=secrets_dir,
        sink_dir=sink_dir,
        api_port=_free_port(),
    )
    try:
        yield w
    finally:
        w.stop_api()
        w.stop_gateway(kill=True)
        w.stop_worker()
        try:
            w.nodes("start", *cfg["nodes"])
            w.localnet("wait", "--dir", cfg["dir"], "--timeout", "240")
        except subprocess.SubprocessError as e:  # pragma: no cover - reported, not hidden
            print(f"localnet restart after the test failed: {e}", flush=True)
        w.evidence["requests"] = w.requests
        w.evidence["accounting_trace"] = w.trace
        if finish is not None:
            finish(w)
        path = Path(os.environ.get(evidence_var, tmp_path / evidence_name))
        path.write_text(json.dumps(w.evidence, indent=2, default=str), encoding="utf-8")
        print(f"{evidence_var} written to {path} ({len(w.requests)} API requests)", flush=True)


# --- independent expectations (plain integer arithmetic, accounting §5.2; not compute_settlement) --------------------


def pool_payouts(stakes: list[tuple[str, str, int]], outcome: str) -> dict[str, int]:
    """Winner-takes-pool pro rata in yip with the 1-yip residuals to the largest remainders (ties: first stake)."""
    total = sum(s for _, _, s in stakes)
    winners: dict[str, int] = {}
    order: list[str] = []
    for who, side, s in stakes:
        if side == outcome:
            winners[who] = winners.get(who, 0) + s
            if who not in order:
                order.append(who)
    w_total = sum(winners.values())
    if w_total in (0, total):  # one-sided: refunds
        out: dict[str, int] = {}
        for who, _, s in stakes:
            out[who] = out.get(who, 0) + s
        return out
    shares = {who: total * winners[who] // w_total for who in order}
    rema = {who: total * winners[who] % w_total for who in order}
    residual = total - sum(shares.values())
    for who in sorted(order, key=lambda x: (-rema[x], order.index(x)))[:residual]:
        shares[who] += 1
    return {**{who: 0 for who, _, _ in stakes}, **shares}


def residual(total: int, winners: list[int], winning_pool: int) -> int:
    """Yip left after flooring every winner's pro-rata share (accounting §5.2)."""
    return total - sum(total * x // winning_pool for x in winners)


# --- the scenario --------------------------------------------------------------------------------------------------


def test_m13_api_scenario_on_the_real_localnet(m13: M13) -> None:
    w = m13
    ev = w.evidence
    ev["fake_vs_real"] = {
        "real": [
            "YapChain localnet 093927a (4 validators + own full node)",
            "gateway signing via the CLI bridge",
            "PostgreSQL 18",
            "yapbet-api (uvicorn) over HTTP",
            "yapbet-worker",
            "yapbet-gateway serve",
        ],
        "fake": [
            "email delivery: development file sink outbox.jsonl",
            "test clock (owner-role offset of yb_now())",
            "test-generated keys and secrets",
            "fictional users",
            "localnet genesis key 'alice' as the faucet",
        ],
        "observed_from_db_not_written": ["accounting trace", "settlement commitments", "stored rules salt"],
    }

    # ============ 0. deployment bootstrap (CLI) ==================================================================
    ident = w.adapter.network_identity()
    p = w.pin.params
    key = w.admin("generate-log-key", "--out", str(w.secrets_dir / "log-signing.key"))
    boot = {
        "ledger": w.admin("bootstrap-ledger"),
        "network": w.admin(
            "register-network",
            "--chain-id",
            ident.chain_id,
            "--genesis-hash",
            ident.genesis_hash,
            "--min-fee",
            str(p.min_fee),
            "--account-creation-fee",
            str(p.account_creation_fee),
            "--max-memo-bytes",
            str(p.max_memo_bytes),
            "--max-tx-ttl-ms",
            str(p.max_tx_ttl_ms),
            "--second-node-threshold",
            str(100_000 * YAP),
            "--start-height",
            str(ident.height),
        ),
        "reserve": [
            w.admin("register-reserve", "--address", a, "--role", r)
            for a, r in ((w.hot, "HOT"), (w.cold, "COLD"), (w.anchor, "ANCHOR"))
        ],
        "log_key": {**key, **w.admin("register-log-key")},
        "start_height": ident.height,
    }
    operator_email = f"operator.{secrets.token_hex(3)}@example.test"
    op = w.admin("create-staff", "--email", operator_email, "--display-name", "Operator", "--role", "OPERATOR")
    operator_id = op["user_id"]
    boot["operator"] = op
    boot["grant_policy_v1"] = w.admin("publish-grant-policy", "--operator", operator_id)
    ev["bootstrap"] = boot
    w.start_worker()
    w.start_gateway()
    w.start_api()
    keys = ok(w.browser("Public").get("/api/v1/verification/keys"))
    assert keys["record"]["keys"][0]["key_id"] == key["key_id"]

    # ============ 1. fund the reserve: grant budget (faucet stand-in) and operator funding (fee float) ===========
    grant_fund = w.send("alice", w.hot, 1_000 * YAP, memo=GRANT_MEMO)
    fee_fund = w.send("carol", w.hot, 50 * YAP, memo=FEE_FLOAT_MEMO)
    heights = {"grant_budget_funding": w.executed(grant_fund), "operator_fee_float": w.executed(fee_fund)}

    def deposit_state(tx: str) -> Any:
        rows = w.q("SELECT status::text, purpose::text FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(tx))
        return rows[0] if rows else None

    wait(
        lambda: (
            deposit_state(grant_fund) == ("CREDITED", "GRANT_BUDGET")
            and deposit_state(fee_fund) == ("CREDITED", "OPERATOR_FEES")
        ),
        120,
        "funding credited",
    )
    ev["funding"] = {
        "grant_budget": {
            "yap_tx_id": grant_fund,
            "height": heights["grant_budget_funding"],
            "amount": 1_000 * YAP,
            "memo": GRANT_MEMO,
            "from": "alice (faucet stand-in)",
        },
        "fee_float": {
            "yap_tx_id": fee_fund,
            "height": heights["operator_fee_float"],
            "amount": 50 * YAP,
            "memo": FEE_FLOAT_MEMO,
            "from": "carol (operator)",
        },
    }
    w.snapshot("1 funding: grant budget and operator fee float")

    # ============ 2. sign-up (email codes from the dev sink), private community, invitations, joins ==============
    alice = w.sign_up("Alice")
    community = ok(
        alice.post(
            "/api/v1/communities",
            {
                "name": "Bus stop bets",
                "locale": "en",
                "description": "Friends only.",
                "policy": {
                    "min_stake": str(1 * YAP),
                    "stake_cap": str(1_000 * YAP),
                    "dispute_window": "PT24H",
                    "challenges_enabled": True,
                },
            },
        ),
        201,
    )
    cid = community["community_id"]
    w.advance(7 * DAY + 1, "SEC-GR3: community older than 24 h, inviter account older than 7 days")
    invite = ok(alice.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 10, "expires_in": "P30D"}), 201)
    code = invite["code"]
    preview = ok(w.browser("Anon").get(f"/api/v1/invitations/{code}"))
    hrv = preview.get("house_rules_version", 1)
    people: dict[str, Browser] = {}
    grants: dict[str, Any] = {}
    for name in ("Bob", "Carol"):
        b = w.sign_up(name)
        people[name] = b
        j = ok(b.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": hrv}), 201)
        grants[name] = j["welcome_grant"]
        assert j["welcome_grant"]["status"] == "CREDITED", j
    bob, carol = people["Bob"], people["Carol"]
    # negative: duplicate welcome grant — a claim after the credit is refused, nothing posted
    dup = problem(bob.post("/api/v1/users/me/wallet/welcome-grant/claim"), 409, "GRANT_UNAVAILABLE")
    ev.setdefault("negative", {})["duplicate_welcome_grant"] = {
        "status": dup.status,
        "code": dup.code,
        "params": dup.params,
        "chain": "real processes, ledger only",
        "grant_postings_bob": w.one(
            "SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", uuid.UUID(bob.user_id)
        ),
    }
    assert ev["negative"]["duplicate_welcome_grant"]["grant_postings_bob"] == 1
    # negative: daily cap reached (policy v2: cap 2, already 2 today) → Dave REFUSED/DAILY_CAP, claimable later
    w.admin("publish-grant-policy", "--operator", operator_id, "--daily-cap", "2")
    dave = people["Dave"] = w.sign_up("Dave")
    j = ok(dave.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": hrv}), 201)
    assert (j["welcome_grant"]["status"], j["welcome_grant"]["refusal_reason"]) == ("REFUSED", "DAILY_CAP"), j
    grants["Dave_at_join"] = j["welcome_grant"]
    # negative: paused (policy v3) → Erin REFUSED/PAUSED; unpaused (v4, cap 3) → Erin's claim CREDITED
    w.admin("publish-grant-policy", "--operator", operator_id, "--paused", "--daily-cap", "3")
    erin = people["Erin"] = w.sign_up("Erin")
    j = ok(erin.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": hrv}), 201)
    assert (j["welcome_grant"]["status"], j["welcome_grant"]["refusal_reason"]) == ("REFUSED", "PAUSED"), j
    grants["Erin_at_join"] = j["welcome_grant"]
    problem(erin.post("/api/v1/users/me/wallet/welcome-grant/claim"), 409, "GRANT_UNAVAILABLE")  # still paused
    w.admin("publish-grant-policy", "--operator", operator_id, "--daily-cap", "3")
    grants["Erin_retry"] = ok(erin.post("/api/v1/users/me/wallet/welcome-grant/claim"), 201)
    assert grants["Erin_retry"]["status"] == "CREDITED", grants["Erin_retry"]
    still = problem(dave.post("/api/v1/users/me/wallet/welcome-grant/claim"), 409, "GRANT_UNAVAILABLE")
    assert still.params.get("reason") == "DAILY_CAP", still.body
    now = w.now()
    next_day = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    w.advance((next_day - now).total_seconds(), "the next UTC day (daily grant cap window)")
    grants["Dave_retry_next_day"] = ok(dave.post("/api/v1/users/me/wallet/welcome-grant/claim"), 201)
    assert grants["Dave_retry_next_day"]["status"] == "CREDITED"
    ev["negative"]["grant_daily_cap_then_later_retry"] = {
        "at_join": grants["Dave_at_join"],
        "same_day_retry": still.params,
        "next_day": grants["Dave_retry_next_day"],
    }
    ev["negative"]["grant_paused_then_retry"] = {"at_join": grants["Erin_at_join"], "retry": grants["Erin_retry"]}
    ev["grants"] = grants
    # Frank: signed up, never invited (unauthorized community access)
    frank = w.sign_up("Frank")
    for name, b in people.items():
        bal = ok(b.get("/api/v1/users/me/wallet"))["balance"]
        assert int(bal["available"]) == 100 * YAP, (name, bal)
    w.snapshot("2 sign-ups, community, joins and welcome grants (incl. daily cap and pause)")

    # ============ 3. Bob deposits 25 YAP from his own CLI wallet with his deposit code ===========================
    instr = ok(bob.get("/api/v1/users/me/wallet/deposit-instructions"))
    assert instr["reserve_address"] == w.hot
    dep = w.send("bob", w.hot, 25 * YAP, memo=instr["deposit_code"])
    dep_height = w.executed(dep)
    wait(lambda: deposit_state(dep) == ("CREDITED", "MEMBER"), 120, "bob's deposit credited")
    bal = ok(bob.get("/api/v1/users/me/wallet"))["balance"]
    assert int(bal["available"]) == 125 * YAP, bal
    hist = ok(bob.get("/api/v1/users/me/wallet/history"))
    assert hist[0]["reason"] == "DEPOSIT" and hist[0]["yap_tx_id"] == dep and int(hist[0]["delta"]) == 25 * YAP
    ev["deposit"] = {
        "yap_tx_id": dep,
        "height": dep_height,
        "amount": 25 * YAP,
        "memo": instr["deposit_code"],
        "from": w.addr["bob"],
        "api_history_head": hist[0],
    }
    w.snapshot("3 Bob's deposit (CLI wallet, deposit code)")

    # ============ 4. market M1 (undisputed YES) ==================================================================
    aliases = ev.setdefault("aliases", {})
    receipts: list[dict[str, Any]] = []

    def market(creator: Browser, alias: str, **extra: Any) -> str:
        close = w.now() + timedelta(minutes=20)
        body = {
            "question": f"{alias}: will the 9:05 bus be on time on Monday?",
            "yes_criteria": "Arrives by 09:06.",
            "source": "City transit live board",
            "close_at": close.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "resolve_by": (close + timedelta(days=2)).astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "ambiguity_rule": "INVALID",
            "prohibited_categories_confirmed": True,
            "influence_declaration": "NO",  # D76 (M1.6): the creator's outcome-influence declaration is required
            **extra,
        }
        mid = str(ok(creator.post(f"/api/v1/communities/{cid}/markets", body), 201)["market_id"])
        aliases[mid] = alias
        return mid

    def predict(b: Browser, mid: str, side: str, stake: int, **kw: Any) -> Resp:
        body = {"side": side, "stake": str(stake), "influence_declaration": "NO"}  # D76 (M1.6): first prediction
        r = b.post(f"/api/v1/markets/{mid}/predictions", body, **kw)
        if r.status == 201:
            receipts.append({"who": b.name, "market_id": mid, "receipt_id": r.data["receipt"]["receipt_id"]})
        return r

    m1 = market(alice, "M1")
    ok(predict(bob, m1, "YES", 30 * YAP), 201)
    ok(predict(carol, m1, "NO", 20 * YAP), 201)
    # negatives on the real processes
    neg = ev["negative"]
    unknown = str(uuid.uuid4())
    hidden_c, unknown_c = frank.get(f"/api/v1/communities/{cid}"), frank.get(f"/api/v1/communities/{unknown}")
    hidden_m, unknown_m = frank.get(f"/api/v1/markets/{m1}"), frank.get(f"/api/v1/markets/{unknown}")
    hidden_l = frank.get(f"/api/v1/communities/{cid}/log/entries")
    for r in (hidden_c, unknown_c, hidden_m, unknown_m, hidden_l):
        problem(r, 404, "NOT_FOUND")

    def strip(body: Any) -> Any:
        return {k: v for k, v in body.items() if k not in ("request_id", "instance", "server_time", "time")}

    assert strip(hidden_c.body) == strip(unknown_c.body) and strip(hidden_m.body) == strip(unknown_m.body)
    neg["unauthorized_community_access"] = {
        "community": hidden_c.status,
        "market": hidden_m.status,
        "log": hidden_l.status,
        "body_equal_to_unknown_id": True,
    }
    problem(predict(frank, m1, "YES", 1 * YAP), 404, "NOT_FOUND")
    problem(
        bob.request(
            "POST", f"/api/v1/markets/{m1}/predictions", {"side": "YES", "stake": str(YAP)}, key=True, csrf=False
        ),
        403,
        "CSRF_FAILED",
    )
    problem(
        Browser("NoSession", w.api_port, w.requests).post(
            f"/api/v1/markets/{m1}/predictions", {"side": "YES", "stake": str(YAP)}
        ),
        401,
        "NOT_AUTHENTICATED",
    )
    problem(bob.get("/api/v1/staff/wallet/reconciliation"), 404, "NOT_FOUND")  # a member calls a staff operation
    before = w.one("SELECT count(*) FROM posting")
    problem(predict(carol, m1, "NO", 500 * YAP), 422, "INSUFFICIENT_BALANCE")  # below the cap, above the balance
    problem(predict(carol, m1, "YES", 1 * YAP), 422, "OTHER_SIDE")
    problem(predict(alice, m1, "YES", 1 * YAP), 403, "RESOLVER_CANNOT_PREDICT")
    assert w.one("SELECT count(*) FROM posting") == before
    neg["insufficient_balance"] = {"status": 422, "code": "INSUFFICIENT_BALANCE", "postings_added": 0}
    neg["unauthorized_market_operations"] = {
        "non_member_predicts": 404,
        "no_csrf": "403 CSRF_FAILED",
        "no_session": "401",
        "member_calls_staff_operation": 404,
        "resolver_predicts": "403 RESOLVER_CANNOT_PREDICT",
    }
    w.snapshot("4a M1 predictions (Bob YES 30, Carol NO 20)")
    # worker restart during the scenario: M1 must still close and settle
    w.stop_worker()
    w.start_worker()
    neg["worker_restart"] = {"at": "M1 open with stakes", "worker_runs": w.worker_runs}
    w.advance(21 * 60, "M1 close_at passed")
    wait(lambda: w.one("SELECT status::text FROM market WHERE id = %s", uuid.UUID(m1)) == "CLOSED", 60, "M1 closed")
    problem(predict(bob, m1, "YES", 1 * YAP), 409, "MARKET_CLOSED")
    neg["prediction_after_close"] = "409 MARKET_CLOSED"
    problem(
        carol.post(
            f"/api/v1/markets/{m1}/resolution", {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "I say NO."}]}
        ),
        403,
        "NOT_ELIGIBLE",
    )
    ok(
        alice.post(
            f"/api/v1/markets/{m1}/resolution",
            {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "The board showed 09:05."}]},
        ),
        201,
    )
    w.advance(DAY + 1, "M1 dispute window passed")
    wait(lambda: w.one("SELECT status::text FROM market WHERE id = %s", uuid.UUID(m1)) == "SETTLED", 60, "M1 settled")
    exp_m1 = pool_payouts([("Bob", "YES", 30 * YAP), ("Carol", "NO", 20 * YAP)], "YES")
    assert exp_m1 == {"Bob": 50 * YAP, "Carol": 0}  # contracts §7.3
    s1 = ok(bob.get(f"/api/v1/markets/{m1}/settlement"))
    dup_settle = alice.post(
        f"/api/v1/markets/{m1}/resolution", {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "again"}]}
    )
    assert dup_settle.status in (409, 403), dup_settle.body
    assert w.one("SELECT count(*) FROM settlement WHERE market_id = %s", uuid.UUID(m1)) == 1
    assert (
        w.one("SELECT count(*) FROM posting WHERE market_id = %s AND kind IN ('SETTLEMENT','REFUND')", uuid.UUID(m1))
        == 1
    )
    neg["duplicate_settlement"] = {
        "second_proposal": f"{dup_settle.status} {dup_settle.code}",
        "settlements": 1,
        "settlement_postings": 1,
    }
    w.snapshot("4b M1 settled (worker, window end)")

    # ============ 5. market M2 (disputed: proposal NO, named reviewer Dave CHANGE → YES) ========================
    m2 = market(alice, "M2", reviewer_member_id=member_id(w, alice, cid, dave))
    ok(predict(bob, m2, "YES", 10 * YAP), 201)
    ok(predict(carol, m2, "NO", 10 * YAP), 201)
    ok(predict(erin, m2, "YES", 20 * YAP), 201)
    w.advance(21 * 60, "M2 close_at passed")
    wait(lambda: w.one("SELECT status::text FROM market WHERE id = %s", uuid.UUID(m2)) == "CLOSED", 60, "M2 closed")
    ok(
        alice.post(
            f"/api/v1/markets/{m2}/resolution",
            {"outcome": "NO", "evidence": [{"kind": "LINK", "url": "https://transit.example/m2"}]},
        ),
        201,
    )
    ok(
        bob.post(
            f"/api/v1/markets/{m2}/disputes",
            {
                "ground": "WRONG_OUTCOME",
                "reason": "The board shows on time.",
                "evidence": [{"kind": "NOTE", "text": "Photo at 09:05."}],
            },
        ),
        201,
    )
    problem(
        erin.post(
            f"/api/v1/markets/{m2}/dispute/decision",
            {"decision": "CHANGE", "outcome": "YES", "reason": "not mine to decide"},
        ),
        403,
        "NOT_ELIGIBLE",
    )
    neg["disputed_outcome_decided_by_non_reviewer"] = "403 NOT_ELIGIBLE"
    ok(
        dave.post(
            f"/api/v1/markets/{m2}/dispute/decision",
            {"decision": "CHANGE", "outcome": "YES", "reason": "The source shows the bus on time."},
        )
    )
    exp_m2 = pool_payouts([("Bob", "YES", 10 * YAP), ("Carol", "NO", 10 * YAP), ("Erin", "YES", 20 * YAP)], "YES")
    assert exp_m2 == {"Bob": 13_333_333, "Carol": 0, "Erin": 26_666_667}
    s2 = ok(bob.get(f"/api/v1/markets/{m2}/settlement"))
    neg["disputed_outcome_following_rules"] = {
        "proposal": "NO",
        "dispute": "Bob (participant)",
        "decision": "Dave (named reviewer) CHANGE → YES",
    }
    w.snapshot("5 M2 disputed and decided (residual 1 yip)")

    # ============ 5b. M3: concurrent predictions on one balance, then a one-sided refund ==========================
    m3 = market(alice, "M3")
    avail = int(ok(erin.get("/api/v1/users/me/wallet"))["balance"]["available"])
    stake = avail // 2 + 1
    results: list[Resp] = []
    barrier = threading.Barrier(2)

    def racer() -> None:
        barrier.wait()
        results.append(predict(erin, m3, "YES", stake))

    threads = [threading.Thread(target=racer) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.status for r in results) == [201, 422], [r.body for r in results]
    assert [r.code for r in results if r.status == 422] == ["INSUFFICIENT_BALANCE"]
    neg["concurrent_predictions_same_balance"] = {
        "available": avail,
        "stake_each": stake,
        "results": sorted(f"{r.status} {r.code or ''}".strip() for r in results),
    }
    # idempotency: a replay is byte-identical, another body with the same key is refused
    k = str(uuid.uuid4())
    first = predict(erin, m3, "YES", 1 * YAP, key=k)
    again = erin.post(
        f"/api/v1/markets/{m3}/predictions", {"side": "YES", "stake": str(YAP), "influence_declaration": "NO"}, key=k
    )
    other = erin.post(
        f"/api/v1/markets/{m3}/predictions",
        {"side": "YES", "stake": str(2 * YAP), "influence_declaration": "NO"},
        key=k,
    )
    assert first.status == again.status == 201 and again.headers.get("idempotent-replayed") == "true"
    assert json.loads(first.raw)["data"] == json.loads(again.raw)["data"]
    problem(other, 422, "IDEMPOTENCY_KEY_REUSED")
    neg["idempotency"] = {"replay_identical": True, "reused_key_other_body": "422 IDEMPOTENCY_KEY_REUSED"}
    w.advance(21 * 60, "M3 close_at passed")
    wait(lambda: w.one("SELECT status::text FROM market WHERE id = %s", uuid.UUID(m3)) == "CLOSED", 60, "M3 closed")
    ok(
        alice.post(
            f"/api/v1/markets/{m3}/resolution", {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "On time."}]}
        ),
        201,
    )
    w.advance(DAY + 1, "M3 dispute window passed")
    wait(lambda: w.one("SELECT status::text FROM market WHERE id = %s", uuid.UUID(m3)) == "SETTLED", 60, "M3 settled")
    s3 = ok(erin.get(f"/api/v1/markets/{m3}/settlement"))
    neg["one_sided_market_refund"] = {"settlement": s3.get("summary", s3)}
    w.snapshot("5b M3 concurrency and one-sided refund")

    # ============ 6. challenge C1 (accepted, confirmed) and C2 (expired: escrow released) =========================
    def challenge(proposer: Browser, opponent: Browser, a: int, c: int, accept_in: int, close_in: int) -> str:
        now = w.now()
        body = {
            "opponent_member_id": member_id(w, proposer, cid, opponent),
            "claim": "The 9:05 bus is on time.",
            "yes_criteria": "Arrives by 09:06.",
            "source": "City transit live board",
            "proposer_side": "YES",
            "proposer_stake": str(a),
            "asked_stake": str(c),
            "accept_deadline": (now + timedelta(seconds=accept_in)).astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "close_at": (now + timedelta(seconds=close_in)).astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "prohibited_categories_confirmed": True,
        }
        return str(ok(proposer.post(f"/api/v1/communities/{cid}/challenges", body), 201)["challenge_id"])

    c1 = challenge(bob, carol, 10 * YAP, 20 * YAP, 3600, 7200)
    aliases[c1] = "C1"
    f_amt = 10 * YAP
    a_matched = 10 * YAP * f_amt // (20 * YAP)
    quote = ok(carol.get(f"/api/v1/challenges/{c1}/quote", amount=str(f_amt)))
    assert quote["terms"] == {"terms_version": 1, "matched_stake": str(a_matched)}
    problem(
        carol.post(
            f"/api/v1/challenges/{c1}/acceptance",
            {"amount": str(f_amt), "terms": {"terms_version": 1, "matched_stake": str(a_matched + 1)}},
        ),
        409,
        "TERMS_CHANGED",
    )
    ok(carol.post(f"/api/v1/challenges/{c1}/acceptance", {"amount": str(f_amt), "terms": quote["terms"]}))
    c2 = challenge(carol, bob, 5 * YAP, 5 * YAP, 1200, 2400)  # D98 (M1.7): at least 15 minutes to accept
    aliases[c2] = "C2"
    w.snapshot("6a C1 accepted (release a − A), C2 open")
    w.advance(7201, "C1 close_at and C2 accept_deadline passed")
    wait(
        lambda: w.one("SELECT status::text FROM challenge WHERE id = %s", uuid.UUID(c2)) == "EXPIRED", 60, "C2 expired"
    )
    wait(lambda: w.one("SELECT status::text FROM challenge WHERE id = %s", uuid.UUID(c1)) == "CLOSED", 60, "C1 closed")
    problem(
        bob.post(
            f"/api/v1/challenges/{c2}/acceptance",
            {"amount": str(5 * YAP), "terms": {"terms_version": 1, "matched_stake": str(5 * YAP)}},
        ),
        409,
        "CHALLENGE_EXPIRED",
    )
    neg["challenge_expiry_releases_escrow"] = {
        "status": "EXPIRED",
        "accept_after_deadline": "409 CHALLENGE_EXPIRED",
        "note": "decline/withdraw/mutual cancel are not in the M1.3 slice; expiry (H5) is the release path",
        "release_postings": w.q("SELECT kind::text FROM posting WHERE challenge_id = %s ORDER BY t", uuid.UUID(c2)),
    }
    ok(
        bob.post(
            f"/api/v1/challenges/{c1}/outcome-proposal",
            {"outcome": "YES", "evidence": [{"kind": "LINK", "url": "https://transit.example/c1"}]},
        )
    )
    ok(carol.post(f"/api/v1/challenges/{c1}/confirmation"))
    sc1 = ok(bob.get(f"/api/v1/challenges/{c1}/settlement"))
    w.snapshot("6b C1 settled (confirmed), C2 expired and released")

    # ============ 7. withdrawal of winnings to an independently controlled wallet ==================================
    recv_key = f"m13bobwallet{secrets.token_hex(3)}"
    recv = new_key(w.cfg, w.pin.yapchain_image.image, recv_key)
    w.step_up(bob)
    aid = ok(bob.post("/api/v1/users/me/wallet/addresses", {"address": recv, "label": "my CLI wallet"}), 201)[
        "address_id"
    ]
    gross = 40 * YAP
    q = ok(bob.get("/api/v1/users/me/wallet/withdrawal-quote", address_id=aid, amount=str(gross)))
    fee = int(q["fees"]["fee"])
    assert fee == MIN_FEE + CREATION_FEE, q  # the address is unknown to the own node: creation surcharge (§9.4)
    # negative: withdrawal during a freeze (operator freeze through yapbet-admin)
    w.admin(
        "raise-freeze",
        "--flag",
        "withdrawals_frozen",
        "--operator",
        operator_id,
        "--reason",
        "operator pause during the integrated scenario",
    )
    wd_body = {"address_id": aid, "amount": str(gross), "fee": str(fee)}
    frozen = problem(bob.post("/api/v1/users/me/wallet/withdrawals", wd_body), 503, "WITHDRAWALS_PAUSED")
    pass_after_freeze = w.pass_now("reserve PASS after the operator freeze (lift precondition)")
    lift = w.admin(
        "lift-freeze",
        "--flag",
        "withdrawals_frozen",
        "--operator",
        operator_id,
        "--reason",
        "pause over: reconciliation passed",
    )
    neg["withdrawal_during_freeze"] = {
        "status": frozen.status,
        "code": frozen.code,
        "params": frozen.params,
        "reserve_pass_before_lift": pass_after_freeze,
        "lift": lift,
    }
    problem(bob.post("/api/v1/users/me/wallet/withdrawals", {**wd_body, "fee": str(fee - 1)}), 409, "FEE_CHANGED")
    wd = ok(bob.post("/api/v1/users/me/wallet/withdrawals", wd_body), 201)
    wid = wd["withdrawal_id"]
    assert wd["status"] in ("COOLING_OFF", "REQUESTED") and wd["review_required"] is True, wd
    ev["withdrawal_request"] = wd
    w.snapshot("7a withdrawal requested (gross moved to pending)")
    # SEC-W7 review (Bob's account is younger than 7 days: NEW_ACCOUNT): approved by the operator through the API
    opb = w.browser("Operator")
    opb.email = operator_email
    w.log_in(opb)
    w.advance(6 * 60, "the operator's login is older than the 5-minute staff step-up window (SEC-UP1)")
    problem(opb.get("/api/v1/staff/wallet/withdrawal-reviews"), 403, "STEP_UP_REQUIRED")
    w.step_up(opb)
    reviews = ok(opb.get("/api/v1/staff/wallet/withdrawal-reviews"))
    assert any(r.get("withdrawal_id") == wid or r.get("withdrawal", {}).get("withdrawal_id") == wid for r in reviews)
    approval = ok(
        opb.post(
            f"/api/v1/staff/wallet/withdrawals/{wid}/approval",
            {"reason": "First withdrawal of a new account; address added by the member."},
        )
    )
    # the gateway restarts while the withdrawal is pending; the address's 24 h cooling-off passes on the test clock
    w.stop_gateway()
    w.advance(DAY + 1, "SEC-W4 cooling-off of the unverified address passed")
    w.start_gateway()
    neg["gateway_restart"] = {"at": "withdrawal approved by review, cooling off", "gateway_runs": w.gateway_runs}
    # API restart: sessions are server-side, the browser continues
    w.stop_api()
    w.start_api()
    wait(
        lambda: bob.get(f"/api/v1/users/me/wallet/withdrawals/{wid}").data["status"] == "FINAL",
        240,
        "the withdrawal FINAL",
    )
    final = ok(bob.get(f"/api/v1/users/me/wallet/withdrawals/{wid}"))
    ev["withdrawal"] = {
        "sec_w7": "review required (NEW_ACCOUNT) → staffApproveWithdrawal by the operator; "
        "SEC-W4 cooling-off → test-clock advance of 24 h + 1 s; then the worker approved",
        "review_approval": approval,
        "final": final,
        "recipient_key": recv_key,
        "recipient": recv,
    }
    w.snapshot("7b withdrawal FINAL (fee charged, pending cleared)")

    # ============ 8–9. chain verification (CLI and RPC, both identifiers) ========================================
    yap_tx, comet = final["yap_tx_id"], final["cometbft_tx_hash"]
    net = gross - fee
    assert int(final["net_amount"]) == net
    cli_acct = _yap_cli(w.cfg, w.pin.yapchain_image.image, "query", "account", recv)
    rpc_acct = w.adapter.account(recv)
    assert rpc_acct.balance == net and _yip(cli_acct["balance"]) == net, (cli_acct, rpc_acct)
    chain_txs: dict[str, Any] = {}
    for label, txid in (
        ("grant_budget_funding", grant_fund),
        ("operator_fee_float", fee_fund),
        ("bob_deposit", dep),
        ("withdrawal", yap_tx),
    ):
        row = w.one(
            """SELECT encode(cometbft_tx_hash, 'hex'), height, amount, fee, sender, recipient
                         FROM chain_tx WHERE yap_tx_id = %s""",
            bytes.fromhex(txid),
        )
        inc = w.adapter.tx_inclusions(txid)
        by_comet = w.adapter.tx_by_cometbft_hash(row[0])
        cli_tx = _yap_cli(w.cfg, w.pin.yapchain_image.image, "tx", row[0])
        assert inc.executed and by_comet is not None and by_comet.height == row[1]
        chain_txs[label] = {
            "yap_tx_id": txid,
            "cometbft_tx_hash": row[0],
            "height": row[1],
            "amount": row[2],
            "fee": row[3],
            "sender": row[4],
            "recipient": row[5],
            "rpc_executed_heights": [i.height for i in inc.inclusions if i.code == 0],
            "cli_tx": cli_tx,
        }
    assert chain_txs["withdrawal"]["cometbft_tx_hash"] == comet
    ev["chain"] = {
        "transactions": chain_txs,
        "recipient": {"address": recv, "cli": cli_acct, "rpc_balance": rpc_acct.balance},
    }

    # ============ 10. reconciliation PASS (chain = mirror), staff view, invariants ===================================
    rec = w.pass_now("final")
    assert rec["chain_balance"] == rec["mirror_balance"], rec
    w.log_in(opb)  # the staff session's 30-minute idle limit passed on the test clock
    w.step_up(opb)
    staff_rec = ok(opb.get("/api/v1/staff/wallet/reconciliation"))
    inv = w.admin("invariant-check")
    assert inv["ok"] is True, inv
    ev["reconciliation"] = {"gateway_run": rec, "staff_view": staff_rec, "invariant_check": inv}

    # negative: an unauthorized correction posting is refused by the database (revision 0007), as the app role
    with psycopg.connect(_url(w.db.cluster.admin_url, w.db.name, APP), password=w.db.cluster.passwords[APP]) as app:
        try:
            app.execute("SET search_path = yapbet")
            app.execute(
                """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t)
                   VALUES (gen_random_uuid(), %s, 1000000, 'member tries to credit himself directly', 'X', %s,
                           yb_now())""",
                (uuid.UUID(bob.user_id), uuid.UUID(bob.user_id)),
            )
            refused: str = "NOT REFUSED"
        except psycopg.errors.CheckViolation as exc:
            refused = f"{exc.sqlstate} {str(exc).splitlines()[0]}"
    assert refused.startswith("23514"), refused
    neg["unauthorized_correction_posting"] = {"as": "yapbet_app_login (application role)", "result": refused}

    # ============ settlement figures: independent expectation vs actual (API and ledger) ==========================
    def actual(s: dict[str, Any]) -> dict[str, int]:
        return {
            w.names.get(ln["member"].get("user_id", ""), ln["member"].get("display_name", "?")): int(ln["payout"])
            for ln in s["lines"]
        }

    m_rows = {
        aliases[str(mid)]: (k, int(t), int(r))
        for mid, k, t, r in w.q(
            "SELECT market_id::text, settlement_kind::text, total, residual FROM settlement WHERE market_id IS NOT NULL"
        )
    }
    ev["settlements"] = {
        "M1": {"expected": exp_m1, "actual_api": actual(s1), "row": m_rows["M1"]},
        "M2": {"expected": exp_m2, "actual_api": actual(s2), "row": m_rows["M2"]},
        "M3": {
            "expected": {"Erin": stake + 1 * YAP},
            "kind": "ONE_SIDED_REFUND",
            "actual_api": actual(s3),
            "row": m_rows["M3"],
        },
        "C1": {
            "expected": {"Bob": a_matched + f_amt, "Carol": 0, "release_to_Bob": 10 * YAP - a_matched},
            "actual_api": actual(sc1),
        },
    }
    assert actual(s1) == exp_m1 and m_rows["M1"] == (
        "WINNER",
        50 * YAP,
        residual(50 * YAP, [30 * YAP], 30 * YAP),
    )
    assert actual(s2) == exp_m2 and m_rows["M2"] == (
        "WINNER",
        40 * YAP,
        residual(40 * YAP, [10 * YAP, 20 * YAP], 30 * YAP),
    )
    assert m_rows["M3"][0] == "ONE_SIDED_REFUND" and actual(s3) == {"Erin": stake + 1 * YAP}
    assert actual(sc1) == {"Bob": 15 * YAP, "Carol": 0}

    # ============ receipts, log, rules commitment, inclusion and settlement recomputation (libs/canonical) ==========
    items: list[dict[str, Any]] = []
    while True:
        page = ok(bob.get(f"/api/v1/communities/{cid}/log/entries", from_index=len(items), limit=100))
        items.extend(e["record"] for e in page)
        if len(page) < 100:
            break
    latest = ok(bob.get(f"/api/v1/communities/{cid}/log/heads/latest"))
    heads = [{"record": latest["record"], "key_id": latest["key_id"], "signature": latest["signature"]}]
    rec_in = []
    for r in receipts:
        got = ok(w.browsers[r["who"]].get(f"/api/v1/receipts/{r['receipt_id']}"))
        rec_in.append(
            {
                "envelope": {k: got[k] for k in ("record", "key_id", "signature")},
                "item_id": r["market_id"],
                "recipient": got["record"]["recipient"],
            }
        )
        heads.append({k: got["head"][k] for k in ("record", "key_id", "signature")})
    rules: dict[str, Any] = {}
    for mid in (m1, m2, m3):
        rules[mid] = w.rules_fields(cid, mid)
    rows = {
        str(i or c): {"input_commitment": bytes(a).hex(), "output_commitment": bytes(b).hex()}
        for i, c, a, b in w.q("SELECT market_id, challenge_id, input_commitment, output_commitment FROM settlement")
    }
    vin, vout = w.tmp / "verify-in.json", w.tmp / "verify-out.json"
    vin.write_text(
        json.dumps(
            {
                "operator_id": OPERATOR_ID,
                "community_id": cid,
                "key_set": keys,
                "items": items,
                "heads": heads,
                "receipts": rec_in,
                "rules": rules,
                "settlement_rows": rows,
            }
        ),
        encoding="utf-8",
    )
    vr = subprocess.run(
        [str(BACKEND_BIN / "python"), "-I", str(VERIFY_SCRIPT), str(vin), str(vout)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert vr.returncode == 0, vr.stdout + vr.stderr
    verified = json.loads(vout.read_text(encoding="utf-8"))
    assert len(verified["receipts"]) == len(receipts) and len(verified["markets"]) == 3
    assert len(verified["challenges"]) == 1
    ev["canonical_verification"] = verified

    # ============ final ledger and chain state ======================================================================
    w.snapshot("final")
    ev["final"] = {
        "chain": {"hot": w.adapter.account(w.hot).balance, "recipient": w.adapter.account(recv).balance},
        "ledger_reserve_mirror_db": -int(
            w.one("SELECT sum(balance) FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES')")
        ),
        "process_runs": {"api": w.api_runs, "worker": w.worker_runs, "gateway": w.gateway_runs},
        "frozen_flags": w.q("SELECT name FROM system_flag WHERE active"),
    }
    assert ev["final"]["frozen_flags"] == []


def member_id(w: M13, viewer: Browser, cid: str, target: Browser) -> str:
    """``member_id`` of ``target`` as ``viewer`` sees it in ``listMembers`` (community-scoped opaque id)."""
    members = ok(viewer.get(f"/api/v1/communities/{cid}/members", limit=100))
    for m in members:
        ref = m.get("member", m)
        if ref.get("display_name") == target.name:
            return str(ref["member_id"])
    raise AssertionError(f"{target.name} is not listed in {cid}")


def _fmt(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
