"""The ``advance_due`` job for markets (state machines §10; M1.3 contracts §8.1): wired into the worker by stream G.

:func:`run_once` selects up to ``limit`` candidates with ``next_due_at ≤ yb_now()`` **without** locks, then handles
each in its own transaction: community ``FOR SHARE``, the market ``FOR NO KEY UPDATE SKIP LOCKED`` (the lock of
``core.lock_market``; skipped if a request holds it), then the same :func:`~yapbet.markets.core.advance` the requests
call. While ``settlement_frozen`` is active a due settlement is skipped (it stays due and settles after the lift). One
failing item never stops the batch; it is logged and retried in the next round. The worker passes its loaded
application log-signing key.
"""

from __future__ import annotations

import logging
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, transaction
from yapbet.errors import YapbetError
from yapbet.logging import log_event
from yapbet.markets import core
from yapbet.resolution.common import Ctx, lock_community

logger = logging.getLogger(__name__)


def run_once(pool: ConnectionPool, ctx: Ctx, *, strict_lock_order: bool, limit: int = 50) -> int:
    """Advance every due market once; returns the number of markets whose state changed."""
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT id, community_id FROM market
                WHERE status NOT IN ('SETTLED','REJECTED') AND next_due_at IS NOT NULL AND next_due_at <= yb_now()
                ORDER BY next_due_at, id LIMIT %s""",
            (limit,),
        ).fetchall()
        conn.rollback()
    changed = 0
    for market_id, community_id in rows:
        try:
            with translate_db_errors(), transaction(pool, strict_lock_order=strict_lock_order) as tx:
                lock_community(tx, UUID(str(community_id)))
                row = tx.lock(
                    LockLevel.ITEM,
                    "SELECT id FROM market WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED",
                    (market_id,),
                    key=f"market:{market_id}",
                ).fetchone()
                if row is None:
                    continue
                m = core.get(tx, UUID(str(market_id)))
                assert m is not None
                after = core.advance(tx, ctx, m, frozen=core.Frozen.SKIP)
                changed += after.status != m.status
        except YapbetError as exc:
            log_event(logger, logging.ERROR, "advance_due.failed", code=exc.code)
    return changed


def expire_review_requests(pool: ConnectionPool, *, strict_lock_order: bool, limit: int = 50) -> int:
    """D67: pending review requests past their 72 h expiry become ``EXPIRED`` (``review_requests.expire_one``), one
    transaction per request; the submitter already sees ``EXPIRED`` before this runs (``status_at``). Returns the
    number expired."""
    from yapbet.markets import review_requests  # noqa: PLC0415 - imports lifecycle, which imports this package

    with pool.connection() as conn:
        due = review_requests.due(conn, limit)
        conn.rollback()
    expired = 0
    for request_id in due:
        try:
            with translate_db_errors(), transaction(pool, strict_lock_order=strict_lock_order) as tx:
                expired += review_requests.expire_one(tx, request_id)
        except YapbetError as exc:
            log_event(logger, logging.ERROR, "review_request_expiry.failed", code=exc.code)
    return expired
