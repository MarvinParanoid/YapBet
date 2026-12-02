"""Transactions and the fixed lock order (state machines §8.1, database-design.md §6–§7).

Every API state change and every job item is one ``READ COMMITTED`` transaction (``transaction()``). Row locks are
taken through ``Tx.lock()``, which records the lock *level* of every acquisition and rejects an acquisition out of
the fixed order — in development and test as an ``AssertionError`` (``LockOrderViolation``); in production the
violation is logged as an error and the statement still runs, so a missed path degrades to a possible deadlock
(retried once, then ``503``) rather than to an outage.

Levels (ascending; a transaction may only move forward):

==  ======================  =====================================================================================
5   ``IDEMPOTENCY_CLAIM``   transaction-scoped advisory lock on ``(principal, Idempotency-Key)``: serialises the
                            requests of one key only (api.md §5 ID-6). No other path takes it, so it cannot
                            close a cycle; it is taken first because the replay check precedes every domain check
                            (api.md §3.2).
10  ``RATE_COUNTER``        rate-limit counter upserts (step 0)
20  ``COMMUNITY``           one ``community`` row (step 1)
30  ``ITEM``                one ``market`` or ``challenge`` row (step 2); never two items in one transaction. The
                            wallet rows ``withdrawal`` and ``deposit`` are items too (M1.2 contract §7): one per
                            transaction, never together with a market or challenge
35  ``OBLIGATION``          the ``chain_obligation`` row of that withdrawal or deposit (M1.2): the lock of record
                            shared with the gateway (``gateway_lock_obligation``)
40  ``MEMBERSHIP``          ``membership`` rows, ascending ``user_id`` (step 3)
45  ``GRANT_EMAIL``         M1.6 (D75): transaction advisory locks on grant e-mail exclusion hashes, ascending
                            (``evidence.grant_email.lock``), between the memberships and the ledger accounts
50  ``LEDGER_ACCOUNTS``     one ``ledger_lock_accounts(ids)`` call, ascending ``id`` (step 4)
60  ``LOG_HEAD``            the community-log head (step 5)
65  ``AUDIT_CHAIN``         the audit chain head (append to ``audit_event``; not in §8.1 — a global serialisation
                            point, therefore after every domain lock)
70  ``IDEMPOTENCY_RECORD``  the ``idempotency_record`` insert (step 6, last)
==  ======================  =====================================================================================

Within a level, repeated acquisitions must use strictly ascending keys (levels that allow several rows) or are
rejected (single-row levels); re-acquiring the lock just taken (same level and key) is a no-op.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, LiteralString
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool

from yapbet.logging import log_event

logger = logging.getLogger(__name__)


class LockLevel(IntEnum):
    IDEMPOTENCY_CLAIM = 5
    RATE_COUNTER = 10
    COMMUNITY = 20
    ITEM = 30
    OBLIGATION = 35
    MEMBERSHIP = 40
    GRANT_EMAIL = 45  # M1.6 (D75): advisory locks on grant e-mail exclusion hashes, ascending (evidence.grant_email)
    LEDGER_ACCOUNTS = 50
    LOG_HEAD = 60
    AUDIT_CHAIN = 65
    IDEMPOTENCY_RECORD = 70


# Levels that may be acquired several times in one transaction (with strictly ascending keys).
MULTI_ROW_LEVELS = frozenset({LockLevel.RATE_COUNTER, LockLevel.MEMBERSHIP, LockLevel.GRANT_EMAIL})


class LockOrderViolation(AssertionError):  # noqa: N818 - an assertion about code, named like one
    """A lock was requested out of the fixed order of state machines §8.1."""


@dataclass
class LockTracker:
    strict: bool
    acquired: list[tuple[LockLevel, str]] = field(default_factory=list)

    def check(self, level: LockLevel, key: str) -> None:
        problem: str | None = None
        if self.acquired:
            last_level, last_key = self.acquired[-1]
            if level < last_level:
                problem = f"{level.name} requested after {last_level.name}"
            elif level == last_level and key == last_key:
                return  # the same lock again (re-entrant): nothing new is acquired
            elif level == last_level:
                if level not in MULTI_ROW_LEVELS:
                    problem = f"{level.name} may be acquired only once per transaction"
                elif key <= last_key:
                    problem = f"{level.name} keys must be strictly ascending ({key!r} after {last_key!r})"
        if problem is not None:
            if self.strict:
                raise LockOrderViolation(problem)
            log_event(logger, logging.ERROR, "lock_order.violation", code=level.name)
        self.acquired.append((level, key))


class Tx:
    """One open transaction on one connection, with lock-order bookkeeping."""

    def __init__(self, conn: Connection[TupleRow], tracker: LockTracker) -> None:
        self.conn = conn
        self.locks = tracker
        # accounts locked by yapbet.ledger.posting.lock_accounts (one ledger_lock_accounts call per transaction)
        self.ledger_locked: frozenset[UUID] = frozenset()

    def execute(self, query: LiteralString, params: Sequence[Any] | dict[str, Any] | None = None) -> Cursor[TupleRow]:
        return self.conn.execute(query, params)

    def lock(
        self,
        level: LockLevel,
        query: LiteralString,
        params: Sequence[Any] | dict[str, Any] | None = None,
        *,
        key: str = "",
    ) -> Cursor[TupleRow]:
        """Run a locking statement (``SELECT … FOR UPDATE``, an upsert, an advisory lock) at ``level``."""
        self.locks.check(level, key)
        return self.conn.execute(query, params)

    def mark(self, level: LockLevel, key: str = "") -> None:
        """Record a lock taken implicitly by the next statement (e.g. a unique-index wait on insert)."""
        self.locks.check(level, key)

    def now(self) -> Any:
        """The database clock ``yb_now()`` (TIME-1). Call it after the item lock."""
        row = self.conn.execute("SELECT yb_now()").fetchone()
        assert row is not None
        return row[0]


@contextmanager
def transaction(pool: ConnectionPool, *, strict_lock_order: bool) -> Iterator[Tx]:
    """A ``READ COMMITTED`` transaction; commits on normal exit, rolls back on any exception."""
    with pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        yield Tx(conn, LockTracker(strict=strict_lock_order))
