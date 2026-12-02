"""Test driver of the withdrawal services for out-of-process callers (``YAPBET_ENVIRONMENT=test`` only).

The chain gateway is a separate process that never imports the application (REQ-B8). Its end-to-end tests drive the
application side of a withdrawal through this driver, as a subprocess, so both sides run their real code against one
database::

    python -m yapbet.transfers.withdrawals.testing '[{"op": "request", ...}, {"op": "approve", ...}]'

prints one JSON line ``{"results": [...]}``; a service error ends the batch with ``{"error": {...}}`` (exit 3).
Configuration: the usual ``YAPBET_APP_DATABASE_URL`` / ``…_PASSWORD_FILE``; ``YAPBET_FAILPOINTS`` works as in the
other processes (for example ``withdrawal.cancel.after_obligation_lock=sleep:3`` to hold the obligation lock).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet import failpoints
from yapbet.config import ConfigError, load_settings, require
from yapbet.db.pool import open_pool
from yapbet.errors import YapbetError
from yapbet.ledger.contracts import CancelReason, ReviewDecision, TransferPurpose
from yapbet.transfers import obligations
from yapbet.transfers.withdrawals import restore, service, worker

STRICT = True  # test mode: lock-order violations are assertion errors


def _jsonable(v: Any) -> Any:
    if is_dataclass(v) and not isinstance(v, type):
        return {k: _jsonable(x) for k, x in asdict(v).items()}
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_jsonable(x) for x in v]
    if isinstance(v, UUID | datetime):
        return str(v)
    if isinstance(v, bytes):
        return v.hex()
    return v


def _u(v: Any) -> UUID | None:
    return None if v is None else UUID(str(v))


def _ops(pool: ConnectionPool) -> dict[str, Callable[[dict[str, Any]], Any]]:
    return {
        "register_address": lambda a: {
            "address_id": service.register_address(
                pool, user_id=UUID(a["user_id"]), address=a["address"], strict=STRICT
            )
        },
        "revoke_address": lambda a: service.revoke_address(
            pool, user_id=UUID(a["user_id"]), address_id=UUID(a["address_id"]), strict=STRICT
        ),
        "request": lambda a: service.request(
            pool,
            user_id=UUID(a["user_id"]),
            address_id=UUID(a["address_id"]),
            gross=int(a["gross"]),
            address_exists=bool(a["address_exists"]),
            echoed_fee=a.get("echoed_fee"),
            review_required=bool(a.get("review_required", False)),
            fee_waived=bool(a.get("fee_waived", False)),
            strict=STRICT,
        ),
        "require_review": lambda a: service.require_review(pool, UUID(a["withdrawal_id"]), strict=STRICT),
        "decide_review": lambda a: service.decide_review(
            pool,
            UUID(a["withdrawal_id"]),
            staff_user_id=UUID(a["staff_user_id"]),
            decision=ReviewDecision(a["decision"]),
            strict=STRICT,
        ),
        "approve": lambda a: service.approve(pool, UUID(a["withdrawal_id"]), strict=STRICT),
        "cancel": lambda a: service.cancel(
            pool,
            UUID(a["withdrawal_id"]),
            reason=CancelReason(a["reason"]),
            actor_user_id=_u(a.get("actor_user_id")),
            strict=STRICT,
        ),
        "get": lambda a: _get(pool, UUID(a["withdrawal_id"])),
        "finalize": lambda a: {"created": worker.finalize(pool, UUID(a["withdrawal_id"]), strict=STRICT)},
        "complete_cancellation": lambda a: {
            "released": worker.complete_cancellation(pool, UUID(a["withdrawal_id"]), strict=STRICT)
        },
        "run_once": lambda a: worker.run_once(pool, strict=STRICT, auto_approve=bool(a.get("auto_approve", False))),
        "create_reserve_transfer": lambda a: {"obligation_id": _reserve_transfer(pool, a)},
        "restore_obligations": lambda a: restore.restore_obligations(pool, a["export"], strict=STRICT),
    }


def _get(pool: ConnectionPool, withdrawal_id: UUID) -> service.Withdrawal:
    with pool.connection() as conn:
        return service.get(conn, withdrawal_id)


def _reserve_transfer(pool: ConnectionPool, a: dict[str, Any]) -> UUID:
    with service._tx(pool, STRICT) as tx:
        return obligations.create_reserve_transfer(
            tx,
            purpose=TransferPurpose(a["purpose"]),
            sender=a["sender"],
            recipient=a["recipient"],
            amount=int(a["amount"]),
            max_fee=int(a["max_fee"]),
            staff_user_id=UUID(a["staff_user_id"]),
            memo=a["memo"].encode() if a.get("memo") else obligations.EMPTY_MEMO,
        )


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        settings = load_settings()
        require(settings, "app")
    except ConfigError as exc:
        print(json.dumps({"error": {"class": "ConfigError", "detail": str(exc)}}))
        return 2
    if not settings.is_test:
        print(json.dumps({"error": {"class": "ConfigError", "detail": "test driver: YAPBET_ENVIRONMENT=test only"}}))
        return 2
    failpoints.configure(settings.failpoints, enabled=True)
    batch = json.loads(args[0] if args else sys.stdin.read())
    if isinstance(batch, dict):
        batch = [batch]
    assert settings.app_db is not None
    pool = open_pool(settings.app_db, max_size=2, statement_timeout="60s", wait=True)
    results: list[Any] = []
    try:
        ops = _ops(pool)
        for cmd in batch:
            try:
                results.append(_jsonable(ops[cmd["op"]](cmd)))
            except YapbetError as exc:
                err = {"class": type(exc).__name__, "code": exc.code, "detail": exc.detail,
                       "params": _jsonable(exc.params)}  # fmt: skip
                print(json.dumps({"results": results, "error": err}))
                return 3
    finally:
        pool.close()
    print(json.dumps({"results": results}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
