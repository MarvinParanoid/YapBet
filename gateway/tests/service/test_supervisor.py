"""Start-up supervision of ``yapbet-gateway serve`` when its own node (or database) is unavailable (M1.3 integration
contracts §11.4 item 2; ``yapbet_gateway.service.supervisor``).

Unit tests of the policy (no database), the real service on the FAKE chain (C1, not real-chain evidence) and a real
PostgreSQL, and the real ``yapbet-gateway serve`` process against a node address nobody listens on. The real-chain
run (own localnet node stopped and restarted) is ``tests/integration/test_supervisor_localnet.py``.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.pgharness import GatewayTestDb
from tests.service.conftest import FakeWorld
from tests.service.harness import YAP, q
from yapbet_gateway.config import DEV_SIGNING_ENV, MARKER_NAME
from yapbet_gateway.errors import ChainUnavailable, ConfigError, NetworkMismatch, ParamsMismatch, StartupTimeout
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.journal import Journal
from yapbet_gateway.lifecycle import ExpectedNetwork
from yapbet_gateway.service.engine import GatewayService, JournalAhead
from yapbet_gateway.service.records import journaled_attempts
from yapbet_gateway.service.runner import GatewayRunner
from yapbet_gateway.service.supervisor import (
    Readiness,
    Started,
    StartupPolicy,
    is_transient,
    serve,
    start_with_retry,
)

GATEWAY_BIN = Path(sys.executable).parent / "yapbet-gateway"


class Waits(threading.Event):
    """A stop event that never really waits: records each delay and runs ``hook(n)`` before returning."""

    def __init__(self, hook: Callable[[int, float], bool] | None = None) -> None:
        super().__init__()
        self.delays: list[float] = []
        self.hook = hook

    def wait(self, timeout: float | None = None) -> bool:
        self.delays.append(float(timeout or 0))
        if self.hook is not None and self.hook(len(self.delays), float(timeout or 0)):
            self.set()
        return self.is_set()


class Switchable:
    """The own node, switchable off: every call raises ``ChainUnavailable`` while ``down``."""

    def __init__(self, inner: FakeChain, *, down: bool) -> None:
        self.inner = inner
        self.down = down
        self.calls_while_down = 0

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self.inner, name)
        if not callable(attr):
            return attr

        def call(*a: Any, **kw: Any) -> Any:
            if self.down:
                self.calls_while_down += 1
                raise ChainUnavailable(f"{name}: connection refused (test)")
            return attr(*a, **kw)

        return call


def read_ready(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


# --- policy (no database) ---------------------------------------------------------------------------------------------


def test_backoff_doubles_from_one_second_to_a_thirty_second_cap() -> None:
    p = StartupPolicy()
    assert [p.delay(n) for n in range(1, 9)] == [1, 2, 4, 8, 16, 30, 30, 30]
    assert StartupPolicy(0.5, 3).delay(10_000) == 3


@pytest.mark.parametrize(
    ("exc", "transient"),
    [
        (ChainUnavailable("status: connection refused"), True),
        (psycopg.OperationalError('connection to server at "db" failed: Connection refused'), True),
        (psycopg.OperationalError('could not translate host name "db" to address'), True),
        (psycopg.OperationalError("FATAL:  the database system is starting up"), True),
        (psycopg.OperationalError('FATAL:  password authentication failed for user "yapbet_gateway_login"'), False),
        (psycopg.OperationalError('FATAL:  database "yapbet" does not exist'), False),
        (NetworkMismatch("node reports another chain"), False),
        (ParamsMismatch("node parameters differ from the pin"), False),
        (JournalAhead(["ab" * 32]), False),
        (ConfigError("dev signing needs ..."), False),
        (RuntimeError("anything else"), False),
    ],
)
def test_only_an_unreachable_node_or_database_is_transient(exc: BaseException, transient: bool) -> None:
    assert is_transient(exc) is transient


def test_start_retries_with_backoff_announces_not_ready_then_starts(tmp_path: Path) -> None:
    ready = tmp_path / "ready.json"
    lines: list[dict[str, Any]] = []
    seen: list[dict[str, Any]] = []
    readiness = Readiness(ready, emit=lambda d: lines.append(dict(d)))
    stop = Waits(lambda n, _d: seen.append(read_ready(ready)) and False)
    attempts = {"n": 0}

    def start() -> str:
        attempts["n"] += 1
        if attempts["n"] <= 5:
            raise ChainUnavailable("status: connection refused")
        return "started"

    assert start_with_retry(start, policy=StartupPolicy(), readiness=readiness, stop=stop) == "started"
    assert stop.delays == [1, 2, 4, 8, 16]
    assert [x["retry_in_s"] for x in lines] == [1, 2, 4, 8, 16]
    assert all(x["ready"] is False and x["phase"] == "waiting" and x["error_type"] == "ChainUnavailable" for x in lines)
    assert [s["attempt"] for s in seen] == [1, 2, 3, 4, 5] and not any(s["ready"] for s in seen)
    assert read_ready(ready)["phase"] == "starting"  # the successful attempt; serve() then sets "running"


def test_a_network_mismatch_is_never_retried(tmp_path: Path) -> None:
    stop = Waits()
    readiness = Readiness(tmp_path / "ready.json")

    def start() -> Started:
        raise NetworkMismatch("node reports yapchain-other/00; configured yapbet-localnet-1")

    with pytest.raises(NetworkMismatch):
        serve(start, policy=StartupPolicy(), readiness=readiness, stop=stop, poll_s=1, emit=lambda _d: None)
    assert stop.delays == []
    state = read_ready(tmp_path / "ready.json")
    assert state["ready"] is False and state["phase"] == "failed" and state["error_type"] == "NetworkMismatch"


def test_the_startup_timeout_ends_the_retries(tmp_path: Path) -> None:
    clock = {"t": 0.0}

    def advance(_n: int, d: float) -> bool:
        clock["t"] += d
        return False

    def start() -> str:
        raise ChainUnavailable("status: connection refused")

    readiness = Readiness(tmp_path / "ready.json")
    stop = Waits(advance)
    with pytest.raises(StartupTimeout):
        start_with_retry(start, policy=StartupPolicy(1, 30, 10), readiness=readiness, stop=stop,
                         monotonic=lambda: clock["t"])  # fmt: skip
    assert stop.delays == [1, 2, 4, 3]  # the last wait is cut to the time left
    assert read_ready(tmp_path / "ready.json")["phase"] == "failed"


def test_stopped_while_waiting_exits_cleanly_and_not_ready(tmp_path: Path) -> None:
    def start() -> Started:
        raise ChainUnavailable("status: connection refused")

    readiness = Readiness(tmp_path / "ready.json")
    stop = Waits(lambda n, _d: n == 2)  # SIGTERM during the second wait
    assert serve(start, policy=StartupPolicy(), readiness=readiness, stop=stop, poll_s=1, emit=lambda _d: None) == 0
    assert read_ready(tmp_path / "ready.json") | {"pid": 0, "updated_at_ms": 0} == {
        "ready": False, "phase": "stopped", "pid": 0, "updated_at_ms": 0,
    }  # fmt: skip


def test_once_makes_a_single_attempt(tmp_path: Path) -> None:
    calls = {"n": 0}

    def start() -> Started:
        calls["n"] += 1
        raise ChainUnavailable("status: connection refused")

    stop = Waits()
    with pytest.raises(ChainUnavailable):
        serve(start, policy=StartupPolicy(), readiness=Readiness(None), stop=stop, poll_s=1, once=True,
              emit=lambda _d: None)  # fmt: skip
    assert calls["n"] == 1 and stop.delays == []


# --- the real service on the fake chain and PostgreSQL ------------------------------------------------------------


def _nothing_happened(fw: FakeWorld) -> dict[str, Any]:
    """What a gateway that has not passed its start-up check must not have done."""
    journal = fw.tmp / "journal.jsonl"
    return {
        "signed": fw.signer.calls,
        "intents": q(fw.seeded, "SELECT count(*) FROM chain_intent")[0][0],
        "attempts": q(fw.seeded, "SELECT count(*) FROM chain_intent_attempt")[0][0],
        "journaled": len(journaled_attempts(Journal(journal))) if journal.exists() else 0,
        "heartbeat": q(fw.seeded, "SELECT count(*) FROM worker_heartbeat WHERE worker_id = 'yapbet-gateway'")[0][0],
        "hot_nonce_on_chain": fw.chain.account(fw.hot).nonce,
        "reconcile_runs": q(fw.seeded, "SELECT count(*) FROM invariant_check_run WHERE kind = 'RESERVE'")[0][0],
    }


NOTHING = {"signed": 0, "intents": 0, "attempts": 0, "journaled": 0, "heartbeat": 0, "hot_nonce_on_chain": 0,
           "reconcile_runs": 0}  # fmt: skip


def _starter(fw: FakeWorld, node: Any, built: list[GatewayService], **over: Any) -> Callable[[], Started]:
    def start() -> Started:
        svc = fw.service(adapter=node, **over)
        built.append(svc)
        svc.startup()
        runner = GatewayRunner(svc)
        return Started(runner, lambda: None)  # the fixture closes the connections

    return start


@pytest.mark.db
def test_own_node_down_at_start_signs_nothing_until_it_returns_then_ready(fw: FakeWorld) -> None:
    wid = fw.withdrawal(10 * YAP)  # approved: signable as soon as the gateway runs
    node = Switchable(fw.chain, down=True)
    ready = fw.tmp / "ready.json"
    during: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def hook(n: int, _delay: float) -> bool:
        if not node.down:
            return False  # the poll wait after the tick
        during.append((_nothing_happened(fw), read_ready(ready)))
        if n == 4:
            node.down = False  # the node comes back
        return False

    lines: list[dict[str, Any]] = []
    built: list[GatewayService] = []
    stop = Waits(hook)
    rc = serve(_starter(fw, node, built), policy=StartupPolicy(), readiness=Readiness(ready, emit=lines.append),
               stop=stop, poll_s=0.5, max_ticks=1, emit=lines.append)  # fmt: skip
    assert rc == 0
    assert stop.delays == [1, 2, 4, 8]  # four failed start-ups, then the tick ran (max_ticks: no poll wait)
    assert node.calls_while_down == 4  # each attempt stopped at its first node call: the identity check
    assert [d[0] for d in during] == [NOTHING] * 4
    assert all(r["ready"] is False and r["phase"] == "waiting" for _n, r in during)
    waiting = [x for x in lines if x.get("phase") == "waiting"]
    assert [x["retry_in_s"] for x in waiting] == [1, 2, 4, 8] and all(x["ready"] is False for x in waiting)
    running = [x for x in lines if x.get("phase") == "running"]
    tick = next(x for x in lines if "tick" in x)
    assert running and running[0]["ready"] is True
    assert tick["ready"] is True and len(tick["service"]["signed"]) == 1 and tick["service"]["own_node"] == "ok"
    after = _nothing_happened(fw)
    assert after["signed"] == after["attempts"] == after["journaled"] == 1 and after["heartbeat"] == 1
    signed_for = q(fw.seeded, "SELECT o.withdrawal_id::text FROM chain_obligation o JOIN chain_intent i "
                              "ON i.obligation_id = o.id")  # fmt: skip
    assert signed_for == [(wid,)]
    assert read_ready(ready)["phase"] == "stopped" and read_ready(ready)["ready"] is False


@pytest.mark.db
def test_wrong_network_at_start_stops_at_once_without_retry(fw: FakeWorld) -> None:
    fw.withdrawal(10 * YAP)
    built: list[GatewayService] = []
    stop = Waits()
    other = ExpectedNetwork(fw.chain.chain_id, "ab" * 32)  # the configured genesis differs from the node's
    with pytest.raises(NetworkMismatch):
        serve(_starter(fw, fw.chain, built, expected=other), policy=StartupPolicy(),
              readiness=Readiness(fw.tmp / "ready.json"), stop=stop, poll_s=0.5, emit=lambda _d: None)  # fmt: skip
    assert stop.delays == [] and len(built) == 1
    assert _nothing_happened(fw) == NOTHING
    assert read_ready(fw.tmp / "ready.json")["phase"] == "failed"


@pytest.mark.db
def test_own_node_lost_after_start_not_ready_no_decision_then_ready_again(fw: FakeWorld) -> None:
    """After start-up the loop keeps running without the node (no decision taken, not ready) and recovers."""
    node = Switchable(fw.chain, down=False)
    ready = fw.tmp / "ready.json"
    states: list[dict[str, Any]] = []
    holder: dict[str, str] = {}

    def hook(n: int, _delay: float) -> bool:
        states.append(read_ready(ready))
        if n == 1:  # after tick 1: the node goes away and a withdrawal arrives
            node.down = True
            holder["wid"] = fw.withdrawal(10 * YAP)
        if n == 2:  # after tick 2 (node down): nothing was signed for it
            assert fw.signer.calls == 0
            node.down = False
        return False

    lines: list[dict[str, Any]] = []
    built: list[GatewayService] = []
    serve(_starter(fw, node, built), policy=StartupPolicy(), readiness=Readiness(ready), stop=Waits(hook),
          poll_s=0.5, max_ticks=3, emit=lines.append)  # fmt: skip
    ticks = [x for x in lines if "tick" in x]
    assert [(t["ready"], t["service"]["own_node"], len(t["service"]["signed"])) for t in ticks] == [
        (True, "ok", 0), (False, "unavailable", 0), (True, "ok", 1),
    ]  # fmt: skip
    assert [(s["ready"], s["phase"]) for s in states] == [(True, "running"), (False, "own_node_unavailable")]
    assert fw.signer.calls == 1


# --- the real process: ``yapbet-gateway serve`` with nobody listening at the node address ---------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _serve_config(tmp: Path, *, ready: Path) -> Path:
    """A dev-signing configuration (marked test wallet, nothing secret) whose node address nobody listens on."""
    wallet = tmp / "wallet"
    (wallet / "keys").mkdir(parents=True)
    (wallet / "keys" / "hot.json").write_text("{}", encoding="utf-8")  # never read: nothing is signed
    pw = tmp / "wallet.password"
    pw.write_text("unused\n", encoding="utf-8")
    chain_id, genesis = "yapbet-localnet-1", "cd" * 32
    (tmp / MARKER_NAME).write_text(json.dumps({"wallet": str(wallet), "password_file": str(pw), "chain_id": chain_id,
                                               "genesis_hash": genesis}), encoding="utf-8")  # fmt: skip
    path = tmp / "gateway.toml"
    path.write_text(
        f'[network]\nchain_id = "{chain_id}"\ngenesis_hash = "{genesis}"\nrpc_url = "http://127.0.0.1:{_free_port()}"\n'
        f'[journal]\npath = "{tmp / "journal.jsonl"}"\n'
        f'[signing]\nmode = "dev-test-wallet"\nwallet_dir = "{wallet}"\npassword_file = "{pw}"\nkey_name = "hot"\n'
        f'[service]\npoll_seconds = 0.5\nready_file = "{ready}"\nstartup_backoff_initial_seconds = 0.2\n'
        f"startup_backoff_max_seconds = 0.4\n",
        encoding="utf-8",
    )
    return path


def _env(db: GatewayTestDb, **over: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_GATEWAY")}
    gw = db.gateway_config()
    env.update({DEV_SIGNING_ENV: "1", "YAPBET_GATEWAY_DATABASE_URL": gw.url,
                "YAPBET_GATEWAY_DATABASE_PASSWORD_FILE": str(gw.password_file), **over})  # fmt: skip
    return env


def _wait_for(pred: Callable[[], bool], timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if pred():
                return
        except OSError, ValueError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.mark.db
def test_serve_process_waits_for_an_unreachable_node_not_ready_and_stops_cleanly(
    gateway_db: GatewayTestDb, tmp_path: Path
) -> None:
    ready = tmp_path / "run" / "ready.json"
    cfg = _serve_config(tmp_path, ready=ready)
    p = subprocess.Popen([str(GATEWAY_BIN), "serve", "--config", str(cfg)], env=_env(gateway_db),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)  # fmt: skip
    try:
        _wait_for(lambda: read_ready(ready).get("attempt", 0) >= 4, 30, "four start-up attempts")
        state = read_ready(ready)
        assert state["ready"] is False and state["error_type"] == "ChainUnavailable" and state["pid"] == p.pid
        assert p.poll() is None  # still running: it did not exit
    finally:
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=30)
    assert p.returncode == 0, err
    lines = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
    waiting = [x for x in lines if x.get("phase") == "waiting"]
    assert len(waiting) >= 3 and all(x["ready"] is False for x in waiting)
    assert [x["retry_in_s"] for x in waiting[:3]] == [0.2, 0.4, 0.4]
    assert not any("tick" in x for x in lines)
    assert "start-up not possible yet" in err  # the structured log line of each retry
    assert read_ready(ready)["phase"] == "stopped" and read_ready(ready)["ready"] is False
    assert not (tmp_path / "journal.jsonl").exists() or journaled_attempts(Journal(tmp_path / "journal.jsonl")) == []
    with gateway_db.connect("yapbet_migrator") as owner:
        assert owner.execute("SELECT count(*) FROM yapbet.worker_heartbeat").fetchone() == (0,)


@pytest.mark.db
def test_serve_once_and_the_startup_timeout_exit_non_zero(gateway_db: GatewayTestDb, tmp_path: Path) -> None:
    ready = tmp_path / "ready.json"
    cfg = _serve_config(tmp_path, ready=ready)
    once = subprocess.run([str(GATEWAY_BIN), "serve", "--config", str(cfg), "--once"], env=_env(gateway_db),
                          capture_output=True, text=True, timeout=60, check=False)  # fmt: skip
    assert once.returncode == 1 and "ChainUnavailable" in once.stderr
    assert read_ready(ready)["phase"] == "failed"
    t0 = time.monotonic()
    bounded = subprocess.run([str(GATEWAY_BIN), "serve", "--config", str(cfg), "--startup-timeout", "1.5"],
                             env=_env(gateway_db), capture_output=True, text=True, timeout=60, check=False)  # fmt: skip
    assert bounded.returncode == 1 and "StartupTimeout" in bounded.stderr
    assert 1.0 <= time.monotonic() - t0 < 30
    assert read_ready(ready)["ready"] is False and read_ready(ready)["phase"] == "failed"


@pytest.mark.db
def test_serve_process_database_unreachable_is_retried_a_refused_login_is_not(
    gateway_db: GatewayTestDb, tmp_path: Path
) -> None:
    ready = tmp_path / "ready.json"
    cfg = _serve_config(tmp_path, ready=ready)
    nobody = f"postgresql://yapbet_gateway_login@127.0.0.1:{_free_port()}/{gateway_db.name}"
    down = subprocess.run([str(GATEWAY_BIN), "serve", "--config", str(cfg), "--startup-timeout", "1"],
                          env=_env(gateway_db, YAPBET_GATEWAY_DATABASE_URL=nobody), capture_output=True, text=True,
                          timeout=60, check=False)  # fmt: skip
    waiting = [json.loads(x) for x in down.stdout.splitlines() if '"waiting"' in x]
    assert down.returncode == 1 and "StartupTimeout" in down.stderr
    assert waiting and all(x["error_type"] == "OperationalError" for x in waiting)
    wrong = tmp_path / "wrong.password"
    wrong.write_text("not-the-password\n", encoding="utf-8")
    wrong.chmod(0o600)
    refused = subprocess.run([str(GATEWAY_BIN), "serve", "--config", str(cfg)],
                             env=_env(gateway_db, YAPBET_GATEWAY_DATABASE_PASSWORD_FILE=str(wrong)),
                             capture_output=True, text=True, timeout=60, check=False)  # fmt: skip
    assert refused.returncode == 1 and "password authentication failed" in refused.stderr
    assert '"waiting"' not in refused.stdout  # no retry: a refused login is a configuration error
