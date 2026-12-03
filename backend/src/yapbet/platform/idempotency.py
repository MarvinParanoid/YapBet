"""Idempotency-Key handling for state-changing operations (api.md §5, state machines §9.1, database-design.md §9).

Flow of one request (``run_idempotent``), all in one ``READ COMMITTED`` transaction:

1. claim: ``pg_advisory_xact_lock`` on ``(principal, key)`` with ``lock_timeout = 5s``. A concurrent request with the
   same key waits here while the first one runs; if the wait exceeds 5 s → ``409 IDEMPOTENCY_IN_PROGRESS`` with
   ``Retry-After: 1`` (ID-6). The ``idempotency_record`` table of ddl.sql has no "in progress" state (its response
   columns are ``NOT NULL``), so the claim is this transaction-scoped lock instead of a placeholder row (ID-3);
2. read ``idempotency_record``: same fingerprint → the stored response, replayed (ID-4); different fingerprint →
   ``422 IDEMPOTENCY_KEY_REUSED`` (ID-5); an expired record not yet purged is deleted (ID-9);
3. run the operation (its own locks, state machines §8.1);
4. last statement: insert the record with the response (step 6 of the lock order); commit with the effect.

Only ``2xx`` results are stored; an error rolls everything back, so a retry is evaluated afresh (ID-7). A deadlock
or lock timeout inside the operation is retried once, then answered ``503 SERVICE_UNAVAILABLE``
(database-design.md §7).

Principal: M1.1 has no authentication. Keys are scoped to a principal UUID; outside production the test-only
endpoint may name it with ``X-Test-Principal``, otherwise the ``anonymous`` principal (the nil UUID) is used. The
revision that adds ``app_user`` (and the FK on ``user_id``) runs after every anonymous record has expired.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from yapbet_canonical import canonicalize_request_body

from yapbet import failpoints
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.logging import key_digest, log_event
from yapbet.platform.errors import ProblemError

logger = logging.getLogger(__name__)

ANONYMOUS_PRINCIPAL = UUID(int=0)

Handler = Callable[[Tx], tuple[int, dict[str, Any]]]


class Retained(dict[str, Any]):
    """A response body whose **stored** form differs from what is sent the first time: ``retain`` is what the generic
    ``idempotency_record`` keeps and a replay returns. For a response that carries data which must not be duplicated
    into a generic table (the identity of an operator reveal, M1.8 contracts §7.7); the caller gets the dict."""

    retain: dict[str, Any]

    def __init__(self, body: dict[str, Any], retain: dict[str, Any]) -> None:
        super().__init__(body)
        self.retain = retain


@dataclass(frozen=True)
class IdempotentResult:
    status: int
    body: dict[str, Any]
    replayed: bool


class _NotStored(Exception):  # noqa: N818 - internal control flow
    """The operation produced a non-2xx result: roll back and return it without storing."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        super().__init__(status)
        self.status = status
        self.body = body


class CommitThenRefuse(Exception):  # noqa: N818 - control flow, like _NotStored
    """Raised by a handler whose refusal must **commit** what it wrote so far (no idempotency record is stored, so a
    retry is evaluated afresh, ID-7) and then answer ``error`` — e.g. a failed passkey registration consumes its
    WebAuthn challenge (M1.5 carry-over 4): the consumption and the refusal are one atomic outcome."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


def fingerprint(
    *,
    method: str,
    route: str,
    path_params: Mapping[str, str],
    query: list[tuple[str, str]],
    if_match: str | None,
    body: Any,
) -> bytes:
    """ID-2: SHA-256 over method, route template, path parameters, sorted query, If-Match and the JCS body.

    JCS in the request-body mode of ``libs/canonical`` (integers within ±(2^53 − 1), text as sent, no NFC
    requirement): bodies are not records, and the bytes equal those of the M1.1 backend JCS module for every body
    (golden values in ``tests/test_jcs.py``), so stored fingerprints stay valid across the M1.2 migration."""
    material = {
        "method": method.upper(),
        "route": route,
        "path_params": dict(path_params),
        "query": [[k, v] for k, v in sorted(query)],
        "if_match": if_match,
        "body": body,
    }
    return hashlib.sha256(canonicalize_request_body(material)).digest()


def parse_key(raw: str | None) -> UUID:
    if raw is None or raw.strip() == "":
        raise ProblemError(400, "IDEMPOTENCY_KEY_REQUIRED", "This operation requires an Idempotency-Key header.")
    try:
        return UUID(raw.strip())
    except ValueError:
        raise ProblemError(
            400,
            "VALIDATION_FAILED",
            "Idempotency-Key must be a UUID.",
            errors=[{"pointer": "#header/Idempotency-Key", "code": "INVALID_FORMAT", "message": "not a UUID"}],
        ) from None


def _attempt(
    pool: ConnectionPool,
    *,
    principal: UUID,
    key: UUID,
    method: str,
    route: str,
    fp: bytes,
    handler: Handler,
    strict_lock_order: bool,
) -> IdempotentResult:
    with transaction(pool, strict_lock_order=strict_lock_order) as tx:
        tx.execute("SET LOCAL lock_timeout = '5s'")  # ID-6: wait at most 5 s for a request with the same key
        try:
            tx.lock(
                LockLevel.IDEMPOTENCY_CLAIM,
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"yapbet:idempotency:{principal}:{key}",),
            )
        except pg_errors.LockNotAvailable:
            raise ProblemError(
                409,
                "IDEMPOTENCY_IN_PROGRESS",
                "A request with the same Idempotency-Key is still being processed.",
                headers={"Retry-After": "1"},
            ) from None
        row = tx.execute(
            """
            SELECT fingerprint, response_status, response_body, expires_at > yb_now()
              FROM idempotency_record WHERE user_id = %s AND key = %s
            """,
            (principal, key),
        ).fetchone()
        if row is not None:
            stored_fp, status, body, live = row
            if live:
                if bytes(stored_fp) != fp:
                    raise ProblemError(
                        422,
                        "IDEMPOTENCY_KEY_REUSED",
                        "The Idempotency-Key was already used with a different request.",
                    )
                return IdempotentResult(status=int(status), body=body, replayed=True)
            tx.execute("DELETE FROM idempotency_record WHERE user_id = %s AND key = %s", (principal, key))
        try:
            status, body = handler(tx)
        except CommitThenRefuse as refusal:
            deferred: Exception | None = refusal.error
        else:
            deferred = None
        # CommitThenRefuse: leave the block normally — the transaction commits what the handler wrote, no record
        if deferred is None and not 200 <= status < 300:
            raise _NotStored(status, body)
        if deferred is None:
            failpoints.hit("idempotency.before_record")
            tx.mark(LockLevel.IDEMPOTENCY_RECORD)
            tx.execute(
                """
                INSERT INTO idempotency_record
                  (user_id, key, method, route, fingerprint, response_status, response_body, created_at, expires_at)
                SELECT %s, %s, %s, %s, %s, %s, %s, n, n + interval '24 hours' FROM (SELECT yb_now() AS n) AS now
                """,
                (
                    principal,
                    key,
                    method.upper(),
                    route,
                    fp,
                    status,
                    Jsonb(body.retain if isinstance(body, Retained) else body),
                ),
            )
            return IdempotentResult(status=status, body=body, replayed=False)
    assert deferred is not None
    raise deferred


def run_idempotent(
    pool: ConnectionPool,
    *,
    principal: UUID,
    key: UUID,
    method: str,
    route: str,
    fp: bytes,
    handler: Handler,
    strict_lock_order: bool,
) -> IdempotentResult:
    retried = False
    while True:
        try:
            result = _attempt(
                pool,
                principal=principal,
                key=key,
                method=method,
                route=route,
                fp=fp,
                handler=handler,
                strict_lock_order=strict_lock_order,
            )
        except _NotStored as not_stored:
            return IdempotentResult(status=not_stored.status, body=not_stored.body, replayed=False)
        except pg_errors.UniqueViolation as exc:
            # A record with this key committed between our read and our insert (not expected while the claim lock
            # is held; kept for safety): re-read and answer from it.
            if retried or getattr(exc.diag, "table_name", None) != "idempotency_record":
                raise
            retried = True
            continue
        except (pg_errors.DeadlockDetected, pg_errors.LockNotAvailable) as exc:
            log_event(
                logger,
                logging.WARNING,
                "idempotency.retry",
                sqlstate=exc.sqlstate,
                key_hash=key_digest(str(key)),
            )
            if retried:
                raise ProblemError(
                    503,
                    "SERVICE_UNAVAILABLE",
                    "Temporary conflict; retry with the same key.",
                    headers={"Retry-After": "1"},
                ) from None
            retried = True
            continue
        log_event(
            logger,
            logging.INFO,
            "idempotency.replayed" if result.replayed else "idempotency.stored",
            key_hash=key_digest(str(key)),
            route=route,
            status=result.status,
            replayed=result.replayed,
        )
        return result


def purge_expired(conn: Connection[Any], *, batch: int = 1000) -> int:
    """Retention (ID-9): delete records whose ``expires_at`` passed, in batches; runs as the maintenance role."""
    total = 0
    while True:
        with conn.transaction():
            cur = conn.execute(
                """
                DELETE FROM idempotency_record WHERE ctid IN (
                  SELECT ctid FROM idempotency_record WHERE expires_at <= yb_now() LIMIT %s)
                """,
                (batch,),
            )
            deleted = cur.rowcount
        total += deleted
        if deleted < batch:
            return total
