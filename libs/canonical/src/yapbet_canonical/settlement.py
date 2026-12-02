"""Settlement arithmetic for recomputation (accounting invariants §5.2, canonical formats §10.4).

Binary pari-mutuel, zero rake, residual yip by largest remainder (then eligible ``first_seq``). This is a port of
the M0.2 reference rules as used by the canonical-format reference verifier; it computes, it never issues.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SettlementSummary:
    """Settlement-level figures (decimal strings as in ``yapbet.settlement/1``; pools ``None`` for a void)."""

    kind: str
    reason: str
    scored: bool
    total: str
    eligible_total: str
    late_refund_total: str
    winning_pool: str | None
    losing_pool: str | None
    residual: str


@dataclass(slots=True)
class _Participant:
    side: str
    stake: int
    late: int
    first_seq: int
    first_elig: int | None


def compute_settlement(
    leaves: Sequence[Mapping[str, Any]], outcome: str, event_time: str | None
) -> tuple[SettlementSummary, list[dict[str, str]]]:
    """``settle(leaves, outcome, event_time)`` for the prediction leaves of one market.

    Returns the summary and the payout-line fields (without ``schema``, ``community_id``, ``market_id``,
    ``visibility`` and ``salt``), one per participant ordered by first ``seq``. Leaves with a ``seq`` are taken in
    ``seq`` order; leaves without one (names hidden) in the given order (the operator's internal order).
    """
    void = outcome in ("INVALID", "CANCELLED")
    cutoff = None if void else event_time
    parts: dict[str, _Participant] = {}
    if all(x["seq"] is not None for x in leaves):
        ordered = [(int(x["seq"]), x) for x in sorted(leaves, key=lambda x: int(x["seq"]))]
    else:
        ordered = list(enumerate(leaves, 1))
    for seq, lf in ordered:
        if lf["kind"] != "PREDICTION":
            continue
        p = parts.get(lf["participant"])
        if p is None:
            p = parts[lf["participant"]] = _Participant(lf["side"], 0, 0, seq, None)
        st = int(lf["stake"])
        p.stake += st
        if cutoff is not None and lf["accepted_at"] >= cutoff:
            p.late += st
        elif p.first_elig is None:
            p.first_elig = seq
    pool = {"YES": 0, "NO": 0}
    for p in parts.values():
        pool[p.side] += p.stake - p.late
    t_total = pool["YES"] + pool["NO"]
    payout = {pid: p.stake - p.late for pid, p in parts.items()}
    share = dict.fromkeys(parts, 0)
    w = loss = residual = 0
    if void:
        kind, reason = "EVENT_VOID", outcome
    elif t_total == 0:
        kind, reason = "NO_STAKES", "NO_STAKES"
    else:
        w = pool[outcome]
        loss = t_total - w
        if w == 0:
            kind, reason = "ONE_SIDED_REFUND", "NO_WINNING_STAKE"
        elif loss == 0:
            kind, reason = "ONE_SIDED_REFUND", "NO_LOSING_STAKE"
        else:
            kind = reason = "WINNER"
            rems: list[tuple[int, int, str]] = []
            for pid, p in parts.items():
                elig = p.stake - p.late
                payout[pid] = 0
                if p.side == outcome and elig > 0:
                    q, r = divmod(t_total * elig, w)
                    payout[pid] = q
                    assert p.first_elig is not None
                    rems.append((-r, p.first_elig, pid))
            residual = t_total - sum(payout.values())
            if not 0 <= residual < max(1, len(rems)):
                raise ArithmeticError("residual out of range")
            rems.sort()
            for _, _, pid in rems[:residual]:
                payout[pid] += 1
                share[pid] = 1
    total = sum(p.stake for p in parts.values())
    late = sum(p.late for p in parts.values())
    if sum(payout.values()) + late != total:
        raise ArithmeticError("settlement does not conserve stakes")
    summary = SettlementSummary(
        kind=kind,
        reason=reason,
        scored=kind != "EVENT_VOID",
        total=str(total),
        eligible_total=str(t_total),
        late_refund_total=str(late),
        winning_pool=None if void else str(w),
        losing_pool=None if void else str(loss),
        residual=str(residual),
    )
    lines = [
        {
            "participant": pid,
            "side": p.side,
            "stake_total": str(p.stake),
            "eligible_stake": str(p.stake - p.late),
            "late_refund": str(p.late),
            "payout": str(payout[pid]),
            "residual_share": str(share[pid]),
            "amount": str(payout[pid] + p.late),
            "first_seq": str(p.first_seq),
        }
        for pid, p in sorted(parts.items(), key=lambda kv: kv[1].first_seq)
    ]
    return summary, lines
