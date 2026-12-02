"""Chain environments for T-CHAIN-CONF: C1 (FakeChain) and C2 (the pinned localnet). Same interface, same tests."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig
from yapbet_gateway.errors import ChainUnavailable
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.fees import FeePolicy
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.journal import Journal
from yapbet_gateway.lifecycle import Attempt, ExpectedNetwork, IntentState, TransferLifecycle
from yapbet_gateway.localnet import LocalnetAdapter
from yapbet_gateway.model import NetworkIdentity, SubmitKind, SubmitOutcome
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.signing import AdapterBroadcaster, Broadcaster, SignedArtifact, Signer, SignRequest
from yapbet_gateway.testing.fake_signer import FakeSigner

KEYS = ("alice", "bob", "carol", "dave")
LOCALNET_SCRIPT = Path(__file__).resolve().parents[2] / "localnet" / "yapchain_localnet.py"


class RecordingBroadcaster:
    """Records the exact bytes of every send (identical-byte and journal-before-broadcast checks)."""

    def __init__(self, inner: Broadcaster, journal: Journal | None = None) -> None:
        self.inner = inner
        self.journal = journal
        self.sent: list[bytes] = []
        self.journaled_at_send: list[bool] = []

    def send(self, tx_bytes: bytes) -> SubmitOutcome:
        self.sent.append(tx_bytes)
        if self.journal is not None:
            fresh = Journal(self.journal.path)  # re-read from disk: durable, not only in memory
            self.journaled_at_send.append(any(bytes.fromhex(a["tx_hex"]) == tx_bytes for a in fresh.attempts()))
        return self.inner.send(tx_bytes)


class CountingSigner:
    def __init__(self, inner: Signer) -> None:
        self.inner = inner
        self.calls = 0

    @property
    def offline(self) -> bool:
        return self.inner.offline

    def sign_transfer(self, req: SignRequest, out_dir: Path) -> SignedArtifact:
        self.calls += 1
        return self.inner.sign_transfer(req, out_dir)


class ChainEnv(ABC):
    kind: str
    adapter: ChainAdapter
    pin: YapChainPin
    hrp: str
    chain_id: str
    genesis_hash: str
    accounts: dict[str, str]
    policy: FeePolicy

    @property
    def expected(self) -> ExpectedNetwork:
        return ExpectedNetwork(self.chain_id, self.genesis_hash)

    @abstractmethod
    def signer(self) -> Signer: ...

    @abstractmethod
    def raw_signer(self) -> Signer:
        """Test-only: signs whatever it is given (no gateway fee policy) to exercise YapChain's own rules."""

    def broadcaster(self) -> Broadcaster:
        return AdapterBroadcaster(self.adapter)

    def lifecycle(
        self,
        tmp: Path,
        *,
        signer: Signer | None = None,
        broadcaster: Broadcaster | None = None,
        expected: ExpectedNetwork | None = None,
        journal_name: str = "journal.jsonl",
        adapter: ChainAdapter | None = None,
    ) -> TransferLifecycle:
        work = tmp / "work"
        work.mkdir(mode=0o700, exist_ok=True)
        return TransferLifecycle(
            adapter=adapter or self.adapter,
            signer=signer or self.signer(),
            broadcaster=broadcaster or self.broadcaster(),
            journal=Journal(tmp / journal_name),
            pin_params=self.pin.params,
            expected=expected or self.expected,
            fee_policy=self.policy,
            hrp=self.hrp,
            workdir=work,
        )

    def fresh_address(self) -> str:
        return encode_address(self.hrp, os.urandom(32))

    def raw_sign(self, tmp: Path, **kw: object) -> bytes:
        fields: dict[str, object] = {"key_name": "carol", "sender": self.accounts["carol"], "recipient":
                                     self.accounts["bob"], "amount": 1, "fee": self.pin.params.min_fee, "memo": b"",
                                     "chain_id": self.chain_id}  # fmt: skip
        fields.update(kw)
        if "nonce" not in fields:
            fields["nonce"] = self.adapter.account(str(fields["sender"])).nonce
        if "expires_at_ms" not in fields:
            fields["expires_at_ms"] = self.adapter.network_identity().last_block_time_ms + 600_000
        work = tmp / "raw"
        work.mkdir(exist_ok=True)
        return self.raw_signer().sign_transfer(SignRequest(**fields), work).tx_bytes  # type: ignore[arg-type]

    @abstractmethod
    def include(self, tx_bytes: bytes, timeout_s: float = 30.0) -> None:
        """Wait until submitted bytes are executed on the own node (fake: produce a block)."""

    @abstractmethod
    def tick(self, tmp: Path) -> NetworkIdentity:
        """A new final block on the own node with a later consensus time; returns the own node's identity after it."""

    @abstractmethod
    def fresh_identity(self, tmp: Path) -> NetworkIdentity:
        """The own node's identity at a block whose consensus time is close to the NEXT block's time, to derive an
        expiry from. After an idle period the latest block time can lag the next block's time by up to one heartbeat
        (BFT time: a block carries its predecessor's commit time; pinned interface F3), so ``last_block_time_ms`` of
        an arbitrary moment is not a safe base for a short window."""

    @abstractmethod
    def settle(self, lc: TransferLifecycle, a: Attempt, timeout_s: float = 30.0) -> IntentState:
        """Let the chain include what is pending, then confirm by identifiers."""

    @abstractmethod
    def unreachable(self) -> Broadcaster:
        """A broadcaster whose connection fails before anything is sent."""

    @abstractmethod
    @contextmanager
    def response_lost(self) -> Iterator[Broadcaster]:
        """A broadcaster whose request arrives but whose answer is lost."""

    @abstractmethod
    def own_node_down(self) -> None: ...

    @abstractmethod
    def own_node_up(self) -> None: ...

    @abstractmethod
    def own_node_pause(self) -> None: ...

    @abstractmethod
    def own_node_resume(self) -> None: ...

    @abstractmethod
    def stall(self) -> None: ...

    @abstractmethod
    def restart_all_losing_mempool(self) -> None: ...

    @abstractmethod
    def expired_at_admission_elsewhere(self, tmp: Path, expires_at_ms: int) -> tuple[Broadcaster, int]:
        """Arrange that CheckTx (at a node other than the own node's current view) judges past ``expires_at_ms``
        while the own node has not shown a final block past it. Returns that node's broadcaster and its height."""

    @abstractmethod
    def wait_own_height(self, height: int, timeout_s: float = 60.0) -> NetworkIdentity: ...


# ====================================================================== C1


class FakeEnv(ChainEnv):
    kind = "fake"

    def __init__(self, pin: YapChainPin) -> None:
        self.pin = pin
        self.hrp = pin.address_hrp
        self._signer = FakeSigner(self.hrp, list(KEYS))
        self.accounts = {k: self._signer.address(k) for k in KEYS}
        balances = {"alice": 10**12, "bob": 10**9, "carol": 10**9, "dave": 10**7}
        self.chain = FakeChain(
            chain_id="yapbet-fake-1",
            chain_params=pin.params,
            hrp=self.hrp,
            genesis_accounts={self.accounts[k]: v for k, v in balances.items()},
        )
        self.adapter = self.chain
        self.chain_id = self.chain.chain_id
        self.genesis_hash = self.chain.genesis_hash
        self.policy = FeePolicy.from_params(pin.params)

    def signer(self) -> Signer:
        return self._signer

    def raw_signer(self) -> Signer:
        return self._signer

    def tick(self, tmp: Path) -> NetworkIdentity:
        self.chain.produce_block(advance_ms=1000)
        return self.chain.network_identity()

    def fresh_identity(self, tmp: Path) -> NetworkIdentity:
        return self.tick(tmp)  # the fake's next block time is whatever the test produces; one tick is fresh

    def include(self, tx_bytes: bytes, timeout_s: float = 30.0) -> None:
        self.chain.produce_block(advance_ms=1000)
        if not self.chain.tx_inclusions(TxIdentifiers.of(tx_bytes).yap_tx_id).executed:
            raise AssertionError("not executed")

    def settle(self, lc: TransferLifecycle, a: Attempt, timeout_s: float = 30.0) -> IntentState:
        self.chain.produce_block(advance_ms=1000)
        return lc.confirm(a)

    def unreachable(self) -> Broadcaster:
        chain = self.chain

        class Refused:
            def send(self, tx_bytes: bytes) -> SubmitOutcome:
                chain.faults.refuse_connections = True
                try:
                    return chain.submit(tx_bytes)
                finally:
                    chain.faults.refuse_connections = False

        return Refused()

    @contextmanager
    def response_lost(self) -> Iterator[Broadcaster]:
        self.chain.faults.drop_responses = 1
        try:
            yield AdapterBroadcaster(self.chain)
        finally:
            self.chain.faults.drop_responses = 0

    def own_node_down(self) -> None:
        self.chain.faults.refuse_connections = True

    def own_node_up(self) -> None:
        self.chain.faults.refuse_connections = False

    def own_node_pause(self) -> None:
        self.chain.faults.reads_unavailable = True

    def own_node_resume(self) -> None:
        self.chain.faults.reads_unavailable = False

    def stall(self) -> None:
        self.chain.faults.stalled = True

    def restart_all_losing_mempool(self) -> None:
        self.chain.restart(lose_mempool=True)
        self.chain.faults.stalled = False

    def expired_at_admission_elsewhere(self, tmp: Path, expires_at_ms: int) -> tuple[Broadcaster, int]:
        # F2 modelled literally: the admitting node's CheckTx clock runs ahead of the last final block.
        self.chain.faults.checktx_clock_ahead_ms = expires_at_ms - self.chain.last_block_time_ms + 1000
        chain = self.chain

        class Ahead:
            def send(self, tx_bytes: bytes) -> SubmitOutcome:
                try:
                    return chain.submit(tx_bytes)
                finally:
                    chain.faults.checktx_clock_ahead_ms = 0

        return Ahead(), self.chain.height

    def wait_own_height(self, height: int, timeout_s: float = 60.0) -> NetworkIdentity:
        if self.chain.height < height:
            raise AssertionError("fake chain below the requested height")
        return self.chain.network_identity()


# ====================================================================== C2


class _DropResponseProxy:
    """TCP proxy to the own node that forwards every request but drops the ANSWER of broadcast_tx_*.

    The transaction reaches the node; the CLI sees the connection close after sending: exit 8 (unknown)."""

    def __init__(self, upstream_host: str, upstream_port: int) -> None:
        self.up = (upstream_host, upstream_port)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.dropped = 0
        self._stop = False
        self._t = threading.Thread(target=self._serve, daemon=True)
        self._t.start()

    def _read_request(self, c: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = c.recv(65536)
            if not chunk:
                return data
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        length = 0
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        while len(body) < length:
            chunk = c.recv(65536)
            if not chunk:
                break
            body += chunk
        return head + b"\r\n\r\n" + body

    def _serve(self) -> None:
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                req = self._read_request(c)
                with socket.create_connection(self.up, timeout=10) as u:
                    u.sendall(req)
                    resp = b""
                    u.settimeout(10)
                    while True:
                        try:
                            chunk = u.recv(65536)
                        except TimeoutError:
                            break
                        if not chunk:
                            break
                        resp += chunk
                        if b"\r\n\r\n" in resp and self._complete(resp):
                            break
                if b"broadcast_tx" in req:
                    self.dropped += 1
                    c.shutdown(socket.SHUT_RDWR)  # the request arrived; the answer is lost
                    continue
                c.sendall(resp)

    @staticmethod
    def _complete(resp: bytes) -> bool:
        head, _, body = resp.partition(b"\r\n\r\n")
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                return len(body) >= int(line.split(b":")[1])
        return False

    def close(self) -> None:
        self._stop = True
        self.sock.close()


class LocalnetEnv(ChainEnv):
    kind = "localnet"

    def __init__(self, pin: YapChainPin, config_path: Path) -> None:
        self.pin = pin
        self.cfg = json.loads(config_path.read_text(encoding="utf-8"))
        self.dir = self.cfg["dir"]
        self.hrp = pin.address_hrp
        self.chain_id = self.cfg["chain_id"]
        self.genesis_hash = self.cfg["genesis_hash"]
        self.accounts = {k: self.cfg["addresses"][k] for k in KEYS}
        self.own_rpc = self.cfg["nodes"][self.cfg["own_node"]]["rpc"]
        self.v0_rpc = self.cfg["nodes"]["validator0"]["rpc"]
        self.adapter = LocalnetAdapter(self.own_rpc)
        self.policy = FeePolicy.from_params(pin.params)
        self.bridge_cfg = CliBridgeConfig(
            image=pin.yapchain_image.image,
            rpc_url=self.own_rpc,
            chain_id=self.chain_id,
            wallet_dir=Path(self.cfg["wallet"]),
            password_file=Path(self.cfg["password_file"]),
        )
        self._bridge = CliBridge(self.bridge_cfg, fee_policy=self.policy)
        self._raw = CliBridge(self.bridge_cfg, fee_policy=None, unchecked_fees_for_tests=True)

    @property
    def bridge(self) -> CliBridge:
        return self._bridge

    def bridge_with(self, **over: object) -> CliBridge:
        cfg = CliBridgeConfig(**{**{f: getattr(self.bridge_cfg, f) for f in self.bridge_cfg.__slots__}, **over})  # type: ignore[arg-type]
        return CliBridge(cfg, fee_policy=self.policy)

    def signer(self) -> Signer:
        return self._bridge

    def raw_signer(self) -> Signer:
        return self._raw

    def broadcaster(self) -> Broadcaster:
        return self._bridge  # `yap network --json send` (CLI bridge)

    # ------------------------------------------------------------------ helpers

    def _script(self, *args: str, timeout: float = 240) -> None:
        subprocess.run([sys.executable, "-I", str(LOCALNET_SCRIPT), *args], check=True, timeout=timeout,
                       capture_output=True)  # fmt: skip

    def _tick_via(self, tmp: Path, adapter: LocalnetAdapter) -> int:
        """Carol sends 1 yip to bob through ``adapter``'s node; returns the height that node executed it at."""
        for _ in range(50):  # a carol transaction of an earlier step may still be in the mempool: ERR_NONCE
            n = adapter.account(self.accounts["carol"]).nonce
            tx = self.raw_sign(tmp, nonce=n, expires_at_ms=adapter.network_identity().last_block_time_ms + 600_000)
            out = adapter.submit(tx)
            if out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN):
                break
            if out.code_name != "ERR_NONCE":
                raise AssertionError(f"tick not admitted: {out}")
            time.sleep(0.2)
        else:
            raise AssertionError("tick: carol's nonce stayed busy")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ex = adapter.executed(self.accounts["carol"], n)
            if ex.exists and ex.height is not None:
                return ex.height
            time.sleep(0.2)
        raise AssertionError("tick not executed within 30 s")

    def tick(self, tmp: Path) -> NetworkIdentity:
        h = self._tick_via(tmp, self.adapter)
        return self.wait_own_height(h)

    def fresh_identity(self, tmp: Path) -> NetworkIdentity:
        """A tick at height h changes the application state, so CometBFT proposes h + 1 at once (``needProofBlock``,
        no wait for the heartbeat); h + 1 carries the commit time of h, which is "now". Its time is therefore at
        most a commit round behind the next block's time, whatever the chain did before (an idle chain's latest
        block, and the tick's own block, may carry a time up to one heartbeat old)."""
        h = self._tick_via(tmp, self.adapter)
        return self.wait_own_height(h + 1)

    @property
    def heartbeat_ms(self) -> int:
        """``create_empty_blocks_interval`` of this localnet (a Go duration in the localnet config, e.g. ``5m``)."""
        return go_duration_ms(str(self.cfg["heartbeat"]))

    def include(self, tx_bytes: bytes, timeout_s: float = 30.0) -> None:
        txid = TxIdentifiers.of(tx_bytes).yap_tx_id
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.adapter.tx_inclusions(txid).executed:
                return
            time.sleep(0.2)
        raise AssertionError("not executed within the timeout")

    def wait_own_height(self, height: int, timeout_s: float = 60.0) -> NetworkIdentity:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                ident = self.adapter.network_identity()
                if ident.height >= height:
                    return ident
            except ChainUnavailable:
                pass
            time.sleep(0.3)
        raise AssertionError(f"own node did not reach height {height}")

    def settle(self, lc: TransferLifecycle, a: Attempt, timeout_s: float = 30.0) -> IntentState:
        deadline = time.monotonic() + timeout_s
        st = lc.confirm(a)
        while (
            st not in (IntentState.FINAL, IntentState.HALTED, IntentState.NOT_EXECUTED) and time.monotonic() < deadline
        ):
            time.sleep(0.3)
            st = lc.confirm(a)
        return st

    def unreachable(self) -> Broadcaster:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()  # nothing listens there now: connection refused

        bridge = self._bridge

        class Closed:
            def send(self, tx_bytes: bytes) -> SubmitOutcome:
                return bridge.send_to(tx_bytes, f"http://127.0.0.1:{port}")

        return Closed()

    @contextmanager
    def response_lost(self) -> Iterator[Broadcaster]:
        host, port = self.own_rpc.removeprefix("http://").split(":")
        proxy = _DropResponseProxy(host, int(port))
        bridge = self._bridge

        class Lost:
            def send(self, tx_bytes: bytes) -> SubmitOutcome:
                return bridge.send_to(tx_bytes, f"http://127.0.0.1:{proxy.port}")

        try:
            yield Lost()
        finally:
            proxy.close()

    def own_node_down(self) -> None:
        self._script("node", "--dir", self.dir, "--stop", self.cfg["own_node"])

    def own_node_up(self) -> None:
        self._script("node", "--dir", self.dir, "--start", self.cfg["own_node"])
        self._script("wait", "--dir", self.dir, "--timeout", "180")

    def own_node_pause(self) -> None:
        self._script("node", "--dir", self.dir, "--pause", self.cfg["own_node"])

    def own_node_resume(self) -> None:
        self._script("node", "--dir", self.dir, "--unpause", self.cfg["own_node"])

    def stall(self) -> None:
        self._script("node", "--dir", self.dir, "--stop", "validator2", "validator3")  # 2 of 4: no quorum

    def restart_all_losing_mempool(self) -> None:
        running = [self.cfg["own_node"], "validator0", "validator1"]
        self._script("node", "--dir", self.dir, "--stop", *running)
        self._script("node", "--dir", self.dir, "--start", *running, "validator2", "validator3")
        self._script("wait", "--dir", self.dir, "--timeout", "180")

    def expired_at_admission_elsewhere(self, tmp: Path, expires_at_ms: int) -> tuple[Broadcaster, int]:
        # The own node is paused (it cannot have seen anything newer); validator0 commits a block whose
        # consensus time is past expires_at_ms, so ITS CheckTx rejects with ERR_EXPIRED.
        while int(time.time() * 1000) <= expires_at_ms + 50:
            time.sleep(0.05)
        v0 = LocalnetAdapter(self.v0_rpc)
        h = self._tick_via(tmp, v0)
        bridge = self._bridge
        url = self.v0_rpc

        class ViaValidator0:
            def send(self, tx_bytes: bytes) -> SubmitOutcome:
                return bridge.send_to(tx_bytes, url)

        return ViaValidator0(), h


def localnet_config() -> Path | None:
    if os.environ.get("YAPBET_LOCALNET") != "1":
        return None
    p = os.environ.get("YAPBET_LOCALNET_CONFIG")
    return Path(p) if p else None


def go_duration_ms(text: str) -> int:
    """A Go duration as CometBFT writes ``create_empty_blocks_interval`` (``5m``, ``30s``, ``1m30s``) in ms."""
    parts = re.findall(r"(\d+)(ms|h|m|s)", text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"not a Go duration: {text!r}")
    unit = {"h": 3_600_000, "m": 60_000, "s": 1000, "ms": 1}
    return sum(int(n) * unit[u] for n, u in parts)
