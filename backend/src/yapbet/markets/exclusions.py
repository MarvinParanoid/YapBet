"""Participant exclusions (PF-01, PF-02; revision 0013, M1.9 contracts §2).

The creator may exclude selected active members from taking part in a market at creation. An excluded member cannot
stake or submit a forecast (zero-stake forecasts included), is not an eligible dispute voter in that market and cannot
be its resolver or reviewer (coordinator decision); comments stay allowed. The list is fixed at creation and is visible
only to the creator and, about themselves, to the excluded members; the market's existence is not hidden (PF-04).

This module owns every write of ``market_exclusion`` (written in the creating transaction by ``lifecycle``). The
participation guard here runs before the influence declaration and any own-position, stake or balance check; the
database triggers of revision 0013 are the backstop.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.resolution.common import Executor
from yapbet.resolution.errors import NotEligible

MAX_EXCLUDED = 20
REASON = "EXCLUDED_BY_CREATOR"


def record(tx: Tx, *, market_id: UUID, community_id: UUID, user_ids: list[UUID], t: datetime) -> None:
    """Insert the creator's exclusion list (the creation guard of the database re-checks roles and timing)."""
    for user_id in sorted(set(user_ids), key=str):
        tx.execute(
            "INSERT INTO market_exclusion (market_id, user_id, community_id, created_at) VALUES (%s, %s, %s, %s)",
            (market_id, user_id, community_id, t),
        )


def is_excluded(db: Executor, market_id: UUID, user_id: UUID) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM market_exclusion WHERE market_id = %s AND user_id = %s", (market_id, user_id)
        ).fetchone()
        is not None
    )


def excluded_users(db: Executor, market_id: UUID) -> list[UUID]:
    rows = db.execute("SELECT user_id FROM market_exclusion WHERE market_id = %s", (market_id,)).fetchall()
    return [UUID(str(r[0])) for r in rows]


def require_not_excluded(db: Executor, market_id: UUID, user_id: UUID) -> None:
    """``403 NOT_ELIGIBLE`` with ``params.reason = EXCLUDED_BY_CREATOR`` for a stake or any forecast revision."""
    if is_excluded(db, market_id, user_id):
        raise NotEligible("The creator of this market excluded you from taking part in it.", params={"reason": REASON})
