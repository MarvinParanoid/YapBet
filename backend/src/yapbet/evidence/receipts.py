"""Member receipts and the published verification material (canonical formats §3.7, §5.3, §6.6; M1.3 contracts §5.4)
— the writer of ``receipt``.

* :func:`issue` — a ``yapbet.receipt/1`` record (``PREDICTION`` or ``CHALLENGE``) signed with the application
  log-signing key (``LogSigner.envelope``; never a YapChain key) and stored as the server copy (JCS bytes, key id,
  signature) under ``UNIQUE (user_id, receipt_type, source_id)`` — a retried action never issues a second receipt.
* :func:`fetch` — the caller's own receipt with the signed head its record names (C6 "with every receipt").
* :func:`list_for_user` — the caller's own receipts, newest first, keyset-paged (``listMyReceipts``; M1.6 stream B,
  granted exception).
* :func:`signed_head` — the stored head envelope of one log index.
* :func:`key_set` — the signed ``yapbet.key-set/1`` of the registered keys (``getVerificationKeys``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from yapbet_canonical import build_record, canonicalize, parse_canonical_value

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.evidence.log import Executor, format_timestamp
from yapbet.evidence.log_signing import LogSigner


def issue(
    tx: Tx,
    signer: LogSigner,
    *,
    community_id: UUID,
    user_id: UUID,
    source_id: UUID,
    record: dict[str, Any],
    created_at: datetime,
) -> dict[str, Any]:
    """Sign and store a receipt; returns the envelope ``{record, key_id, signature}``. The record must already be
    a valid ``yapbet.receipt/1`` (built with ``yapbet_canonical.build_record``)."""
    rec = build_record("yapbet.receipt/1", **{k: v for k, v in record.items() if k != "schema"})
    envelope = signer.envelope(rec)
    tx.execute(
        """INSERT INTO receipt (id, community_id, user_id, receipt_type, source_id, body, key_id, signature, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            UUID(rec["receipt_id"]),
            community_id,
            user_id,
            rec["kind"],
            source_id,
            canonicalize(rec),
            signer.key_id,
            bytes.fromhex(envelope["signature"]),
            created_at,
        ),
    )
    return envelope


def signed_head(db: Executor, community_id: UUID, index: int) -> dict[str, Any]:
    """The ``SignedHead`` object (OpenAPI) of ``index``: the envelope plus its convenience copies."""
    row = db.execute(
        """SELECT entry_hash, key_id, signature, signed_at FROM signed_head
            WHERE community_id = %s AND idx = %s ORDER BY signed_at DESC LIMIT 1""",
        (community_id, index),
    ).fetchone()
    if row is None:
        raise InternalError(f"log entry {community_id}/{index} has no signed head")
    stamp = format_timestamp(row[3])
    record = {
        "schema": "yapbet.head/1",
        "community_id": str(community_id),
        "index": str(index),
        "entry_hash": bytes(row[0]).hex(),
        "signed_at": stamp,
    }
    return {
        "community_id": str(community_id),
        "index": index,
        "entry_hash": record["entry_hash"],
        "signed_at": stamp,
        "record": record,
        "key_id": str(row[1]),
        "signature": bytes(row[2]).hex(),
    }


def fetch(db: Executor, receipt_id: UUID, user_id: UUID) -> dict[str, Any] | None:
    """The ``Receipt`` object (OpenAPI) of ``user_id``'s own receipt, or ``None`` (unknown or someone else's)."""
    row = db.execute(
        """SELECT community_id, receipt_type, body, key_id, signature, created_at FROM receipt
            WHERE id = %s AND user_id = %s""",
        (receipt_id, user_id),
    ).fetchone()
    if row is None:
        return None
    return _receipt(db, receipt_id, row)


def list_for_user(
    db: Executor,
    user_id: UUID,
    *,
    community_id: UUID | None,
    item_type: str | None,
    item_id: UUID | None,
    limit: int,
    after: list[str] | None,
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """``listMyReceipts``: ``user_id``'s own receipts only (never another member's), newest first, keyset
    ``(created_at, id)`` descending; optional community and item filters (``MARKET``/``CHALLENGE`` id, read from the
    signed record)."""
    a_t, a_id = (after[0], after[1]) if after else (None, None)
    item = None if item_id is None else str(item_id)
    rows = db.execute(
        """SELECT id, community_id, receipt_type, body, key_id, signature, created_at FROM receipt
            WHERE user_id = %s
              AND (%s::uuid IS NULL OR community_id = %s::uuid)
              AND (%s::text IS NULL OR (convert_from(body, 'UTF8')::jsonb ->> 'item_type' = %s
                                        AND convert_from(body, 'UTF8')::jsonb ->> 'item_id' = %s::text))
              AND (%s::timestamptz IS NULL OR (created_at, id) < (%s::timestamptz, %s::uuid))
            ORDER BY created_at DESC, id DESC LIMIT %s""",
        (user_id, community_id, community_id, item, item_type, item, a_t, a_t, a_id, limit + 1),
    ).fetchall()
    page = rows[:limit]
    out = [_receipt(db, UUID(str(r[0])), r[1:]) for r in page]
    nxt = [page[-1][6].isoformat(), str(page[-1][0])] if len(rows) > limit else None
    return out, nxt


def _receipt(db: Executor, receipt_id: UUID, row: Any) -> dict[str, Any]:
    community_id = UUID(str(row[0]))
    record = parse_canonical_value(bytes(row[2]))
    assert isinstance(record, dict)
    head = record["head"]
    assert isinstance(head, dict)
    return {
        "receipt_id": str(receipt_id),
        "community_id": str(community_id),
        "kind": str(row[1]),
        "subject": {"type": record["item_type"], "id": record["item_id"]},
        "issued_at": record["issued_at"],
        "record": record,
        "signature": bytes(row[4]).hex(),
        "key_id": str(row[3]),
        "head": signed_head(db, community_id, int(str(head["index"]))),
    }


def key_set(db: Executor, signer: LogSigner, *, operator_id: str, issued_at: datetime) -> dict[str, Any]:
    """The signed key set (canonical formats §3.7): every registered key activated by ``issued_at``, oldest first,
    signed by the loaded key (the only key in M1.3; rotation is deferred)."""
    rows = db.execute(
        """SELECT key_id, algorithm, public_key, purpose, activated_at, retired_at, compromised_since, introduced_by
             FROM signing_key WHERE activated_at <= %s ORDER BY activated_at, key_id""",
        (issued_at,),
    ).fetchall()
    keys = []
    for kid, alg, pub, purpose, activated, retired, compromised, introduced in rows:
        status = "COMPROMISED" if compromised is not None else "RETIRED" if retired is not None else "ACTIVE"
        keys.append(
            {
                "key_id": str(kid),
                "algorithm": str(alg),
                "public_key": bytes(pub).hex(),
                "purpose": str(purpose),
                "status": status,
                "activated_at": format_timestamp(activated),
                "retired_at": None if retired is None else format_timestamp(retired),
                "compromised_since": None if compromised is None else format_timestamp(compromised),
                "introduced_by": None if introduced is None else bytes(introduced).hex(),
            }
        )
    if signer.key_id not in {k["key_id"] for k in keys}:
        raise InternalError("the loaded log-signing key is not registered (yapbet-admin register-log-key)")
    record = build_record("yapbet.key-set/1", operator_id=operator_id, issued_at=format_timestamp(issued_at), keys=keys)
    return signer.envelope(record)
