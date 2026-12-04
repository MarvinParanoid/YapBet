"""Operator-run member data export and erasure (M1.9 DR-01; the alpha form of D61, PRV-X and PRV-DL4).

No self-service: the member asks the operator, an active ``OPERATOR`` runs ``yapbet-admin export-member`` or
``erase-member`` and both commands are audited (``STAFF_MEMBER_EXPORT``, ``STAFF_MEMBER_ERASED``; ids, never content).

**Export** is read-only and deterministic for a given state: one JSON file per data group of PRV-X4 that exists in the
alpha, a ``manifest.json`` with the SHA-256 of every file and a short plain-text summary, packed as a ZIP with fixed
timestamps. It holds the member's own data only: never other members' hidden facts, hashes, keys, token or code
hashes, deposit-code values or staff notes (PRV-X5). Names-hidden activity of the member (own predictions, forecasts,
pseudonym numbers) is included as the member's own (PRV-X1).

**Erasure** is the account-level step of PRV-DL4 in **one application-role transaction**: refused unless the account
holds no YAP (nothing available, locked or in a withdrawal: balances are never swept or forfeited, DR-03/L17 are owner
decisions), it is not a staff account and it owns no open community (``OWNER_MUST_TRANSFER``). It then leaves every
community (the signed ``MEMBER_LEFT`` entries), revokes deposit codes and sessions, removes passkeys and challenge
blocks, tombstones the account (status ``DELETED``, email, name, locale and WebAuthn handle erased) and writes the
``deletion_journal`` entry and the audit event. Ledger rows, settlement lines, log entries, receipts and withdrawal
addresses stay (financial retention, PRV-D8, PRV-DL5-DL8, PRV-DL11 until counsel decides). The rows only the
**maintenance** role may delete or blank (notifications, outbox, login requests, sessions, review requests and, on
request, comment texts) are swept by :func:`sweep` in a second idempotent step; a re-run of the command on a deleted
account performs the sweep again.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from psycopg import Connection

from yapbet.audit import events as audit
from yapbet.communities import members
from yapbet.communities.service import LogContext
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, NotFound
from yapbet.evidence import ids
from yapbet.ledger import accounts
from yapbet.ledger._support import require_operator, require_reason

# --- export -----------------------------------------------------------------------------------------------------------

# Explicit column lists (never ``SELECT *``): hashes, keys, token material and other members' data are not listed.
_GROUPS: tuple[tuple[str, str], ...] = (
    (
        "profile",
        """SELECT id, email, display_name, locale, status, age_confirmed_at, age_threshold, terms_version,
                          terms_accepted_at, accepts_challenges, created_at, deletion_requested_at
                     FROM app_user WHERE id = %(u)s""",
    ),
    (
        "memberships",
        """SELECT community_id, role, status, joined_at, left_at FROM membership WHERE user_id = %(u)s
                        ORDER BY joined_at, community_id""",
    ),
    (
        "markets_created",
        """SELECT m.id, m.community_id, m.status, m.visibility, m.close_at, m.resolve_by, m.created_at,
                                  (SELECT r.question FROM market_rules r WHERE r.market_id = m.id AND r.version = 1)
                                    AS question
                             FROM market m WHERE m.created_by_user_id = %(u)s ORDER BY m.created_at, m.id""",
    ),
    (
        "predictions",
        """SELECT id, market_id, community_id, seq, t, side, stake FROM prediction WHERE user_id = %(u)s
                        ORDER BY t, id""",
    ),
    (
        "forecast_revisions",
        """SELECT id, market_id, community_id, seq, t, probability, stake_free FROM forecast_revision
                               WHERE user_id = %(u)s ORDER BY t, id""",
    ),
    (
        "market_pseudonyms",
        """SELECT market_id, community_id, label FROM market_pseudonym WHERE user_id = %(u)s
                              ORDER BY market_id""",
    ),
    (
        "comments",
        """SELECT id, market_id, community_id, body, created_at, edited_at, deleted_at FROM market_comment
                     WHERE user_id = %(u)s ORDER BY created_at, id""",
    ),
    (
        "challenges",
        """SELECT id, community_id, status, proposer_user_id = %(u)s AS as_proposer, created_at FROM challenge
                       WHERE %(u)s IN (proposer_user_id, opponent_user_id) ORDER BY created_at, id""",
    ),
    (
        "settlement_lines",
        """SELECT s.market_id, s.challenge_id, s.community_id, l.side, l.stake_total, l.payout,
                                   l.late_refund, l.amount, s.t
                              FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id
                             WHERE l.user_id = %(u)s ORDER BY s.t, s.id""",
    ),
    (
        "forecast_scores",
        """SELECT market_id, community_id, probability, outcome_yes, brier_e4, stake_free, settled_at,
                                  season FROM forecast_score WHERE user_id = %(u)s ORDER BY settled_at, market_id""",
    ),
    (
        "yap_history",
        """SELECT id, kind, t, community_id, market_id, challenge_id, reason FROM posting
                        WHERE user_id = %(u)s ORDER BY t, id""",
    ),
    (
        "deposits",
        """SELECT id, status, created_at, updated_at FROM deposit WHERE user_id = %(u)s ORDER BY created_at, id""",
    ),
    (
        "deposit_codes",
        """SELECT id, created_at, revoked_at FROM deposit_code WHERE user_id = %(u)s
                          ORDER BY created_at, id""",
    ),
    (
        "withdrawals",
        """SELECT id, address, gross, fee_reserved, net, status, requested_at, sent_at, final_at, rejected_at
                         FROM withdrawal WHERE user_id = %(u)s ORDER BY requested_at, id""",
    ),
    (
        "withdrawal_addresses",
        """SELECT id, address, label, status, created_at, verified_at, revoked_at
                                  FROM withdrawal_address WHERE user_id = %(u)s ORDER BY created_at, id""",
    ),
    (
        "welcome_grant",
        """SELECT id, amount, status, refusal_reason, t, credited_at FROM welcome_grant
                          WHERE user_id = %(u)s""",
    ),
    (
        "receipts",
        """SELECT id, community_id, receipt_type, source_id, encode(body, 'escape') AS record, key_id,
                           encode(signature, 'hex') AS signature, created_at FROM receipt WHERE user_id = %(u)s
                     ORDER BY created_at, id""",
    ),
    (
        "account_receipts",
        """SELECT id, receipt_type, source_id, stage, encode(body, 'escape') AS record, key_id,
                                   encode(signature, 'hex') AS signature, created_at FROM account_receipt
                             WHERE user_id = %(u)s ORDER BY created_at, id""",
    ),
    (
        "passkeys",
        """SELECT id, user_label, created_at, last_used_at FROM passkey_credential WHERE user_id = %(u)s
                     ORDER BY created_at, id""",
    ),
    (
        "sessions",
        """SELECT id, auth_method, created_at, last_seen_at, revoked_at, user_agent_summary FROM user_session
                     WHERE user_id = %(u)s ORDER BY created_at, id""",
    ),
    (
        "notifications",
        """SELECT id, community_id, kind, payload, created_at, read_at FROM notification
                          WHERE user_id = %(u)s ORDER BY created_at, id""",
    ),
    (
        "audit_events_about_me",
        """SELECT seq, at, actor_kind, action, target_type, community_id, reason FROM audit_event
                                  WHERE actor_id = %(u)s OR target_id = %(u)s ORDER BY seq""",
    ),
)


@dataclass
class ExportReport:
    files: dict[str, str] = field(default_factory=dict)  # name -> sha256
    zip_sha256: str = ""
    zip_bytes: bytes = b""

    def summary(self) -> dict[str, Any]:
        return {"groups": len(self.files), "zip_sha256": self.zip_sha256}


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    return str(value)


def export_member(tx: Tx, k_member: bytes | None, *, user_id: UUID) -> ExportReport:
    """Build the export of ``user_id`` (read-only; the caller audits it). ``NotFound`` for an unknown account."""
    if tx.execute("SELECT 1 FROM app_user WHERE id = %s", (user_id,)).fetchone() is None:
        raise NotFound("No such account.")
    report = ExportReport()
    files: dict[str, bytes] = {}
    for name, sql in _GROUPS:
        cur = tx.execute(sql, {"u": user_id})
        cols = [d.name for d in cur.description or ()]
        rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
        files[f"{name}.json"] = (json.dumps(rows, default=_jsonable, sort_keys=True, indent=2) + "\n").encode()
    communities = tx.execute(
        "SELECT community_id FROM membership WHERE user_id = %s ORDER BY community_id", (user_id,)
    ).fetchall()
    files["community_member_ids.json"] = (
        json.dumps(
            [{"community_id": str(c[0]), "cmid": ids.cmid(k_member, UUID(str(c[0])), user_id)} for c in communities],
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode()
    for name, data in files.items():
        report.files[name] = hashlib.sha256(data).hexdigest()
    manifest = {"format": "yapbet.member-export/1", "user_id": str(user_id), "files": report.files}
    files["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    files["README.txt"] = (
        b"Export of one member's own data (PRV-X). Machine-readable JSON per data group; manifest.json lists the "
        b"SHA-256 of every file. Other members' data, keys, hashes and token or code material are never "
        b"included. Signed receipts carry their key id and signature and can be verified with the published key set.\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, files[name])
    report.zip_bytes = buf.getvalue()
    report.zip_sha256 = hashlib.sha256(report.zip_bytes).hexdigest()
    return report


def audit_export(tx: Tx, *, operator: UUID, user_id: UUID, reason: str, report: ExportReport) -> None:
    """The audit event and the journal entry that makes the copy's expiry traceable (``EXPORT_BUNDLE``, 7 days)."""
    audit.append(tx, actor_kind="STAFF", actor_id=operator, action="STAFF_MEMBER_EXPORT", target_type="user",
                 target_id=user_id, reason=reason, details={"bundle_sha256": report.zip_sha256})  # fmt: skip
    tx.execute(
        "INSERT INTO deletion_journal (id, kind, subject_id) VALUES (%s, 'EXPORT_BUNDLE', %s)", (uuid7(), user_id)
    )


# --- erasure ----------------------------------------------------------------------------------------------------------


@dataclass
class ErasureReport:
    already_deleted: bool = False
    dry_run: bool = False
    communities_left: int = 0
    deposit_codes_revoked: int = 0
    sessions_revoked: int = 0
    passkeys_removed: int = 0
    blocks_removed: int = 0

    def as_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _count(tx: Tx, sql: str, user_id: UUID) -> int:
    row = tx.execute(sql, (user_id,)).fetchone()
    return 0 if row is None else int(row[0])


def erase_member(tx: Tx, ctx: LogContext, *, user_id: UUID, operator: UUID, reason: str,
                 erase_comment_text: bool = False, dry_run: bool = False) -> ErasureReport:  # fmt: skip
    """PRV-DL4 for one account in the caller's transaction (see the module docstring for the refusals)."""
    require_operator(tx, operator)
    require_reason(reason)
    row = tx.execute("SELECT status FROM app_user WHERE id = %s FOR UPDATE", (user_id,)).fetchone()
    if row is None:
        raise NotFound("No such account.")
    report = ErasureReport(dry_run=dry_run)
    if row[0] == "DELETED":
        report.already_deleted = True
        return report
    if tx.execute("SELECT 1 FROM staff_grant WHERE user_id = %s AND revoked_at IS NULL", (user_id,)).fetchone():
        raise Forbidden("a staff account is not erased by this command; revoke the staff grant first")
    held = accounts.member_balances(tx, user_id)
    if held.holdings != 0:
        raise InvalidState(
            "the account still holds YAP (available, locked or in a withdrawal); it must be withdrawn or settle first "
            "(the balance is never swept; DR-03 is an owner decision)",
            params={"available": str(held.available), "locked": str(held.locked),
                    "in_withdrawal": str(held.withdrawals_in_progress)},
        )  # fmt: skip
    communities = [
        UUID(str(r[0]))
        for r in tx.execute(
            "SELECT community_id FROM membership WHERE user_id = %s AND status = 'ACTIVE' ORDER BY community_id",
            (user_id,),
        ).fetchall()
    ]
    report.communities_left = len(communities)
    report.deposit_codes_revoked = _count(
        tx, "SELECT count(*) FROM deposit_code WHERE user_id = %s AND revoked_at IS NULL", user_id
    )
    report.sessions_revoked = _count(
        tx, "SELECT count(*) FROM user_session WHERE user_id = %s AND revoked_at IS NULL", user_id
    )
    report.passkeys_removed = _count(tx, "SELECT count(*) FROM passkey_credential WHERE user_id = %s", user_id)
    blocks = tx.execute(
        "SELECT count(*) FROM challenge_block WHERE %s IN (blocker_user_id, blocked_user_id)", (user_id,)
    ).fetchone()
    report.blocks_removed = 0 if blocks is None else int(blocks[0])
    if dry_run:
        return report
    for community_id in communities:  # signed MEMBER_LEFT entries; refuses an owner of an open community
        members.leave(tx, ctx, community_id=community_id, user_id=user_id)
    tx.execute("UPDATE deposit_code SET revoked_at = yb_now() WHERE user_id = %s AND revoked_at IS NULL", (user_id,))
    tx.execute(
        """UPDATE user_session SET revoked_at = yb_now(), revoked_reason = 'ACCOUNT_ERASED'
            WHERE user_id = %s AND revoked_at IS NULL""",
        (user_id,),
    )
    tx.execute("DELETE FROM passkey_credential WHERE user_id = %s", (user_id,))
    tx.execute("DELETE FROM challenge_block WHERE %s IN (blocker_user_id, blocked_user_id)", (user_id,))
    tx.execute(
        """UPDATE app_user SET email = NULL, display_name = NULL, locale = NULL, webauthn_user_handle = NULL,
                  status = 'DELETED', erased_at = yb_now(),
                  deletion_requested_at = coalesce(deletion_requested_at, yb_now())
            WHERE id = %s""",
        (user_id,),
    )
    tx.execute("INSERT INTO deletion_journal (id, kind, subject_id) VALUES (%s, 'ACCOUNT', %s)", (uuid7(), user_id))
    if erase_comment_text:
        tx.execute(
            "INSERT INTO deletion_journal (id, kind, subject_id) VALUES (%s, 'COMMENT_TEXT', %s)", (uuid7(), user_id)
        )
    audit.append(tx, actor_kind="STAFF", actor_id=operator, action="STAFF_MEMBER_ERASED", target_type="user",
                 target_id=user_id, reason=reason,
                 details={"communities_left": str(report.communities_left),
                          "comment_text": "ERASED" if erase_comment_text else "KEPT"})  # fmt: skip
    return report


def sweep(conn: Connection[Any], *, user_id: UUID, erase_comment_text: bool) -> dict[str, int]:
    """The second step, as the **maintenance** role (the only role that may delete or blank these rows). Idempotent;
    only touches a tombstoned account (``DELETED``). Returns the counts."""
    row = conn.execute("SELECT status FROM app_user WHERE id = %s", (user_id,)).fetchone()
    if row is None or row[0] != "DELETED":
        raise InvalidState("the sweep runs only for an erased account")
    out = {}
    for name, sql in (
        ("notifications", "DELETE FROM notification WHERE user_id = %s"),
        ("outbox_messages", "DELETE FROM outbox_message WHERE user_id = %s"),
        ("login_requests", "DELETE FROM login_request WHERE user_id = %s"),
        ("sessions", "DELETE FROM user_session WHERE user_id = %s"),
        ("review_requests", "DELETE FROM review_request WHERE submitter_user_id = %s"),
    ):
        out[name] = conn.execute(sql, (user_id,)).rowcount
    if erase_comment_text:
        out["comment_texts"] = conn.execute(
            "UPDATE market_comment SET body = NULL, deleted_at = coalesce(deleted_at, yb_now()) "
            "WHERE user_id = %s AND body IS NOT NULL",
            (user_id,),
        ).rowcount
    return out


# --- the deletion journal across a restore (SEC-B4, PRV-D6) -----------------------------------------------------------


def export_journal(db: Any, *, since: datetime | None = None) -> list[dict[str, str]]:
    """The journal entries to preserve off the database (a restore returns the database to an older state, so the
    journal of the newer erasures must live elsewhere): ``[{id, kind, subject_id, executed_at}]``, oldest first."""
    rows = db.execute(
        """SELECT id, kind, subject_id, executed_at FROM deletion_journal
            WHERE (%s::timestamptz IS NULL OR executed_at >= %s) ORDER BY executed_at, id""",
        (since, since),
    ).fetchall()
    return [
        {"id": str(r[0]), "kind": str(r[1]), "subject_id": str(r[2]), "executed_at": r[3].isoformat()} for r in rows
    ]


def reapply_journal(tx: Tx, entries: list[dict[str, str]]) -> dict[str, int]:
    """Re-apply erasures to a restored database before it reopens: every ``ACCOUNT`` entry whose account is not yet
    tombstoned gets the personal-data erasure of :func:`erase_member` without its guards (the erasure was authorised and
    its guards passed when it first ran); an entry whose account does not exist is skipped. Idempotent. Memberships,
    balances and ledger rows are not touched here: they are whatever the restore holds."""
    done = {"accounts": 0, "already": 0, "unknown": 0}
    for entry in entries:
        if entry["kind"] != "ACCOUNT":
            continue
        user_id = UUID(entry["subject_id"])
        row = tx.execute("SELECT status FROM app_user WHERE id = %s FOR UPDATE", (user_id,)).fetchone()
        if row is None:
            done["unknown"] += 1
            continue
        if row[0] == "DELETED":
            done["already"] += 1
            continue
        tx.execute(
            "UPDATE deposit_code SET revoked_at = yb_now() WHERE user_id = %s AND revoked_at IS NULL", (user_id,)
        )
        tx.execute("DELETE FROM passkey_credential WHERE user_id = %s", (user_id,))
        tx.execute(
            """UPDATE user_session SET revoked_at = yb_now(), revoked_reason = 'ACCOUNT_ERASED'
                WHERE user_id = %s AND revoked_at IS NULL""",
            (user_id,),
        )
        tx.execute(
            """UPDATE app_user SET email = NULL, display_name = NULL, locale = NULL, webauthn_user_handle = NULL,
                      status = 'DELETED', erased_at = yb_now(),
                      deletion_requested_at = coalesce(deletion_requested_at, yb_now()) WHERE id = %s""",
            (user_id,),
        )
        tx.execute("INSERT INTO deletion_journal (id, kind, subject_id) VALUES (%s, 'ACCOUNT', %s)", (uuid7(), user_id))
        done["accounts"] += 1
    return done
