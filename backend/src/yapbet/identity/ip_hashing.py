"""Monthly IP-hash keys and the request context of audit events and sessions (SEC-AL1, SEC-AL3; privacy §5 row 8;
M1.5 contracts §7 "the monthly ``ip_hash`` helper").

* ``ip_hash = HMAC-SHA-256(k_ip, ip)[:16]`` where ``k_ip`` is a random 256-bit key of the current UTC calendar month,
  kept only in ``ip_hash_key`` (created on first use by :func:`current_key`, concurrently safe through
  ``ON CONFLICT DO NOTHING``).
* :func:`destroy_expired` (retention, maintenance role) sets ``key = NULL`` for every month older than the previous
  one: a key lives for at most two months, after which nobody — including the operator — can recompute or
  brute-force the hashes made with it.
* :class:`RequestContext` carries ``request_id``, the client IP (resolved behind the trusted proxies by
  ``api.client_ip``; never stored) and the coarse device label; :meth:`RequestContext.audit` gives the keyword
  arguments of ``audit.append``.

The rate-limit IP digest (``platform.limits.ip_digest``, ``k_session``) is a different, non-rotating key: counters
live 48 h only.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection

from yapbet.db.tx import Tx


def current_key(tx: Tx) -> bytes:
    """The key of the current UTC month (created on first use)."""
    tx.execute(
        """INSERT INTO ip_hash_key (month, key, created_at)
           VALUES (date_trunc('month', yb_now() AT TIME ZONE 'UTC')::date, %s, yb_now())
           ON CONFLICT (month) DO NOTHING""",
        (secrets.token_bytes(32),),
    )
    row = tx.execute(
        "SELECT key FROM ip_hash_key WHERE month = date_trunc('month', yb_now() AT TIME ZONE 'UTC')::date"
    ).fetchone()
    if row is None or row[0] is None:
        raise RuntimeError("the IP-hash key of the current month is missing or destroyed")
    return bytes(row[0])


def ip_hash(tx: Tx, ip: str | None) -> bytes | None:
    """SEC-AL3: the 128-bit keyed hash of ``ip`` under this month's key (``None`` without an address)."""
    if not ip:
        return None
    return hmac.new(current_key(tx), ip.encode("utf-8"), hashlib.sha256).digest()[:16]


def destroy_expired(conn: Connection[Any]) -> int:
    """Retention (maintenance role): destroy every key older than the previous month; returns the count."""
    cur = conn.execute(
        """UPDATE ip_hash_key SET key = NULL, destroyed_at = yb_now()
             WHERE key IS NOT NULL
               AND month < (date_trunc('month', yb_now() AT TIME ZONE 'UTC') - interval '1 month')::date"""
    )
    return cur.rowcount


@dataclass(frozen=True, slots=True)
class RequestContext:
    """Who/where a request came from, as far as the audit log and the session list may know it."""

    request_id: UUID | None = None
    ip: str | None = None
    user_agent_summary: str | None = None

    def ip_hash(self, tx: Tx) -> bytes | None:
        return ip_hash(tx, self.ip)

    def audit(self, tx: Tx) -> dict[str, Any]:
        """Keyword arguments for ``audit.append`` (SEC-AL1 request context)."""
        return {
            "request_id": self.request_id,
            "ip_hash": self.ip_hash(tx),
            "user_agent_summary": self.user_agent_summary,
        }


NO_CONTEXT = RequestContext()
