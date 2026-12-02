"""Start-up check against the pin (pinned-interface gap X1): chain id + genesis hash from configuration, protocol
parameters from the lock, the image's binaries, and probe queries of the internal ABCI paths the gateway uses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .adapter import ChainAdapter
from .bech32m import encode_address
from .errors import NetworkMismatch, PinMismatch
from .lifecycle import ExpectedNetwork
from .pin import YapChainPin


@dataclass(slots=True)
class StartupReport:
    adapter: str
    real_chain: bool
    chain_id: str
    genesis_hash: str
    height: int
    last_block_time_ms: int
    params_match_pin: bool
    probes: dict[str, Any] = field(default_factory=dict)
    binaries: dict[str, str] = field(default_factory=dict)


def startup_check(
    adapter: ChainAdapter,
    expected: ExpectedNetwork,
    pin: YapChainPin,
    *,
    image_binaries: dict[str, str] | None = None,
    node_network: str | None = None,
) -> StartupReport:
    ident = adapter.network_identity()
    if ident.chain_id != expected.chain_id or ident.genesis_hash != expected.genesis_hash:
        raise NetworkMismatch(
            f"node: {ident.chain_id}/{ident.genesis_hash}, configured: {expected.chain_id}/{expected.genesis_hash}"
        )
    if node_network is not None and node_network != expected.chain_id:
        raise NetworkMismatch(f"CometBFT reports network {node_network}, configured {expected.chain_id}")
    pin.check_params(adapter.params())
    if image_binaries is not None:
        want = pin.yapchain_image.binaries_sha256
        if {k: image_binaries.get(k) for k in want} != want:
            raise PinMismatch(f"image binaries {image_binaries} differ from the pin {want}")
    probe_addr = encode_address(pin.address_hrp, bytes(32))
    ex = adapter.executed(probe_addr, 0)
    inc = adapter.tx_inclusions("0" * 64)
    if ex.exists or inc.executed or inc.inclusions:
        raise PinMismatch("probe queries returned unexpected data")
    return StartupReport(
        adapter=adapter.name,
        real_chain=adapter.is_real,
        chain_id=ident.chain_id,
        genesis_hash=ident.genesis_hash,
        height=ident.height,
        last_block_time_ms=ident.last_block_time_ms,
        params_match_pin=True,
        probes={
            "executed": {"exists": ex.exists, "height": ex.answered_height},
            "tx": {"inclusions": len(inc.inclusions), "executed": inc.executed},
        },
        binaries=dict(image_binaries or {}),
    )
