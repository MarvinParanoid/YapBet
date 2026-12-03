"""The ``advance_due`` job for markets (state machines §10; M1.3 contracts §8.1; M1.8 contracts §3.5): wired into the
worker by stream G. Candidates are selected **without locks** in keyset pages ordered ``(next_due_at, id)`` — those with
``next_due_at ≤ yb_now()`` and those of a closed community (the closure cascade, CC; closure itself never locks
items) — so that markets whose settling step waits for a ``settlement_frozen`` lift cannot starve the releasing and
closing transitions behind them (D114). Then, per market in its own transaction: community ``FOR SHARE``, the market
``FOR NO KEY UPDATE SKIP LOCKED`` (the lock of ``core.lock_market``; skipped if a request holds it) and the same
:func:`~yapbet.markets.core.advance` the requests call, which applies every due transition in order. While
``settlement_frozen`` is active a due settling step is skipped (the market stays due and settles unchanged after the
lift). One failing item never stops the batch; it is logged and retried in the next round. The worker passes its loaded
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

MAX_PAGES = 20  # pages of ``limit`` candidates per run; the next run (30 s) continues


def _due_page(pool: ConnectionPool, after: tuple[object, object] | None, limit: int) -> list[tuple[object, ...]]:
    with pool.connection() as conn:
        rows = conn.execute(
            """SELECT m.id, m.community_id, m.next_due_at FROM market m JOIN community c ON c.id = m.community_id
                WHERE m.status NOT IN ('SETTLED','REJECTED')
                  AND ((m.next_due_at IS NOT NULL AND m.next_due_at <= yb_now()) OR c.closed_at IS NOT NULL)
                  AND (%s::timestamptz IS NULL OR (m.next_due_at, m.id) > (%s::timestamptz, %s::uuid))
                ORDER BY m.next_due_at, m.id LIMIT %s""",
            (after and after[0], after and after[0], after and after[1], limit),
        ).fetchall()
        conn.rollback()
    return rows


def run_once(pool: ConnectionPool, ctx: Ctx, *, strict_lock_order: bool, limit: int = 50) -> int:
    """Advance every due market once; returns the number of markets whose state changed (a status change, or any
    other applied transition such as the opening of a vote)."""
    changed = 0
    after: tuple[object, object] | None = None
    for _ in range(MAX_PAGES):
        rows = _due_page(pool, after, limit)
        for market_id, community_id, _due in rows:
            changed += _advance_one(pool, ctx, market_id, community_id, strict_lock_order)
        if len(rows) < limit:
            break
        after = (rows[-1][2], rows[-1][0])
    return changed


def _advance_one(pool: ConnectionPool, ctx: Ctx, market_id: object, community_id: object, strict: bool) -> int:
    try:
        with translate_db_errors(), transaction(pool, strict_lock_order=strict) as tx:
            lock_community(tx, UUID(str(community_id)))
            row = tx.lock(
                LockLevel.ITEM,
                "SELECT id FROM market WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED",
                (market_id,),
                key=f"market:{market_id}",
            ).fetchone()
            if row is None:
                return 0
            m = core.get(tx, UUID(str(market_id)))
            assert m is not None
            after = core.advance(tx, ctx, m, frozen=core.Frozen.SKIP)
            return int((after.status, after.last_event_at) != (m.status, m.last_event_at))
    except YapbetError as exc:
        log_event(logger, logging.ERROR, "advance_due.failed", code=exc.code)
        return 0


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


def write_reminders(pool: ConnectionPool, *, strict_lock_order: bool) -> int:
    """M1.8 (contracts §7.3, D111): the deadline reminders that became due by the database clock (the resolver 24 h
    before ``void_at``, the reviewer or challenge decider 24 h before the decider deadline, voters who have not voted
    12 h before ``vote_ends_at``), idempotent by ``dedupe_key``, in one transaction. Returns the number written."""
    from yapbet.notifications import inbox  # noqa: PLC0415 - the inbox imports nothing of this package

    try:
        with translate_db_errors(), transaction(pool, strict_lock_order=strict_lock_order) as tx:
            made = inbox.write_due_reminders(tx)
    except YapbetError as exc:
        log_event(logger, logging.ERROR, "reminders.failed", code=exc.code)
        return 0
    if made:
        log_event(logger, logging.INFO, "reminders.pass", count=made)
    return made
