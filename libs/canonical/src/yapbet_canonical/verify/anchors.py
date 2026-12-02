"""Procedure (g): anchors on YapChain, anchor comparison and the chain-side scan (canonical formats §10.8)."""

from __future__ import annotations

from dataclasses import dataclass

from ..anchor import decode_anchor_memo, encode_anchor_memo
from ..encoding import Record, check_profile
from ..errors import ErrorCode, fail
from ..hashing import record_hash
from ..ids import anchor_key
from ..keys import KeyTimeline
from ..merkle import verify_inclusion_path
from ..records import check_chain_tx, check_envelope, check_record, check_value


@dataclass(frozen=True, slots=True)
class AnchorContext:
    """Expected deployment, network and anchor address (from the verified address publication), and the
    member's community (``None`` if the proof carries no leaf to check)."""

    operator_id: str
    chain_id: str
    anchor_address: str
    community_id: str | None = None


@dataclass(frozen=True, slots=True)
class AnchorVerification:
    """``on_chain`` is false when no transaction was supplied (the anchor is then only a signed claim)."""

    period: int
    root: str
    on_chain: bool
    anchored_index: int | None


def verify_anchor(
    proof: object,
    timeline: KeyTimeline,
    expect: AnchorContext,
    *,
    chain_tx: object | None = None,
    held_head: object | None = None,
) -> AnchorVerification:
    """Verify a ``yapbet.anchor-proof/1`` container (§10.8 steps 1-7).

    ``chain_tx`` is the ``Burn`` as observed on a YapChain node the verifier trusts; ``held_head`` a signed head
    of the member's community the member already holds.
    """
    for v in (proof, chain_tx, held_head):
        check_profile(v)
    pr = check_record(proof, "yapbet.anchor-proof/1", "$.proof")
    a: Record = pr["anchor"]["record"]
    timeline.verify_signed(pr["anchor"], a["signed_at"])
    if (
        a["operator_id"] != expect.operator_id
        or a["chain_id"] != expect.chain_id
        or a["anchor_address"] != expect.anchor_address
    ):
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "operator, chain or anchor address")
    if a["memo"] != encode_anchor_memo(int(a["period"]), bytes.fromhex(a["root"])).hex():
        raise fail(ErrorCode.E_ANCHOR_MEMO, "memo does not encode period and root")
    if chain_tx is not None:
        tx = check_chain_tx(chain_tx)
        if tx["chain_id"] != a["chain_id"]:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, "transaction on another chain")
        if (
            tx["tx_id"] != pr["tx_id"]
            or tx["type"] != "BURN"
            or tx["sender"] != a["anchor_address"]
            or tx["amount"] == "0"
            or tx["code"] != "0"
            or tx["memo"] != a["memo"]
            or tx["block_time"] < a["as_of"]
        ):
            raise fail(ErrorCode.E_CHAIN_MISMATCH, "anchor transaction")
    anchored: int | None = None
    if pr["leaf"] is not None:
        lf: Record = pr["leaf"]
        if expect.community_id is None or lf["anchor_key"] != anchor_key(expect.community_id).hex():
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, "anchor leaf of another community")
        if not verify_inclusion_path(
            int(pr["leaf_index"]),
            int(a["leaf_count"]),
            record_hash(lf),
            [bytes.fromhex(x) for x in pr["path"]],
            bytes.fromhex(a["root"]),
        ):
            raise fail(ErrorCode.E_MERKLE_PROOF_INVALID, "anchor leaf")
        anchored = int(lf["index"])
        if held_head is not None:
            held = check_envelope(held_head, "yapbet.head/1", "$.held_head")
            hr: Record = held["record"]
            timeline.verify_signed(held, hr["signed_at"])
            if hr["community_id"] != expect.community_id:
                raise fail(ErrorCode.E_CONTEXT_MISMATCH, "held head")
            if hr["index"] == lf["index"] and hr["entry_hash"] != lf["entry_hash"]:
                raise fail(ErrorCode.E_EQUIVOCATION, f"anchored head differs at index {lf['index']}")
    return AnchorVerification(
        period=int(a["period"]), root=a["root"], on_chain=chain_tx is not None, anchored_index=anchored
    )


@dataclass(frozen=True, slots=True)
class AnchorComparison:
    """``comparable`` is true iff both anchors are for the same period (and then they agree)."""

    comparable: bool


def compare_anchors(a: object, b: object, timeline: KeyTimeline) -> AnchorComparison:
    """Two signed anchors of one period with a different ``root``, ``leaf_count`` or ``prev_anchor_hash`` are
    equivocation (§5.12)."""
    check_profile(a)
    check_profile(b)
    envs: list[Record] = []
    for name, env in (("a", a), ("b", b)):
        e = check_envelope(env, "yapbet.anchor/1", f"$.{name}")
        timeline.verify_signed(e, e["record"]["signed_at"])
        envs.append(e)
    ra, rb = envs[0]["record"], envs[1]["record"]
    keys = ("operator_id", "chain_id", "anchor_address")
    if any(ra[k] != rb[k] for k in keys):
        raise fail(ErrorCode.E_CONTEXT_MISMATCH)
    same = ra["period"] == rb["period"]
    if same and any(ra[k] != rb[k] for k in ("root", "leaf_count", "prev_anchor_hash")):
        raise fail(ErrorCode.E_EQUIVOCATION, f"period {ra['period']}")
    return AnchorComparison(comparable=same)


@dataclass(frozen=True, slots=True)
class AnchoredPeriod:
    """One period anchored on chain: its root (hex) and every transaction carrying that memo."""

    period: int
    root: str
    tx_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AnchorScan:
    """Anchored periods in ascending order and every period of the requested range without an anchor."""

    anchored: tuple[AnchoredPeriod, ...]
    gaps: tuple[int, ...]


def scan_anchors(txs: object, *, chain_id: str, anchor_address: str, from_period: int, to_period: int) -> AnchorScan:
    """Chain-side scan (§10.8): ``Burn``s with code 0 from the anchor address, decoded and grouped by period.

    Other transactions are ignored; a malformed memo from the anchor address is ``E_ANCHOR_MEMO``; two roots for
    one period are ``E_EQUIVOCATION``; identical memos are one anchor.
    """
    check_profile(txs)
    check_profile([chain_id, anchor_address])
    check_value(chain_id, "chain", "$.chain_id")
    check_value(anchor_address, "addr", "$.anchor_address")
    if not isinstance(txs, list):
        raise fail(ErrorCode.E_BAD_VALUE, "$.txs")
    seen: dict[int, tuple[str, list[str]]] = {}
    for i, raw in enumerate(txs):
        tx = check_chain_tx(raw, f"$.txs[{i}]")
        if tx["chain_id"] != chain_id:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, f"$.txs[{i}]")
        if tx["sender"] != anchor_address or tx["type"] != "BURN" or tx["code"] != "0":
            continue
        memo = decode_anchor_memo(bytes.fromhex(tx["memo"]))
        root, ids = seen.setdefault(memo.period, (memo.root.hex(), []))
        if root != memo.root.hex():
            raise fail(ErrorCode.E_EQUIVOCATION, f"two roots for period {memo.period}")
        ids.append(tx["tx_id"])
    anchored = tuple(AnchoredPeriod(p, seen[p][0], tuple(seen[p][1])) for p in sorted(seen))
    gaps = tuple(p for p in range(from_period, to_period + 1) if p not in seen)
    return AnchorScan(anchored=anchored, gaps=gaps)
