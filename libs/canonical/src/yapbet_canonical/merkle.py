"""RFC 9162 Merkle trees, inclusion proofs and D46 padded trees (canonical formats §7, §7.1).

Items are 32-byte item hashes (tagged record hashes). Only SHA-256 from ``hashlib`` is used.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .hashing import TAG_DUMMY_LEAF, sha256, tagged_hash

MIN_PADDED_SIZE = 8


def _split(n: int) -> int:
    """Largest power of two strictly smaller than ``n`` (n >= 2)."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def leaf_node(item_hash: bytes) -> bytes:
    """``SHA-256(0x00 || d)``."""
    return sha256(b"\x00" + item_hash)


def merkle_root(items: Sequence[bytes]) -> bytes:
    """``MTH(D)`` of RFC 9162 §2.1.1; the empty tree hashes to ``SHA-256()``."""
    n = len(items)
    if n == 0:
        return sha256(b"")
    if n == 1:
        return leaf_node(items[0])
    k = _split(n)
    return sha256(b"\x01" + merkle_root(items[:k]) + merkle_root(items[k:]))


def inclusion_path(index: int, items: Sequence[bytes]) -> list[bytes]:
    """``PATH(m, D[n])`` of RFC 9162 §2.1.3.1, bottom-up."""
    n = len(items)
    if not 0 <= index < n:
        raise IndexError("leaf index out of range")
    if n == 1:
        return []
    k = _split(n)
    if index < k:
        return [*inclusion_path(index, items[:k]), merkle_root(items[k:])]
    return [*inclusion_path(index - k, items[k:]), merkle_root(items[:k])]


def verify_inclusion_path(index: int, tree_size: int, item_hash: bytes, path: Sequence[bytes], root: bytes) -> bool:
    """RFC 9162 §2.1.3.2 verification exactly as written in canonical formats §7."""
    if index < 0 or index >= tree_size:
        return False
    fn, sn, r = index, tree_size - 1, leaf_node(item_hash)
    for p in path:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = sha256(b"\x01" + p + r)
            if not fn & 1:
                while not (fn & 1) and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = sha256(b"\x01" + r + p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == root


def padded_size(n: int) -> int:
    """``P = max(8, smallest power of two >= n)`` (§7.1): 0->8, 5->8, 8->8, 9->16."""
    if n < 0:
        raise ValueError("negative item count")
    p = MIN_PADDED_SIZE
    while p < n:
        p *= 2
    return p


def is_padded_size(size: int) -> bool:
    """True iff ``size`` is a power of two >= 8 (the only sizes a padded tree may publish)."""
    return size >= MIN_PADDED_SIZE and size & (size - 1) == 0


def dummy_item_hashes(pad_salt: bytes, count: int) -> list[bytes]:
    """``dummy_i = H("YAPBET/v1/dummy-leaf", pad_salt || u32be(i))`` for ``i = 0 .. count-1``."""
    if len(pad_salt) != 32:
        raise ValueError("pad_salt must be 32 bytes")
    return [tagged_hash(TAG_DUMMY_LEAF, pad_salt + i.to_bytes(4, "big")) for i in range(count)]


def padded_item_hashes(real: Sequence[bytes], pad_salt: bytes) -> list[bytes]:
    """Items of a padded tree: real item hashes plus dummies, sorted ascending bytewise (§7.1)."""
    items = sorted([*real, *dummy_item_hashes(pad_salt, padded_size(len(real)) - len(real))])
    if len(set(items)) != len(items):
        raise ValueError("duplicate item hash in a padded tree")
    return items


@dataclass(frozen=True, slots=True)
class PaddedTree:
    """A built padded tree (operator or auditor side). ``pad_salt`` must never be published (§7.1)."""

    items: tuple[bytes, ...]
    root: bytes

    @property
    def tree_size(self) -> int:
        return len(self.items)

    def index_of(self, item_hash: bytes) -> int:
        """Pseudo-random position of a real item (its rank among all item hashes)."""
        return self.items.index(item_hash)

    def proof(self, item_hash: bytes) -> tuple[int, list[bytes]]:
        """``(leaf_index, path)`` of a real item, for the member's inclusion proof."""
        i = self.index_of(item_hash)
        return i, inclusion_path(i, self.items)


def build_padded_tree(real: Sequence[bytes], pad_salt: bytes) -> PaddedTree:
    """Build the padded, hash-sorted tree over real item hashes with the given 32-byte ``pad_salt``."""
    items = padded_item_hashes(real, pad_salt)
    return PaddedTree(items=tuple(items), root=merkle_root(items))
