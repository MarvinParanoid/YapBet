"""Start ``yapbet-api`` / ``yapbet-worker`` / ``yapbet-migrate`` as real subprocesses and capture their logs."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

BIN = Path(sys.executable).parent


@dataclass
class Proc:
    popen: subprocess.Popen[bytes]
    log_path: Path
    port: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def logs(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def events(self) -> list[dict[str, Any]]:
        out = []
        for line in self.logs().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def wait_for_event(self, event: str, timeout: float = 15.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for entry in self.events():
                if entry.get("event") == event:
                    return entry
            if self.popen.poll() is not None:
                break
            time.sleep(0.05)
        raise AssertionError(f"event {event!r} not seen; exit={self.popen.poll()}; logs:\n{self.logs()[-4000:]}")

    def kill(self) -> None:
        if self.popen.poll() is None:
            self.popen.send_signal(signal.SIGKILL)
        self.popen.wait(timeout=10)

    def terminate(self, timeout: float = 15.0) -> int:
        if self.popen.poll() is None:
            self.popen.send_signal(signal.SIGTERM)
        return self.popen.wait(timeout=timeout)


def spawn(script: str, env: dict[str, str], log_path: Path, *args: str) -> Proc:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = log_path.open("wb")
    popen = subprocess.Popen(
        [str(BIN / script), *args], env=env, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True
    )
    fh.close()
    return Proc(popen=popen, log_path=log_path)


def run(script: str, env: dict[str, str], *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN / script), *args], env=env, capture_output=True, text=True, timeout=timeout, check=False
    )


def start_api(env: dict[str, str], log_path: Path, port: int, *, wait: bool = True) -> Proc:
    env = {**env, "YAPBET_API_PORT": str(port), "YAPBET_API_HOST": "127.0.0.1"}
    proc = spawn("yapbet-api", env, log_path)
    proc.port = port
    if wait:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if proc.popen.poll() is not None:
                raise AssertionError(f"api exited with {proc.popen.returncode}:\n{proc.logs()}")
            try:
                if httpx.get(f"{proc.base_url}/healthz", timeout=0.5).status_code == 200:
                    return proc
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        proc.kill()
        raise AssertionError(f"api did not start:\n{proc.logs()}")
    return proc


def stop(proc: Proc) -> None:
    if proc.popen.poll() is None:
        try:
            proc.terminate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def env_without_yapbet() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_")}
