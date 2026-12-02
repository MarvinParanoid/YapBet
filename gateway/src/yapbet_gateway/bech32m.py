"""Bech32m account addresses (BIP-350; YapChain protocol.md §5.3) for display and comparison only.

``address = Bech32m(hrp, [0] || convertbits_8_to_5(account_id, pad=True))``. Parsing follows the protocol's order:
general Bech32m validity, HRP, version 0 with exactly 53 data characters, 32 bytes with zero padding bits.
"""

from __future__ import annotations

from typing import Literal

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32M_CONST = 0x2BC830A3
ADDRESS_VERSION = 0
DATA_CHARS = 53  # version + 52 characters of the 32-byte account id

type AddressErrorKind = Literal["bech32", "wrong_hrp", "wrong_version", "wrong_length", "non_zero_padding"]


class AddressError(ValueError):
    def __init__(self, kind: AddressErrorKind, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind: AddressErrorKind = kind


def _polymod(values: list[int]) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _checksum(hrp: str, data: list[int]) -> list[int]:
    pm = _polymod([*_hrp_expand(hrp), *data, 0, 0, 0, 0, 0, 0]) ^ BECH32M_CONST
    return [(pm >> 5 * (5 - i)) & 31 for i in range(6)]


def _convertbits(data: bytes | list[int], frombits: int, tobits: int, pad: bool) -> list[int] | None:
    acc = 0
    bits = 0
    out: list[int] = []
    maxv = (1 << tobits) - 1
    for value in data:
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            out.append((acc >> bits) & maxv)
    if pad:
        if bits:
            out.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return out


def bech32m_decode(text: str) -> tuple[str, list[int]]:
    """General BIP-350 validation; returns (lower-case hrp, data without checksum)."""
    if len(text) > 90:
        raise AddressError("bech32", "longer than 90 characters")
    if any(ord(c) < 33 or ord(c) > 126 for c in text):
        raise AddressError("bech32", "character outside 0x21..0x7E")
    if text.lower() != text and text.upper() != text:
        raise AddressError("bech32", "mixed case")
    s = text.lower()
    pos = s.rfind("1")
    if pos < 1 or pos > 83:
        raise AddressError("bech32", "human-readable part must have 1..83 characters")
    if len(s) - pos - 1 < 6:
        raise AddressError("bech32", "data part shorter than the checksum")
    hrp = s[:pos]
    try:
        data = [CHARSET.index(c) for c in s[pos + 1 :]]
    except ValueError:
        raise AddressError("bech32", "character outside the Bech32 alphabet") from None
    if _polymod([*_hrp_expand(hrp), *data]) != BECH32M_CONST:
        raise AddressError("bech32", "checksum (Bech32m) does not verify")
    return hrp, data[:-6]


def decode_address(text: str, expected_hrp: str) -> bytes:
    """Address text -> 32-byte account id, strictly (protocol.md §5.3)."""
    hrp, data = bech32m_decode(text)
    if hrp != expected_hrp.lower():
        raise AddressError("wrong_hrp", f"expected {expected_hrp}, got {hrp}")
    if not data:
        raise AddressError("wrong_length", "no data")
    if data[0] != ADDRESS_VERSION:
        raise AddressError("wrong_version", f"version {data[0]}")
    if len(data) != DATA_CHARS:
        raise AddressError("wrong_length", f"{len(data)} data characters, expected {DATA_CHARS}")
    raw = _convertbits(data[1:], 5, 8, pad=False)
    if raw is None:
        raise AddressError("non_zero_padding", "padding bits must be zero")
    if len(raw) != 32:
        raise AddressError("wrong_length", f"{len(raw)} bytes")
    return bytes(raw)


def encode_address(hrp: str, account_id: bytes) -> str:
    if len(account_id) != 32:
        raise ValueError("account id must have 32 bytes")
    conv = _convertbits(account_id, 8, 5, pad=True)
    if conv is None:  # pad=True never fails
        raise ValueError("convertbits")
    data = [ADDRESS_VERSION, *conv]
    return hrp + "1" + "".join(CHARSET[d] for d in data + _checksum(hrp, data))


def normalize_address(text: str, hrp: str) -> str:
    """Canonical (lower-case) form of a valid address; raises AddressError otherwise."""
    return encode_address(hrp, decode_address(text, hrp))
