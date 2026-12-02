"""Deposit codes (yapchain-first §4.3, DEP-5; auth SEC-DC1–DC5): random, rotatable, never derived from identity, and
stored **sealed** (SEC-DC2, M1.5 decision DEC-3, contracts §5.4).

A code is 10 random bytes in RFC 4648 base32 without padding: 16 characters ``A–Z2–7``. One active code per member
(partial unique index); a rotated code stays attributable to the same member for 30 days after its revocation (DEP-5).

Storage (revision 0008 h): every row this module writes holds only ``code_hmac`` (the lookup value), the AES-GCM
``code_ciphertext`` bound to the row id and the ``key_version`` of ``k_deposit``; the plaintext column stays ``NULL``.
The deposit ingestion matches a memo through ``code_hmac = ANY(sealer.lookup_hmacs(code))`` (every configured key
version, so a code issued before a ``k_deposit`` change keeps its 30-day grace); the owner's deposit instructions
decrypt the copy (:func:`ensure_code`). Rows written before 0008 (plaintext) are sealed in place the first time their
owner reads them, and in batches by ``sealing.seal_plaintext_codes`` (``yapbet-admin seal-deposit-codes``, I); until
then :func:`resolve` still matches them by the plaintext column, so no deposit is lost during the migration (the
fallback goes away with the ``code`` column).

The member writes the code as the transfer memo; :func:`memo_code` reads it back (SEC-DC5): ASCII, whitespace,
spaces and dashes removed (the code is shown in groups of four), case-insensitive. Codes never appear in a log line,
an exception message, an audit detail, an e-mail or a receipt; the dataclass hides the code from its ``repr``.
"""

from __future__ import annotations

import base64
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString, Protocol
from uuid import UUID, uuid7

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError
from yapbet.transfers.deposits.sealing import DepositCodeSealer

CODE_RE = re.compile(r"^[A-Z2-7]{16}$")
REVOKED_GRACE = timedelta(days=30)  # DEP-5
_SEPARATORS = re.compile(r"[ \t\r\n-]")
_COLUMNS: LiteralString = "id, user_id, code, code_hmac, code_ciphertext, key_version, created_at, revoked_at"


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True, slots=True)
class DepositCode:
    """A deposit code row. ``code`` is the plaintext only where its owner may see it (:func:`ensure_code`,
    :func:`rotate_code`) and ``None`` otherwise; it is never part of the ``repr``."""

    id: UUID
    user_id: UUID
    created_at: datetime
    revoked_at: datetime | None
    code: str | None = field(default=None, repr=False)


def generate_code() -> str:
    code = base64.b32encode(secrets.token_bytes(10)).decode("ascii")
    assert CODE_RE.fullmatch(code)
    return code


def memo_code(memo: bytes) -> str | None:
    """The deposit code a memo carries, or None (not ASCII, wrong length or alphabet after normalisation)."""
    try:
        text = memo.decode("ascii")
    except UnicodeDecodeError:
        return None
    text = _SEPARATORS.sub("", text).upper()
    return text if CODE_RE.fullmatch(text) else None


def _require(sealer: DepositCodeSealer | None) -> DepositCodeSealer:
    if sealer is None:
        raise InternalError("k_deposit is not configured (YAPBET_DEPOSIT_CODE_KEY_FILE): deposit codes are sealed")
    return sealer


def _row(r: tuple[Any, ...], sealer: DepositCodeSealer | None = None) -> DepositCode:
    cid = UUID(str(r[0]))
    plain: str | None = None
    if sealer is not None and r[3] is not None:
        plain = sealer.unseal(cid, bytes(r[4]), int(r[5]))
    return DepositCode(cid, UUID(str(r[1])), r[6], r[7], plain)


def _seal_in_place(tx: Tx, sealer: DepositCodeSealer, r: tuple[Any, ...]) -> tuple[Any, ...]:
    """A pre-0008 row (plaintext only): seal it, then clear the plaintext (``deposit_code_seal_guard`` order)."""
    cid, plain = UUID(str(r[0])), str(r[2])
    sealed = sealer.seal(cid, plain)
    tx.execute(
        "UPDATE deposit_code SET code_hmac = %s, code_ciphertext = %s, key_version = %s WHERE id = %s",
        (sealed.code_hmac, sealed.code_ciphertext, sealed.key_version, cid),
    )
    row = tx.execute(f"UPDATE deposit_code SET code = NULL WHERE id = %s RETURNING {_COLUMNS}", (cid,)).fetchone()
    assert row is not None
    return tuple(row)


def active_code(db: Executor, user_id: UUID) -> DepositCode | None:
    """The member's active code row (without the plaintext)."""
    r = db.execute(f"SELECT {_COLUMNS} FROM deposit_code WHERE user_id = %s AND revoked_at IS NULL", (user_id,))
    row = r.fetchone()
    return None if row is None else _row(row)


def _insert(tx: Tx, user_id: UUID, sealer: DepositCodeSealer) -> DepositCode:
    for _ in range(5):  # a collision of 80 random bits is not expected; retry anyway
        cid, code = uuid7(), generate_code()
        sealed = sealer.seal(cid, code)
        r = tx.execute(
            f"""INSERT INTO deposit_code (id, user_id, code, code_hmac, code_ciphertext, key_version)
                VALUES (%s, %s, NULL, %s, %s, %s) ON CONFLICT (code_hmac) DO NOTHING RETURNING {_COLUMNS}""",
            (cid, user_id, sealed.code_hmac, sealed.code_ciphertext, sealed.key_version),
        ).fetchone()
        if r is not None:
            return DepositCode(cid, user_id, r[6], r[7], code)
    raise InternalError("could not allocate a unique deposit code")


def _lock_user_codes(tx: Tx, user_id: UUID) -> tuple[Any, ...] | None:
    r = tx.lock(
        LockLevel.ITEM,
        f"SELECT {_COLUMNS} FROM deposit_code WHERE user_id = %s AND revoked_at IS NULL FOR UPDATE",
        (user_id,),
        key=f"deposit_code:{user_id}",
    ).fetchone()
    return None if r is None else tuple(r)


def ensure_code(tx: Tx, user_id: UUID, *, sealer: DepositCodeSealer | None) -> DepositCode:
    """The member's active code with its plaintext (for its owner only), created sealed if there is none; a
    pre-0008 plaintext row is sealed in place first."""
    s = _require(sealer)
    current = _lock_user_codes(tx, user_id)
    if current is None:
        return _insert(tx, user_id, s)
    if current[3] is None:
        current = _seal_in_place(tx, s, current)
    return _row(current, s)


def rotate_code(tx: Tx, user_id: UUID, *, sealer: DepositCodeSealer | None) -> DepositCode:
    """Revoke the active code (still attributed for 30 days, DEP-5) and issue a new sealed one."""
    s = _require(sealer)
    current = _lock_user_codes(tx, user_id)
    if current is not None:
        if current[3] is None:  # never leave a revoked plaintext row behind
            current = _seal_in_place(tx, s, current)
        tx.execute("UPDATE deposit_code SET revoked_at = yb_now() WHERE id = %s", (current[0],))
    return _insert(tx, user_id, s)


def revoke_code(tx: Tx, user_id: UUID) -> None:
    """Revoke without a successor (grace period of an account deletion, DEP-6)."""
    current = _lock_user_codes(tx, user_id)
    if current is not None:
        tx.execute("UPDATE deposit_code SET revoked_at = yb_now() WHERE id = %s", (current[0],))


def find_by_memo(db: Executor, memo: bytes, *, sealer: DepositCodeSealer | None) -> DepositCode | None:
    """The code row a memo names, whatever its age (no plaintext): by ``code_hmac`` under every configured key
    version, or — a not yet sealed pre-0008 row — by its plaintext (migration window)."""
    code = memo_code(memo)
    if code is None:
        return None
    hmacs = [] if sealer is None else sealer.lookup_hmacs(code)
    r = db.execute(
        f"""SELECT {_COLUMNS} FROM deposit_code
             WHERE code_hmac = ANY(%s::bytea[]) OR (code_hmac IS NULL AND code = %s)
             ORDER BY code_hmac IS NULL LIMIT 1""",
        (hmacs, code),
    ).fetchone()
    return None if r is None else _row(r)


def valid_at(found: DepositCode, at: datetime) -> bool:
    """DEP-5: issued by ``at`` and active then, or revoked less than 30 days before ``at``."""
    if found.created_at > at:
        return False  # not issued yet when the transfer was observed
    return found.revoked_at is None or found.revoked_at > at - REVOKED_GRACE


def resolve(db: Executor, memo: bytes, *, at: datetime, sealer: DepositCodeSealer | None) -> DepositCode | None:
    """The code a memo names if it is active at ``at`` or was revoked less than 30 days before ``at`` (DEP-5)."""
    found = find_by_memo(db, memo, sealer=sealer)
    return found if found is not None and valid_at(found, at) else None
