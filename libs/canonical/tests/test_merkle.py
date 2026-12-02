"""RFC 9162 trees, inclusion proofs and D46 padding (canonical formats §7, §7.1)."""

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

from yapbet_canonical import (
    build_padded_tree,
    dummy_item_hashes,
    inclusion_path,
    is_padded_size,
    merkle_root,
    padded_size,
    sha256,
    tagged_hash,
    verify_inclusion_path,
)

_hashes = st.lists(st.binary(min_size=32, max_size=32), min_size=1, max_size=40, unique=True)
_salt = st.binary(min_size=32, max_size=32)


def test_empty_tree() -> None:
    assert merkle_root([]).hex() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


@pytest.mark.parametrize(("n", "p"), [(0, 8), (1, 8), (3, 8), (5, 8), (8, 8), (9, 16), (16, 16), (17, 32), (100, 128)])
def test_padded_size_table(n: int, p: int) -> None:
    assert padded_size(n) == p


@given(st.integers(min_value=0, max_value=10_000))
def test_padded_size_properties(n: int) -> None:
    p = padded_size(n)
    assert is_padded_size(p)
    assert p >= max(8, n)
    assert p == 8 or p // 2 < n  # smallest such power of two


@pytest.mark.parametrize("size", [0, 1, 2, 4, 6, 12, 24, 1000])
def test_is_padded_size_rejects(size: int) -> None:
    assert not is_padded_size(size)


def test_small_trees_match_rfc9162_definition() -> None:
    d = [hashlib.sha256(bytes([i])).digest() for i in range(3)]
    leaf = [sha256(b"\x00" + x) for x in d]
    assert merkle_root(d[:1]) == leaf[0]
    assert merkle_root(d[:2]) == sha256(b"\x01" + leaf[0] + leaf[1])
    assert merkle_root(d) == sha256(b"\x01" + sha256(b"\x01" + leaf[0] + leaf[1]) + leaf[2])


@given(_hashes, st.data())
def test_every_proof_verifies_and_tampering_fails(items: list[bytes], data: st.DataObject) -> None:
    root = merkle_root(items)
    n = len(items)
    i = data.draw(st.integers(min_value=0, max_value=n - 1))
    path = inclusion_path(i, items)
    assert verify_inclusion_path(i, n, items[i], path, root)
    assert not verify_inclusion_path(n, n, items[i], path, root)  # index out of range
    assert not verify_inclusion_path(i, n, sha256(items[i]), path, root)  # other item
    if path:
        bad = [*path]
        bad[0] = sha256(bad[0])
        assert not verify_inclusion_path(i, n, items[i], bad, root)
        assert not verify_inclusion_path(i, n, items[i], path[:-1], root)
    assert not verify_inclusion_path(i, n, items[i], [*path, root], root)
    if n > 1:
        j = (i + 1) % n
        assert not verify_inclusion_path(j, n, items[i], path, root)


@given(st.lists(st.binary(min_size=32, max_size=32), max_size=40, unique=True), _salt)
def test_padded_tree(real: list[bytes], salt: bytes) -> None:
    tree = build_padded_tree(real, salt)
    assert tree.tree_size == padded_size(len(real))
    assert list(tree.items) == sorted(tree.items)
    assert set(real) <= set(tree.items)
    dummies = set(tree.items) - set(real)
    assert dummies == set(dummy_item_hashes(salt, tree.tree_size - len(real)))
    assert tree.root == merkle_root(tree.items)
    for d in real:
        idx, path = tree.proof(d)
        assert len(path) == tree.tree_size.bit_length() - 1  # depth log2 P
        assert verify_inclusion_path(idx, tree.tree_size, d, path, tree.root)


def test_dummy_construction() -> None:
    salt = bytes(range(32))
    assert dummy_item_hashes(salt, 2) == [
        tagged_hash("YAPBET/v1/dummy-leaf", salt + b"\x00\x00\x00\x00"),
        tagged_hash("YAPBET/v1/dummy-leaf", salt + b"\x00\x00\x00\x01"),
    ]
    with pytest.raises(ValueError, match="pad_salt"):
        dummy_item_hashes(b"short", 1)
