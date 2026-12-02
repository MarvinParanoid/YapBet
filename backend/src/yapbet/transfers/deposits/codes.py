"""Deposit codes (yapchain-first §4.3, DEP-5): random, rotatable, never derived from identity.

A code is 10 random bytes in RFC 4648 base32 without padding: 16 characters ``A–Z2–7`` (DDL CHECK). One active
code per member (partial unique index); a rotated code stays attributable to the same member for 30 days after its
revocation (DEP-5). The member writes the code as the transfer memo; :func:`memo_code` reads it back from the memo
bytes: UTF-8, surrounding ASCII whitespace ignored, case-insensitive (base32 has one case). Codes are never logged
(SEC-GW8, PW-3).
"""

from __future__ import annotations

import base64
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString, Protocol
from uuid import UUID, uuid7

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.db.tx import LockLevel, Tx

CODE_RE = re.compile(r"^[A-Z2-7]{16}$")
REVOKED_GRACE = timedelta(days=30)  # DEP-5


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True, slots=True)
class DepositCode:
    id: UUID
    user_id: UUID
    code: str
    created_at: datetime
    revoked_at: datetime | None


def generate_code() -> str:
    code = base64.b32encode(secrets.token_bytes(10)).decode("ascii")
    assert CODE_RE.fullmatch(code)
    return code


def memo_code(memo: bytes) -> str | None:
    """The deposit code a memo carries, or None (not UTF-8, wrong length or alphabet)."""
    try:
        text = memo.decode("utf-8").strip(" \t\r\n")
    except UnicodeDecodeError:
        return None
    text = text.upper()
    return text if CODE_RE.fullmatch(text) else None


def _row(r: tuple[Any, ...]) -> DepositCode:
    return DepositCode(UUID(str(r[0])), UUID(str(r[1])), str(r[2]), r[3], r[4])


def active_code(db: Executor, user_id: UUID) -> DepositCode | None:
    r = db.execute(
        "SELECT id, user_id, code, created_at, revoked_at FROM deposit_code WHERE user_id = %s AND revoked_at IS NULL",
        (user_id,),
    ).fetchone()
    return None if r is None else _row(r)


def _insert(tx: Tx, user_id: UUID) -> DepositCode:
    for _ in range(5):  # a collision of 80 random bits is not expected; retry anyway
        code = generate_code()
        r = tx.execute(
            """INSERT INTO deposit_code (id, user_id, code) VALUES (%s, %s, %s) ON CONFLICT (code) DO NOTHING
               RETURNING id, user_id, code, created_at, revoked_at""",
            (uuid7(), user_id, code),
        ).fetchone()
        if r is not None:
            return _row(r)
    raise RuntimeError("could not allocate a unique deposit code")


def _lock_user_codes(tx: Tx, user_id: UUID) -> DepositCode | None:
    r = tx.lock(
        LockLevel.ITEM,
        """SELECT id, user_id, code, created_at, revoked_at FROM deposit_code
            WHERE user_id = %s AND revoked_at IS NULL FOR UPDATE""",
        (user_id,),
        key=f"deposit_code:{user_id}",
    ).fetchone()
    return None if r is None else _row(r)


def ensure_code(tx: Tx, user_id: UUID) -> DepositCode:
    """The member's active code, created if there is none (sign-up, deposit instructions)."""
    current = _lock_user_codes(tx, user_id)
    return current if current is not None else _insert(tx, user_id)


def rotate_code(tx: Tx, user_id: UUID) -> DepositCode:
    """Revoke the active code (still attributed for 30 days, DEP-5) and issue a new one."""
    current = _lock_user_codes(tx, user_id)
    if current is not None:
        tx.execute("UPDATE deposit_code SET revoked_at = clock_timestamp() WHERE id = %s", (current.id,))
    return _insert(tx, user_id)


def revoke_code(tx: Tx, user_id: UUID) -> None:
    """Revoke without a successor (grace period of an account deletion, DEP-6)."""
    current = _lock_user_codes(tx, user_id)
    if current is not None:
        tx.execute("UPDATE deposit_code SET revoked_at = clock_timestamp() WHERE id = %s", (current.id,))


def resolve(db: Executor, memo: bytes, *, at: datetime) -> DepositCode | None:
    """The code a memo names if it is active at ``at`` or was revoked less than 30 days before ``at``."""
    code = memo_code(memo)
    if code is None:
        return None
    r = db.execute(
        "SELECT id, user_id, code, created_at, revoked_at FROM deposit_code WHERE code = %s", (code,)
    ).fetchone()
    if r is None:
        return None
    found = _row(r)
    if found.created_at > at:
        return None  # not issued yet when the transfer was observed
    if found.revoked_at is not None and found.revoked_at <= at - REVOKED_GRACE:
        return None
    return found
