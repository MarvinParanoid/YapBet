"""Append-only, hash-chained security audit log (``audit_event``; SEC-AL1, SEC-AL4, canonical-formats §5.10).

``entry_hash = H("YAPBET/v1/audit-entry", JCS(entry))`` where ``entry`` is the ``yapbet.audit-entry/1`` record of
the row: every SEC-AL1 column except ``entry_hash`` (``prev_hash`` included; the first entry's ``prev_hash`` is 32
zero bytes), in the canonical value profile (decimal-string ``seq``, 6-digit UTC timestamps, lower-case hex bytes,
``null`` for absent values) plus ``schema`` (canonical-formats §2.3). ``details`` must already be in the profile:
ids and enumerations as strings, no numbers (SEC-AL1 "ids and enumerations only").

Appends are serialised by a transaction-scoped advisory lock (lock level ``AUDIT_CHAIN``), so ``seq`` is gap-free
and every entry links to its predecessor. The table's triggers reject ``UPDATE``/``DELETE``/``TRUNCATE`` for every
role except retention deletes by ``yapbet_maintenance``; ``yapbet_app`` has only ``INSERT``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb
from yapbet_canonical import canonicalize_request_body, tagged_hash

from yapbet.audit import context as request_context
from yapbet.db.tx import LockLevel, Tx

TAG = "YAPBET/v1/audit-entry"
SCHEMA = "yapbet.audit-entry/1"
GENESIS = bytes(32)


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _check_profile(value: Any, path: str = "details") -> None:
    if value is None or isinstance(value, bool | str):
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            _check_profile(item, f"{path}[{i}]")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise TypeError(f"{path}: member names must be strings")
            _check_profile(v, f"{path}.{k}")
        return
    raise TypeError(f"{path}: only strings, booleans, null, arrays and objects are allowed")


def entry_record(row: dict[str, Any]) -> dict[str, Any]:
    def opt_uuid(v: Any) -> str | None:
        return None if v is None else str(v)

    def opt_hex(v: Any) -> str | None:
        return None if v is None else bytes(v).hex()

    return {
        "schema": SCHEMA,
        "seq": str(row["seq"]),
        "at": _ts(row["at"]),
        "actor_kind": row["actor_kind"],
        "actor_id": opt_uuid(row["actor_id"]),
        "action": row["action"],
        "target_type": row["target_type"],
        "target_id": opt_uuid(row["target_id"]),
        "community_id": opt_uuid(row["community_id"]),
        "request_id": opt_uuid(row["request_id"]),
        "ip_hash": opt_hex(row["ip_hash"]),
        "user_agent_summary": row["user_agent_summary"],
        "reason": row["reason"],
        "case_id": row["case_id"],
        "details": row["details"],
        "prev_hash": bytes(row["prev_hash"]).hex(),
    }


def entry_hash(row: dict[str, Any]) -> bytes:
    """``H("YAPBET/v1/audit-entry", JCS(entry))`` with ``libs/canonical``.

    JCS is the library's request-body mode, not the strict record profile: M1.1 hashed audit entries without the
    NFC check, so a free-text ``reason`` that is not NFC must keep its M1.1 hash (never silently change a stored
    hash). Both modes produce identical bytes for every value of the record profile (property-tested in the
    library), and ``append`` still refuses numbers in ``details``."""
    return tagged_hash(TAG, canonicalize_request_body(entry_record(row)))


def append(
    tx: Tx,
    *,
    actor_kind: str,
    action: str,
    actor_id: UUID | None = None,
    target_type: str | None = None,
    target_id: UUID | None = None,
    community_id: UUID | None = None,
    request_id: UUID | None = None,
    reason: str | None = None,
    case_id: str | None = None,
    details: dict[str, Any] | None = None,
    ip_hash: bytes | None = None,
    user_agent_summary: str | None = None,
) -> int:
    """Append one event in the caller's transaction; returns its ``seq``.

    M1.5 (SEC-AL1, gap K3; stream A's granted additive edit): the request context — ``request_id``, ``ip_hash``
    (128-bit HMAC under the monthly ``k_ip``, ``identity.ip_hashing``) and ``user_agent_summary`` (browser and OS
    family, ≤ 100 characters) — is recorded when the caller passes it, or else (M1.5 integration CR-C5) taken from
    the request context the API bound for this request (``audit.context``). Absent values stay ``null`` in the
    hashed record, so the hashes of existing rows are unchanged."""
    details = details or {}
    if request_id is None and ip_hash is None and user_agent_summary is None:
        bound = request_context.bound()  # M1.5 CR-C5: the API request's context unless the caller passed its own
        if bound is not None:
            kw = bound.audit(tx)
            request_id, ip_hash, user_agent_summary = kw["request_id"], kw["ip_hash"], kw["user_agent_summary"]
    if ip_hash is not None and len(ip_hash) != 16:
        raise ValueError("ip_hash is 128 bits")
    if user_agent_summary is not None:
        user_agent_summary = user_agent_summary[:100]
    _check_profile(details)
    tx.lock(LockLevel.AUDIT_CHAIN, "SELECT pg_advisory_xact_lock(hashtextextended('yapbet:audit_chain', 0))")
    last = tx.execute("SELECT seq, entry_hash FROM audit_event ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (1, GENESIS) if last is None else (int(last[0]) + 1, bytes(last[1]))
    now_row = tx.execute("SELECT yb_now()").fetchone()
    assert now_row is not None
    row: dict[str, Any] = {
        "seq": seq,
        "at": now_row[0],
        "actor_kind": actor_kind,
        "actor_id": actor_id,
        "action": action,
        "target_type": target_type,
        "target_id": target_id,
        "community_id": community_id,
        "request_id": request_id,
        "ip_hash": ip_hash,
        "user_agent_summary": user_agent_summary,
        "reason": reason,
        "case_id": case_id,
        "details": details,
        "prev_hash": prev,
    }
    digest = entry_hash(row)
    tx.execute(
        """
        INSERT INTO audit_event (seq, at, actor_kind, actor_id, action, target_type, target_id, community_id,
                                 request_id, ip_hash, user_agent_summary, reason, case_id, details, prev_hash,
                                 entry_hash)
        VALUES (%(seq)s, %(at)s, %(actor_kind)s, %(actor_id)s, %(action)s, %(target_type)s, %(target_id)s,
                %(community_id)s, %(request_id)s, %(ip_hash)s, %(user_agent_summary)s, %(reason)s, %(case_id)s,
                %(details)s, %(prev_hash)s, %(entry_hash)s)
        """,
        {**row, "details": Jsonb(details), "entry_hash": digest},
    )
    return seq


def verify(conn: Connection[Any]) -> int | None:
    """Recompute the chain in ``seq`` order; returns the first bad ``seq`` or ``None`` when the chain is intact."""
    names = [
        "seq", "at", "actor_kind", "actor_id", "action", "target_type", "target_id", "community_id", "request_id",
        "ip_hash", "user_agent_summary", "reason", "case_id", "details", "prev_hash", "entry_hash",
    ]  # fmt: skip
    prev: bytes | None = None
    expected_seq: int | None = None
    with conn.cursor() as cur:
        cur.execute(
            """SELECT seq, at, actor_kind, actor_id, action, target_type, target_id, community_id, request_id, ip_hash,
                      user_agent_summary, reason, case_id, details, prev_hash, entry_hash
                 FROM audit_event ORDER BY seq"""
        )
        for values in cur:
            row = dict(zip(names, values, strict=True))
            seq = int(row["seq"])
            if expected_seq is not None and seq != expected_seq:
                return seq
            if prev is None:
                prev = GENESIS if seq == 1 else bytes(row["prev_hash"])  # a pruned prefix starts later (SEC-AL5)
            if bytes(row["prev_hash"]) != prev or entry_hash(row) != bytes(row["entry_hash"]):
                return seq
            prev = bytes(row["entry_hash"])
            expected_seq = seq + 1
    return None
