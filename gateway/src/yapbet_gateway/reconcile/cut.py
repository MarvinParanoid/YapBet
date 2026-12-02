"""The consistent cut (accounting §9.4 step 2; pinned interface F14; T-CHAIN-19).

YapChain answers account state only at the latest height and reports that height with every answer. A cut reads
``/chain`` (``H0``), every address of R (balance, nonce, exists, each with its answering height ``h_a``) and
``/chain`` again (``H1``), and is accepted iff ``H0 = H1 = h_a`` for all ``a``. Otherwise it is retried at once, up
to ``max_attempts`` (5) times; then there is no consistent cut. Only the own node is read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from yapbet_gateway.adapter import ChainAdapter

from .classify import AddressObs, Cut


@dataclass
class CutAttempts:
    cut: Cut | None
    attempts: list[dict[str, Any]] = field(default_factory=list)  # the rejected attempts' heights


def take_cut(adapter: ChainAdapter, addresses: list[tuple[str, str]], *, max_attempts: int = 5) -> CutAttempts:
    """``addresses``: (address, role) of every reserve address, retired ones included."""
    out = CutAttempts(cut=None)
    for attempt in range(1, max_attempts + 1):
        first = adapter.network_identity()
        obs = []
        for address, role in addresses:
            a = adapter.account(address)
            obs.append(AddressObs(address, role, a.balance, a.nonce, a.exists, a.height))
        last = adapter.network_identity()
        heights = {first.height, last.height, *(o.height for o in obs)}
        if len(heights) == 1:
            out.cut = Cut(first.height, last.last_block_time_ms, tuple(obs), attempt)
            return out
        out.attempts.append(
            {
                "type": "cut_attempt",
                "attempt": attempt,
                "h0": first.height,
                "h1": last.height,
                "account_heights": [o.height for o in obs],
            }
        )
    return out
