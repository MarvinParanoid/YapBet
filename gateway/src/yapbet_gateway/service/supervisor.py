"""Start-up supervision and readiness of ``yapbet-gateway serve`` (M1.3 integration contracts §11.4 item 2).

The gateway does not exit when its own node (or its database) is unreachable at start: it retries the WHOLE start-up
with a capped exponential backoff (``[service] startup_backoff_initial_seconds`` = 1 s, doubling, capped at
``startup_backoff_max_seconds`` = 30 s), reports itself not ready, and signs, broadcasts and records nothing until
the start-up has passed — the network identity and parameter check against the configuration and the pin
(:meth:`~yapbet_gateway.service.engine.GatewayService.check_network`) is the first thing a start-up does, and the
chain-facing loops (watcher, service, reconciliation) are built and stepped only after it.

What is retried (:func:`is_transient`) — nothing else ever is:

* :class:`~yapbet_gateway.errors.ChainUnavailable` (the own node does not answer, or answers garbage);
* a database that cannot be reached (connection refused, host not resolvable, timeout, server starting up or shutting
  down, too many clients).

Everything else stops the process at once with a non-zero exit (fail closed): ``NetworkMismatch``,
``ParamsMismatch``, ``PinMismatch``, ``JournalAhead`` and every other journal error, ``DatabaseRoleMismatch``,
``ConfigError`` (exit 2), a database refusing the login (authentication, unknown role or database), any other error.
With ``startup_timeout_seconds`` > 0 (or ``serve --startup-timeout``) the retries end after that time with
:class:`~yapbet_gateway.errors.StartupTimeout` (exit 1); 0 (the default) retries until the process is stopped.

Readiness is published two ways (both written on every change, retry and tick):

* ``[service] ready_file`` (optional): a JSON object replaced atomically (temporary file, ``fsync``, ``rename``)::

      {"ready": false, "phase": "waiting", "attempt": 3, "retry_in_s": 4.0, "error_type": "ChainUnavailable",
       "error": "...", "pid": 4242, "updated_at_ms": 1764633600000}

  ``phase`` is ``starting`` → ``waiting`` (a retry is scheduled) → ``running`` (``ready: true``) or
  ``own_node_unavailable`` (after start-up the own node stopped answering: the tick took no decision; ``ready:
  false`` until it answers again) → ``stopped`` (clean exit) or ``failed`` (fatal error; ``ready: false``);
* one JSON line per event on stdout: ``{"ready": false, "phase": "waiting", "retry_in_s": …}`` while waiting, and
  ``{"tick": n, "ready": true, …}`` per tick.

The file can be stale after a ``SIGKILL`` (it is not removed): a probe checks ``ready`` AND that ``updated_at_ms`` is
recent (see deployment-and-operations.md).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import psycopg

from yapbet_gateway.errors import ChainUnavailable, StartupTimeout

logger = logging.getLogger("yapbet_gateway.supervisor")

# libpq / server messages of a database that is not reachable YET (as opposed to one that refuses this login)
_DB_TRANSIENT = re.compile(
    r"connection refused|timeout expired|could not translate host name|name or service not known|no route to host"
    r"|network is unreachable|server closed the connection unexpectedly|the database system is "
    r"(starting up|shutting down|in recovery mode|not yet accepting connections|not accepting connections)"
    r"|too many clients|terminating connection due to administrator command|no such file or directory",
    re.IGNORECASE,
)


def is_transient(exc: BaseException) -> bool:
    """A start-up failure that waiting can cure: the own node or the database is not reachable (yet)."""
    if isinstance(exc, ChainUnavailable):
        return True
    if isinstance(exc, psycopg.OperationalError):
        state = exc.sqlstate
        if state is not None:  # 08: connection exception; 57P01-03: admin/crash shutdown, cannot connect now
            return state.startswith("08") or state in ("57P01", "57P02", "57P03")
        return bool(_DB_TRANSIENT.search(str(exc)))
    return False


@dataclass(frozen=True, slots=True)
class StartupPolicy:
    initial_s: float = 1.0
    max_s: float = 30.0
    timeout_s: float = 0.0  # 0: retry until stopped

    def delay(self, attempt: int) -> float:
        """Wait after the ``attempt``-th failed start-up (1-based): 1, 2, 4, … s, capped."""
        return float(min(self.max_s, self.initial_s * 2 ** min(attempt - 1, 62)))


class Readiness:
    """The readiness state of the process: the optional ready file and the JSON lines on stdout."""

    def __init__(
        self,
        path: Path | None,
        *,
        emit: Callable[[dict[str, Any]], None] | None = None,
        wall_ms: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        self.path = path
        self.emit = emit
        self.wall_ms = wall_ms
        self.state: dict[str, Any] = {"ready": False, "phase": "starting"}

    @property
    def ready(self) -> bool:
        return bool(self.state["ready"])

    def set(self, ready: bool, phase: str, *, announce: bool = False, **fields: Any) -> None:
        self.state = {"ready": ready, "phase": phase, **fields, "pid": os.getpid(), "updated_at_ms": self.wall_ms()}
        if self.path is not None:
            _write_atomic(self.path, json.dumps(self.state, sort_keys=True, default=str) + "\n")
        if announce and self.emit is not None:
            self.emit(self.state)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class StepRunner(Protocol):
    def step(self) -> Any: ...  # a StepReport (``as_json()``, ``watcher``, ``service``)


@dataclass
class Started:
    """A started gateway: the loops to step and how to release their connections."""

    runner: StepRunner
    close: Callable[[], None]


def start_with_retry[T](
    start: Callable[[], T],
    *,
    policy: StartupPolicy,
    readiness: Readiness,
    stop: threading.Event,
    monotonic: Callable[[], float] = time.monotonic,
) -> T | None:
    """Run ``start`` until it succeeds; retry only :func:`is_transient` failures. Returns ``None`` when ``stop`` is
    set while waiting; raises the first non-transient failure, or :class:`StartupTimeout`."""
    began = monotonic()
    attempt = 0
    while True:
        attempt += 1
        readiness.set(False, "starting", attempt=attempt)
        try:
            return start()
        except Exception as e:
            if not is_transient(e):
                raise
            err = {"error_type": type(e).__name__, "error": str(e)[:500]}
            delay = policy.delay(attempt)
            if policy.timeout_s > 0:
                left = policy.timeout_s - (monotonic() - began)
                if left <= 0:
                    readiness.set(False, "failed", announce=True, attempt=attempt, **err)
                    raise StartupTimeout(
                        f"start-up did not succeed within {policy.timeout_s:g} s ({attempt} attempts): {e}"
                    ) from e
                delay = min(delay, left)
            readiness.set(False, "waiting", announce=True, attempt=attempt, retry_in_s=delay, **err)
            logger.warning("start-up not possible yet: %s", json.dumps(readiness.state, sort_keys=True, default=str))
            if stop.wait(delay):
                return None


def tick_ready(rep: Any) -> bool:
    """After start-up: ready while the own node answers (a tick without it takes no decision)."""
    service = getattr(rep, "service", {}) or {}
    watcher = str(getattr(rep, "watcher", "ok"))
    return service.get("own_node", "ok") == "ok" and not watcher.startswith("own node unavailable")


def serve(
    start: Callable[[], Started],
    *,
    policy: StartupPolicy,
    readiness: Readiness,
    stop: threading.Event,
    poll_s: float,
    once: bool = False,
    max_ticks: int = 0,
    emit: Callable[[dict[str, Any]], None],
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Start (with retries unless ``once``), then step the loops every ``poll_s`` until ``stop``. ``once``: a single
    start-up attempt (a failure propagates, so the exit is non-zero) and one tick."""
    try:
        started = start() if once else start_with_retry(start, policy=policy, readiness=readiness, stop=stop,
                                                        monotonic=monotonic)  # fmt: skip
    except BaseException as e:
        if readiness.state.get("phase") != "failed":
            readiness.set(False, "failed", announce=once, error_type=type(e).__name__, error=str(e)[:500])
        raise
    if started is None:
        readiness.set(False, "stopped", announce=True)
        return 0
    phase = "stopped"
    try:
        readiness.set(True, "running", announce=True)
        ticks = 0
        while not stop.is_set():
            rep = started.runner.step()
            ticks += 1
            ready = tick_ready(rep)
            readiness.set(ready, "running" if ready else "own_node_unavailable", tick=ticks)
            emit({"tick": ticks, "ready": ready, **rep.as_json()})
            if once or (max_ticks and ticks >= max_ticks):
                break
            stop.wait(poll_s)
    except BaseException:
        phase = "failed"
        raise
    finally:
        readiness.set(False, phase)
        started.close()
    return 0


__all__ = ["Readiness", "Started", "StartupPolicy", "is_transient", "serve", "start_with_retry", "tick_ready"]
