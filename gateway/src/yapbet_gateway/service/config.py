"""``[service]`` and ``[restore]`` sections of the gateway TOML (the shared ``[network]``/``[signing]``/``[journal]``
sections are read by :mod:`yapbet_gateway.config`).

    [service]
    poll_seconds = 2.0            # one tick per interval
    ttl_ms = 600000               # expiry window of a new attempt (consensus time, ≤ max_tx_ttl_ms)
    rebroadcast_seconds = 30.0    # identical-byte resubmission of BROADCAST/UNKNOWN attempts
    workdir = "signing-tmp"       # temporary signed files (emptied at start); default next to the journal
    worker_id = "yapbet-gateway"  # worker_heartbeat row
    hot_key_name = "alice"        # wallet key of the active HOT address (default: [signing] key_name)
    ready_file = ""               # readiness JSON, replaced atomically (service/supervisor.py); "" = none
    startup_backoff_initial_seconds = 1.0  # own node / database unreachable at start: retry after 1, 2, 4, … s
    startup_backoff_max_seconds = 30.0     # … capped here
    startup_timeout_seconds = 0   # > 0: give up (exit 1) after this long; 0 = retry until stopped

    [restore]                     # dev/test only: re-import journal entries newer than a restored database at start
    owner_url = "postgresql://yapbet_migrator@127.0.0.1:5432/yapbet"
    owner_password_file = "owner.password"

Without ``[restore]`` a journal ahead of the database stops the service (``JournalAhead``) until the restore tool
(``yapbet-gateway reimport-journal``) has run.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from yapbet_gateway.errors import ConfigError


@dataclass(frozen=True, slots=True)
class ServiceConfig:
    poll_seconds: float
    ttl_ms: int
    rebroadcast_seconds: float
    workdir: Path
    worker_id: str
    hot_key_name: str | None
    owner_url: str | None
    owner_password_file: Path | None
    ready_file: Path | None = None
    startup_backoff_initial_s: float = 1.0
    startup_backoff_max_s: float = 30.0
    startup_timeout_s: float = 0.0


def load_service_config(path: Path, journal_path: Path, default_key: str | None) -> ServiceConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    s = raw.get("service", {})
    r = raw.get("restore", {})
    base = path.parent
    workdir = s.get("workdir")
    pw = r.get("owner_password_file")
    ready = str(s.get("ready_file", "") or "")
    cfg = ServiceConfig(
        poll_seconds=float(s.get("poll_seconds", 2.0)),
        ttl_ms=int(s.get("ttl_ms", 600_000)),
        rebroadcast_seconds=float(s.get("rebroadcast_seconds", 30.0)),
        workdir=(base / workdir).resolve() if workdir else journal_path.parent / "signing-tmp",
        worker_id=str(s.get("worker_id", "yapbet-gateway")),
        hot_key_name=s.get("hot_key_name", default_key),
        owner_url=r.get("owner_url"),
        owner_password_file=(base / pw).resolve() if pw else None,
        ready_file=(base / ready).resolve() if ready else None,
        startup_backoff_initial_s=float(s.get("startup_backoff_initial_seconds", 1.0)),
        startup_backoff_max_s=float(s.get("startup_backoff_max_seconds", 30.0)),
        startup_timeout_s=float(s.get("startup_timeout_seconds", 0.0)),
    )
    if cfg.poll_seconds <= 0 or cfg.ttl_ms <= 0 or cfg.rebroadcast_seconds < 0:
        raise ConfigError("[service] intervals must be positive")
    if not 0 < cfg.startup_backoff_initial_s <= cfg.startup_backoff_max_s or cfg.startup_timeout_s < 0:
        raise ConfigError("[service] startup backoff must satisfy 0 < initial <= max and timeout >= 0")
    return cfg
