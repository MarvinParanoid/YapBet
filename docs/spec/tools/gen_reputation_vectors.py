#!/usr/bin/env python3
"""Generate the YapBet reputation test vectors (docs/spec/vectors/reputation/board-cases.json).

Reference implementation of docs/spec/reputation.md for the MVP (M0.5, revised in M0.5.1 for native YAP and
zero-stake forecasts, D47). Standard library only; every mean is an exact fractions.Fraction, never a float; every
amount is an integer number of yip (1 YAP = 1 000 000 yip). The output is deterministic: running the script twice
produces the same bytes.

Usage (from the repository root):
    python3 docs/spec/tools/gen_reputation_vectors.py           # (re)write the vectors file
    python3 docs/spec/tools/gen_reputation_vectors.py --check   # exit 1 if the committed file differs

The production implementation must reproduce every "expected" object in the vectors file. Hand-computed values
from the worked examples in reputation.md are asserted below (HAND_CHECKS) so that the reference cannot drift from
the document silently.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "docs" / "spec" / "vectors" / "reputation" / "board-cases.json"

MIN_LISTED = 10  # D34 / P-4: ordered by Brier from 10 scored forecasts
PROVISIONAL_BELOW = 20  # "provisional" label below 20
SCORED_KINDS = {"WINNER", "ONE_SIDED_REFUND", "NO_STAKES"}
TIERS = ((Fraction(12, 100), "SHARP"), (Fraction(20, 100), "SOLID"), (Fraction(27, 100), "COINFLIP"))
YIP_PER_YAP = 1_000_000


# ----------------------------------------------------------------------------------------------- primitives


def parse_t(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError(f"timestamp without offset: {s}")
    return t.astimezone(timezone.utc)


def brier_e4(p: int, o: int) -> int:
    """Brier score scaled by 10 000: (p - 100*o)^2 for an integer percent p in 1..99 and o in {0, 1}."""
    if not (isinstance(p, int) and 1 <= p <= 99):
        raise ValueError(f"probability must be an integer 1..99, got {p!r}")
    if o not in (0, 1):
        raise ValueError(f"outcome must be 0 or 1, got {o!r}")
    return (p - 100 * o) ** 2


def fraction_str(x: Fraction) -> str:
    return f"{x.numerator}/{x.denominator}"


def display3(x: Fraction) -> str:
    """Round a non-negative rational to 3 decimals, half up (exact), and format it as d.ddd."""
    if x < 0:
        raise ValueError("display3 expects a non-negative value")
    k = (x * 1000 + Fraction(1, 2)).__floor__()
    return f"{k // 1000}.{k % 1000:03d}"


def display3_signed(x: Fraction) -> str:
    """Signed variant: round half away from zero; '+' for positive, U+2212 minus for negative, no sign for zero."""
    mag = display3(abs(x))
    if mag == "0.000":
        return "0.000"
    return ("+" if x > 0 else "−") + mag


def yap_display(yip: int, signed: bool = True) -> str:
    """Integer yip -> YAP string: up to 6 decimals, trailing zeros removed; '+' / U+2212 when signed; '0' for zero."""
    if not isinstance(yip, int):
        raise ValueError(f"amounts are integer yip, got {yip!r}")
    whole, frac = divmod(abs(yip), YIP_PER_YAP)
    text = str(whole) + (("." + f"{frac:06d}".rstrip("0")) if frac else "")
    if not signed or yip == 0:
        return text
    return ("+" if yip > 0 else "\u2212") + text


def tier(mean: Fraction) -> str:
    for bound, name in TIERS:
        if mean < bound:
            return name
    return "OFF_TARGET"


def season_of(ts: str) -> str:
    t = parse_t(ts)
    return f"{t.year}-Q{(t.month - 1) // 3 + 1}"


def competition_ranks(keys: list) -> list[int]:
    """1-based standard competition ranking ("1, 2, 2, 4") of already sorted keys."""
    ranks: list[int] = []
    for i, k in enumerate(keys):
        ranks.append(ranks[-1] if i and keys[i - 1] == k else i + 1)
    return ranks


# ------------------------------------------------------------------------------------- scored forecasts


def scored_forecasts(market: dict) -> list[dict]:
    """Forecast scores created at settlement of one pool market (reputation §2.2-§2.5, §2.9).

    market["predictions"] lists every accepted prediction as {member, t}. A scored forecast is stake_free when the
    member has no prediction with t < cutoff, i.e. nothing at risk on the outcome (zero-stake forecast, D47, or a
    stake that was refunded as late). Stake-freeness never changes the score.
    """
    if market["settlement_kind"] not in SCORED_KINDS:
        return []
    o = {"YES": 1, "NO": 0}[market["outcome"]]
    close_at = parse_t(market["close_at"])
    event_time = parse_t(market["event_time"]) if market.get("event_time") else None
    cutoff = min(close_at, event_time) if event_time else close_at
    by_member: dict[str, dict] = {}
    for rev in sorted(market["revisions"], key=lambda r: r["seq"]):
        if parse_t(rev["t"]) < cutoff:
            by_member[rev["member"]] = rev  # later seq replaces earlier
    staked_before_cutoff = {p["member"] for p in market["predictions"] if parse_t(p["t"]) < cutoff}
    out = []
    for member in sorted(by_member):
        rev = by_member[member]
        if member == market.get("subject"):
            continue  # §2.5: the subject's forecast on a market about them is never scored
        if rev["p"] is None:
            continue  # withdrawn: no forecast, never imputed
        out.append({"member": member, "market": market["id"], "revision_seq": rev["seq"], "p": rev["p"],
                    "o": o, "brier_e4": brier_e4(rev["p"], o), "stake_free": member not in staked_before_cutoff})
    return out


# ------------------------------------------------------------------------------------- forecasting board


def forecasting_board(members: list[str], forecasts: list[list]) -> dict:
    """forecasts: [member, market, p, o, stake_free] rows (already scored, same season, filtered for visibility).

    stake_free never enters n, the mean, the tier, vs group or the ordering; stake_free_n is reported for the
    member's profile only (reputation §2.9).
    """
    per: dict[str, list[int]] = {m: [] for m in members}
    free: dict[str, int] = {m: 0 for m in members}
    by_market: dict[str, list[tuple[str, int]]] = {}
    for member, market, p, o, stake_free in forecasts:
        b = brier_e4(p, o)
        per[member].append(b)
        free[member] += 1 if stake_free else 0
        by_market.setdefault(market, []).append((member, b))
    rows = []
    for m in members:
        n = len(per[m])
        total = sum(per[m])
        mean = Fraction(total, 10000 * n) if n else None
        rel = []
        for market, entries in by_market.items():
            own = [b for (mm, b) in entries if mm == m]
            others = [b for (mm, b) in entries if mm != m]
            if own and len(others) >= 2:
                rel.append(Fraction(sum(others), len(others)) - own[0])
        vs = (sum(rel, Fraction(0)) / len(rel) / 10000) if rel else None
        status = "UNLISTED" if n < MIN_LISTED else ("PROVISIONAL" if n < PROVISIONAL_BELOW else "ESTABLISHED")
        rows.append({"member": m, "n": n, "sum_brier_e4": total, "mean": mean, "status": status,
                     "vs_group": vs, "vs_group_n": len(rel), "stake_free_n": free[m]})
    listed = sorted((r for r in rows if r["status"] != "UNLISTED"), key=lambda r: (r["mean"], -r["n"], r["member"]))
    unlisted = sorted((r for r in rows if r["status"] == "UNLISTED"), key=lambda r: (-r["n"], r["member"]))
    ranks = competition_ranks([(r["mean"], -r["n"]) for r in listed])

    def out(r: dict, rank) -> dict:
        d = {"member": r["member"], "rank": rank, "status": r["status"], "n": r["n"],
             "sum_brier_e4": r["sum_brier_e4"]}
        if r["mean"] is None:
            d.update({"mean": None, "mean_display": None, "tier": None})
        else:
            d.update({"mean": fraction_str(r["mean"]), "mean_display": display3(r["mean"]), "tier": tier(r["mean"])})
        d["vs_group"] = None if r["vs_group"] is None else fraction_str(r["vs_group"])
        d["vs_group_display"] = None if r["vs_group"] is None else display3_signed(r["vs_group"])
        d["vs_group_n"] = r["vs_group_n"]
        d["stake_free_n"] = r["stake_free_n"]
        return d

    return {"listed": [out(r, k) for r, k in zip(listed, ranks)], "unlisted": [out(r, None) for r in unlisted]}


# ----------------------------------------------------------------------------------------- results board


def results_board(members: list[str], items: list[dict], season: str, include_hidden: bool,
                  postings: list[dict]) -> dict:
    """Results board (reputation §4): net = sum(paid) - sum(staked) in yip over settlement lines only.

    Postings are read only for CORRECTION, which is reported separately and never enters net. Grants, deposits,
    withdrawals, withdrawal and network fees, deposit returns and suspense never enter the board.
    """
    staked = {m: 0 for m in members}
    paid = {m: 0 for m in members}
    count = {m: 0 for m in members}
    for it in items:
        if it["kind"] == "CHALLENGE" and it["status"] != "SETTLED":
            continue  # declined / withdrawn / expired / mutually cancelled: never contested
        if season_of(it["settled_at"]) != season:
            continue
        if it.get("visibility") == "NAMES_HIDDEN" and not include_hidden:
            continue
        for line in it["lines"]:
            staked[line["member"]] += line["staked"]
            paid[line["member"]] += line["paid"]
            count[line["member"]] += 1
    corrections = {m: 0 for m in members}
    for p in postings:
        if p["reason"] == "CORRECTION" and season_of(p["t"]) == season:
            corrections[p["member"]] += p["amount"]
    rows = [{"member": m, "net": paid[m] - staked[m], "net_display": yap_display(paid[m] - staked[m]),
             "items": count[m], "staked": staked[m], "staked_display": yap_display(staked[m], signed=False),
             "corrections": corrections[m], "corrections_display": yap_display(corrections[m])} for m in members]
    listed = sorted((r for r in rows if r["items"]), key=lambda r: (-r["net"], r["member"]))
    ranks = competition_ranks([-r["net"] for r in listed])
    return {"listed": [{"rank": k, **r} for r, k in zip(listed, ranks)],
            "unlisted": sorted((dict(r) for r in rows if not r["items"]), key=lambda r: r["member"])}


# ----------------------------------------------------------------------------------------------- inputs

T = "2027-01-{:02d}T12:00:00Z".format
YAP = YIP_PER_YAP  # input amounts below are written as whole YAP * YAP or as explicit yip


def scoring_cases() -> list[dict]:
    cases = [
        {
            "id": "S1-revision-selection",
            "note": "Last revision by seq before close wins; null withdraws; a later non-null revision restores; "
                    "a prediction without a probability is not scored.",
            "market": {
                "id": "mk-s1", "settlement_kind": "WINNER", "outcome": "YES", "close_at": T(10), "event_time": None,
                "subject": None,
                "revisions": [
                    {"member": "cm-a", "seq": 1, "t": T(2), "p": 60},
                    {"member": "cm-b", "seq": 2, "t": T(3), "p": None},
                    {"member": "cm-a", "seq": 3, "t": T(5), "p": 70},
                    {"member": "cm-b", "seq": 4, "t": T(6), "p": 40},
                    {"member": "cm-c", "seq": 5, "t": T(6), "p": 80},
                    {"member": "cm-c", "seq": 6, "t": T(7), "p": None},
                    {"member": "cm-e", "seq": 8, "t": T(8), "p": 30},
                    {"member": "cm-e", "seq": 9, "t": T(8), "p": None},
                    {"member": "cm-e", "seq": 10, "t": T(9), "p": 90},
                ],
                "predictions": [{"member": "cm-a", "t": T(2)}, {"member": "cm-b", "t": T(3)},
                                {"member": "cm-c", "t": T(6)}, {"member": "cm-d", "t": T(7)},
                                {"member": "cm-e", "t": T(8)}],
                "predictions_without_probability": ["cm-d"],
            },
        },
        {
            "id": "S2-event-time-cutoff",
            "note": "Revisions at or after event_time are ignored (t < event_time is required); a member whose only "
                    "prediction is late is refunded and not scored.",
            "market": {
                "id": "mk-s2", "settlement_kind": "WINNER", "outcome": "NO", "close_at": "2027-01-20T12:00:00Z",
                "event_time": "2027-01-15T00:00:00Z", "subject": None,
                "revisions": [
                    {"member": "cm-a", "seq": 1, "t": "2027-01-10T09:00:00Z", "p": 30},
                    {"member": "cm-c", "seq": 2, "t": "2027-01-12T09:00:00Z", "p": 50},
                    {"member": "cm-c", "seq": 3, "t": "2027-01-15T00:00:00Z", "p": 1},
                    {"member": "cm-a", "seq": 4, "t": "2027-01-16T09:00:00Z", "p": 5},
                    {"member": "cm-b", "seq": 5, "t": "2027-01-16T10:00:00Z", "p": 10},
                ],
                "predictions": [{"member": "cm-a", "t": "2027-01-10T09:00:00Z"},
                                {"member": "cm-c", "t": "2027-01-12T09:00:00Z"},
                                {"member": "cm-b", "t": "2027-01-16T10:00:00Z"}],
            },
        },
        {
            "id": "S3-one-sided-refund-is-scored",
            "note": "Stakes are refunded because nobody took the other side, but the outcome is valid.",
            "market": {
                "id": "mk-s3", "settlement_kind": "ONE_SIDED_REFUND", "outcome": "YES", "close_at": T(10),
                "event_time": None, "subject": None,
                "revisions": [{"member": "cm-a", "seq": 1, "t": T(2), "p": 75}],
                "predictions": [{"member": "cm-a", "t": T(2)}],
            },
        },
        {
            "id": "S4-event-void-invalid",
            "note": "Outcome INVALID: event void, nothing is scored, stake-free forecasts included.",
            "market": {
                "id": "mk-s4", "settlement_kind": "EVENT_VOID", "outcome": "INVALID", "close_at": T(10),
                "event_time": None, "subject": None,
                "revisions": [{"member": "cm-a", "seq": 1, "t": T(2), "p": 90},
                              {"member": "cm-b", "seq": 2, "t": T(3), "p": 20},
                              {"member": "cm-f", "seq": 3, "t": T(4), "p": 50}],
                "predictions": [{"member": "cm-a", "t": T(2)}, {"member": "cm-b", "t": T(3)}],
            },
        },
        {
            "id": "S5-event-void-cancelled",
            "note": "Outcome CANCELLED (e.g. ADMIN_CANCELLED): event void, nothing is scored.",
            "market": {
                "id": "mk-s5", "settlement_kind": "EVENT_VOID", "outcome": "CANCELLED", "close_at": T(10),
                "event_time": None, "subject": None,
                "revisions": [{"member": "cm-a", "seq": 1, "t": T(2), "p": 90}],
                "predictions": [{"member": "cm-a", "t": T(2)}],
            },
        },
        {
            "id": "S6-subject-not-scored",
            "note": "Policy subject_may_predict is on; the subject's forecast on a market about them is not scored.",
            "market": {
                "id": "mk-s6", "settlement_kind": "WINNER", "outcome": "YES", "close_at": T(10),
                "event_time": None, "subject": "cm-s",
                "revisions": [{"member": "cm-s", "seq": 1, "t": T(2), "p": 99},
                              {"member": "cm-a", "seq": 2, "t": T(3), "p": 40}],
                "predictions": [{"member": "cm-s", "t": T(2)}, {"member": "cm-a", "t": T(3)}],
            },
        },
        {
            "id": "S7-zero-stake-forecasts-on-a-market-without-stakes",
            "note": "D47: zero-stake forecasts are scored exactly like forecasts with a stake. A market with no "
                    "stakes settles NO_STAKES with a valid outcome, so its stake-free forecasts are scored; null "
                    "withdraws a stake-free forecast like any other.",
            "market": {
                "id": "mk-s7", "settlement_kind": "NO_STAKES", "outcome": "NO", "close_at": T(10),
                "event_time": None, "subject": None,
                "revisions": [{"member": "cm-f", "seq": 1, "t": T(2), "p": 20},
                              {"member": "cm-g", "seq": 2, "t": T(3), "p": 70},
                              {"member": "cm-h", "seq": 3, "t": T(4), "p": 40},
                              {"member": "cm-g", "seq": 4, "t": T(5), "p": None},
                              {"member": "cm-h", "seq": 5, "t": T(6), "p": 10}],
                "predictions": [],
            },
        },
        {
            "id": "S8-zero-stake-forecasts-and-the-event-time-cutoff",
            "note": "The cutoff applies to stake-free revisions exactly as to staked ones. stake_free = no prediction "
                    "before the cutoff: a zero-stake forecast later backed by a timely stake is not stake-free; one "
                    "followed only by a late (refunded) stake is.",
            "market": {
                "id": "mk-s8", "settlement_kind": "WINNER", "outcome": "YES", "close_at": "2027-01-20T12:00:00Z",
                "event_time": "2027-01-15T00:00:00Z", "subject": None,
                "revisions": [
                    {"member": "cm-y", "seq": 1, "t": "2027-01-10T09:00:00Z", "p": 70},
                    {"member": "cm-z", "seq": 2, "t": "2027-01-11T09:00:00Z", "p": 60},
                    {"member": "cm-w", "seq": 3, "t": "2027-01-12T09:00:00Z", "p": 30},
                    {"member": "cm-v", "seq": 5, "t": "2027-01-14T09:00:00Z", "p": 80},
                    {"member": "cm-v", "seq": 6, "t": "2027-01-15T00:00:00Z", "p": 99},
                    {"member": "cm-z", "seq": 7, "t": "2027-01-16T09:00:00Z", "p": 95},
                ],
                "predictions": [{"member": "cm-y", "t": "2027-01-10T09:00:00Z"},
                                {"member": "cm-w", "t": "2027-01-13T09:00:00Z"},
                                {"member": "cm-z", "t": "2027-01-16T09:00:00Z"}],
            },
        },
    ]
    for c in cases:
        c["expected"] = {"scores": scored_forecasts(c["market"])}
    return cases


def board_inputs() -> list[dict]:
    def yes(member, prefix, k, p, free=False):
        return [[member, f"{prefix}{i:02d}", p, 1, free] for i in range(1, k + 1)]

    # B1: D34 ordering. All markets resolved YES.
    b1 = (yes("cm-p", "mk-", 12, 80)     # 12 x 400   -> 0.04,  provisional
          + yes("cm-e", "mk-", 20, 70)   # 20 x 900   -> 0.09,  established
          + yes("cm-f", "mk-", 25, 60)   # 25 x 1600  -> 0.16,  established
          + yes("cm-u", "mk-", 9, 99))   #  9 x 1     -> 0.0001, fewer than 10: unlisted

    # B2: ties and display rounding. A set of ten Brier values summing to 12 300.
    def a_set(member: str, prefix: str) -> list[list]:
        rows = [[member, f"{prefix}{i:02d}", 65, 1, False] for i in range(1, 9)]   # 8 x 1225
        return rows + [[member, f"{prefix}09", 52, 1, False], [member, f"{prefix}10", 86, 1, False]]  # 2304 + 196

    b2 = (a_set("cm-k", "t1-")                              # n=10, 12 300 -> 0.123
          + a_set("cm-j", "t1-") + a_set("cm-j", "t2-")     # n=20, 24 600 -> 0.123 (more forecasts: ahead)
          + a_set("cm-h", "t3-")                            # n=10, 12 300 -> equal rank with cm-k
          + [["cm-d", f"t4-{i:02d}", 65, 1, False] for i in range(1, 8)]                 # 7 x 1225
          + [["cm-d", "t4-08", 42, 1, False], ["cm-d", "t4-09", 80, 1, False],
             ["cm-d", "t4-10", 99, 1, False]]                                            # 3364+400+1 -> 12 340
          + [["cm-x", f"t5-{i:02d}", 65, 1, False] for i in range(1, 7)]                 # 6 x 1225
          + [["cm-x", "t5-07", 52, 1, False], ["cm-x", "t5-08", 52, 1, False],
             ["cm-x", "t5-09", 86, 1, False], ["cm-x", "t5-10", 86, 1, False]])          # 2x2304 + 2x196 -> 12 350

    # B3: vs group (members below 10 forecasts are unlisted but the comparison is still defined).
    b3 = [["cm-a", "mx", 80, 1, False], ["cm-b", "mx", 60, 1, False], ["cm-c", "mx", 50, 1, False],
          ["cm-a", "my", 30, 0, False], ["cm-b", "my", 20, 0, False],
          ["cm-a", "mz", 90, 1, False], ["cm-b", "mz", 70, 1, False], ["cm-c", "mz", 60, 1, False],
          ["cm-d", "mz", 99, 1, False]]

    # B5: stake-free forecasts are scored and ordered exactly like staked ones (D47, §2.9).
    b5 = (yes("cm-q", "sf-", 10, 70)                                    # 10 x 900, all staked
          + yes("cm-r", "sf-", 10, 70, free=True)                       # 10 x 900, all stake-free
          + yes("cm-m", "sf-", 6, 80)                                   # 6 x 400 staked
          + [["cm-m", f"sf-{i:02d}", 80, 1, True] for i in range(7, 11)])  # 4 x 400 stake-free

    return [
        {"id": "B1-d34-provisional-ordered-with-established",
         "note": "Everyone with >= 10 scored forecasts is ordered by mean Brier; provisional (10-19) members are "
                 "not placed below established ones; fewer than 10 are listed separately even with the best "
                 "mean; a member with no scored forecast is listed with n = 0.",
         "members": ["cm-e", "cm-f", "cm-p", "cm-u", "cm-z"], "forecasts": b1},
        {"id": "B2-ties-and-rounding",
         "note": "Exact rational comparison; equal means -> more scored forecasts first; equal mean and n -> equal "
                 "rank, display order by cmid; 0.1234 and 0.123 both display 0.123 but rank differently; 0.1235 "
                 "displays 0.124 (half up).",
         "members": ["cm-d", "cm-h", "cm-j", "cm-k", "cm-x"], "forecasts": b2},
        {"id": "B3-vs-group",
         "note": "vs group uses only questions with at least two other scored forecasts; mean of "
                 "(mean of others' brier_e4 - own brier_e4) / 10 000; display only, never used for ordering.",
         "members": ["cm-a", "cm-b", "cm-c", "cm-d"], "forecasts": b3},
        {"id": "B5-stake-free-forecasts-not-distinguished",
         "note": "Identical forecasts with and without a stake give identical n, mean, tier, vs group and an equal "
                 "rank; stake_free_n differs and is shown on the member's profile only, never on the board.",
         "members": ["cm-m", "cm-q", "cm-r"], "forecasts": b5},
    ]


def hidden_fold_case() -> dict:
    """B4: names-hidden markets are applied to the shared boards only when the season is finalised."""
    open_rows = [[m, f"op-{i:02d}", p, 1, False] for m, p in (("cm-a", 70), ("cm-b", 60)) for i in range(1, 11)]
    hidden_rows = [["cm-a", "hd-01", 10, 1, False], ["cm-c", "hd-01", 90, 1, True]]
    members = ["cm-a", "cm-b", "cm-c"]
    return {"id": "B4-names-hidden-applied-at-season-finalisation",
            "note": "Live board of the running season: OPEN markets only. Final board: OPEN and NAMES_HIDDEN. "
                    "The member's own private view (not a board) may include their own hidden scores at once. "
                    "cm-c's hidden forecast is stake-free and folds in exactly like a staked one.",
            "members": members,
            "forecasts_open": open_rows,
            "forecasts_names_hidden": hidden_rows,
            "expected": {"live": forecasting_board(members, open_rows),
                         "final": forecasting_board(members, open_rows + hidden_rows)}}


def season_cases() -> list[dict]:
    stamps = ["2026-12-31T23:59:59.999999Z", "2027-01-01T00:00:00Z", "2027-03-31T23:59:59.999999Z",
              "2027-04-01T00:00:00Z", "2027-06-30T21:30:00-03:00", "2027-09-30T23:59:59Z", "2027-10-01T00:00:00Z"]
    return [{"settled_at": s, "settled_at_utc": parse_t(s).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
             "expected_season": season_of(s)} for s in stamps]


def results_cases() -> list[dict]:
    members = ["cm-a", "cm-b", "cm-c", "cm-d", "cm-e", "cm-f"]
    items = [
        {"id": "mk-r1", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "WINNER",
         "settled_at": "2027-01-20T10:00:00Z",
         "lines": [{"member": "cm-a", "staked": 100 * YAP, "paid": 160 * YAP},
                   {"member": "cm-b", "staked": 60 * YAP, "paid": 0}]},
        {"id": "mk-r2", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "ONE_SIDED_REFUND",
         "settled_at": "2027-02-01T10:00:00Z",
         "lines": [{"member": "cm-a", "staked": 50 * YAP, "paid": 50 * YAP},
                   {"member": "cm-c", "staked": 20 * YAP, "paid": 20 * YAP}]},
        {"id": "mk-r3", "kind": "MARKET", "visibility": "NAMES_HIDDEN", "settlement_kind": "WINNER",
         "settled_at": "2027-02-10T10:00:00Z",
         "lines": [{"member": "cm-b", "staked": 30 * YAP, "paid": 0},
                   {"member": "cm-c", "staked": 30 * YAP, "paid": 60 * YAP}]},
        {"id": "ch-r1", "kind": "CHALLENGE", "status": "SETTLED", "settlement_kind": "WINNER",
         "settled_at": "2027-03-01T10:00:00Z",
         "note": "proposer offered a = 50 YAP, opponent accepted F = 60 of c = 75 YAP: A = floor(a*F/c) = 40 YAP; "
                 "the unmatched 10 YAP was released at acceptance and is not part of the result; the opponent won "
                 "A + F",
         "lines": [{"member": "cm-a", "staked": 40 * YAP, "paid": 0},
                   {"member": "cm-d", "staked": 60 * YAP, "paid": 100 * YAP}]},
        {"id": "ch-r2", "kind": "CHALLENGE", "status": "DECLINED", "settlement_kind": None,
         "settled_at": "2027-03-02T10:00:00Z",
         "lines": [{"member": "cm-b", "staked": 0, "paid": 0}]},
        {"id": "mk-r4", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "WINNER",
         "settled_at": "2027-04-02T10:00:00Z",
         "lines": [{"member": "cm-c", "staked": 10 * YAP, "paid": 0},
                   {"member": "cm-e", "staked": 10 * YAP, "paid": 20 * YAP}]},
    ]
    postings = [{"member": m, "reason": "GRANT", "amount": 100 * YAP, "t": "2027-01-02T09:00:00Z"}
                for m in members]
    postings += [
        {"member": "cm-a", "reason": "DEPOSIT_CREDIT", "amount": 50 * YAP, "t": "2027-01-05T09:00:00Z"},
        {"member": "cm-c", "reason": "WITHDRAWAL_REQUEST", "amount": 30 * YAP, "t": "2027-02-20T09:00:00Z"},
        {"member": "cm-c", "reason": "WITHDRAWAL_FINAL", "amount": 1000, "t": "2027-02-20T09:00:00Z"},
        {"member": "cm-b", "reason": "CORRECTION", "amount": 25 * YAP, "t": "2027-02-15T09:00:00Z"},
    ]

    tie_members = ["cm-a", "cm-b", "cm-c", "cm-d"]
    tie_items = [
        {"id": "mk-t1", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "WINNER",
         "settled_at": "2027-05-05T10:00:00Z",
         "lines": [{"member": "cm-c", "staked": 20 * YAP, "paid": 40 * YAP},
                   {"member": "cm-a", "staked": 20 * YAP, "paid": 0}]},
        {"id": "mk-t2", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "WINNER",
         "settled_at": "2027-05-06T10:00:00Z",
         "lines": [{"member": "cm-b", "staked": 20 * YAP, "paid": 40 * YAP},
                   {"member": "cm-a", "staked": 20 * YAP, "paid": 0}]},
    ]

    frac_members = ["cm-a", "cm-b", "cm-c", "cm-d", "cm-e"]
    frac_items = [
        {"id": "mk-f1", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "WINNER",
         "settled_at": "2027-08-01T10:00:00Z",
         "note": "YES pool 1 + 2 YAP, NO pool 1.500001 YAP; YES wins; the losing pool is shared pro rata with "
                 "the largest-remainder residual (1 yip) going to cm-b (lines as produced by the M0.2 rules)",
         "lines": [{"member": "cm-a", "staked": 1_000_000, "paid": 1_500_000},
                   {"member": "cm-b", "staked": 2_000_000, "paid": 3_000_001},
                   {"member": "cm-c", "staked": 1_500_001, "paid": 0}]},
        {"id": "mk-f2", "kind": "MARKET", "visibility": "OPEN", "settlement_kind": "ONE_SIDED_REFUND",
         "settled_at": "2027-08-02T10:00:00Z",
         "lines": [{"member": "cm-d", "staked": 10_000, "paid": 10_000}]},
    ]
    return [
        {"id": "R1-net-results-season-2027-Q1",
         "note": "Net = sum(paid) - sum(staked) in yip over items settled in the season; grants, deposits, "
                 "withdrawals and fees never count; corrections are excluded and reported separately; declined "
                 "challenge not counted; item settled in Q2 not counted; names-hidden market only in the "
                 "finalised season board; cm-f only made stake-free forecasts and has no item.",
         "season": "2027-Q1", "members": members, "items": items, "postings": postings,
         "expected": {"live": results_board(members, items, "2027-Q1", False, postings),
                      "final": results_board(members, items, "2027-Q1", True, postings)}},
        {"id": "R2-equal-net-equal-rank",
         "note": "Equal net -> equal rank, display order by cmid; members without settled items are listed "
                 "separately, not as 0 among participants.",
         "season": "2027-Q2", "members": tie_members, "items": tie_items, "postings": [],
         "expected": {"final": results_board(tie_members, tie_items, "2027-Q2", True, [])}},
        {"id": "R3-yip-precision-and-display",
         "note": "Net is compared in exact yip; display is YAP with up to 6 decimals, trailing zeros removed, "
                 "'+' or U+2212; a net of 0 is a listed item, not 'no items'.",
         "season": "2027-Q3", "members": frac_members, "items": frac_items, "postings": [],
         "expected": {"final": results_board(frac_members, frac_items, "2027-Q3", True, [])}},
    ]


# ------------------------------------------------------------------------------------------ hand checks


def hand_checks(doc: dict) -> None:
    s = {c["id"]: c["expected"]["scores"] for c in doc["scoring_cases"]}
    assert [(x["member"], x["brier_e4"], x["stake_free"]) for x in s["S1-revision-selection"]] == [
        ("cm-a", 900, False), ("cm-b", 3600, False), ("cm-e", 100, False)]
    assert [(x["member"], x["p"], x["brier_e4"]) for x in s["S2-event-time-cutoff"]] == [
        ("cm-a", 30, 900), ("cm-c", 50, 2500)]
    assert [(x["member"], x["brier_e4"]) for x in s["S3-one-sided-refund-is-scored"]] == [("cm-a", 625)]
    assert s["S4-event-void-invalid"] == [] and s["S5-event-void-cancelled"] == []
    assert [x["member"] for x in s["S6-subject-not-scored"]] == ["cm-a"]
    assert [(x["member"], x["brier_e4"], x["stake_free"])
            for x in s["S7-zero-stake-forecasts-on-a-market-without-stakes"]] == [
        ("cm-f", 400, True), ("cm-h", 100, True)]
    assert [(x["member"], x["p"], x["brier_e4"], x["stake_free"])
            for x in s["S8-zero-stake-forecasts-and-the-event-time-cutoff"]] == [
        ("cm-v", 80, 400, True), ("cm-w", 30, 4900, False), ("cm-y", 70, 900, False), ("cm-z", 60, 1600, True)]

    b = {c["id"]: c["expected"] for c in doc["board_cases"]}
    b1 = b["B1-d34-provisional-ordered-with-established"]
    assert [(r["member"], r["rank"], r["status"], r["mean"], r["mean_display"]) for r in b1["listed"]] == [
        ("cm-p", 1, "PROVISIONAL", "1/25", "0.040"), ("cm-e", 2, "ESTABLISHED", "9/100", "0.090"),
        ("cm-f", 3, "ESTABLISHED", "4/25", "0.160")]
    assert [(r["member"], r["n"]) for r in b1["unlisted"]] == [("cm-u", 9), ("cm-z", 0)]

    b2 = b["B2-ties-and-rounding"]
    assert [(r["member"], r["rank"], r["n"], r["mean"], r["mean_display"]) for r in b2["listed"]] == [
        ("cm-j", 1, 20, "123/1000", "0.123"), ("cm-h", 2, 10, "123/1000", "0.123"),
        ("cm-k", 2, 10, "123/1000", "0.123"), ("cm-d", 4, 10, "617/5000", "0.123"),
        ("cm-x", 5, 10, "247/2000", "0.124")]

    b3 = {r["member"]: r for r in b["B3-vs-group"]["unlisted"]}
    assert (b3["cm-a"]["vs_group"], b3["cm-a"]["vs_group_display"], b3["cm-a"]["vs_group_n"]) == (
        "7151/60000", "+0.119", 2)
    assert (b3["cm-b"]["vs_group"], b3["cm-b"]["vs_group_display"]) == ("-483/20000", "−0.024")
    assert (b3["cm-c"]["vs_group"], b3["cm-c"]["vs_group_n"]) == ("-8299/60000", 2)
    assert (b3["cm-d"]["vs_group"], b3["cm-d"]["vs_group_n"]) == ("2597/30000", 1)

    b5 = b["B5-stake-free-forecasts-not-distinguished"]
    assert [(r["member"], r["rank"], r["mean"], r["tier"], r["vs_group"], r["stake_free_n"])
            for r in b5["listed"]] == [
        ("cm-m", 1, "1/25", "SHARP", "1/20", 4), ("cm-q", 2, "9/100", "SHARP", "-1/40", 0),
        ("cm-r", 2, "9/100", "SHARP", "-1/40", 10)]

    h = doc["names_hidden_case"]["expected"]
    assert [(r["member"], r["n"]) for r in h["live"]["unlisted"]] == [("cm-c", 0)]
    assert [(r["member"], r["n"], r["stake_free_n"]) for r in h["final"]["unlisted"]] == [("cm-c", 1, 1)]
    assert [(r["member"], r["n"], r["mean"]) for r in h["final"]["listed"]] == [
        ("cm-a", 11, "171/1100"), ("cm-b", 10, "4/25")]

    r1 = doc["results_cases"][0]["expected"]
    M = YIP_PER_YAP
    assert [(r["member"], r["rank"], r["net"], r["net_display"], r["items"]) for r in r1["live"]["listed"]] == [
        ("cm-d", 1, 40 * M, "+40", 1), ("cm-a", 2, 20 * M, "+20", 3), ("cm-c", 3, 0, "0", 1),
        ("cm-b", 4, -60 * M, "−60", 1)]
    assert [(r["member"], r["rank"], r["net"], r["items"], r["corrections"]) for r in r1["final"]["listed"]] == [
        ("cm-d", 1, 40 * M, 1, 0), ("cm-c", 2, 30 * M, 2, 0), ("cm-a", 3, 20 * M, 3, 0),
        ("cm-b", 4, -90 * M, 2, 25 * M)]
    assert [r["member"] for r in r1["final"]["unlisted"]] == ["cm-e", "cm-f"]
    r2 = doc["results_cases"][1]["expected"]["final"]
    assert [(r["member"], r["rank"], r["net"]) for r in r2["listed"]] == [
        ("cm-b", 1, 20 * M), ("cm-c", 1, 20 * M), ("cm-a", 3, -40 * M)]
    assert [r["member"] for r in r2["unlisted"]] == ["cm-d"]
    r3 = doc["results_cases"][2]["expected"]["final"]
    assert [(r["member"], r["rank"], r["net"], r["net_display"]) for r in r3["listed"]] == [
        ("cm-b", 1, 1_000_001, "+1.000001"), ("cm-a", 2, 500_000, "+0.5"), ("cm-d", 3, 0, "0"),
        ("cm-c", 4, -1_500_001, "−1.500001")]
    assert [r["member"] for r in r3["unlisted"]] == ["cm-e"]

    assert [c["expected_season"] for c in doc["season_cases"]] == [
        "2026-Q4", "2027-Q1", "2027-Q1", "2027-Q2", "2027-Q3", "2027-Q3", "2027-Q4"]


# ----------------------------------------------------------------------------------------------- output


def build() -> dict:
    boards = board_inputs()
    for c in boards:
        c["expected"] = forecasting_board(c["members"], c["forecasts"])
        c["forecasts"] = [list(f) for f in c["forecasts"]]
    doc = {
        "format": "yapbet/reputation-vectors/v2",
        "generated_by": "docs/spec/tools/gen_reputation_vectors.py",
        "spec": "docs/spec/reputation.md",
        "conventions": {
            "probability": "integer percent of YES, 1..99; null = no forecast",
            "brier_e4": "(p - 100*o)^2, o = 1 for YES, 0 for NO; range 1..9801 for p in 1..99",
            "mean": "exact rational sum(brier_e4) / (10000 * n), written as 'numerator/denominator' in lowest terms",
            "mean_display": "mean rounded to 3 decimals, half up",
            "vs_group": "exact rational; display rounded half away from zero with '+' or U+2212",
            "forecast_row": "[member cmid, market id, p, o, stake_free]",
            "stake_free": "true if the member had no prediction before the cutoff (zero-stake forecast, D47, or "
                          "only late stakes); never changes the score; stake_free_n is shown on the profile only",
            "predictions": "every accepted prediction of the market as {member, t}; used only for stake_free",
            "amounts": "integer yip (1 YAP = 1 000 000 yip); net may be negative",
            "yap_display": "YAP with up to 6 decimals, trailing zeros removed, '+' or U+2212 for signed values, "
                           "'.' as decimal separator (the UI uses the locale's separator)",
            "posting_reason": "posting kinds of accounting-invariants.md (GRANT, DEPOSIT_CREDIT, WITHDRAWAL_REQUEST, "
                              "WITHDRAWAL_FINAL, CORRECTION); only CORRECTION is read, and only for the separate "
                              "corrections column",
            "rank": "standard competition ranking (1, 2, 2, 4); null for unlisted rows",
            "status": "PROVISIONAL (10-19 scored), ESTABLISHED (>= 20), UNLISTED (< 10)",
            "tier": "SHARP < 0.12 <= SOLID < 0.20 <= COINFLIP < 0.27 <= OFF_TARGET (exact comparison)",
            "member_ids": "cm-* are placeholders for community-scoped member ids (cmid); ordering is bytewise",
        },
        "scoring_cases": scoring_cases(),
        "board_cases": boards,
        "names_hidden_case": hidden_fold_case(),
        "season_cases": season_cases(),
        "results_cases": results_cases(),
    }
    hand_checks(doc)
    return doc


def render() -> str:
    return json.dumps(build(), indent=1, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    text = render()
    if argv[1:] == ["--check"]:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print(f"{OUT.relative_to(ROOT)} is out of date; run {Path(__file__).relative_to(ROOT)}", file=sys.stderr)
            return 1
        print("reputation vectors up to date")
        return 0
    if argv[1:]:
        print(__doc__, file=sys.stderr)
        return 2
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
