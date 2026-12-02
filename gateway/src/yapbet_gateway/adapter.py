"""The gateway's node-facing port (C1 fake chain and C2 localnet implement it)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .model import (
    AccountState,
    Block,
    ChainParams,
    CometTxResult,
    Execution,
    NetworkIdentity,
    SubmitOutcome,
    TxInclusions,
)


@runtime_checkable
class ChainAdapter(Protocol):
    """Reads from the gateway's OWN node and submits signed bytes to it.

    ``is_real`` is False for the fake chain: a fake success is never reported as a real-chain success.
    """

    @property
    def name(self) -> str: ...

    @property
    def is_real(self) -> bool: ...

    def network_identity(self) -> NetworkIdentity: ...

    def params(self) -> ChainParams: ...

    def account(self, address: str) -> AccountState: ...

    def block(self, height: int) -> Block | None: ...

    def executed(self, sender: str, nonce: int) -> Execution: ...

    def tx_inclusions(self, yap_tx_id: str) -> TxInclusions: ...

    def tx_by_cometbft_hash(self, cometbft_tx_hash: str) -> CometTxResult | None: ...

    def submit(self, tx_bytes: bytes) -> SubmitOutcome: ...
