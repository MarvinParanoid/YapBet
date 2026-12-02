"""Hashes of the pinned YapChain protocol (protocol.md §4) and the two transaction identifiers (R-1, R-2).

* ``yap_tx_id = H_tag("YAP/txid/v1", tx_bytes)`` — YapChain's identifier, 64 lower-case hex; used with the ABCI
  queries ``/tx/<yap_tx_id>`` and ``/executed``.
* ``cometbft_tx_hash = SHA-256(tx_bytes)`` — CometBFT's identifier; CometBFT prints it upper-case, YapBet stores it
  lower-case and compares case-insensitively; used with CometBFT RPC ``/tx?hash=`` and ``yap network tx|wait``.

They are never interchanged.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

TXID_TAG = "YAP/txid/v1"
ADDR_TAG = "YAP/addr/v1"
ED25519_ALGORITHM = b"\x00"


def tagged_hash(tag: str, msg: bytes) -> bytes:
    """``H_tag(tag, msg) = SHA-256(u8(len(tag)) || tag || msg)`` (protocol.md §4.2)."""
    t = tag.encode("ascii")
    if not 1 <= len(t) <= 255:
        raise ValueError("tag length must be 1..255 bytes")
    return hashlib.sha256(bytes([len(t)]) + t + msg).digest()


def yap_tx_id(tx_bytes: bytes) -> str:
    return tagged_hash(TXID_TAG, tx_bytes).hex()


def cometbft_tx_hash(tx_bytes: bytes) -> str:
    """Lower-case hex (R-1: stored lower-case; CometBFT prints the same value upper-case)."""
    return hashlib.sha256(tx_bytes).hexdigest()


def account_id_from_pubkey(pubkey: bytes) -> bytes:
    """``account_id = H_tag("YAP/addr/v1", 0x00 || pubkey)`` (protocol.md §5.3; 0x00 = Ed25519)."""
    if len(pubkey) != 32:
        raise ValueError("an Ed25519 public key has 32 bytes")
    return tagged_hash(ADDR_TAG, ED25519_ALGORITHM + pubkey)


@dataclass(frozen=True, slots=True)
class TxIdentifiers:
    yap_tx_id: str
    cometbft_tx_hash: str

    @classmethod
    def of(cls, tx_bytes: bytes) -> TxIdentifiers:
        return cls(yap_tx_id=yap_tx_id(tx_bytes), cometbft_tx_hash=cometbft_tx_hash(tx_bytes))

    @property
    def cometbft_tx_hash_upper(self) -> str:
        """The form CometBFT and ``yap network tx`` print and accept."""
        return self.cometbft_tx_hash.upper()

    def matches_cometbft(self, other: str) -> bool:
        return self.cometbft_tx_hash == other.lower()
