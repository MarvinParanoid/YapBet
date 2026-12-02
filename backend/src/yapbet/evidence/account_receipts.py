"""Account receipts (canonical formats §5.11) — the shared primitive and the only writer of ``account_receipt``
(M1.5 foundation; revision 0008 a; closes gap G-5).

YAP entering or leaving a member's balance yields a signed receipt for that user only: ``yapbet.deposit-receipt/1``
(deposit ``CREDITED``), ``yapbet.grant-receipt/1`` (welcome grant credited) and ``yapbet.withdrawal-receipt/1`` (at
``REQUESTED``, ``FINAL`` and ``REJECTED``). The record names the user by ``account`` (canonical formats §3.2,
``HMAC(k_member, "yapbet/v1/acct" ‖ uuid16(user_id))``), never by user id, e-mail or address of another member, and
is signed with the **application log-signing key** (``LogSigner.envelope``; never a YapChain key). Encoding, hashing
and validation come from ``yapbet_canonical`` (``build_record``); the stored copy is the record's JCS bytes, the key
id and the signature.

:func:`issue` is idempotent per ``(user_id, receipt_type, source_id, stage)`` (the table's unique constraint): a
retried credit, a worker re-run or two racing transactions store one receipt and every caller gets that one back
(``created = False`` for the repeats). Call it in the transaction that makes the balance change (the credit, the
request, the final posting, the rejection), after the domain locks, so the receipt commits with the change or not at
all. Rows are never updated or deleted (ledger fact; not even by a community purge).

Callers (M1.5 contracts §5.3): B — grant receipts at a credited join or claim; C — deposit receipts at
``CREDITED`` (ingestion, staff attribution) and withdrawal receipts at ``REQUESTED``/``FINAL``/``REJECTED``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString, Protocol
from uuid import UUID, uuid7

from psycopg import Cursor
from psycopg.rows import TupleRow
from yapbet_canonical import build_record, canonicalize, derive_account, parse_canonical_value

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.evidence.log import format_timestamp
from yapbet.evidence.log_signing import LogSigner

SCHEMAS: Mapping[str, str] = {
    "DEPOSIT": "yapbet.deposit-receipt/1",
    "GRANT": "yapbet.grant-receipt/1",
    "WITHDRAWAL": "yapbet.withdrawal-receipt/1",
}
WITHDRAWAL_STAGES = frozenset({"REQUESTED", "FINAL", "REJECTED"})
_COMMON = frozenset({"schema", "operator_id", "chain_id", "account", "receipt_id", "issued_at"})


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True, slots=True)
class AccountReceipt:
    """A stored account receipt: the signed envelope ``{record, key_id, signature}`` and its identity."""

    receipt_id: UUID
    user_id: UUID
    receipt_type: str
    source_id: UUID
    stage: str
    created_at: datetime
    envelope: dict[str, Any]
    created: bool = False


def account_of(k_member: bytes | None, user_id: UUID) -> str:
    """The ``account`` id of a user (canonical formats §3.2)."""
    if k_member is None or len(k_member) != 32:
        raise InternalError("k_member is not configured (YAPBET_MEMBER_ID_KEY_FILE)")
    return derive_account(k_member, str(user_id))


def _row(r: tuple[Any, ...], *, created: bool = False) -> AccountReceipt:
    record = parse_canonical_value(bytes(r[5]))
    assert isinstance(record, dict)
    return AccountReceipt(
        receipt_id=UUID(str(r[0])),
        user_id=UUID(str(r[1])),
        receipt_type=str(r[2]),
        source_id=UUID(str(r[3])),
        stage=str(r[4]),
        created_at=r[8],
        envelope={"record": record, "key_id": str(r[6]), "signature": bytes(r[7]).hex()},
        created=created,
    )


_COLUMNS: LiteralString = "id, user_id, receipt_type, source_id, stage, body, key_id, signature, created_at"


def find(db: Executor, *, user_id: UUID, receipt_type: str, source_id: UUID, stage: str) -> AccountReceipt | None:
    r = db.execute(
        f"""SELECT {_COLUMNS} FROM account_receipt
             WHERE user_id = %s AND receipt_type = %s AND source_id = %s AND stage = %s""",
        (user_id, receipt_type, source_id, stage),
    ).fetchone()
    return None if r is None else _row(r)


def chain_id(db: Executor) -> str:
    """The configured YapChain network (``chain_network``, bootstrap): the ``chain_id`` of every account receipt."""
    r = db.execute("SELECT chain_id FROM chain_network WHERE id = 1").fetchone()
    if r is None:
        raise InternalError("chain_network is not configured; account receipts cannot be issued")
    return str(r[0])


def issue(
    tx: Tx,
    signer: LogSigner,
    *,
    k_member: bytes | None,
    operator_id: str,
    user_id: UUID,
    receipt_type: str,
    source_id: UUID,
    fields: Mapping[str, Any],
) -> AccountReceipt:
    """Sign and store the receipt of ``receipt_type`` (``DEPOSIT``, ``GRANT``, ``WITHDRAWAL``) for ``source_id``.

    ``fields`` are the schema-specific fields of canonical formats §5.11 in their canonical text forms (amounts as
    decimal strings of yip, timestamps from :func:`yapbet.evidence.log.format_timestamp`, ``stage`` for withdrawals);
    the common fields (``operator_id``, ``chain_id``, ``account``, ``receipt_id``, ``issued_at`` = ``yb_now()``) are
    added here. An invalid record raises ``yapbet_canonical.VerificationError`` (a bug: nothing is stored).
    """
    schema = SCHEMAS.get(receipt_type)
    if schema is None:
        raise InternalError(f"unknown account receipt type {receipt_type!r}")
    if _COMMON & set(fields):
        raise InternalError("account receipt fields must not set the common fields")
    if receipt_type == "WITHDRAWAL":
        stage = str(fields.get("stage"))
        if stage not in WITHDRAWAL_STAGES:
            raise InternalError("a withdrawal receipt needs stage REQUESTED, FINAL or REJECTED")
    else:
        stage = "CREDITED"
    existing = find(tx, user_id=user_id, receipt_type=receipt_type, source_id=source_id, stage=stage)
    if existing is not None:
        return existing
    receipt_id = uuid7()
    now = tx.now()
    record = build_record(
        schema,
        operator_id=operator_id,
        chain_id=chain_id(tx),
        account=account_of(k_member, user_id),
        receipt_id=str(receipt_id),
        issued_at=format_timestamp(now),
        **dict(fields),
    )
    envelope = signer.envelope(record)
    row = tx.execute(
        f"""INSERT INTO account_receipt ({_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT ON CONSTRAINT account_receipt_source_stage_uq DO NOTHING RETURNING {_COLUMNS}""",
        (
            receipt_id,
            user_id,
            receipt_type,
            source_id,
            stage,
            canonicalize(record),
            signer.key_id,
            bytes.fromhex(envelope["signature"]),
            now,
        ),
    ).fetchone()
    if row is None:  # a concurrent transaction stored it first (it committed while this one waited)
        again = find(tx, user_id=user_id, receipt_type=receipt_type, source_id=source_id, stage=stage)
        if again is None:
            raise InternalError("account receipt conflict without a stored row")
        return again
    return _row(row, created=True)


def get(db: Executor, *, user_id: UUID, receipt_id: UUID) -> AccountReceipt | None:
    """The caller's own receipt, or ``None`` (unknown or another user's: callers answer ``404`` for both)."""
    r = db.execute(f"SELECT {_COLUMNS} FROM account_receipt WHERE id = %s AND user_id = %s", (receipt_id, user_id))
    row = r.fetchone()
    return None if row is None else _row(row)


def list_for_user(
    db: Executor, *, user_id: UUID, limit: int, before: tuple[datetime, UUID] | None = None
) -> list[AccountReceipt]:
    """The user's receipts, newest first, keyset-paged on ``(created_at, id)`` (index ``account_receipt_user_idx``)."""
    if before is None:
        rows = db.execute(
            f"""SELECT {_COLUMNS} FROM account_receipt WHERE user_id = %s
                 ORDER BY created_at DESC, id DESC LIMIT %s""",
            (user_id, limit),
        ).fetchall()
    else:
        rows = db.execute(
            f"""SELECT {_COLUMNS} FROM account_receipt WHERE user_id = %s AND (created_at, id) < (%s, %s)
                 ORDER BY created_at DESC, id DESC LIMIT %s""",
            (user_id, before[0], before[1], limit),
        ).fetchall()
    return [_row(r) for r in rows]
