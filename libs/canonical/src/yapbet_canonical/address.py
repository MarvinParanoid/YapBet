"""YapChain account addresses: canonical lower-case Bech32m (BIP-350), canonical formats §2.1 ``address``.

``address = Bech32m(hrp, [0] || convertbits_8_to_5(account_id))`` with HRP ``tyap`` (every chain id until YapChain
defines the mainnet one), witness-version character ``q`` (0), 52 data characters for the 32-byte account id, zero
padding bits and the Bech32m checksum constant ``0x2bc830a3``: 64 characters in total. This is an encoding with a
checksum, not a cryptographic primitive; the code follows the BIP-350 reference implementation.
"""

from __future__ import annotations

from .hashing import tagged_hash

ADDRESS_HRP = "tyap"
"""HRP of every current chain id (YapChain protocol §5.3)."""
BECH32M_CONST = 0x2BC830A3
_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)


def _polymod(values: list[int]) -> int:
    chk = 1
    for v in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ v
        for i in range(5):
            if (top >> i) & 1:
                chk ^= _GEN[i]
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _convertbits(data: list[int] | bytes, frm: int, to: int, pad: bool) -> list[int] | None:
    acc = bits = 0
    out: list[int] = []
    maxv = (1 << to) - 1
    for d in data:
        acc = (acc << frm) | d
        bits += frm
        while bits >= to:
            bits -= to
            out.append((acc >> bits) & maxv)
    if pad:
        if bits:
            out.append((acc << (to - bits)) & maxv)
    elif bits >= frm or (acc << (to - bits)) & maxv:
        return None
    return out


def encode_address(account_id: bytes, hrp: str = ADDRESS_HRP) -> str:
    """Encode a 32-byte YapChain account id as a canonical Bech32m address."""
    if len(account_id) != 32:
        raise ValueError("account id must be 32 bytes")
    five = _convertbits(account_id, 8, 5, True)
    assert five is not None
    data = [0, *five]
    pm = _polymod(_hrp_expand(hrp) + data + [0] * 6) ^ BECH32M_CONST
    checksum = [(pm >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[x] for x in data + checksum)


def parse_address(address: str, hrp: str = ADDRESS_HRP) -> bytes | None:
    """Decode a canonical address of the expected HRP to its 32-byte account id; ``None`` if not canonical.

    Rejects upper or mixed case, another HRP, Bech32 (constant 1) checksums, a version other than 0, another
    length and non-zero padding bits.
    """
    pos = address.rfind("1")
    if address != address.lower() or pos < 1 or address[:pos] != hrp or len(address) > 90:
        return None
    tail = address[pos + 1 :]
    if any(ch not in _CHARSET for ch in tail):
        return None
    data = [_CHARSET.index(ch) for ch in tail]
    if len(data) != 59 or _polymod(_hrp_expand(hrp) + data) != BECH32M_CONST or data[0] != 0:
        return None
    aid = _convertbits(data[1:-6], 5, 8, False)
    return bytes(aid) if aid is not None and len(aid) == 32 else None


def yapchain_account_id(public_key: bytes) -> bytes:
    """YapChain ``account_id = H("YAP/addr/v1", 0x00 || pubkey)`` (protocol §5.3); used only to read chain data."""
    return tagged_hash("YAP/addr/v1", b"\x00" + public_key)
