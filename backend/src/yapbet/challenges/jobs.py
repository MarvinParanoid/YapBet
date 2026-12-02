"""The ``advance_due`` job for challenges (state machines §10; M1.3 contracts §8.1): expiry (H5), closure (H7) and
settlement on silence (H11) of due challenges, wired into the worker by stream G next to
``yapbet.markets.jobs.run_once`` (``markets`` and ``challenges`` are independent layers, so each has its own job
function). Same pattern: candidates without locks, then per item community ``FOR SHARE``, challenge ``FOR UPDATE
SKIP LOCKED`` and ``advance``; a due settlement waits while ``settlement_frozen`` is active."""

from __future__ import annotations

import logging
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.challenges import service
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, transaction
from yapbet.errors import YapbetError
from yapbet.logging import log_event
from yapbet.resolution.common import Ctx, lock_community

logger = logging.getLogger(__name__)


def run_once(pool: ConnectionPool, ctx: Ctx, *, strict_lock_order: bool, limit: int = 50) -> int:
    """Advance every due challenge once; returns the number of challenges whose state changed."""
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT id, community_id FROM challenge
                WHERE status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL')
                  AND next_due_at IS NOT NULL AND next_due_at <= yb_now()
                ORDER BY next_due_at, id LIMIT %s""",
            (limit,),
        ).fetchall()
        conn.rollback()
    changed = 0
    for challenge_id, community_id in rows:
        try:
            with translate_db_errors(), transaction(pool, strict_lock_order=strict_lock_order) as tx:
                lock_community(tx, UUID(str(community_id)))
                row = tx.lock(
                    LockLevel.ITEM,
                    "SELECT id FROM challenge WHERE id = %s FOR UPDATE SKIP LOCKED",
                    (challenge_id,),
                    key=f"challenge:{challenge_id}",
                ).fetchone()
                if row is None:
                    continue
                ch = service.get(tx, UUID(str(challenge_id)))
                assert ch is not None
                after = service.advance(tx, ctx, ch, frozen=False)
                changed += after.status != ch.status
        except YapbetError as exc:
            log_event(logger, logging.ERROR, "advance_due.failed", code=exc.code)
    return changed
