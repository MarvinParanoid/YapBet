"""Application rate limits on ``rate_counter`` (auth SEC-RL1–RL4, §6.2; M1.3 contracts §3.1, §6.6).

Fixed windows: one row per ``(key, window_start)``, incremented with ``INSERT … ON CONFLICT DO UPDATE … RETURNING
count`` in the request transaction at lock level ``RATE_COUNTER`` (keys taken in ascending order). A request that
exceeds a limit raises :class:`~yapbet.identity.refusals.RateLimited`; its transaction rolls back, so the refused
attempt is not counted and nothing else is applied (SEC-RL2). Counters that must survive a refusal of the *request*
(wrong codes) are written with :func:`add` in a transaction that commits.

Keys never contain an email address or a raw IP: ``action:<scope>:<hex of a keyed hash>`` (SEC-RL4). The IP hash
is ``HMAC(k_session, "yapbet/v1/rate-ip" ‖ ip)`` truncated to 128 bits; the monthly ``ip_hash_key`` of SEC-AL3 is
deferred in M1.3 (contracts §6.6), so these hashes are not stored anywhere else.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta

from yapbet.db.tx import LockLevel, Tx
from yapbet.identity.refusals import RateLimited

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
_IP_TAG = b"yapbet/v1/rate-ip"


@dataclass(frozen=True, slots=True)
class Limit:
    key: str
    window: timedelta
    limit: int


def ip_digest(k_session: bytes, ip: str | None) -> str:
    return hmac.new(k_session, _IP_TAG + (ip or "unknown").encode("utf-8"), hashlib.sha256).digest()[:16].hex()


def _window_start(now: datetime, window: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=now.tzinfo)
    step = int(window.total_seconds())
    return epoch + timedelta(seconds=int((now - epoch).total_seconds()) // step * step)


def _retry_after(now: datetime, start: datetime, window: timedelta) -> int:
    return int((start + window - now).total_seconds()) + 1


def consume(tx: Tx, limits: list[Limit]) -> None:
    """Count one attempt against every limit; :class:`RateLimited` (the caller's transaction rolls back) if any is
    exceeded."""
    now = tx.now()
    worst: int | None = None
    for lim in sorted(limits, key=lambda x: x.key):
        start = _window_start(now, lim.window)
        row = tx.lock(
            LockLevel.RATE_COUNTER,
            """INSERT INTO rate_counter (key, window_start, count) VALUES (%s, %s, 1)
               ON CONFLICT (key, window_start) DO UPDATE SET count = rate_counter.count + 1 RETURNING count""",
            (lim.key, start),
            key=lim.key,
        ).fetchone()
        assert row is not None
        if int(row[0]) > lim.limit:
            after = _retry_after(now, start, lim.window)
            worst = after if worst is None else max(worst, after)
    if worst is not None:
        raise RateLimited(worst)


def exceeded(tx: Tx, limits: list[Limit]) -> None:
    """Read-only check: :class:`RateLimited` if a counter already reached its limit (wrong-code limits)."""
    now = tx.now()
    for lim in limits:
        start = _window_start(now, lim.window)
        row = tx.execute(
            "SELECT count FROM rate_counter WHERE key = %s AND window_start = %s", (lim.key, start)
        ).fetchone()
        if row is not None and int(row[0]) >= lim.limit:
            raise RateLimited(_retry_after(now, start, lim.window))


def add(tx: Tx, keys: list[Limit]) -> None:
    """Count one event (a wrong code) without checking; commits with the caller's transaction."""
    now = tx.now()
    for lim in sorted(keys, key=lambda x: x.key):
        tx.lock(
            LockLevel.RATE_COUNTER,
            """INSERT INTO rate_counter (key, window_start, count) VALUES (%s, %s, 1)
               ON CONFLICT (key, window_start) DO UPDATE SET count = rate_counter.count + 1""",
            (lim.key, _window_start(now, lim.window)),
            key=lim.key,
        )
