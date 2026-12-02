"""``ops/yapchain.lock``: the single source of the pinned YapChain commit, images and protocol parameters."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigError, ParamsMismatch
from .model import ChainParams


def default_lock_path() -> Path:
    """``<repo>/ops/yapchain.lock`` relative to this source tree (gateway/src/yapbet_gateway/pin.py)."""
    return Path(__file__).resolve().parents[3] / "ops" / "yapchain.lock"


@dataclass(frozen=True, slots=True)
class ImagePin:
    target: str
    image: str
    image_id: str | None
    binaries_sha256: dict[str, str]


@dataclass(frozen=True, slots=True)
class YapChainPin:
    repository: str
    commit: str
    protocol_version: int
    images: dict[str, ImagePin]
    params: ChainParams
    address_hrp: str
    raw: dict[str, Any]

    @property
    def yapchain_image(self) -> ImagePin:
        return self.images["yapchain"]

    def check_params(self, observed: ChainParams) -> None:
        if observed != self.params:
            raise ParamsMismatch(f"node parameters {observed} differ from the pin {self.params}")


def load_pin(path: Path | None = None) -> YapChainPin:
    p = path or default_lock_path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        commit = raw["commit"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ConfigError("lock: commit must be a full 40-hex SHA")
        images = {
            name: ImagePin(
                target=t["target"],
                image=t["image"],
                image_id=t.get("image_id"),
                binaries_sha256=dict(t.get("binaries_sha256", {})),
            )
            for name, t in raw["build"]["targets"].items()
        }
        for img in images.values():
            if img.image in raw["build"].get("forbidden_tags", []):
                raise ConfigError(f"lock: {img.image} is reserved for YapChain's own builds")
        cp = raw["chain_params"]
        params = ChainParams(
            min_fee=int(cp["min_fee"]),
            account_creation_fee=int(cp["account_creation_fee"]),
            max_memo_bytes=int(cp["max_memo_bytes"]),
            max_tx_ttl_ms=int(cp["max_tx_ttl_ms"]),
            max_tx_bytes=int(cp["max_tx_bytes"]),
        )
        return YapChainPin(
            repository=raw["repository"],
            commit=commit,
            protocol_version=int(raw["protocol_version"]),
            images=images,
            params=params,
            address_hrp=raw["address_hrp"],
            raw=raw,
        )
    except (OSError, KeyError, TypeError, ValueError) as e:
        raise ConfigError(f"cannot read the pin {p}: {e}") from e
