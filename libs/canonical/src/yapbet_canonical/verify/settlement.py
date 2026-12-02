"""Procedure (d): settlement recomputation for an Open market (canonical formats §10.4)."""

from __future__ import annotations

from dataclasses import dataclass

from ..encoding import check_profile
from ..errors import ErrorCode, fail
from ..hashing import record_hash
from ..merkle import merkle_root
from ..records import check_record
from ..settlement import compute_settlement


@dataclass(frozen=True, slots=True)
class SettlementVerification:
    """A recomputed settlement: its ``output_root`` (hex) and ``kind``."""

    output_root: str
    kind: str


def settlement_core(
    *,
    rules: object,
    leaves: object,
    checkpoint: object,
    resolution: object,
    settlement: object,
    lines: object,
) -> SettlementVerification:
    """Steps 1-6 of §10.4 on profile-checked records."""
    ru = check_record(rules, "yapbet.rules/1", "$.rules")
    if not isinstance(leaves, list) or not isinstance(lines, list):
        raise fail(ErrorCode.E_BAD_VALUE, "leaves/lines")
    lvs = [check_record(lf, "yapbet.prediction-leaf/1", f"$.leaves[{i}]") for i, lf in enumerate(leaves)]
    cp = check_record(checkpoint, "yapbet.prediction-set/1", "$.checkpoint")
    res = check_record(resolution, "yapbet.resolution/1", "$.resolution")
    st = check_record(settlement, "yapbet.settlement/1", "$.settlement")
    lns = [check_record(ln, "yapbet.payout-line/1", f"$.lines[{i}]") for i, ln in enumerate(lines)]
    cid, mid = ru["community_id"], ru["market_id"]
    for r in [*lvs, cp, res, st, *lns]:
        if r["community_id"] != cid or r["market_id"] != mid:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, r["schema"])
    if not (ru["visibility"] == cp["visibility"] == st["visibility"] == "OPEN") or any(
        x["visibility"] != "OPEN" for x in lvs
    ):
        raise fail(ErrorCode.E_BAD_VALUE, "recomputation needs an OPEN market")
    lvs = sorted(lvs, key=lambda x: int(x["seq"]))
    if [int(x["seq"]) for x in lvs] != list(range(1, len(lvs) + 1)):
        raise fail(ErrorCode.E_CHECKPOINT_MISMATCH, "seq not contiguous")
    if any(x["accepted_at"] >= ru["close_at"] for x in lvs):
        raise fail(ErrorCode.E_CHECKPOINT_MISMATCH, "accepted after close")
    if cp["totals_commitment"] is not None:
        raise fail(ErrorCode.E_BAD_VALUE, "OPEN checkpoint")
    ty = sum(int(x["stake"]) for x in lvs if x["kind"] == "PREDICTION" and x["side"] == "YES")
    tn = sum(int(x["stake"]) for x in lvs if x["kind"] == "PREDICTION" and x["side"] == "NO")
    if (
        cp["root"] != merkle_root([record_hash(x) for x in lvs]).hex()
        or cp["leaf_count"] != str(len(lvs))
        or cp["total_yes"] != str(ty)
        or cp["total_no"] != str(tn)
        or cp["rules_hash"] != record_hash(ru).hex()
    ):
        raise fail(ErrorCode.E_CHECKPOINT_MISMATCH)
    cph, rsh = record_hash(cp).hex(), record_hash(res).hex()
    if (
        res["checkpoint_hash"] != cph
        or st["checkpoint_hash"] != cph
        or st["resolution_hash"] != rsh
        or st["outcome"] != res["outcome"]
        or st["event_time"] != res["event_time"]
        or st["void_cause"] != res["void_cause"]
    ):
        raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, "references")
    summary, want = compute_settlement(lvs, res["outcome"], res["event_time"])
    for k in (
        "kind",
        "reason",
        "scored",
        "total",
        "eligible_total",
        "late_refund_total",
        "winning_pool",
        "losing_pool",
        "residual",
    ):
        if st[k] != getattr(summary, k):
            raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, k)
    if st["rake_bps"] != "0" or st["line_count"] != str(len(lns)) or len(lns) != len(want):
        raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, "line_count/rake")
    for got, w in zip(lns, want, strict=True):
        if any(got[k] != w[k] for k in w) or got["visibility"] != "OPEN":
            raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, f"line {w['participant']}")
    if st["output_root"] != merkle_root([record_hash(x) for x in lns]).hex():
        raise fail(ErrorCode.E_SETTLEMENT_MISMATCH, "output_root")
    return SettlementVerification(output_root=st["output_root"], kind=st["kind"])


def verify_settlement(
    *,
    rules: object,
    leaves: object,
    checkpoint: object,
    resolution: object,
    settlement: object,
    lines: object,
) -> SettlementVerification:
    """Recompute an Open market's C3, C4/C5 references, settlement figures, lines and ``output_root``."""
    for v in (rules, leaves, checkpoint, resolution, settlement, lines):
        check_profile(v)
    return settlement_core(
        rules=rules, leaves=leaves, checkpoint=checkpoint, resolution=resolution, settlement=settlement, lines=lines
    )
