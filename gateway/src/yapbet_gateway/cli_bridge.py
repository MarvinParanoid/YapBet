"""CLI bridge (alpha phase 1, M1.1 feasibility): the pinned ``yap`` CLI in the pinned image, via ``docker run``.

* Signing: ``yap tx transfer`` OFFLINE (``--network none``) with explicit ``--nonce --fee --expires --chain-id
  --memo --out FILE --yes``; the keystore directory and password file are mounted read-only from a dev/test wallet
  (never real keys in M1.1, see :mod:`yapbet_gateway.config`). The written file is the authoritative artifact: its
  hex is read back and returned; stdout is kept for logs only (and parsed only if asked, for diagnostics).
* Broadcast: ``yap network --json send FILE`` (one JSON object; exit codes F12). Exit 6 = definitely not sent,
  8 = unknown, 10 = chain mismatch (not sent); 8, timeouts and expiry are never treated as failures.
* Lookup: ``yap network --json tx HASH`` keys on the CometBFT hash (F7).

This module is the only place in YapBet that invokes signing.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .decoder import parse_tx_hex
from .errors import FeeRejected, SigningFailed
from .fees import FeePolicy
from .model import CODE_BY_NAME, SubmitKind, SubmitOutcome, code_name
from .signing import SignedArtifact, SignRequest

YAP = "/usr/local/bin/yap"
NET_HOME = "/tmp/yaphome"  # noqa: S108 (a tmpfs inside the container: network commands need no state)
TMPFS = "/tmp:size=16m"  # noqa: S108 (inside the container)
EXIT_USAGE = 1
EXIT_OK, EXIT_REJECTED, EXIT_NOT_SENT, EXIT_NOT_FOUND, EXIT_UNKNOWN, EXIT_FAILED, EXIT_CHAIN = 0, 2, 6, 7, 8, 9, 10


@dataclass(frozen=True, slots=True)
class CliResult:
    exit_code: int
    json: dict[str, Any]
    stdout: str
    stderr: str
    argv: tuple[str, ...]


@dataclass(slots=True)
class CliBridgeConfig:
    image: str
    rpc_url: str
    chain_id: str
    wallet_dir: Path | None = None
    password_file: Path | None = None
    docker: str = "docker"
    uid: int = field(default_factory=os.getuid)
    gid: int = field(default_factory=os.getgid)
    network: str = "host"  # docker network for `yap network …` (the RPC is published on 127.0.0.1)
    timeout_s: float = 60.0
    rpc_timeout_ms: int = 10_000
    parse_stdout: bool = False  # diagnostics only: results must be identical either way (R-6 d)


def parse_kv(text: str) -> dict[str, str]:
    """``key: value`` lines of ``yap tx …`` (diagnostic logging only)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition(": ")
        if sep:
            out[k.strip()] = v.strip()
    return out


def classify_send(exit_code: int, j: dict[str, Any], detail: str = "") -> SubmitOutcome:
    """Map ``yap network --json send`` to an outcome (F12). Exit 8, 9 and anything unexpected are UNKNOWN."""
    status = str(j.get("status", ""))
    if exit_code == EXIT_OK:
        if status == "accepted_mempool":
            return SubmitOutcome(SubmitKind.ACCEPTED, code=0, code_name="OK", raw=j)
        if status in ("already_known", "finalized"):
            h = j.get("height")
            return SubmitOutcome(
                SubmitKind.ALREADY_KNOWN,
                detail=status,
                executed_height=int(h) if status == "finalized" and h is not None else None,
                raw=j,
            )
        return SubmitOutcome(SubmitKind.UNKNOWN, detail=f"exit 0 with status {status!r}", raw=j)
    if exit_code == EXIT_REJECTED and status in ("rejected", "not_accepted"):
        code = int(j["check_tx_code"]) if "check_tx_code" in j else None
        name = str(j.get("result") or (code_name(code) if code is not None else status))
        return SubmitOutcome(
            SubmitKind.REJECTED,
            code=code if code is not None else CODE_BY_NAME.get(name),
            code_name=name,
            detail=str(j.get("execution", status)),
            raw=j,
        )
    if exit_code == EXIT_USAGE:  # rejected by the CLI's own argument parsing: nothing was sent
        return SubmitOutcome(SubmitKind.DEFINITELY_NOT_SENT, detail=f"usage: {j.get('error', detail)}", raw=j)
    if exit_code == EXIT_NOT_SENT:
        return SubmitOutcome(SubmitKind.DEFINITELY_NOT_SENT, detail=str(j.get("error", detail)), raw=j)
    if exit_code == EXIT_CHAIN:
        return SubmitOutcome(
            SubmitKind.DEFINITELY_NOT_SENT, detail=str(j.get("error", "chain mismatch")), chain_mismatch=True, raw=j
        )
    # 8 unknown, 9 included with a failure (not final while the window is open), 2 without a status, others.
    return SubmitOutcome(
        SubmitKind.UNKNOWN, detail=f"exit {exit_code}: {j.get('status') or j.get('error') or detail}", raw=j
    )


class CliBridge:
    """Implements :class:`Signer` and :class:`Broadcaster` with the pinned CLI."""

    def __init__(
        self,
        config: CliBridgeConfig,
        *,
        fee_policy: FeePolicy | None,
        unchecked_fees_for_tests: bool = False,
    ) -> None:
        if fee_policy is None and not unchecked_fees_for_tests:
            raise ValueError("a fee policy is required (unchecked fees exist only to test YapChain's own behaviour)")
        self.config = config
        self.fee_policy = fee_policy
        self.calls: list[tuple[str, ...]] = []

    @property
    def offline(self) -> bool:
        return True

    # ------------------------------------------------------------------ process

    def _run(self, docker_args: list[str], yap_args: list[str], timeout_s: float | None = None) -> CliResult:
        c = self.config
        name = f"yapbet-cli-{secrets.token_hex(6)}"
        argv = [
            c.docker, "run", "--rm", "--name", name, "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--tmpfs", TMPFS,
            "--user", f"{c.uid}:{c.gid}", *docker_args, "--entrypoint", YAP, c.image, *yap_args,
        ]  # fmt: skip
        self.calls.append(tuple(argv))
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s or c.timeout_s, check=False)
        except subprocess.TimeoutExpired as e:
            subprocess.run([c.docker, "kill", name], capture_output=True, check=False)
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            return CliResult(-1, {}, out, "timeout", tuple(argv))
        j: dict[str, Any] = {}
        text = r.stdout.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    j = parsed
            except ValueError:
                j = {}
        return CliResult(r.returncode, j, r.stdout, r.stderr, tuple(argv))

    # ------------------------------------------------------------------ signing (offline)

    def sign_transfer(self, req: SignRequest, out_dir: Path) -> SignedArtifact:
        c = self.config
        if c.wallet_dir is None or c.password_file is None:
            raise SigningFailed("no test wallet configured: this bridge cannot sign")
        if self.fee_policy is not None and req.fee > self.fee_policy.ceiling:
            raise FeeRejected(f"fee {req.fee} yip above the gateway ceiling {self.fee_policy.ceiling} (bridge guard)")
        try:
            memo = req.memo.decode("utf-8")
        except UnicodeDecodeError:
            raise SigningFailed("the CLI takes the memo as text: binary memos cannot be signed here") from None
        if "\x00" in memo:
            raise SigningFailed("memo contains NUL")
        out_dir = out_dir.resolve()
        fname = f"tx-{secrets.token_hex(8)}.hex"
        args = [
            "--home", "/wallet", "--password-file", "/wallet.password", "tx", "transfer",
            "--from", req.key_name, "--to", req.recipient, "--amount", str(req.amount), "--fee", str(req.fee),
            "--nonce", str(req.nonce), "--expires", str(req.expires_at_ms), "--chain-id", req.chain_id,
            "--out", f"/out/{fname}", "--yes",
        ]  # fmt: skip
        if memo:
            args += ["--memo", memo]
        docker_args = [
            "--network", "none",  # offline: the signer can reach nothing
            "-v", f"{c.wallet_dir.resolve()}:/wallet:ro",
            "-v", f"{c.password_file.resolve()}:/wallet.password:ro",
            "-v", f"{out_dir}:/out",
        ]  # fmt: skip
        r = self._run(docker_args, args)
        path = out_dir / fname
        if r.exit_code != 0 or not path.exists():
            path.unlink(missing_ok=True)
            raise SigningFailed(f"yap tx transfer exit {r.exit_code}: {r.stderr.strip()[-500:]}")
        tx = parse_tx_hex(path.read_text(encoding="ascii"))
        fields = parse_kv(r.stdout) if c.parse_stdout else None
        return SignedArtifact(path=path, tx_bytes=tx, stdout=r.stdout, stdout_fields=fields)

    # ------------------------------------------------------------------ network

    def _net(self, yap_args: list[str], mounts: list[str] | None = None, rpc_url: str | None = None,
             chain_id: str | None = None) -> CliResult:  # fmt: skip
        c = self.config
        args = ["--home", NET_HOME, "network", "--json", *yap_args, "--rpc", rpc_url or c.rpc_url,
                "--chain-id", chain_id or c.chain_id, "--timeout-ms", str(c.rpc_timeout_ms)]  # fmt: skip
        return self._run(["--network", c.network, *(mounts or [])], args)

    def send_file(self, tx_bytes: bytes, *, rpc_url: str | None = None, chain_id: str | None = None) -> CliResult:
        with tempfile.TemporaryDirectory(prefix="yapbet-send-") as d:
            p = Path(d) / "tx.hex"
            p.write_text(tx_bytes.hex() + "\n", encoding="ascii")
            os.chmod(d, 0o755)  # noqa: S103 (the container user reads the signed hex, nothing secret)
            p.chmod(0o644)
            return self._net(["send", "/in/tx.hex"], ["-v", f"{d}:/in:ro"], rpc_url, chain_id)

    def send(self, tx_bytes: bytes) -> SubmitOutcome:
        r = self.send_file(tx_bytes)
        if r.exit_code == -1:
            return SubmitOutcome(SubmitKind.UNKNOWN, detail="CLI timed out after the request may have been sent")
        return classify_send(r.exit_code, r.json, r.stderr.strip())

    def send_to(self, tx_bytes: bytes, rpc_url: str, chain_id: str | None = None) -> SubmitOutcome:
        r = self.send_file(tx_bytes, rpc_url=rpc_url, chain_id=chain_id)
        if r.exit_code == -1:
            return SubmitOutcome(SubmitKind.UNKNOWN, detail="CLI timed out after the request may have been sent")
        return classify_send(r.exit_code, r.json, r.stderr.strip())

    def network_tx(self, tx_hash: str, rpc_url: str | None = None) -> CliResult:
        return self._net(["tx", tx_hash], rpc_url=rpc_url)

    def network_wait(self, tx_hash: str, timeout_s: int = 5, rpc_url: str | None = None) -> CliResult:
        return self._net(["wait", tx_hash, "--timeout", str(timeout_s)], rpc_url=rpc_url)

    def query_chain(self, rpc_url: str | None = None) -> CliResult:
        return self._net(["query", "chain"], rpc_url=rpc_url)

    def image_binaries_sha256(self, paths: list[str]) -> dict[str, str]:
        """sha256 of binaries inside the pinned image (start-up version check; the CLI has no --version)."""
        c = self.config
        argv = [c.docker, "run", "--rm", "--network", "none", "--entrypoint", "sha256sum", c.image, *paths]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
        if r.returncode != 0:
            raise SigningFailed(f"cannot inspect {c.image}: {r.stderr.strip()}")
        out: dict[str, str] = {}
        for line in r.stdout.splitlines():
            digest, path = line.split()
            out[path] = digest
        return out
