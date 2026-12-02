"""Signer and broadcaster ports. Only the gateway package implements them (the application never signs)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .model import SubmitOutcome


@dataclass(frozen=True, slots=True)
class SignRequest:
    """Everything explicit: the signer never chooses a nonce, fee, expiry or chain id (F10)."""

    key_name: str
    sender: str
    recipient: str
    amount: int
    fee: int
    nonce: int
    expires_at_ms: int
    memo: bytes
    chain_id: str


@dataclass(frozen=True, slots=True)
class SignedArtifact:
    """The signed binary file (authoritative) and, for logs only, what the signer printed."""

    path: Path
    tx_bytes: bytes
    stdout: str
    stdout_fields: dict[str, str] | None = None  # diagnostic only; never used for a decision (R-5, R-6 d)


class Signer(Protocol):
    @property
    def offline(self) -> bool: ...

    def sign_transfer(self, req: SignRequest, out_dir: Path) -> SignedArtifact: ...


class Broadcaster(Protocol):
    def send(self, tx_bytes: bytes) -> SubmitOutcome: ...


class AdapterBroadcaster:
    """Broadcast through the node-facing port (``broadcast_tx_sync`` on C2, admission on C1)."""

    def __init__(self, adapter: _Submits) -> None:
        self.adapter = adapter

    def send(self, tx_bytes: bytes) -> SubmitOutcome:
        return self.adapter.submit(tx_bytes)


class _Submits(Protocol):
    def submit(self, tx_bytes: bytes) -> SubmitOutcome: ...
