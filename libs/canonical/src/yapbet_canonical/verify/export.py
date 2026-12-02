"""Export bundle verification (canonical formats §9, §10.6)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..encoding import Record, check_profile
from ..errors import ErrorCode, fail
from ..hashing import ZERO_HASH, record_hash
from ..keys import KeyTimeline, key_set_core
from ..records import check_record
from .log import log_core
from .receipt import receipt_core
from .settlement import settlement_core
from .trees import InclusionContext, inclusion_core


@dataclass(frozen=True, slots=True)
class ExportVerification:
    """Result of :func:`verify_export`."""

    verified_to: int
    receipts: int
    settlements_recomputed: int


def check_export_order(bundle: Record) -> None:
    """§9 determinism: heads, receipts, proofs and documents in canonical order; ``exported_at`` = latest time."""
    heads = [int(h["record"]["index"]) for h in bundle["heads"]]
    rkeys = [(e["record"]["issued_at"], e["record"]["receipt_id"]) for e in bundle["receipts"]]
    pkeys = [(p["tree"], p["market_id"], int(p["leaf_index"])) for p in bundle["proofs"]]
    dkeys = [record_hash(d).hex() for d in bundle["documents"]]
    times = (
        [it["entry"]["logged_at"] for it in bundle["log"]]
        + [h["record"]["signed_at"] for h in bundle["heads"]]
        + [k[0] for k in rkeys]
    )
    if (
        heads != sorted(set(heads))
        or rkeys != sorted(set(rkeys))
        or pkeys != sorted(set(pkeys))
        or dkeys != sorted(set(dkeys))
        or not times
        or bundle["exported_at"] != max(times)
    ):
        raise fail(ErrorCode.E_NOT_CANONICAL, "export order or exported_at")


def verify_export(bundle: object, timeline: KeyTimeline, *, operator_id: str) -> ExportVerification:
    """Verify a member's export bundle end to end (§10.6 steps 1-9).

    ``timeline`` must hold the member's pinned root key (and known rotations); the log's ``KEY_ROTATED``
    entries extend it in place.
    """
    check_profile(bundle)
    b = check_record(bundle, "yapbet.export/1")
    cid, me = b["community_id"], b["member"]
    log = log_core(
        b["log"],
        b["heads"],
        community_id=cid,
        start_index=0,
        start_prev_hash=ZERO_HASH,
        timeline=timeline,
        operator_id=operator_id,
    )
    if log.verified_to is None or log.verified_to != len(b["log"]) - 1:
        raise fail(ErrorCode.E_HEAD_MISMATCH, "export log not covered by a signed head")
    hashes = log.entry_hashes
    key_set_core(b["key_set"], timeline, operator_id)
    check_export_order(b)

    opened: dict[str, tuple[int, Record]] = {}
    closed: dict[str, tuple[int, Record]] = {}
    settled: dict[str, tuple[int, Record]] = {}
    leaves_by_market: dict[str, list[tuple[int, Record]]] = {}
    votes_roots: dict[str, str] = {}
    for it in b["log"]:
        e, p = it["entry"], it["payload"]
        if p is None:
            continue
        idx = int(e["index"])
        if e["type"] == "MARKET_OPENED":
            opened[p["market_id"]] = (idx, p)
        elif e["type"] == "MARKET_CLOSED":
            closed[p["checkpoint"]["market_id"]] = (idx, p["checkpoint"])
        elif e["type"] == "MARKET_SETTLED":
            settled[p["settlement"]["market_id"]] = (idx, p)
        elif e["type"] == "DISPUTE_DECIDED" and p["votes_root"] is not None:
            votes_roots[p["dispute_id"]] = p["votes_root"]
        elif e["type"] in ("PREDICTION_ACCEPTED", "FORECAST_REVISED"):
            leaves_by_market.setdefault(p["leaf"]["market_id"], []).append((idx, p["leaf"]))

    rules_docs: dict[str, Record] = {}
    for i, d in enumerate(b["documents"]):
        if d["community_id"] != cid:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, f"$.documents[{i}]")
        if d["schema"] == "yapbet.rules/1":
            o = opened.get(d["market_id"])
            if o is None or o[1]["rules_hash"] != record_hash(d).hex():
                raise fail(ErrorCode.E_HASH_MISMATCH, f"$.documents[{i}]")
            rules_docs[d["market_id"]] = d

    my_leaves: dict[str, list[Record]] = {}
    for i, env in enumerate(b["receipts"]):
        rec = env["record"]
        receipt_core(env, timeline, cid, rec["item_id"], me)
        for ref in (rec["log_entry"], rec["head"]):
            if ref is not None and hashes.get(int(ref["index"])) != ref["entry_hash"]:
                raise fail(ErrorCode.E_RECEIPT_NOT_IN_LOG, f"$.receipts[{i}]")
        if rec["leaf"] is not None and rec["kind"] != "VOTE":
            lf = rec["leaf"]
            o = opened.get(lf["market_id"])
            if o is None or lf["rules_hash"] != o[1]["rules_hash"] or int(rec["head"]["index"]) < o[0]:
                raise fail(ErrorCode.E_RECEIPT_NOT_IN_LOG, f"$.receipts[{i}] rules")
            c = closed.get(lf["market_id"])
            if c is not None and int(rec["head"]["index"]) >= c[0]:
                raise fail(ErrorCode.E_RECEIPT_NOT_IN_LOG, f"$.receipts[{i}] after close")
            if rec["log_entry"] is not None:
                logged = dict(leaves_by_market.get(lf["market_id"], []))
                if logged.get(int(rec["log_entry"]["index"])) != lf:
                    raise fail(ErrorCode.E_RECEIPT_NOT_IN_LOG, f"$.receipts[{i}] leaf")
            my_leaves.setdefault(lf["market_id"], []).append(lf)

    proofs: list[Any] = b["proofs"]
    for mid, lfs in my_leaves.items():
        if lfs[0]["visibility"] != "NAMES_HIDDEN" or mid not in closed:
            continue
        cp = closed[mid][1]
        for lf in lfs:
            found = [p for p in proofs if p["tree"] == "PREDICTION_SET" and p["item"] == lf]
            if not found:
                raise fail(ErrorCode.E_PROOF_MISSING, f"{mid} leaf {lf['accepted_at']}")
            inclusion_core(
                found[0],
                cp["root"],
                InclusionContext("PREDICTION_SET", cid, mid, int(cp["tree_size"]), cp["visibility"]),
            )
    for i, pr in enumerate(proofs):
        if pr["tree"] == "VOTES":
            root = votes_roots.get(pr["item"]["dispute_id"])
            if root is None or pr["item"]["voter"] != me:
                raise fail(ErrorCode.E_CONTEXT_MISMATCH, f"$.proofs[{i}] vote")
            inclusion_core(pr, root, InclusionContext("VOTES", cid, pr["market_id"]))
            continue
        if pr["tree"] != "PAYOUT_LINES":
            continue
        mid = pr["market_id"]
        if mid not in settled:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, f"$.proofs[{i}] unsettled market")
        st = settled[mid][1]["settlement"]
        inclusion_core(
            pr,
            st["output_root"],
            InclusionContext("PAYOUT_LINES", cid, mid, int(st["output_tree_size"]), st["visibility"]),
        )
        if pr["item"]["participant"] not in {lf["participant"] for lf in my_leaves.get(mid, [])}:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, f"$.proofs[{i}] not the member's line")

    recomputed = 0
    for mid, (_, sp) in settled.items():
        st = sp["settlement"]
        if sp["checkpoint"] is not None:
            cp = sp["checkpoint"]
        elif mid in closed:
            cp = closed[mid][1]
        else:
            raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, f"{mid}: no checkpoint")
        if st["visibility"] == "OPEN":
            if mid not in rules_docs:
                raise fail(ErrorCode.E_DOCUMENT_MISSING, mid)
            settlement_core(
                rules=rules_docs[mid],
                leaves=[lf for _, lf in leaves_by_market.get(mid, [])],
                checkpoint=cp,
                resolution=sp["resolution"],
                settlement=st,
                lines=sp["lines"],
            )
            recomputed += 1
        elif sp["lines"] or st["checkpoint_hash"] != record_hash(cp).hex():
            raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, mid)
    return ExportVerification(
        verified_to=log.verified_to, receipts=len(b["receipts"]), settlements_recomputed=recomputed
    )
