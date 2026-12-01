"""Forecasting with proper scoring rules: unstaked scoring and the weighted-score wagering mechanism.

Reports are integer basis points per outcome summing to 10_000, so all scores are exact rationals.

Quadratic (Brier) score, normalised to [0, 1]:  s(p, w) = 1 - (1/2) * sum_k (p_k - 1[k = w])^2
Logarithmic score:                              ln p_w  (unbounded below; reports clipped to >= 1 bp)

Weighted-score wagering mechanism (Lambert et al. 2008, 2015): agent i wagers m_i >= 0 and reports p_i.

    Pi_i = m_i * ( 1 + s_i - sum_j m_j s_j / M ),      M = sum_j m_j

Budget balanced (sum Pi_i = M), individually rational in the sense Pi_i >= 0, and truthful for risk-neutral
agents who cannot influence the outcome. Payouts are exact Fractions, floored to yip; the residual
(< number of agents) is distributed by largest remainder with ties broken by submission sequence.
"""

from __future__ import annotations

import math
from fractions import Fraction

BPS = 10_000


def to_bps(p: list[float]) -> list[int]:
    """Round a probability vector to integer bps summing to exactly 10_000 (largest remainder), >= 1 bp each."""
    k = len(p)
    raw = [max(x, 0.0) for x in p]
    s = sum(raw) or 1.0
    scaled = [x / s * (BPS - k) for x in raw]
    base = [int(math.floor(x)) for x in scaled]
    rem = (BPS - k) - sum(base)
    order = sorted(range(k), key=lambda i: (-(scaled[i] - base[i]), i))
    for i in order[:rem]:
        base[i] += 1
    return [b + 1 for b in base]


def quad_score(p_bps: list[int], w: int) -> Fraction:
    sq = sum((Fraction(x, BPS) - (1 if k == w else 0)) ** 2 for k, x in enumerate(p_bps))
    return 1 - sq / 2


def brier(p: list[float], w: int) -> float:
    """Multi-class Brier score in [0, 2] (lower is better)."""
    return sum((x - (1.0 if k == w else 0.0)) ** 2 for k, x in enumerate(p))


def log_score(p: list[float], w: int, floor: float = 1e-4) -> float:
    return math.log(max(p[w], floor))


def wswm_payouts(reports: list[tuple[str, int, list[int]]], w: int) -> dict[str, int]:
    """reports: (agent, wager_yip, p_bps) in submission order. Exact integer payouts summing to M."""
    m_total = sum(m for _, m, _ in reports)
    if m_total == 0:
        return {}
    scores = [quad_score(p, w) for _, _, p in reports]
    avg = sum(Fraction(m) * s for (_, m, _), s in zip(reports, scores)) / m_total
    exact = [Fraction(m) * (1 + s - avg) for (_, m, _), s in zip(reports, scores)]
    floors = [math.floor(x) for x in exact]
    residual = m_total - sum(floors)
    assert 0 <= residual <= len(reports)
    order = sorted(range(len(reports)), key=lambda i: (-(exact[i] - floors[i]), i))
    for i in order[:residual]:
        floors[i] += 1
    out: dict[str, int] = {}
    for (a, _, _), v in zip(reports, floors):
        out[a] = out.get(a, 0) + v
    assert sum(out.values()) == m_total
    return out
