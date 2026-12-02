"""The request context of audit events (SEC-AL1: ``request_id``, ``ip_hash``, ``user_agent_summary``; M1.5 gap K3,
integration change request CR-C5) as a neutral, request-scoped binding.

Streams B (communities) and C (wallet) must not import ``identity`` (independent layers), where the monthly IP-hash
key lives (``identity.ip_hashing``, SEC-AL3). So the API binds, per request, an object with
``audit(tx) -> {request_id, ip_hash, user_agent_summary}`` (``identity.ip_hashing.RequestContext``: the request id,
the client IP behind the trusted proxies — only ever hashed — and the coarse device label) and :func:`events.append`
uses it for every event appended while that request runs **unless the caller passes its own context** (stream A
passes it explicitly). The worker, the CLI and tests outside a request bind nothing: their events carry no request
context, as before.

``ContextVar`` semantics: the binding is visible to the endpoint's thread-pool work (Starlette copies the context)
and to nothing else; it is reset when the request ends.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any, Protocol

from yapbet.db.tx import Tx


class AuditContext(Protocol):
    def audit(self, tx: Tx) -> dict[str, Any]:
        """Keyword arguments ``request_id``, ``ip_hash``, ``user_agent_summary`` of ``audit.append``."""
        ...


_bound: ContextVar[AuditContext | None] = ContextVar("yapbet_audit_context", default=None)


def bind(ctx: AuditContext | None) -> Token[AuditContext | None]:
    return _bound.set(ctx)


def reset(token: Token[AuditContext | None]) -> None:
    _bound.reset(token)


def bound() -> AuditContext | None:
    return _bound.get()
