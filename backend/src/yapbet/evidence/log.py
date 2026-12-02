"""Community log append with a signed head per entry (canonical formats §6.1, §6.6; state machines §8.1 step 5).

:func:`append` runs in the caller's transaction, **after** every other domain lock (lock level ``LOG_HEAD``, before
audit and the idempotency record), and is the only writer of ``log_head``, ``log_entry`` and ``signed_head``:

1. the community's ``log_head`` row is created if missing and locked ``FOR UPDATE`` (appends serialise per community);
2. idempotency: an entry with the same ``(community_id, entry_type, source_id)`` (state machines §9.2) is returned
   unchanged (``created = False``) — a retried transition never appends twice;
3. the payload is validated against its entry type by ``yapbet_canonical`` (``build_log_item``), the header gets
   ``index = next_idx``, ``prev_hash`` (64 zeros at index 0) and ``logged_at = greatest(yb_now(), last_logged_at)``
   (non-decreasing; ``yb_now()`` is ``clock_timestamp()`` in production, the test clock in tests);
4. ``log_entry`` stores the JCS bytes of the payload; the head ``yapbet.head/1`` of the new entry is signed with the
   application log-signing key and stored in ``signed_head`` (decision CF-8: one head per entry).

Payload contents (ids, enums, integers, times, hashes — never names, user ids or free text, §6.2) are the caller's
responsibility; the library rejects anything outside the entry type's schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, LiteralString, Protocol
from uuid import UUID

from psycopg import Cursor
from psycopg.rows import TupleRow
from yapbet_canonical import ZERO_HASH, build_log_item, build_record, canonicalize, parse_canonical_value, payload_hash

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError
from yapbet.evidence.log_signing import LogSigner


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


def format_timestamp(value: datetime) -> str:
    """Canonical timestamp (canonical formats §2.1): UTC, 6 fractional digits, ``Z``."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True, slots=True)
class LogAppend:
    community_id: UUID
    index: int
    entry_hash: str  # hex
    head: dict[str, Any]  # signed envelope of yapbet.head/1 for this index
    created: bool

    @property
    def position(self) -> dict[str, str]:
        """``{index, entry_hash}`` as receipts and payloads reference an entry (canonical formats §5.3)."""
        return {"index": str(self.index), "entry_hash": self.entry_hash}


def _head_envelope(tx: Executor, community_id: UUID, index: int) -> dict[str, Any]:
    row = tx.execute(
        """SELECT entry_hash, key_id, signature, signed_at FROM signed_head
            WHERE community_id = %s AND idx = %s ORDER BY signed_at DESC LIMIT 1""",
        (community_id, index),
    ).fetchone()
    if row is None:
        raise InternalError(f"log entry {community_id}/{index} has no signed head")
    record = {
        "schema": "yapbet.head/1",
        "community_id": str(community_id),
        "index": str(index),
        "entry_hash": bytes(row[0]).hex(),
        "signed_at": format_timestamp(row[3]),
    }
    return {"record": record, "key_id": str(row[1]), "signature": bytes(row[2]).hex()}


def append(
    tx: Tx,
    signer: LogSigner,
    *,
    community_id: UUID,
    entry_type: str,
    source_id: UUID,
    payload: dict[str, Any],
) -> LogAppend:
    """Append one entry (or return the existing one for this source) and sign its head; see the module docstring."""
    key = f"log:{community_id}"
    tx.lock(LockLevel.LOG_HEAD, "INSERT INTO log_head (community_id) VALUES (%s) ON CONFLICT DO NOTHING",
            (community_id,), key=key)  # fmt: skip
    head = tx.lock(
        LockLevel.LOG_HEAD,
        """SELECT next_idx, head_hash, greatest(yb_now(), last_logged_at) FROM log_head
            WHERE community_id = %s FOR UPDATE""",
        (community_id,),
        key=key,
    ).fetchone()
    assert head is not None
    existing = tx.execute(
        "SELECT idx, entry_hash FROM log_entry WHERE community_id = %s AND entry_type = %s AND source_id = %s",
        (community_id, entry_type, source_id),
    ).fetchone()
    if existing is not None:
        idx = int(existing[0])
        return LogAppend(community_id, idx, bytes(existing[1]).hex(), _head_envelope(tx, community_id, idx), False)
    index, prev = int(head[0]), (bytes(head[1]).hex() if head[1] is not None else ZERO_HASH)
    logged_at: datetime = head[2]
    stamp = format_timestamp(logged_at)
    item, entry_hash = build_log_item(
        community_id=str(community_id), index=index, prev_hash=prev, entry_type=entry_type, logged_at=stamp,
        payload=payload,
    )  # fmt: skip
    tx.execute(
        """INSERT INTO log_entry (community_id, idx, entry_type, source_id, prev_hash, payload, entry_hash, logged_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (community_id, index, entry_type, source_id, bytes.fromhex(prev), canonicalize(item["payload"]),
         bytes.fromhex(entry_hash), logged_at),
    )  # fmt: skip
    tx.execute(
        """UPDATE log_head SET next_idx = %s, head_hash = %s, last_logged_at = %s, updated_at = clock_timestamp()
            WHERE community_id = %s""",
        (index + 1, bytes.fromhex(entry_hash), logged_at, community_id),
    )
    record = build_record(
        "yapbet.head/1", community_id=str(community_id), index=str(index), entry_hash=entry_hash, signed_at=stamp
    )
    envelope = signer.envelope(record)
    tx.execute(
        """INSERT INTO signed_head (community_id, idx, entry_hash, key_id, signature, signed_at)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (community_id, index, bytes.fromhex(entry_hash), signer.key_id, bytes.fromhex(envelope["signature"]),
         logged_at),
    )  # fmt: skip
    return LogAppend(community_id, index, entry_hash, envelope, True)


def sign_missing_head(tx: Tx, signer: LogSigner, community_id: UUID, index: int) -> dict[str, Any]:
    """Sign the head of an existing entry that has no signed head (M1.5 change request CR-B1: the gap filler of the
    daily ``signed_heads`` job, canonical formats §3.4/§6.6). Takes the log head lock (the same serialisation as
    :func:`append`), re-reads the entry and does nothing (``{}``) if a head already exists; ``signed_at`` is
    ``yb_now()``. Never re-signs an existing (possibly invalid) head: that would hide tampering."""
    key = f"log:{community_id}"
    tx.lock(LockLevel.LOG_HEAD, "SELECT 1 FROM log_head WHERE community_id = %s FOR UPDATE", (community_id,), key=key)
    row = tx.execute(
        """SELECT e.entry_hash, yb_now() FROM log_entry e
            WHERE e.community_id = %s AND e.idx = %s
              AND NOT EXISTS (SELECT 1 FROM signed_head h WHERE h.community_id = e.community_id AND h.idx = e.idx)""",
        (community_id, index),
    ).fetchone()
    if row is None:
        return {}
    entry_hash, now = bytes(row[0]).hex(), row[1]
    record = build_record("yapbet.head/1", community_id=str(community_id), index=str(index), entry_hash=entry_hash,
                          signed_at=format_timestamp(now))  # fmt: skip
    envelope = signer.envelope(record)
    tx.execute(
        """INSERT INTO signed_head (community_id, idx, entry_hash, key_id, signature, signed_at)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (community_id, index, bytes.fromhex(entry_hash), signer.key_id, bytes.fromhex(envelope["signature"]), now),
    )
    return envelope


def items(db: Executor, community_id: UUID, *, from_index: int = 0, limit: int = 100) -> list[dict[str, Any]]:
    """Log items ``{entry, payload}`` from ``from_index`` in index order, as canonical formats §6.1 publishes them
    (the header is rebuilt from the stored columns; ``payload`` is the stored JCS document)."""
    rows = db.execute(
        """SELECT idx, prev_hash, entry_type, payload, logged_at FROM log_entry
            WHERE community_id = %s AND idx >= %s ORDER BY idx LIMIT %s""",
        (community_id, from_index, limit),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for idx, prev, entry_type, payload, logged_at in rows:
        body = parse_canonical_value(bytes(payload))
        assert isinstance(body, dict)
        header = {
            "schema": "yapbet.log-entry/1",
            "community_id": str(community_id),
            "index": str(idx),
            "prev_hash": bytes(prev).hex(),
            "type": str(entry_type),
            "logged_at": format_timestamp(logged_at),
            "payload_hash": payload_hash(body).hex(),
        }
        out.append({"entry": header, "payload": body})
    return out


def latest_head(db: Executor, community_id: UUID) -> dict[str, Any] | None:
    """The signed head of the community's latest entry (``getLatestSignedHead``), or ``None`` for an empty log."""
    row = db.execute("SELECT next_idx FROM log_head WHERE community_id = %s", (community_id,)).fetchone()
    if row is None or int(row[0]) == 0:
        return None
    return _head_envelope(db, community_id, int(row[0]) - 1)
