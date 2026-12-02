"""Read-only verification decoder for protocol v2 ``SignedTx`` (R-5).

Strict YCS decoding (protocol.md §3.2): truncation, trailing bytes, undefined enum tags, field limits checked before
the length is trusted, content rules of ``chain_id``. ``Transfer`` and ``Burn`` are the payloads the gateway signs;
``ClaimAchievement`` is decoded structurally (so the strict rules hold for every valid transaction) and then
reported as unsupported by :mod:`yapbet_gateway.verifier`.

This module never encodes, never signs and is used for nothing but verification: signing and encoding stay with
the YapChain CLI.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import Literal

from .bech32m import encode_address
from .hashing import TxIdentifiers, account_id_from_pubkey

type DecodeErrorKind = Literal["truncated", "trailing_bytes", "invalid_enum_tag", "invalid_content", "length_limit"]

CHAIN_ID_MAX = 32
MEMO_DECODER_CEILING = 1024
SIGNATURE_BYTES = 64
_CHAIN_ID_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")

PAYLOAD_TRANSFER = 0x00
PAYLOAD_BURN = 0x01
PAYLOAD_CLAIM = 0x02


class DecodeError(ValueError):
    def __init__(self, kind: DecodeErrorKind, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind: DecodeErrorKind = kind


class _Reader:
    __slots__ = ("_buf", "_pos")

    def __init__(self, buf: bytes) -> None:
        self._buf = buf
        self._pos = 0

    @property
    def pos(self) -> int:
        return self._pos

    def remaining(self) -> int:
        return len(self._buf) - self._pos

    def take(self, n: int, what: str) -> bytes:
        if n > self.remaining():
            raise DecodeError("truncated", f"{what}: need {n} bytes, {self.remaining()} left")
        out = self._buf[self._pos : self._pos + n]
        self._pos += n
        return out

    def u8(self, what: str) -> int:
        return self.take(1, what)[0]

    def u16(self, what: str) -> int:
        return int(struct.unpack("<H", self.take(2, what))[0])

    def u32(self, what: str) -> int:
        return int(struct.unpack("<I", self.take(4, what))[0])

    def u64(self, what: str) -> int:
        return int(struct.unpack("<Q", self.take(8, what))[0])

    def fixed(self, n: int, what: str) -> bytes:
        return self.take(n, what)

    def var_bytes(self, limit: int, what: str) -> bytes:
        n = self.u32(what + " length")
        if n > limit:  # the field's limit is checked before the length is trusted
            raise DecodeError("length_limit", f"{what}: {n} bytes > limit {limit}")
        return self.take(n, what)

    def chain_id(self, what: str) -> str:
        raw = self.var_bytes(CHAIN_ID_MAX, what)
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError:
            raise DecodeError("invalid_content", f"{what}: not ASCII") from None
        if not _CHAIN_ID_RE.fullmatch(text):
            raise DecodeError("invalid_content", f"{what}: {text!r} is not [a-z0-9-], 1..32, no leading/trailing -")
        return text


@dataclass(frozen=True, slots=True)
class TransferPayload:
    to_account_id: bytes
    amount: int
    type: Literal["transfer"] = "transfer"


@dataclass(frozen=True, slots=True)
class BurnPayload:
    amount: int
    type: Literal["burn"] = "burn"


@dataclass(frozen=True, slots=True)
class ClaimPayload:
    attestation_version: int
    attestation_chain_id: str
    issuer_id: int
    key_id: int
    achievement_id: int
    subject: bytes
    claim_id: bytes
    evidence_hash: bytes
    issued_at_s: int
    expires_at_s: int
    issuer_signature: bytes
    type: Literal["claim"] = "claim"


type Payload = TransferPayload | BurnPayload | ClaimPayload


@dataclass(frozen=True, slots=True)
class DecodedTx:
    """A strictly decoded ``SignedTx`` with everything the gateway compares (R-3)."""

    tx_bytes: bytes
    body_bytes: bytes
    version: int
    chain_id: str
    sender_pubkey: bytes
    sender_account_id: bytes
    nonce: int
    fee: int
    expires_at_ms: int
    memo: bytes
    payload: Payload
    signature: bytes
    ids: TxIdentifiers

    def sender_address(self, hrp: str) -> str:
        return encode_address(hrp, self.sender_account_id)

    def recipient_address(self, hrp: str) -> str | None:
        if isinstance(self.payload, TransferPayload):
            return encode_address(hrp, self.payload.to_account_id)
        return None

    @property
    def amount(self) -> int | None:
        if isinstance(self.payload, TransferPayload | BurnPayload):
            return self.payload.amount
        return None


def _payload(r: _Reader) -> Payload:
    tag = r.u8("payload tag")
    if tag == PAYLOAD_TRANSFER:
        return TransferPayload(to_account_id=r.fixed(32, "transfer.to"), amount=r.u64("transfer.amount"))
    if tag == PAYLOAD_BURN:
        return BurnPayload(amount=r.u64("burn.amount"))
    if tag == PAYLOAD_CLAIM:
        return ClaimPayload(
            attestation_version=r.u16("attestation.version"),
            attestation_chain_id=r.chain_id("attestation.chain_id"),
            issuer_id=r.u32("attestation.issuer_id"),
            key_id=r.u8("attestation.key_id"),
            achievement_id=r.u32("attestation.achievement_id"),
            subject=r.fixed(32, "attestation.subject"),
            claim_id=r.fixed(16, "attestation.claim_id"),
            evidence_hash=r.fixed(32, "attestation.evidence_hash"),
            issued_at_s=r.u64("attestation.issued_at_s"),
            expires_at_s=r.u64("attestation.expires_at_s"),
            issuer_signature=r.fixed(64, "attestation.issuer_signature"),
        )
    raise DecodeError("invalid_enum_tag", f"payload tag 0x{tag:02x} is not defined in protocol v2")


def decode_signed_tx(tx_bytes: bytes) -> DecodedTx:
    """Strictly decode ``YCS(SignedTx)``. Raises :class:`DecodeError` (never returns a partial result)."""
    r = _Reader(bytes(tx_bytes))
    version = r.u16("version")
    chain_id = r.chain_id("chain_id")
    sender_pubkey = r.fixed(32, "sender_pubkey")
    nonce = r.u64("nonce")
    fee = r.u64("fee")
    expires_at_ms = r.u64("expires_at_ms")
    memo = r.var_bytes(MEMO_DECODER_CEILING, "memo")
    payload = _payload(r)
    body_end = r.pos
    signature = r.fixed(SIGNATURE_BYTES, "signature")
    if r.remaining():
        raise DecodeError("trailing_bytes", f"{r.remaining()} bytes after SignedTx")
    raw = bytes(tx_bytes)
    return DecodedTx(
        tx_bytes=raw,
        body_bytes=raw[:body_end],
        version=version,
        chain_id=chain_id,
        sender_pubkey=sender_pubkey,
        sender_account_id=account_id_from_pubkey(sender_pubkey),
        nonce=nonce,
        fee=fee,
        expires_at_ms=expires_at_ms,
        memo=memo,
        payload=payload,
        signature=signature,
        ids=TxIdentifiers.of(raw),
    )


def parse_tx_hex(text: str) -> bytes:
    """The CLI's ``--out`` file: hex text, optional surrounding whitespace, nothing else."""
    s = text.strip()
    if not s or len(s) % 2 or not re.fullmatch(r"[0-9a-fA-F]+", s):
        raise DecodeError("invalid_content", "signed transaction file is not a single hex string")
    return bytes.fromhex(s)
