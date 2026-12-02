"""Transactional outbox (``outbox_message``; database-design.md §8.5): at-least-once delivery.

* ``enqueue`` runs in the caller's business transaction (``ON CONFLICT (dedupe_key) DO NOTHING``), so a message
  exists iff the effect committed, and a replayed request never enqueues twice.
* ``claim`` is the DDL's statement: lease up to 20 due messages by moving ``available_at`` to ``now + lease`` and
  counting the attempt, under ``FOR UPDATE SKIP LOCKED``.
* The send happens outside any transaction; the sink receives ``dedupe_key`` as the per-message idempotency key.
* ``mark``: success → ``sent_at``; permanent failure or ``attempts ≥ 10`` → ``dead_at``; transient → backoff.

A crash after claiming re-sends after the lease; a crash after the sink accepted but before ``sent_at`` committed
sends again (duplicates are possible and accepted, losses are not).

Retention (privacy §5: the payload may hold names and addresses; M1.5 integration CR-A4): :func:`purge_finished`
deletes messages sent or dead for more than 30 days, as the maintenance role.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid7

from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from yapbet import failpoints
from yapbet.db.tx import Tx
from yapbet.logging import key_digest, log_event
from yapbet.notifications.sinks import Sink, SinkPermanentError

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 10
CLAIM_LIMIT = 20


@dataclass(frozen=True)
class OutboxMessage:
    id: UUID
    dedupe_key: str
    channel: str
    user_id: UUID | None  # None only for an email to an address without an account (revision 0006)
    template: str
    payload: dict[str, Any]
    attempts: int


def enqueue(
    tx: Tx, *, channel: str, user_id: UUID | None, template: str, payload: dict[str, Any], dedupe_key: str
) -> UUID | None:
    """Write a message in the caller's transaction; ``None`` if ``dedupe_key`` already exists.

    ``user_id`` is ``None`` only for an ``EMAIL`` to an address without an account (the sign-up email, SEC-L2); the
    address is then ``payload["to"]`` (``outbox_message_recipient_check``, revision 0006)."""
    row = tx.execute(
        """
        INSERT INTO outbox_message (id, dedupe_key, channel, user_id, template, payload, created_at, available_at)
        SELECT %s, %s, %s, %s, %s, %s, n, n FROM (SELECT yb_now() AS n) AS now
        ON CONFLICT (dedupe_key) DO NOTHING
        RETURNING id
        """,
        (uuid7(), dedupe_key, channel, user_id, template, Jsonb(payload)),
    ).fetchone()
    return None if row is None else row[0]


def claim(pool: ConnectionPool, *, lease_seconds: int, limit: int = CLAIM_LIMIT) -> list[OutboxMessage]:
    with pool.connection() as conn, conn.transaction():
        rows = conn.execute(
            """
            UPDATE outbox_message SET available_at = yb_now() + make_interval(secs => %s), attempts = attempts + 1
             WHERE id IN (SELECT id FROM outbox_message
                           WHERE sent_at IS NULL AND dead_at IS NULL AND available_at <= yb_now()
                           ORDER BY available_at LIMIT %s FOR UPDATE SKIP LOCKED)
            RETURNING id, dedupe_key, channel, user_id, template, payload, attempts
            """,
            (lease_seconds, limit),
        ).fetchall()
    return [OutboxMessage(*r) for r in rows]


def _backoff_seconds(attempts: int) -> float:
    return float(min(30 * 2 ** max(attempts - 1, 0), 3600))


def dispatch_once(pool: ConnectionPool, sink: Sink, *, lease_seconds: int) -> int:
    """Claim, send and mark one batch; returns the number of messages claimed."""
    messages = claim(pool, lease_seconds=lease_seconds)
    for msg in messages:
        failpoints.hit("outbox.after_claim")
        fields: dict[str, Any] = {
            "message_id": str(msg.id),
            "template": msg.template,
            "channel": msg.channel,
            "dedupe_hash": key_digest(msg.dedupe_key),
            "attempts": msg.attempts,
        }
        try:
            failpoints.hit("outbox.send")
            sink.send(msg.dedupe_key, msg.channel, msg.template, msg.payload)
        except SinkPermanentError as exc:
            _mark_failed(pool, msg, type(exc).__name__, permanent=True)
            log_event(logger, logging.ERROR, "outbox.dead", **fields)
            continue
        except Exception as exc:  # noqa: BLE001 - any other sink error is transient
            dead = _mark_failed(pool, msg, type(exc).__name__, permanent=False)
            log_event(
                logger,
                logging.ERROR if dead else logging.WARNING,
                "outbox.dead" if dead else "outbox.retry",
                **fields,
            )
            continue
        failpoints.hit("outbox.after_send")
        with pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE outbox_message SET sent_at = yb_now(), last_error = NULL WHERE id = %s", (msg.id,))
        log_event(logger, logging.INFO, "outbox.sent", **fields)
    return len(messages)


def _mark_failed(pool: ConnectionPool, msg: OutboxMessage, error: str, *, permanent: bool) -> bool:
    dead = permanent or msg.attempts >= MAX_ATTEMPTS
    with pool.connection() as conn, conn.transaction():
        if dead:
            conn.execute(
                "UPDATE outbox_message SET dead_at = yb_now(), last_error = %s WHERE id = %s AND sent_at IS NULL",
                (error, msg.id),
            )
        else:
            conn.execute(
                """
                UPDATE outbox_message SET available_at = yb_now() + make_interval(secs => %s), last_error = %s
                 WHERE id = %s AND sent_at IS NULL
                """,
                (_backoff_seconds(msg.attempts), error, msg.id),
            )
    return dead


RETENTION_DAYS = 30  # the statement below spells it out


def purge_finished(conn: Connection[Any]) -> int:
    """Retention (maintenance role ``yapbet_maintenance``, which holds ``DELETE`` on ``outbox_message``): delete the
    messages sent or dead for more than 30 days; pending ones are never touched. Returns the count (idempotent)."""
    cur = conn.execute(
        "DELETE FROM outbox_message WHERE coalesce(sent_at, dead_at) < yb_now() - make_interval(days => 30)"
    )
    return cur.rowcount
