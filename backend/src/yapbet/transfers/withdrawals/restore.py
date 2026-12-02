"""Restore from backup, application side (accounting §9.6 step 2; M1.2 integration contracts §15 R).

A database restored from a backup may lack obligations that the gateway already signed: their attempts are in the
gateway's append-only journal. The restore procedure has three steps, each run by the owner of the tables it writes:

1. ``yapbet-gateway restore-export`` (gateway package, gateway role, read-only): verifies the journal (hash chain,
   identifiers recomputed from the bytes) and writes the application records of every journaled attempt the
   database lacks — the obligation terms and, for a withdrawal, the withdrawal record;
2. ``yapbet-admin restore-obligations`` (this module, **application role**): re-creates what the application owns —
   the withdrawal (with its member's ``WITHDRAWAL_REQUEST`` posting through the posting primitive, its staff review
   and its approval, replayed through the guards) and the obligation with its journaled id and terms;
3. ``yapbet-gateway reimport-journal`` (gateway package, owner role for the ``journal_reimport`` bypass): re-imports
   the intents and attempts as **potentially executable**.

Nothing here touches chain facts, intents or attempts. Every re-created row passes the same guards as a live one
(``withdrawal_transition_guard`` — a review decision is never inserted, revision 0005 — ``chain_obligation_guard``,
``posting_check``, ``withdrawal_status_check``). A record that cannot be re-created automatically (a fee waiver, a
member balance that no longer covers the request, a reviewer whose staff grant is gone, a withdrawal that moved on)
stops the restore with :class:`RestoreNeedsOwnerDecision`; signing stays stopped until the owner decides.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg_pool import ConnectionPool

from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.errors import InsufficientBalance, InternalError
from yapbet.ledger import naming
from yapbet.ledger.contracts import AccountKind, ChainOp, ObligationKind, PostingKind, TransferPurpose
from yapbet.ledger.posting import Entry, create_account, find_account, lock_accounts, post
from yapbet.transfers import obligations

EXPORT_VERSION = 1


class RestoreNeedsOwnerDecision(InternalError):  # noqa: N818 - the gateway's name for the same decision
    """A journaled obligation cannot be re-created automatically; signing stays stopped until the owner decides."""


@dataclass
class RestoreReport:
    obligations_created: list[str] = field(default_factory=list)
    withdrawals_created: list[str] = field(default_factory=list)
    withdrawals_approved: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)


def _ts(v: Any) -> datetime | None:
    return None if v is None else datetime.fromisoformat(str(v))


def _create_withdrawal(tx: Tx, w: dict[str, Any], report: RestoreReport) -> None:
    """The withdrawal as it was requested (``REQUESTED``) and the member's ``WITHDRAWAL_REQUEST`` (WD-1), unless the
    restored database still has it. Lock order: the withdrawal (new row), then the accounts."""
    wid = UUID(str(w["id"]))
    tx.mark(LockLevel.ITEM, f"withdrawal:{wid}")
    if tx.execute("SELECT 1 FROM withdrawal WHERE id = %s", (wid,)).fetchone() is not None:
        return
    if w.get("fee_waived"):
        raise RestoreNeedsOwnerDecision(f"withdrawal {wid} had a fee waiver: re-create it by an owner decision")
    user, gross = UUID(str(w["user_id"])), int(w["gross"])
    tx.execute(
        """INSERT INTO withdrawal_address (id, user_id, address, label) VALUES (%s, %s, %s, %s)
           ON CONFLICT DO NOTHING""",
        (UUID(str(w["address_id"])), user, w["address"], w.get("address_label")),
    )
    tx.execute(
        """INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, fee_waived, status,
                  requested_at, review_required)
           VALUES (%s, %s, %s, %s, %s, %s, %s, false, 'REQUESTED', %s, %s)""",
        (wid, user, UUID(str(w["address_id"])), w["address"], gross, int(w["fee_reserved"]), int(w["net"]),
         _ts(w["requested_at"]), bool(w.get("review_required"))),
    )  # fmt: skip
    member = find_account(tx, AccountKind.MEMBER, user)
    if member is None:
        raise RestoreNeedsOwnerDecision(f"member {user} of withdrawal {wid} has no account in the restored database")
    pending = create_account(tx, AccountKind.PENDING_WITHDRAWAL, wid)
    locked = lock_accounts(tx, [member, pending])
    if locked[member].balance < gross:
        raise RestoreNeedsOwnerDecision(
            f"the restored balance of {user} ({locked[member].balance} yip) cannot cover withdrawal {wid} ({gross} yip)"
        )
    post(tx, PostingKind.WITHDRAWAL_REQUEST, naming.withdrawal(wid, "request"),
         [Entry(member, -gross), Entry(pending, gross)], user_id=user, withdrawal_id=wid,
         t=_ts(w["requested_at"]))  # fmt: skip
    report.withdrawals_created.append(str(wid))


def _approve_withdrawal(tx: Tx, w: dict[str, Any], report: RestoreReport) -> None:
    """Replay the staff review (if any) and the approval through the guards: the obligation was signed, so the
    approval is a fact to restore (cooling-off and freezes are not re-evaluated)."""
    wid = UUID(str(w["id"]))
    row = tx.lock(
        LockLevel.ITEM, "SELECT status FROM withdrawal WHERE id = %s FOR UPDATE", (wid,), key=f"withdrawal:{wid}"
    ).fetchone()
    if row is None:  # pragma: no cover - created in the previous transaction
        raise RestoreNeedsOwnerDecision(f"withdrawal {wid} is missing")
    status = str(row[0])
    if status == "APPROVED":
        return
    if status not in ("REQUESTED", "COOLING_OFF"):
        raise RestoreNeedsOwnerDecision(f"withdrawal {wid} is {status} in the restored database")
    if w.get("review_decision") is not None:
        if w["review_decision"] != "APPROVED":
            raise RestoreNeedsOwnerDecision(f"withdrawal {wid} was signed although its review was not approved")
        cur = tx.execute(
            """UPDATE withdrawal SET review_required = true, review_decision = 'APPROVED', reviewed_by_user_id = %s,
                      reviewed_at = %s
                WHERE id = %s AND review_decision IS NULL""",
            (UUID(str(w["reviewed_by_user_id"])), _ts(w["reviewed_at"]), wid),
        )
        if cur.rowcount != 1:
            raise RestoreNeedsOwnerDecision(f"withdrawal {wid}: the restored review differs from the journal")
    tx.execute(
        "UPDATE withdrawal SET status = 'APPROVED', approved_at = %s WHERE id = %s", (_ts(w["approved_at"]), wid)
    )
    report.withdrawals_approved.append(str(wid))


def _ensure_obligation(tx: Tx, ob: dict[str, Any], report: RestoreReport) -> None:
    oid = UUID(str(ob["id"]))
    kind = ObligationKind(ob["kind"])
    if kind not in (ObligationKind.WITHDRAWAL, ObligationKind.RESERVE_TRANSFER):
        raise RestoreNeedsOwnerDecision(f"re-creating a {kind} obligation needs its source record ({ob['key']})")
    got = obligations.create(
        tx,
        kind,
        sender=ob["sender"],
        recipient=ob["recipient"],
        op=ChainOp(ob["op"]),
        amount=int(ob["amount"]),
        max_fee=int(ob["max_fee"]),
        memo=bytes.fromhex(ob["memo_hex"]),
        key=ob["key"],
        withdrawal_id=None if ob.get("withdrawal_id") is None else UUID(str(ob["withdrawal_id"])),
        transfer_purpose=None if ob.get("transfer_purpose") is None else TransferPurpose(ob["transfer_purpose"]),
        created_by_user_id=None if ob.get("created_by_user_id") is None else UUID(str(ob["created_by_user_id"])),
        signed_offline=bool(ob.get("signed_offline")),
        obligation_id=oid,
    )
    if got != oid:
        raise RestoreNeedsOwnerDecision(f"obligation key {ob['key']} belongs to another obligation ({got})")
    report.obligations_created.append(str(oid))


def restore_obligations(pool: ConnectionPool, export: dict[str, Any], *, strict: bool = False) -> RestoreReport:
    """Re-create the application rows of an export (``yapbet-gateway restore-export``), one transaction per
    obligation, idempotent: an obligation that exists (same id) is left alone."""
    if export.get("version") != EXPORT_VERSION:
        raise RestoreNeedsOwnerDecision(f"unknown restore export version {export.get('version')!r}")
    report = RestoreReport()
    for rec in export.get("records", []):
        ob = rec["obligation"]
        with pool.connection() as conn:
            present = conn.execute("SELECT 1 FROM chain_obligation WHERE id = %s", (UUID(str(ob["id"])),)).fetchone()
            conn.rollback()
        if present:
            report.already_present.append(str(ob["id"]))
            continue
        if ob["kind"] == ObligationKind.WITHDRAWAL and rec.get("withdrawal") is not None:
            try:
                with translate_db_errors(), transaction(pool, strict_lock_order=strict) as tx:
                    _create_withdrawal(tx, rec["withdrawal"], report)
            except InsufficientBalance as e:  # the ledger CHECK backstop
                raise RestoreNeedsOwnerDecision(str(e)) from e
        with translate_db_errors(), transaction(pool, strict_lock_order=strict) as tx:
            if ob["kind"] == ObligationKind.WITHDRAWAL:
                if rec.get("withdrawal") is None:
                    raise RestoreNeedsOwnerDecision(f"withdrawal obligation {ob['key']} lacks its withdrawal record")
                _approve_withdrawal(tx, rec["withdrawal"], report)
            _ensure_obligation(tx, ob, report)
    return report
