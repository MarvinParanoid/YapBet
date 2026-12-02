"""Verification of the signed binary transaction against the intended obligation (R-3, R-5).

The signed file is the authoritative artifact: its bytes are decoded with the read-only decoder and every field is
compared with what the gateway intended. Human-readable CLI output is never consulted.
"""

from __future__ import annotations

from dataclasses import dataclass

from .bech32m import AddressError, decode_address
from .decoder import BurnPayload, DecodedTx, DecodeError, TransferPayload, decode_signed_tx
from .errors import SignedTxMismatch
from .model import ChainParams

TX_VERSION = 2


@dataclass(frozen=True, slots=True)
class IntendedTx:
    """What the gateway means to sign. ``recipient`` is None for a burn."""

    chain_id: str
    sender: str
    nonce: int
    fee: int
    expires_at_ms: int
    payload_type: str  # "transfer" | "burn"
    amount: int
    recipient: str | None
    memo: bytes


def verify_signed_tx(tx_bytes: bytes, intended: IntendedTx, *, hrp: str, params: ChainParams) -> DecodedTx:
    """Decode and compare every field; raise :class:`SignedTxMismatch` listing each differing field."""
    try:
        tx = decode_signed_tx(tx_bytes)
    except DecodeError as e:
        raise SignedTxMismatch([f"decode ({e.kind})"]) from e
    bad: list[str] = []
    if len(tx_bytes) > params.max_tx_bytes:
        bad.append("size")
    if tx.version != TX_VERSION:
        bad.append("version")
    if tx.chain_id != intended.chain_id:
        bad.append("chain_id")
    try:
        if tx.sender_account_id != decode_address(intended.sender, hrp):
            bad.append("sender")
    except AddressError:
        bad.append("sender (intended address invalid)")
    if tx.nonce != intended.nonce:
        bad.append("nonce")
    if tx.fee != intended.fee:
        bad.append("fee")
    if tx.expires_at_ms != intended.expires_at_ms:
        bad.append("expires_at_ms")
    if tx.memo != intended.memo:
        bad.append("memo")
    if len(tx.memo) > params.max_memo_bytes:
        bad.append("memo length")
    p = tx.payload
    if p.type != intended.payload_type:
        bad.append(f"payload type ({p.type})")
    elif isinstance(p, TransferPayload):
        if p.amount != intended.amount:
            bad.append("amount")
        try:
            if intended.recipient is None or p.to_account_id != decode_address(intended.recipient, hrp):
                bad.append("recipient")
        except AddressError:
            bad.append("recipient (intended address invalid)")
    elif isinstance(p, BurnPayload):
        if p.amount != intended.amount:
            bad.append("amount")
    else:
        bad.append("payload unsupported")
    if bad:
        raise SignedTxMismatch(bad)
    return tx
