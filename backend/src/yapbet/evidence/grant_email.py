"""Grant e-mail exclusion identifiers (SEC-GR1, D56, D57, **D75**; revisions 0008 g and 0009 f) — **shared M1.6
primitive, frozen** (M1.6 integration contracts §5.6). Mechanics only; the eligibility policy that uses them is the
integrator's carry-over 5 work (contracts §7).

Two kinds of identifier, both ``evidence.ids.grant_email_hash`` (a ``k_member``-keyed HMAC of the normalised address;
no address is ever stored):

* **GRANTED** — ``grant_email_exclusion`` (primary key ``email_hash``): an address used by an account whose welcome
  grant was credited. The primary key is the database uniqueness of a granted identifier, so the first successful
  issuance wins and a competing credit fails as a whole (:func:`record_granted` raises, the transaction rolls back);
* **PROVISIONAL** — ``grant_email_provisional`` (``(user_id, email_hash)``): an address an account used before its
  grant was credited. It never excludes another account and never blocks its own; at the account's credit it is
  checked against the GRANTED identifiers and promoted (:func:`record_granted`) in the crediting transaction.

Deterministic lock order (D75): a crediting transaction calls :func:`lock` with every identifier of the account (its
provisional ones and its current address) **before** reading them for the decision — transaction advisory locks in
ascending hash order at ``LockLevel.GRANT_EMAIL`` (after the memberships, before the ledger accounts, state machines
§8.1). Two transactions that share an identifier therefore serialise on it and never deadlock.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError
from yapbet.evidence.log import Executor

LOCK_CLASS = 0x59424745  # "YBGE": the first key of the two-key advisory lock (pg_advisory_xact_lock(int4, int4))


class GrantedElsewhereError(InternalError):
    """A GRANTED identifier already belongs to another account: the crediting transaction must roll back (D75; the
    caller should have refused ``NOT_ELIGIBLE`` after :func:`lock` and :func:`granted_to_others`)."""


def lock(tx: Tx, hashes: Iterable[bytes]) -> list[bytes]:
    """Transaction advisory locks on ``hashes`` in ascending order; returns the sorted, de-duplicated list."""
    ordered = sorted(set(hashes))
    for h in ordered:
        if len(h) != 32:
            raise InternalError("a grant e-mail hash is 32 bytes")
        tx.lock(
            LockLevel.GRANT_EMAIL,
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (LOCK_CLASS, int.from_bytes(h[:4], "big", signed=True)),
            key=h.hex(),
        )
    return ordered


def provisional_hashes(db: Executor, user_id: UUID) -> list[bytes]:
    """The account's PROVISIONAL identifiers, ascending."""
    rows = db.execute(
        "SELECT email_hash FROM grant_email_provisional WHERE user_id = %s ORDER BY email_hash", (user_id,)
    ).fetchall()
    return [bytes(r[0]) for r in rows]


def granted_to_others(db: Executor, user_id: UUID, hashes: Iterable[bytes]) -> list[bytes]:
    """Those of ``hashes`` that are GRANTED to another account (call after :func:`lock`)."""
    wanted = sorted(set(hashes))
    if not wanted:
        return []
    rows = db.execute(
        """SELECT email_hash FROM grant_email_exclusion WHERE email_hash = ANY(%s) AND user_id <> %s
            ORDER BY email_hash""",
        (wanted, user_id),
    ).fetchall()
    return [bytes(r[0]) for r in rows]


def record_provisional(tx: Tx, user_id: UUID, email_hash: bytes) -> None:
    """A PROVISIONAL identifier of ``user_id`` (idempotent)."""
    tx.execute(
        """INSERT INTO grant_email_provisional (email_hash, user_id) VALUES (%s, %s)
           ON CONFLICT (user_id, email_hash) DO NOTHING""",
        (email_hash, user_id),
    )


def record_granted(tx: Tx, user_id: UUID, email_hash: bytes) -> None:
    """A GRANTED identifier of ``user_id`` (idempotent for the same account); :class:`GrantedElsewhereError` if another
    account holds it (the first issuance won)."""
    tx.execute(
        "INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (%s, %s) ON CONFLICT (email_hash) DO NOTHING",
        (email_hash, user_id),
    )
    row = tx.execute("SELECT user_id FROM grant_email_exclusion WHERE email_hash = %s", (email_hash,)).fetchone()
    if row is None or UUID(str(row[0])) != user_id:
        raise GrantedElsewhereError("a granted e-mail identifier belongs to another account")
