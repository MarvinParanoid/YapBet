"""The posting primitive: accounts, account locks and idempotent postings (accounting §4.1, M1.2 contract §4).

Everything here runs **in the caller's transaction** (``yapbet.db.tx.Tx``) and commits with it. The database is the
authority on shape and balance: ``posting_check`` (deferred, at commit) enforces Σ = 0, ≥ 2 entries, the shape of
the kind, own accounts only and the facts behind the amounts; ``entry_apply`` + the ``ledger_account`` CHECKs reject
a negative balance immediately. This module adds the lock order, key idempotency and error translation:

* :func:`lock_accounts` — **one** ``ledger_lock_accounts(ids)`` call per transaction with every account the
  transaction will post to (state machines §8.1 step 4; ascending id inside the function). It returns the locked
  balances for the service's own checks (``INSUFFICIENT_BALANCE`` before the database backstop).
* :func:`post` — inserts the posting and its entries. Same key and same content → the existing posting, nothing
  written (``created = False``); same key, other content → :class:`~yapbet.errors.PostingKeyConflict`.
  It locks the accounts itself unless the transaction already locked a superset with :func:`lock_accounts`.
* :func:`create_account` / :func:`find_account` / :func:`ensure_singleton_accounts` — accounts start at 0 and are
  get-or-create by their natural key (owner column, or the kind for singletons).

Errors are raised as the taxonomy of ``yapbet.errors``. A rejection at commit (unbalanced, wrong shape, facts
differ) surfaces from the commit: wrap the transaction in ``yapbet.db.errors.translate_db_errors()``.
Shared file (contract §12): extend only by change request.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID, uuid7

from psycopg import Cursor
from psycopg import errors as pg
from psycopg.rows import TupleRow

from yapbet.db import deployment
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError, PostingInvalid, PostingKeyConflict
from yapbet.ledger.contracts import (
    ACCOUNT_OWNER_COLUMN,
    BACKED_SINGLETON_KINDS,
    SINGLETON_ACCOUNT_KINDS,
    STANDALONE_SINGLETON_KINDS,
    AccountKind,
    PostingKind,
)

BIGINT_MAX = 2**63 - 1
# Reference columns of ``posting`` a caller may set (every column except id, kind, idempotency_key, asset, t,
# created_txid). Compared on an idempotent repeat together with the kind and the entries.
REF_COLUMNS = (
    "community_id",
    "market_id",
    "challenge_id",
    "prediction_id",
    "correction_id",
    "user_id",
    "deposit_id",
    "withdrawal_id",
    "grant_id",
    "obligation_id",
    "yap_tx_id",
    "actor_user_id",
    "reason",
)


class Executor(Protocol):
    """A ``Tx`` or a psycopg connection (anything with ``execute``)."""

    def execute(self, query: Any, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True, slots=True)
class Entry:
    """One entry: credit = positive amount, debit = negative (accounting §4.2)."""

    account_id: UUID
    amount: int


@dataclass(frozen=True, slots=True)
class LockedAccount:
    id: UUID
    kind: AccountKind
    balance: int


@dataclass(frozen=True, slots=True)
class PostingResult:
    id: UUID
    created: bool  # False: the key existed with the same content (an idempotent repeat); nothing was written


# --- accounts ---------------------------------------------------------------------------------------------------


def _owner(kind: AccountKind, owner_id: UUID | None) -> tuple[str | None, UUID | None]:
    column = ACCOUNT_OWNER_COLUMN.get(kind)
    if kind in SINGLETON_ACCOUNT_KINDS:
        if owner_id is not None:
            raise PostingInvalid(f"{kind} is a singleton account; it has no owner")
        return None, None
    if owner_id is None:
        raise PostingInvalid(f"{kind} account needs its {column}")
    return column, owner_id


def find_account(db: Executor, kind: AccountKind, owner_id: UUID | None = None) -> UUID | None:
    """The account of ``kind`` (singleton) or of ``kind`` + owner (user, market, challenge or withdrawal id)."""
    kind = AccountKind(kind)
    column, owner = _owner(kind, owner_id)
    if column is None:
        row = db.execute("SELECT id FROM ledger_account WHERE kind = %s", (kind,)).fetchone()
    else:
        row = db.execute(
            f"SELECT id FROM ledger_account WHERE kind = %s AND {column} = %s",  # column from a fixed table
            (kind, owner),
        ).fetchone()
    return None if row is None else row[0]


def create_account(
    db: Executor, kind: AccountKind, owner_id: UUID | None = None, *, community_id: UUID | None = None
) -> UUID:
    """Get-or-create an account (balance 0). ``owner_id`` is the user (``MEMBER``), market (``MARKET_ESCROW``),
    challenge (``CHALLENGE_ESCROW``) or withdrawal (``PENDING_WITHDRAWAL``); escrows also need ``community_id``.

    Who creates which account: contract §3.1 (member at sign-up, pending withdrawal at the request, escrow with its
    item, singletons by :func:`ensure_singleton_accounts`)."""
    kind = AccountKind(kind)
    column, owner = _owner(kind, owner_id)
    is_escrow = kind in (AccountKind.MARKET_ESCROW, AccountKind.CHALLENGE_ESCROW)
    if is_escrow != (community_id is not None):
        raise PostingInvalid("escrow accounts, and only they, carry the community_id of their item")
    values = dict.fromkeys(ACCOUNT_OWNER_COLUMN.values())
    if column is not None:
        values[column] = owner
    with translate_db_errors():
        row = db.execute(
            """INSERT INTO ledger_account (id, kind, user_id, community_id, market_id, challenge_id, withdrawal_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
            (
                uuid7(),
                kind,
                values["user_id"],
                community_id,
                values["market_id"],
                values["challenge_id"],
                values["withdrawal_id"],
            ),
        ).fetchone()
        if row is not None:
            return UUID(str(row[0]))
        existing = find_account(db, kind, owner_id)
    if existing is None:  # a conflict on something other than the natural key
        raise InternalError(f"ledger account {kind} could not be created")
    return existing


def singleton_kinds(db: Executor, mode: deployment.Mode | None = None) -> frozenset[AccountKind]:
    """The singleton accounts of a deployment mode: the seven of a YAPCHAIN_BACKED deployment or the five of a
    STANDALONE one (no reserve, fees or suspense; with ``ISSUANCE``). ``mode`` defaults to the recorded mode; with no
    mode recorded (and none passed, as ``init-mode`` does) it raises :class:`ModeMissingError` (fail closed: a
    database without a mode is never treated as BACKED)."""
    if mode is None:
        mode = deployment.require(db).mode
    if mode is deployment.Mode.STANDALONE:
        return STANDALONE_SINGLETON_KINDS
    return BACKED_SINGLETON_KINDS


def ensure_singleton_accounts(db: Executor) -> dict[AccountKind, UUID]:
    """Create the singleton accounts of the deployment's mode if missing (idempotent); their ids by kind."""
    return {kind: create_account(db, kind) for kind in sorted(singleton_kinds(db))}


def lock_accounts(tx: Tx, account_ids: Iterable[UUID]) -> dict[UUID, LockedAccount]:
    """Lock every account the transaction posts to, in one call (lock level ``LEDGER_ACCOUNTS``).

    Calling it again with a subset of the locked accounts is a no-op that re-reads their balances; a call with a new
    account is a lock-order violation (all accounts are locked at once, §8.1 step 4)."""
    ids = sorted(set(account_ids))
    if not ids:
        raise PostingInvalid("no accounts to lock")
    with translate_db_errors():
        if tx.ledger_locked and set(ids) <= tx.ledger_locked:
            rows = tx.execute("SELECT id, kind, balance FROM ledger_account WHERE id = ANY(%s)", (ids,)).fetchall()
        else:
            rows = tx.lock(
                LockLevel.LEDGER_ACCOUNTS,
                "SELECT id, kind, balance FROM ledger_lock_accounts(%s)",
                (ids,),
                key=",".join(str(i) for i in ids),
            ).fetchall()
            tx.ledger_locked = tx.ledger_locked | frozenset(ids)
    found = {UUID(str(r[0])): LockedAccount(UUID(str(r[0])), AccountKind(r[1]), int(r[2])) for r in rows}
    missing = set(ids) - set(found)
    if missing:
        raise PostingInvalid(f"unknown ledger accounts: {sorted(str(m) for m in missing)}")
    return found


# --- postings ---------------------------------------------------------------------------------------------------


def _check_entries(entries: Sequence[Entry]) -> list[Entry]:
    if len(entries) < 2:
        raise PostingInvalid("a posting has at least two entries")
    seen: set[UUID] = set()
    for e in entries:
        if not isinstance(e.amount, int) or isinstance(e.amount, bool) or e.amount == 0:
            raise PostingInvalid("entry amounts are non-zero integers (yip)")
        if abs(e.amount) > BIGINT_MAX:
            raise PostingInvalid("entry amount does not fit BIGINT (accounting §3.5)")
        if e.account_id in seen:
            raise PostingInvalid("at most one entry per account and posting")
        seen.add(e.account_id)
    return sorted(entries, key=lambda e: e.account_id)


def _existing(tx: Tx, key: str) -> tuple[UUID, PostingKind, dict[str, Any], dict[UUID, int]] | None:
    cols = ", ".join(REF_COLUMNS)
    row = tx.execute(f"SELECT id, kind, {cols} FROM posting WHERE idempotency_key = %s", (key,)).fetchone()
    if row is None:
        return None
    pid = UUID(str(row[0]))
    refs = dict(zip(REF_COLUMNS, row[2:], strict=True))
    if refs["yap_tx_id"] is not None:
        refs["yap_tx_id"] = bytes(refs["yap_tx_id"])
    entries = {
        UUID(str(a)): int(m)
        for a, m in tx.execute("SELECT account_id, amount FROM entry WHERE posting_id = %s", (pid,)).fetchall()
    }
    return pid, PostingKind(row[1]), refs, entries


def _same_or_conflict(
    key: str,
    found: tuple[UUID, PostingKind, dict[str, Any], dict[UUID, int]],
    kind: PostingKind,
    refs: Mapping[str, Any],
    entries: Sequence[Entry],
) -> PostingResult:
    pid, found_kind, found_refs, found_entries = found
    wanted = {e.account_id: e.amount for e in entries}
    differs = [name for name in REF_COLUMNS if found_refs[name] != refs[name]]
    if found_kind != kind:
        differs.insert(0, "kind")
    if found_entries != wanted:
        differs.append("entries")
    if differs:
        raise PostingKeyConflict(
            f"posting key {key!r} exists with different content", params={"key": key, "fields": differs}
        )
    return PostingResult(pid, created=False)


def post(
    tx: Tx,
    kind: PostingKind,
    key: str,
    entries: Sequence[Entry],
    *,
    t: datetime | None = None,
    community_id: UUID | None = None,
    market_id: UUID | None = None,
    challenge_id: UUID | None = None,
    prediction_id: UUID | None = None,
    correction_id: UUID | None = None,
    user_id: UUID | None = None,
    deposit_id: UUID | None = None,
    withdrawal_id: UUID | None = None,
    grant_id: UUID | None = None,
    obligation_id: UUID | None = None,
    yap_tx_id: bytes | None = None,
    actor_user_id: UUID | None = None,
    reason: str | None = None,
) -> PostingResult:
    """Insert one posting with its entries in the caller's transaction (idempotent on ``key``).

    ``t`` defaults to ``yb_now()``. The reference columns are required or forbidden per kind by the posting CHECKs
    (contract §4.2); ``posting_check`` verifies the shape and the facts at commit."""
    kind = PostingKind(kind)
    if not key or len(key) > 300:
        raise PostingInvalid("a posting key is 1–300 characters (accounting §4.3)")
    ordered = _check_entries(entries)
    refs: dict[str, Any] = {
        "community_id": community_id,
        "market_id": market_id,
        "challenge_id": challenge_id,
        "prediction_id": prediction_id,
        "correction_id": correction_id,
        "user_id": user_id,
        "deposit_id": deposit_id,
        "withdrawal_id": withdrawal_id,
        "grant_id": grant_id,
        "obligation_id": obligation_id,
        "yap_tx_id": None if yap_tx_id is None else bytes(yap_tx_id),
        "actor_user_id": actor_user_id,
        "reason": reason,
    }
    lock_accounts(tx, (e.account_id for e in ordered))
    with translate_db_errors():
        found = _existing(tx, key)
        if found is not None:
            return _same_or_conflict(key, found, kind, refs, ordered)
        pid = uuid7()
        cols = ", ".join(REF_COLUMNS)
        marks = ", ".join(["%s"] * len(REF_COLUMNS))
        try:
            with tx.conn.transaction():  # savepoint: a concurrent insert of the same key is re-read, not fatal
                tx.execute(
                    f"""INSERT INTO posting (id, kind, idempotency_key, t, {cols})
                        VALUES (%s, %s, %s, coalesce(%s, yb_now()), {marks})""",
                    (pid, kind, key, t, *(refs[c] for c in REF_COLUMNS)),
                )
        except pg.UniqueViolation as exc:
            if exc.diag.constraint_name != "posting_idempotency_key_key":
                raise
            found = _existing(tx, key)
            if found is None:  # pragma: no cover - the conflicting row is committed by definition
                raise
            return _same_or_conflict(key, found, kind, refs, ordered)
        tx.execute(
            """INSERT INTO entry (posting_id, account_id, amount)
               SELECT %s, a, m FROM unnest(%s::uuid[], %s::bigint[]) AS x(a, m)""",
            (pid, [e.account_id for e in ordered], [e.amount for e in ordered]),
        )
    return PostingResult(pid, created=True)
