"""``[service]`` and ``[restore]`` sections of the gateway TOML (the shared ``[network]``/``[signing]``/``[journal]``
sections are read by :mod:`yapbet_gateway.config`).

    [service]
    poll_seconds = 2.0            # one tick per interval
    ttl_ms = 600000               # expiry window of a new attempt (consensus time, ≤ max_tx_ttl_ms)
    rebroadcast_seconds = 30.0    # identical-byte resubmission of BROADCAST/UNKNOWN attempts
    workdir = "signing-tmp"       # temporary signed files (emptied at start); default next to the journal
    worker_id = "yapbet-gateway"  # worker_heartbeat row
    hot_key_name = "alice"        # wallet key of the active HOT address (default: [signing] key_name)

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
    cfg = ServiceConfig(
        poll_seconds=float(s.get("poll_seconds", 2.0)),
        ttl_ms=int(s.get("ttl_ms", 600_000)),
        rebroadcast_seconds=float(s.get("rebroadcast_seconds", 30.0)),
        workdir=(base / workdir).resolve() if workdir else journal_path.parent / "signing-tmp",
        worker_id=str(s.get("worker_id", "yapbet-gateway")),
        hot_key_name=s.get("hot_key_name", default_key),
        owner_url=r.get("owner_url"),
        owner_password_file=(base / pw).resolve() if pw else None,
    )
    if cfg.poll_seconds <= 0 or cfg.ttl_ms <= 0 or cfg.rebroadcast_seconds < 0:
        raise ConfigError("[service] intervals must be positive")
    return cfg
