"""One-off administrative backfill of GRANTED grant e-mail identifiers for accounts credited before M1.6 (owner
decision 6 of the M1.6 acceptance; D75; ``yapbet-admin backfill-grant-email-exclusions``). The analysis, the exact gap
and the pre-alpha procedure: ``docs/spec/deployment-and-operations.md`` §11a.9.

**The gap.** Since M1.6 a credit records every identifier the account holds (its PROVISIONAL ones and its current
address) as GRANTED in the crediting transaction. A credit made before M1.6 recorded nothing: M1.5 wrote an identifier
only when an account with a ``welcome_grant`` row *changed* its address (the old one). The address a pre-M1.6 account
held at its credit and **still holds** is therefore not GRANTED. Today it cannot fund a second grant while the
account holds it (``app_user_email_uq`` is on ``lower(email)``, the same equivalence as the identifier) and it
becomes GRANTED at the account's next address change (``identity.address``); it would escape only if an address
were released without that path (no such path exists yet; M1.9 erasure will NULL addresses) — and a GRANTED row is
the database backstop the D75 rule relies on. This backfill closes it from the live address, the only record that
holds it (no raw historical address is retained, and none is stored here: only the ``k_member``-keyed hash).

**What is inserted.** For each account with a ``CREDITED`` grant: the hash of its current address, GRANTED to it, if
and only if the account has held that address since before its credit — the latest address change (``app_user.
security_hold_until`` − 24 h, set by every change path since revision 0008 and never cleared; cross-checked against
the ``ACCOUNT_EMAIL_CHANGED`` audit events still present) is earlier than ``credited_at``. An address acquired after
the credit was not an identifier at the credit (D75: first *successful issuance* wins), exactly as for an account
credited under M1.6; it becomes GRANTED when the account leaves it. Nothing else is written: no grant, posting,
balance, provisional row or raw address; an existing row is never changed (the table is append-only).

**What is reported, never changed.** ``conflicts``: the hash is GRANTED to another account (never overwritten);
``ambiguous``: the evidence does not establish that the address was held at the credit (a change at the same instant
as the credit, or an audit event after the credit that the hold does not show); ``unrecoverable``: a credited account
without an address (erased; nothing to hash); ``legacy_uncredited``: GRANTED rows owned by an account that was never
credited — the over-exclusions M1.5 wrote for the old address of any account with a ``welcome_grant`` row, including
temporary refusals, which D75 would treat as PROVISIONAL (deleting or converting one is an owner decision; the table
is append-only). ``changed_during_run``: an account whose address changed between the first read and the locks (its
old address was recorded by the change itself; rerun to classify it).

**Locking.** One transaction (all or nothing; a failure rolls every insert back, and a rerun is idempotent): read the
candidates, take the ``GRANT_EMAIL`` advisory locks of every current-address hash in ascending order
(``evidence.grant_email.lock``, the D75 order of claims and address changes, before any other lock of the
transaction), re-read under the locks and decide from the re-read only. A concurrent claim or address change that
shares an identifier therefore runs entirely before or after the backfill; the primary key of
``grant_email_exclusion`` remains the backstop (``INSERT … ON CONFLICT DO NOTHING`` and a re-read of the owner). A
dry run takes the same locks, writes nothing and reports what a run would insert.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.evidence import grant_email
from yapbet.evidence.ids import grant_email_hash
from yapbet.identity.address import SECURITY_HOLD

AUDIT_ACTION = "GRANT_EMAIL_EXCLUSIONS_BACKFILLED"

_CANDIDATES = """SELECT g.user_id, g.credited_at, u.email, u.security_hold_until
                   FROM welcome_grant g JOIN app_user u ON u.id = g.user_id
                  WHERE g.status = 'CREDITED'
                  ORDER BY g.user_id"""


@dataclass(slots=True)
class Report:
    dry_run: bool
    credited_accounts: int = 0
    inserted: list[str] = field(default_factory=list)
    already_present: int = 0
    changed_after_credit: int = 0
    conflicts: list[dict[str, str]] = field(default_factory=list)
    ambiguous: list[dict[str, str]] = field(default_factory=list)
    unrecoverable: list[str] = field(default_factory=list)
    changed_during_run: list[str] = field(default_factory=list)
    legacy_uncredited: list[dict[str, str]] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        """Counts and account ids only (no address, no hash)."""
        return {
            "dry_run": self.dry_run,
            "credited_accounts": self.credited_accounts,
            "inserted": len(self.inserted),
            "inserted_user_ids": self.inserted,
            "already_present": self.already_present,
            "changed_after_credit": self.changed_after_credit,
            "conflicts": len(self.conflicts),
            "conflict_details": self.conflicts,
            "ambiguous": len(self.ambiguous),
            "ambiguous_details": self.ambiguous,
            "unrecoverable": len(self.unrecoverable),
            "unrecoverable_user_ids": self.unrecoverable,
            "changed_during_run": len(self.changed_during_run),
            "changed_during_run_user_ids": self.changed_during_run,
            "legacy_uncredited": len(self.legacy_uncredited),
            "legacy_uncredited_details": self.legacy_uncredited,
        }


def _candidates(tx: Tx) -> list[tuple[UUID, datetime, str | None, datetime | None]]:
    rows = tx.execute(_CANDIDATES).fetchall()
    return [(UUID(str(r[0])), r[1], None if r[2] is None else str(r[2]), r[3]) for r in rows]


def _last_audited_changes(tx: Tx) -> dict[UUID, datetime]:
    rows = tx.execute(
        """SELECT target_id, max(at) FROM audit_event
            WHERE action = 'ACCOUNT_EMAIL_CHANGED' AND target_type = 'app_user' AND target_id IS NOT NULL
            GROUP BY target_id"""
    ).fetchall()
    return {UUID(str(r[0])): r[1] for r in rows}


def _held_since_credit(credited_at: datetime, hold_until: datetime | None, audited: datetime | None) -> str | None:
    """``None`` when the current address was held at the credit; else ``CHANGED_AFTER_CREDIT`` or an ambiguity."""
    changed_at = None if hold_until is None else hold_until - SECURITY_HOLD
    if changed_at is not None and changed_at > credited_at:
        return "CHANGED_AFTER_CREDIT"
    if changed_at is not None and changed_at == credited_at:
        return "CHANGE_AT_CREDIT_TIME"
    if audited is not None and audited >= credited_at:
        return "AUDIT_SHOWS_LATER_CHANGE"  # the hold (latest change) disagrees with the audit: do not guess
    return None


def _owner(tx: Tx, digest: bytes) -> UUID | None:
    row = tx.execute("SELECT user_id FROM grant_email_exclusion WHERE email_hash = %s", (digest,)).fetchone()
    return None if row is None else UUID(str(row[0]))


def _legacy_uncredited(tx: Tx) -> list[dict[str, str]]:
    rows = tx.execute(
        """SELECT x.user_id, x.created_at, coalesce(g.status::text, 'NO_GRANT_RECORD')
             FROM grant_email_exclusion x LEFT JOIN welcome_grant g ON g.user_id = x.user_id
            WHERE g.status IS DISTINCT FROM 'CREDITED'
            ORDER BY x.user_id, x.created_at"""
    ).fetchall()
    return [{"user_id": str(r[0]), "recorded_at": r[1].isoformat(), "grant_status": str(r[2])} for r in rows]


def backfill(tx: Tx, k_member: bytes | None, *, dry_run: bool, operator: UUID | None = None) -> Report:
    """One run in the caller's transaction (module docstring). ``operator`` is recorded in the audit event of a run
    that is not a dry run."""
    report = Report(dry_run=dry_run)
    first = _candidates(tx)
    locked = set(grant_email.lock(tx, [grant_email_hash(k_member, e) for _, _, e, _ in first if e is not None]))
    audited = _last_audited_changes(tx)
    for user_id, credited_at, email, hold_until in _candidates(tx):  # re-read under the locks
        report.credited_accounts += 1
        if email is None:
            report.unrecoverable.append(str(user_id))
            continue
        verdict = _held_since_credit(credited_at, hold_until, audited.get(user_id))
        if verdict == "CHANGED_AFTER_CREDIT":
            report.changed_after_credit += 1
            continue
        if verdict is not None:
            report.ambiguous.append({"user_id": str(user_id), "reason": verdict})
            continue
        digest = grant_email_hash(k_member, email)
        if digest not in locked:
            report.changed_during_run.append(str(user_id))
            continue
        owner = _owner(tx, digest)
        if owner == user_id:
            report.already_present += 1
        elif owner is not None:
            report.conflicts.append({"user_id": str(user_id), "granted_to_user_id": str(owner)})
        else:
            if not dry_run:
                grant_email.record_granted(tx, user_id, digest)  # PK backstop: raises if another account won
            report.inserted.append(str(user_id))
    report.legacy_uncredited = _legacy_uncredited(tx)
    if not dry_run:
        counts = {k: str(v) for k, v in report.as_json().items() if isinstance(v, int) and not isinstance(v, bool)}
        audit.append(tx, actor_kind="STAFF" if operator is not None else "SYSTEM", actor_id=operator,
                     action=AUDIT_ACTION, reason="owner decision 6 of the M1.6 acceptance", details=counts)  # fmt: skip
    return report
