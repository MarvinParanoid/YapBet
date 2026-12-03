"""quotePrediction (P0, REQ-P7, D31): a deterministic payout preview — no AMM, no order book, no position trading.

* ``CURRENT_POOL`` (Open): the exact pool **including the new stake**. With ``T`` the pool total, ``W`` the pool of
  the chosen side and ``L`` the other side, all after adding ``stake``, and ``a`` = the caller's resulting position on
  that side (``amount_at_risk``): ``gross = floor(T·a / W)`` (the pari-mutuel share of accounting §5.2 before the
  residual yip), ``multiplier = T / W`` in lowest terms, ``net = gross − a``. ``L = 0`` → ``NONE``
  (``NO_OPPOSING_STAKE``: a one-sided pool is refunded).
* ``PUBLISHED_BATCH`` (names hidden, PRV-A4): only the stored, rounded YES share of the last published batch
  (``market_published_aggregate``, stream C) — never the live pool, so repeated quotes reveal nothing new. With
  ``s`` = the side's rounded share in percent: ``gross = floor(a·100 / s)``, ``multiplier = 100 / s``. No shown batch
  → ``NONE`` (``AGGREGATES_NOT_SHOWN``). A rounded share of 0 % or 100 % for the chosen side → ``NONE``
  (``INSUFFICIENT_DATA``, owner decision 2 of the M1.6 acceptance): a rounded 0 % gives no finite multiplier, and a
  rounded 100 % does not establish that the other side is empty (it may hold up to 2.5 %), so no share is invented
  (the earlier clamp to 5 % is gone) and no reason that claims more than the published batch states is given. The
  ``NONE`` answer carries only the caller's own figures (``side``, ``stake``, ``amount_at_risk`` = the maximum
  possible loss, ``max_stake``) and the reason — no pool value, no ``as_of``, nothing finer than the shown batch.

``max_stake = max(0, min(stake_cap − own position, available balance))``. Integer and exact-rational arithmetic only
(never a float, api.md §1.3). The figures are labelled estimates (D-M2), never a chance; they are pool shares and
payout multipliers, never the subjective probability (zero-stake forecasts and forecast revisions never move them,
D64). Eligibility is not checked here (``placePrediction`` does); a closed market is ``409 MARKET_CLOSED``.

Stream B of M1.6 (M1.6 integration contracts §2.1).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from yapbet.markets.core import Market, position
from yapbet.resolution.common import Executor, fmt, policy, rational
from yapbet.resolution.errors import MarketClosed


def _pools(db: Executor, market_id: UUID) -> tuple[int, int]:
    row = db.execute(
        """SELECT coalesce(sum(stake) FILTER (WHERE side = 'YES'), 0),
                  coalesce(sum(stake) FILTER (WHERE side = 'NO'), 0)
             FROM prediction WHERE market_id = %s""",
        (market_id,),
    ).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def _available(db: Executor, user_id: UUID) -> int:
    row = db.execute("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (user_id,)).fetchone()
    return 0 if row is None else int(row[0])


def pool_estimate(*, yes: int, no: int, side: str, stake: int, held_on_side: int) -> dict[str, Any] | str:
    """The ``CURRENT_POOL`` figures, or the ``NONE`` reason. Pure (T-PRV-30, unit tests)."""
    t_total = yes + no + stake
    w = (yes if side == "YES" else no) + stake
    if t_total - w == 0:
        return "NO_OPPOSING_STAKE"
    a = held_on_side + stake
    gross = t_total * a // w
    return {"estimated_gross_payout": str(gross), "estimated_net_gain": str(gross - a),
            "estimated_multiplier": rational(t_total, w), "amount_at_risk": str(a)}  # fmt: skip


def batch_estimate(*, yes_share_pct: int, side: str, stake: int, held_on_side: int) -> dict[str, Any] | str:
    """The ``PUBLISHED_BATCH`` figures from the rounded YES share only, or the ``NONE`` reason. Pure."""
    share = yes_share_pct if side == "YES" else 100 - yes_share_pct
    if share <= 0 or share >= 100:
        return "INSUFFICIENT_DATA"
    a = held_on_side + stake
    gross = a * 100 // share
    return {"estimated_gross_payout": str(gross), "estimated_net_gain": str(gross - a),
            "estimated_multiplier": rational(100, share), "amount_at_risk": str(a)}  # fmt: skip


def quote(db: Executor, m: Market, user_id: UUID, *, side: str, stake: int) -> dict[str, Any]:
    """``PredictionQuoteResult`` for the caller (read-only; nothing locked, nothing written)."""
    now = db.execute("SELECT yb_now()").fetchone()
    assert now is not None
    if m.status != "OPEN" or now[0] >= m.close_at:
        raise MarketClosed("The market does not accept predictions.")
    pol = policy(db, m.community_id, m.policy_version)
    own = position(db, m.id, user_id)
    held_total = own[1] if own is not None else 0
    held_on_side = held_total if own is not None and own[0] == side else 0
    max_stake = max(0, min(pol.stake_cap - held_total, _available(db, user_id)))
    base: dict[str, Any] = {"side": side, "stake": str(stake), "amount_at_risk": str(held_on_side + stake),
                            "max_stake": str(max_stake)}  # fmt: skip
    if m.names_hidden:
        row = db.execute(
            "SELECT as_of, shown, yes_share_pct FROM market_published_aggregate WHERE market_id = %s", (m.id,)
        ).fetchone()
        if row is None or not row[1] or row[2] is None:
            return {"basis": "NONE", **base, "reason": "AGGREGATES_NOT_SHOWN"}
        est = batch_estimate(yes_share_pct=int(row[2]), side=side, stake=stake, held_on_side=held_on_side)
        if isinstance(est, str):
            return {"basis": "NONE", **base, "reason": est}
        return {"basis": "PUBLISHED_BATCH", **base, **est, "as_of": fmt(row[0])}
    yes, no = _pools(db, m.id)
    est = pool_estimate(yes=yes, no=no, side=side, stake=stake, held_on_side=held_on_side)
    if isinstance(est, str):
        return {"basis": "NONE", **base, "reason": est}
    return {"basis": "CURRENT_POOL", **base, **est, "as_of": fmt(now[0])}
