"""Fake signer for the C1 fake chain: YCS-shaped bytes with a deterministic, NON-cryptographic signature.

Test-only. It writes a hex file exactly like ``yap tx transfer --out`` so the gateway's path (read the file, decode,
verify, journal, broadcast) is the same on C1 and C2. Its bytes are accepted only by :class:`FakeChain`; a real node
rejects them (``ERR_SIGNATURE``). It never touches a real key.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from yapbet_gateway.bech32m import decode_address, encode_address
from yapbet_gateway.hashing import account_id_from_pubkey
from yapbet_gateway.signing import SignedArtifact, SignRequest

SIGN_PREFIX = b"YAPCHAIN/TX/V2\x00"
FAKE_TAG = b"YAPBET-FAKE-SIGNATURE\x00"


def fake_pubkey(key_name: str) -> bytes:
    return hashlib.sha256(b"yapbet-fake-key:" + key_name.encode()).digest()


def fake_signature(pubkey: bytes, body: bytes) -> bytes:
    return hashlib.sha512(FAKE_TAG + pubkey + SIGN_PREFIX + body).digest()


def _bytes(b: bytes) -> bytes:
    return struct.pack("<I", len(b)) + b


def encode_body(
    *,
    chain_id: str,
    sender_pubkey: bytes,
    nonce: int,
    fee: int,
    expires_at_ms: int,
    memo: bytes,
    to_account_id: bytes | None,
    amount: int,
    version: int = 2,
) -> bytes:
    """YCS(TxBody) for Transfer (``to_account_id``) or Burn (None). Test-only."""
    out = struct.pack("<H", version) + _bytes(chain_id.encode("ascii")) + sender_pubkey
    out += struct.pack("<QQQ", nonce, fee, expires_at_ms) + _bytes(memo)
    if to_account_id is None:
        out += b"\x01" + struct.pack("<Q", amount)
    else:
        out += b"\x00" + to_account_id + struct.pack("<Q", amount)
    return out


class FakeSigner:
    """Implements :class:`yapbet_gateway.signing.Signer` for the fake chain."""

    def __init__(self, hrp: str, key_names: list[str], tamper: Callable[[SignRequest], SignRequest] | None = None):
        self.hrp = hrp
        self.keys = {n: fake_pubkey(n) for n in key_names}
        self.tamper = tamper
        self.calls = 0
        self._seq = 0

    @property
    def offline(self) -> bool:
        return True

    def address(self, key_name: str) -> str:
        return encode_address(self.hrp, account_id_from_pubkey(self.keys[key_name]))

    def encode_signed(self, req: SignRequest, *, version: int = 2) -> bytes:
        pub = self.keys[req.key_name]
        body = encode_body(
            chain_id=req.chain_id,
            sender_pubkey=pub,
            nonce=req.nonce,
            fee=req.fee,
            expires_at_ms=req.expires_at_ms,
            memo=req.memo,
            to_account_id=decode_address(req.recipient, self.hrp),
            amount=req.amount,
            version=version,
        )
        return body + fake_signature(pub, body)

    def sign_transfer(self, req: SignRequest, out_dir: Path) -> SignedArtifact:
        self.calls += 1
        if req.key_name not in self.keys:
            raise KeyError(f"no fake key {req.key_name}")
        actual = self.tamper(req) if self.tamper else req
        actual = replace(actual, key_name=req.key_name)
        tx = self.encode_signed(actual)
        self._seq += 1
        path = out_dir / f"fake-{self._seq:06d}-{req.nonce}.hex"
        path.write_text(tx.hex() + "\n", encoding="ascii")
        stdout = (
            f"type: transfer\nchain_id: {actual.chain_id}\nnonce: {actual.nonce}\n"
            f"fee: {actual.fee}\nexpires_at_ms: {actual.expires_at_ms}\ntx_file: {path}\n"
        )
        return SignedArtifact(path=path, tx_bytes=bytes.fromhex(path.read_text(encoding="ascii")), stdout=stdout)
