"""Procedures (c) and (f): inclusion of an own item, and an auditor's padded-tree check (§10.3, §10.7)."""

from __future__ import annotations

from dataclasses import dataclass

from ..encoding import Record, check_profile
from ..errors import ErrorCode, fail
from ..hashing import record_hash
from ..merkle import is_padded_size, merkle_root, padded_item_hashes, padded_size, verify_inclusion_path
from ..records import check_record, check_value

TREE_ITEM_SCHEMA = {
    "PREDICTION_SET": "yapbet.prediction-leaf/1",
    "PAYOUT_LINES": "yapbet.payout-line/1",
    "VOTES": "yapbet.vote/1",
}
PADDED_TREE_ITEM_SCHEMA = {
    "PREDICTION_SET": "yapbet.prediction-leaf/1",
    "PAYOUT_LINES": "yapbet.payout-line/1",
    "BALANCES": "yapbet.balance-line/1",
}


@dataclass(frozen=True, slots=True)
class InclusionContext:
    """What the verifier expects of a proof (§10.3 input).

    ``tree_size`` is the committed size (C3 ``tree_size``, C5 ``output_tree_size``) or ``None`` when no size
    is committed (vote trees); ``visibility`` is the market's, or ``None`` to skip that comparison.
    """

    tree: str
    community_id: str
    market_id: str
    tree_size: int | None = None
    visibility: str | None = None


@dataclass(frozen=True, slots=True)
class InclusionVerification:
    """A verified inclusion: the proven item's hash (hex) and the item record."""

    item_hash: str
    item: Record


def inclusion_core(proof: object, root: str, expect: InclusionContext) -> InclusionVerification:
    """Steps 1-4 of §10.3 on a profile-checked proof."""
    pr = check_record(proof, "yapbet.inclusion-proof/1")
    item: Record = pr["item"]
    if item["schema"] != TREE_ITEM_SCHEMA[pr["tree"]]:
        raise fail(ErrorCode.E_SCHEMA_MISMATCH, "proof item")
    if (
        pr["tree"] != expect.tree
        or pr["community_id"] != expect.community_id
        or pr["market_id"] != expect.market_id
        or item["community_id"] != pr["community_id"]
        or item["market_id"] != pr["market_id"]
        or (expect.visibility is not None and item.get("visibility") != expect.visibility)
    ):
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "proof context")
    idx, size = int(pr["leaf_index"]), int(pr["tree_size"])
    if item.get("visibility") == "NAMES_HIDDEN":
        if not is_padded_size(size) or (expect.tree_size is not None and size != expect.tree_size):
            raise fail(ErrorCode.E_PADDING_INVALID, "names-hidden tree must be padded to the committed size")
    else:
        if pr["tree"] == "PREDICTION_SET" and idx != int(item["seq"]) - 1:
            raise fail(ErrorCode.E_MERKLE_PROOF_INVALID, "leaf_index != seq - 1")
        if expect.tree_size is not None and size != expect.tree_size:
            raise fail(ErrorCode.E_MERKLE_PROOF_INVALID, "tree_size")
    ih = record_hash(item)
    if not verify_inclusion_path(idx, size, ih, [bytes.fromhex(p) for p in pr["path"]], bytes.fromhex(root)):
        raise fail(ErrorCode.E_MERKLE_PROOF_INVALID)
    return InclusionVerification(item_hash=ih.hex(), item=item)


def verify_inclusion(proof: object, root: str, expect: InclusionContext) -> InclusionVerification:
    """Procedure (c): a ``yapbet.inclusion-proof/1`` against a root (hex) from the verified log (§10.3)."""
    check_profile(proof)
    check_value(root, "h", "$.root")
    return inclusion_core(proof, root, expect)


@dataclass(frozen=True, slots=True)
class MerkleRootResult:
    """Item hashes (hex, in the given order) and the RFC 9162 root (hex) over them."""

    item_hashes: tuple[str, ...]
    root: str


def merkle_root_of_items(items: object) -> MerkleRootResult:
    """Validate proof items (leaves, votes, payout lines) and compute the unpadded tree in the given order."""
    check_profile(items)
    if not isinstance(items, list):
        raise fail(ErrorCode.E_BAD_VALUE, "$.items")
    hashes: list[bytes] = []
    for i, it in enumerate(items):
        check_value(it, "item", f"$.items[{i}]")
        assert isinstance(it, dict)
        hashes.append(record_hash(it))
    return MerkleRootResult(item_hashes=tuple(h.hex() for h in hashes), root=merkle_root(hashes).hex())


@dataclass(frozen=True, slots=True)
class PaddedTreeVerification:
    """Result of :func:`verify_padded_tree`: size, root and the padded, sorted item hashes (hex)."""

    tree_size: int
    root: str
    item_hashes: tuple[str, ...]


def verify_padded_tree(
    tree: str, items: object, pad_salt: str, claimed_tree_size: str, claimed_root: str
) -> PaddedTreeVerification:
    """Procedure (f), auditor only (§10.7): recompute a padded tree from every real item and ``pad_salt``.

    ``tree`` is ``PREDICTION_SET``, ``PAYOUT_LINES`` or ``BALANCES``; ``pad_salt`` and ``claimed_root`` are
    hex; ``claimed_tree_size`` is the committed size as a decimal string.
    """
    check_profile(items)
    check_profile([tree, pad_salt, claimed_tree_size, claimed_root])
    check_value(tree, "e:ptree", "$.tree")
    check_value(pad_salt, "h", "$.pad_salt")
    check_value(claimed_tree_size, "u", "$.claimed.tree_size")
    check_value(claimed_root, "h", "$.claimed.root")
    if not isinstance(items, list):
        raise fail(ErrorCode.E_BAD_VALUE, "$.items")
    ctx = ("operator_id", "period") if tree == "BALANCES" else ("community_id", "market_id")
    recs: list[Record] = []
    for i, it in enumerate(items):
        rec = check_record(it, PADDED_TREE_ITEM_SCHEMA[tree], f"$.items[{i}]")
        first = recs[0] if recs else rec
        if any(rec[k] != first[k] for k in ctx) or (tree != "BALANCES" and rec["visibility"] != "NAMES_HIDDEN"):
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, f"$.items[{i}]")
        recs.append(rec)
    real = [record_hash(r) for r in recs]
    if len(set(real)) != len(real):
        raise fail(ErrorCode.E_BAD_VALUE, "duplicate item")
    size = padded_size(len(real))
    if claimed_tree_size != str(size):
        raise fail(ErrorCode.E_PADDING_INVALID, f"{len(real)} items pad to {size}")
    ds = padded_item_hashes(real, bytes.fromhex(pad_salt))
    root = merkle_root(ds).hex()
    if claimed_root != root:
        raise fail(ErrorCode.E_ROOT_MISMATCH)
    return PaddedTreeVerification(tree_size=size, root=root, item_hashes=tuple(d.hex() for d in ds))
