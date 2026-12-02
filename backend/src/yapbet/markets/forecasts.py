"""Forecasts (stream B of M1.6; M1.6 integration contracts §2.1, §5.4; REQ-P4, REQ-W9, D29, D47, D64, D73): the
probability given with a prediction, forecast revisions (P2), zero-stake forecasts (P3 — no position, no posting, no
escrow, no settlement line, never refused by ``exposure_frozen``), and the ``forecast_score`` rows written in the
settlement transaction from :mod:`yapbet.markets.scoring_inputs`.

:func:`record_scores` is a **frozen signature** called by ``core.settle`` (Open) and by stream B's names-hidden
settlement, inside the settlement transaction after the ``settlement`` row exists.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from yapbet.db.tx import Tx

if TYPE_CHECKING:
    from yapbet.markets.core import Market


def record_scores(tx: Tx, m: Market, *, settlement_id: UUID, outcome: str, t: datetime) -> int:
    """Write one ``forecast_score`` per eligible forecaster (reputation §2.3, §2.9; D36: the subject is never scored;
    no rows when the outcome is ``INVALID``/``CANCELLED`` or the settlement is not scored) and return how many were
    written; idempotent per ``(market_id, user_id)``. Until stream B implements it no forecast revision can exist,
    so writing nothing is the correct result. **Stream B.**"""
    del tx, m, settlement_id, outcome, t
    return 0
