"""The ``advance_due`` job for challenges (state machines §10; M1.7 integration contracts §3.5): expiry (H5), closure
(H7), the no-proposal void (H9), settlement on silence (H11) and the arbitration timeouts (H15) of due challenges
(``markets`` and ``challenges`` are independent layers, so each has its own job function). Candidates are selected
without locks by ``next_due_at ≤ yb_now()`` — and every non-terminal challenge of a closed community, which the
closure cascade of :func:`yapbet.challenges.core.advance` voids (M1.8 D110) — in keyset pages (so challenges whose
settling step waits for a ``settlement_frozen`` lift cannot starve releasing steps behind them), then per item:
community ``FOR SHARE``, challenge ``FOR NO KEY UPDATE SKIP LOCKED`` and :func:`yapbet.challenges.core.advance`,
which applies every due
transition in order. A due settling step waits while ``settlement_frozen`` is active and stays due."""

from __future__ import annotations

import logging
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.challenges import core
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, transaction
from yapbet.errors import YapbetError
from yapbet.logging import log_event
from yapbet.resolution.common import Ctx, lock_community

logger = logging.getLogger(__name__)


MAX_PAGES = 20  # pages of ``limit`` candidates per run; the next run (30 s) continues


def _due_page(pool: ConnectionPool, after: tuple[object, object] | None, limit: int) -> list[tuple[object, ...]]:
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT ch.id, ch.community_id, ch.next_due_at FROM challenge ch
                  JOIN community c ON c.id = ch.community_id
                WHERE ch.status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL')
                  AND ((ch.next_due_at IS NOT NULL AND ch.next_due_at <= yb_now()) OR c.closed_at IS NOT NULL)
                  AND (%s::timestamptz IS NULL OR (ch.next_due_at, ch.id) > (%s::timestamptz, %s::uuid))
                ORDER BY ch.next_due_at, ch.id LIMIT %s""",
            (after and after[0], after and after[0], after and after[1], limit),
        ).fetchall()
        conn.rollback()
    return rows


def run_once(pool: ConnectionPool, ctx: Ctx, *, strict_lock_order: bool, limit: int = 50) -> int:
    """Advance every due challenge once; returns the number of challenges whose state changed."""
    changed = 0
    after: tuple[object, object] | None = None
    for _ in range(MAX_PAGES):
        rows = _due_page(pool, after, limit)
        for challenge_id, community_id, _due in rows:
            changed += _advance_one(pool, ctx, challenge_id, community_id, strict_lock_order)
        if len(rows) < limit:
            break
        after = (rows[-1][2], rows[-1][0])
    return changed


def _advance_one(pool: ConnectionPool, ctx: Ctx, challenge_id: object, community_id: object, strict: bool) -> int:
    try:
        with translate_db_errors(), transaction(pool, strict_lock_order=strict) as tx:
            lock_community(tx, UUID(str(community_id)))
            row = tx.lock(
                LockLevel.ITEM,
                "SELECT id FROM challenge WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED",
                (challenge_id,),
                key=f"challenge:{challenge_id}",
            ).fetchone()
            if row is None:
                return 0
            ch = core.get(tx, UUID(str(challenge_id)))
            assert ch is not None
            after = core.advance(tx, ctx, ch, frozen=core.Frozen.SKIP)
            return int(after.status != ch.status)
    except YapbetError as exc:
        log_event(logger, logging.ERROR, "advance_due.failed", code=exc.code)
        return 0
