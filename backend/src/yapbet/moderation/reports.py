"""Reports and the one staff queue (M1.8 integration contracts §7.4, D113; stream C).

* :func:`report_content` — ``reportContent``: any **active member** of the community reports a market, a challenge, a
  comment or an evidence item they can see (a hidden, deleted, erased or invisible target is the same ``404`` as an
  unknown id). One report per reporter and target: a second one returns the existing report (``200``). The free text
  (≤ 500 characters, normalised by the route) is checked only for the reliable personal-data patterns of the screening
  layer (the comment rule; no keyword work, D102/D105): a report never carries another person's identity. Rate limited.
* The queue is **staff only** (D113): :func:`staff_list` (``OPEN`` first, then oldest first; keyset), :func:`staff_get`
  (audited ``STAFF_VIEWED``, SEC-ST6, with a snapshot of the reported content), :func:`staff_decide`:
  ``DISMISS`` (reason required) or ``MARK_ACTIONED`` — which hides a comment or an evidence item here, or removes a
  market
  or a challenge through the removal functions of stream B (registered by :mod:`yapbet.moderation.wiring` through
  :func:`set_item_remover` when the application is created; without a registration, actioning such a report is refused
  with ``INVALID_STATE`` ``NOT_IN_THIS_VERSION`` and nothing is written) — and tells the author with
  the **category only** (``CONTENT_REMOVED``). There is no ``IN_REVIEW`` state, no community-admin routing and no
  ``listCommunityReports``.
* :func:`remove_comment`, :func:`remove_evidence` — ``staffRemoveComment`` / ``staffRemoveEvidence`` (hide only, no
  YAP):
  ``moderation_action`` + ``hidden_content`` + the ``MODERATION_ACTION`` log entry + the audit event in one transaction.
  A named report of the same target is marked ``ACTIONED`` in the same transaction.

**Reporter identity.** ``report.reporter_user_id`` is shown to staff only (SEC-MO11); it is never in the community log,
never in a notification, never shown to the author, the community or its admins, and the audit records carry only the
report id (never the reporter).

**Locks** (state machines §8.1): rate counter → community ``FOR SHARE`` → one item-level lock (the report row, or an
advisory lock on the target) → community-log head → audit chain. Staff hold no membership, so no membership is locked.

This package imports neither item layer: targets are resolved with SQL over the shared tables.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_payload

from yapbet.audit import events as audit
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InvalidState, NotFound
from yapbet.evidence import log
from yapbet.identity.suspension import audit_event_id
from yapbet.notifications import inbox
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.platform.screening import Context, Outcome, screen
from yapbet.resolution.common import Ctx, lock_community, visible_community

CATEGORIES = ("PROHIBITED_TOPIC", "HARASSMENT", "SPAM", "MISLEADING_RULES", "PERSONAL_DATA", "OTHER")
TARGET_TYPES = ("MARKET", "CHALLENGE", "COMMENT", "EVIDENCE")
MAX_TEXT = 500
REPORTS_PER_DAY = (
    20  # per reporter (no catalogue entry: ``platform/limits.py`` is frozen; change request in the report)
)
DEFAULT_REASON_CODE = "OTHER"
HIDDEN_UNTIL_OPEN = ("PENDING_CONSENT", "REJECTED")
_AUDIT_TARGET = {"COMMENT": "market_comment", "EVIDENCE": "evidence_item", "MARKET": "market", "CHALLENGE": "challenge"}


# --- the removal functions of stream B (markets and challenges) -----------------------------------


@dataclass(frozen=True, slots=True)
class Removal:
    """What an item remover reports back: the ``MODERATION_ACTION`` log index and the audit sequence number."""

    log_index: int | None
    audit_seq: int


# ``remover(tx, ctx, staff_user_id=…, target_id=…, reason=…, report_id=…, category=…) -> Removal`` (stream B's
# ``staffRemoveMarket`` / ``staffRemoveChallenge`` functions; wired by the integrator, see the stream C report).
ItemRemover = Callable[..., Removal]
_REMOVERS: dict[str, ItemRemover] = {}


def set_item_remover(target_type: str, remover: ItemRemover | None) -> None:
    """Register (or with ``None`` unregister) the removal function of ``MARKET`` or ``CHALLENGE`` targets."""
    if target_type not in ("MARKET", "CHALLENGE"):
        raise ValueError(target_type)
    if remover is None:
        _REMOVERS.pop(target_type, None)
    else:
        _REMOVERS[target_type] = remover


# --- text ---------------------------------------------------------------------------------------------


def screen_text(text: str) -> None:
    """``400 VALIDATION_FAILED`` (``/text`` ``NOT_ALLOWED``) for a reliable personal-data pattern only (the comment
    rule, D78; no keyword work, D102/D105). ``PROHIBITED_TOPIC`` is not a documented answer of ``reportContent``, so
    the refusal is a field error that names no category."""
    result = screen({"text": text}, context=Context.COMMENT)
    if any(m.action is Outcome.REJECT and m.term == "<pattern>" for m in result.matches):
        raise validation_failed(
            [{"pointer": "/text", "code": "NOT_ALLOWED", "message": "a report must not contain personal data"}]
        )


def _pack(text: str | None, prohibited: str | None) -> str | None:
    if text is None and prohibited is None:
        return None
    return json.dumps({"text": text, "prohibited_category": prohibited}, ensure_ascii=False, separators=(",", ":"))


def _unpack(details: str | None) -> tuple[str | None, str | None]:
    if details is None:
        return None, None
    try:
        data = json.loads(details)
    except ValueError:
        return details, None  # a value written by retention or another tool: shown as text
    return data.get("text"), data.get("prohibited_category")


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# --- targets --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Target:
    type: str
    id: UUID
    community_id: UUID
    author_id: UUID | None
    market_id: UUID | None  # the market the target belongs to (market, comment, market evidence)


def _is_hidden(tx: Tx, target_type: str, target_id: UUID) -> bool:
    return inbox.hidden(tx, target_type, target_id)


def resolve_target(tx: Tx, target_type: str, target_id: UUID, *, community_id: UUID | None = None,
                   viewer: UUID | None = None) -> Target:  # fmt: skip
    """The target with its community and author. With ``viewer`` (a reporter) the target must also be visible to them,
    exactly as the item reads decide it; otherwise (staff) existence is enough. ``NotFound`` for everything else — the
    same text for an unknown, a hidden and an invisible target."""
    nf = NotFound("No such resource.")
    t: Target | None = None
    if target_type == "MARKET":
        row = tx.execute(
            "SELECT community_id, created_by_user_id, subject_user_id, status FROM market WHERE id = %s", (target_id,)
        ).fetchone()
        if row is not None and not (
            viewer is not None
            and row[3] in HIDDEN_UNTIL_OPEN
            and viewer not in (UUID(str(row[1])), None if row[2] is None else UUID(str(row[2])))
        ):
            t = Target("MARKET", target_id, UUID(str(row[0])), UUID(str(row[1])), target_id)
    elif target_type == "CHALLENGE":
        row = tx.execute("SELECT community_id, proposer_user_id FROM challenge WHERE id = %s", (target_id,)).fetchone()
        if row is not None:
            t = Target("CHALLENGE", target_id, UUID(str(row[0])), UUID(str(row[1])), None)
    elif target_type == "COMMENT":
        row = tx.execute(
            """SELECT c.community_id, c.user_id, c.market_id, m.status, m.created_by_user_id, m.subject_user_id, c.body
                 FROM market_comment c JOIN market m ON m.id = c.market_id WHERE c.id = %s""",
            (target_id,),
        ).fetchone()
        if (
            row is not None
            and (viewer is None or row[3] not in HIDDEN_UNTIL_OPEN)
            and (viewer is None or row[6] is not None)
        ):
            t = Target("COMMENT", target_id, UUID(str(row[0])), UUID(str(row[1])), UUID(str(row[2])))
    elif target_type == "EVIDENCE":
        t = _evidence_target(tx, target_id, viewer)
    if (
        t is None
        or (community_id is not None and t.community_id != community_id)
        or _is_hidden(tx, target_type, target_id)
    ):
        raise nf
    return t


def _evidence_target(tx: Tx, evidence_id: UUID, viewer: UUID | None) -> Target | None:
    row = tx.execute(
        """SELECT e.community_id, e.added_by_user_id, e.erased_at,
                  coalesce(r.market_id, d.market_id) AS market_id,
                  coalesce(r.challenge_id, d.challenge_id) AS challenge_id,
                  d.decider_user_id
             FROM evidence_item e
             LEFT JOIN resolution r ON r.id = e.resolution_id
             LEFT JOIN dispute_claim c ON c.id = e.dispute_claim_id
             LEFT JOIN dispute d ON d.id = c.dispute_id
            WHERE e.id = %s""",
        (evidence_id,),
    ).fetchone()
    if row is None:
        return None
    cid, author, erased, market_id, challenge_id, decider = row
    if viewer is not None:
        if erased is not None:
            return None
        if market_id is not None:
            m = tx.execute(
                "SELECT status, created_by_user_id, subject_user_id FROM market WHERE id = %s", (market_id,)
            ).fetchone()
            if m is None or (
                m[0] in HIDDEN_UNTIL_OPEN and viewer not in (UUID(str(m[1])), None if m[2] is None else UUID(str(m[2])))
            ):
                return None
        else:
            # dispute evidence of a challenge is for the parties and the decider only (D99)
            ch = tx.execute(
                "SELECT proposer_user_id, opponent_user_id FROM challenge WHERE id = %s", (challenge_id,)
            ).fetchone()
            allowed = {UUID(str(x)) for x in ch or ()} | ({UUID(str(decider))} if decider is not None else set())
            if viewer not in allowed:
                return None
    return Target(
        "EVIDENCE", evidence_id, UUID(str(cid)), UUID(str(author)), None if market_id is None else UUID(str(market_id))
    )


# --- reportContent --------------------------------------------------------------------------------


def _row_view(row: tuple[Any, ...]) -> dict[str, Any]:
    rid, cid, reporter, ttype, tid, category, details, status, created, handled_by = row
    text, prohibited = _unpack(details)
    out: dict[str, Any] = {
        "report_id": str(rid), "community_id": str(cid), "target": {"type": ttype, "id": str(tid)},
        "category": category, "status": status, "created_at": _ts(created), "reporter_user_id": str(reporter),
        "assigned_to_staff_id": None if handled_by is None else str(handled_by),
    }  # fmt: skip
    if text is not None:
        out["text"] = text
    if prohibited is not None:
        out["prohibited_category"] = prohibited
    return out


_COLUMNS = """r.id, r.community_id, r.reporter_user_id, r.target_type, r.target_id, r.category, r.details, r.status,
              r.created_at, r.handled_by_user_id"""


def member_view(row: dict[str, Any], me: UUID) -> dict[str, Any]:
    """``Report`` as its reporter sees it: never another reporter, never a staff member."""
    out: dict[str, Any] = {
        "report_id": row["report_id"], "target": row["target"], "category": row["category"], "status": row["status"],
        "handled_by": "STAFF", "created_at": row["created_at"], "is_mine": row["reporter_user_id"] == str(me),
    }  # fmt: skip
    for key in ("text", "prohibited_category"):
        if key in row:
            out[key] = row[key]
    return out


def report_content(
    tx: Tx, rate_limits: limits.RateLimits | None, *, user_id: UUID, community_id: UUID, target_type: str,
    target_id: UUID, category: str, prohibited_category: str | None, text: str | None
) -> tuple[bool, dict[str, Any]]:  # fmt: skip
    """``(created, Report)``. ``created`` is ``False`` for a repeated report of the same target by the same reporter."""
    del rate_limits
    limits.consume(tx, [limits.Limit(f"report:user:{user_id}", limits.DAY, REPORTS_PER_DAY, "report.user_day")])
    visible_community(tx, community_id, user_id)  # byte-identical 404 for a non-member
    lock_community(tx, community_id)
    tx.lock(LockLevel.ITEM, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"report:{user_id}:{target_id}",), key=f"report:{user_id}:{target_id}")  # fmt: skip
    t = resolve_target(tx, target_type, target_id, community_id=community_id, viewer=user_id)
    existing = tx.execute(
        f"SELECT {_COLUMNS} FROM report r WHERE r.reporter_user_id = %s AND r.target_type = %s AND r.target_id = %s "
        "ORDER BY r.created_at, r.id LIMIT 1",
        (user_id, target_type, target_id),
    ).fetchone()
    if existing is not None:
        return False, member_view(_row_view(existing), user_id)
    rid = uuid7()
    tx.execute(
        """INSERT INTO report (id, community_id, reporter_user_id, target_type, target_id, category, details, status,
                               created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 'OPEN', yb_now())""",
        (rid, t.community_id, user_id, target_type, target_id, category, _pack(text, prohibited_category)),
    )
    inbox.report_filed(tx, report_id=rid, community_id=t.community_id, category=category)
    row = tx.execute(f"SELECT {_COLUMNS} FROM report r WHERE r.id = %s", (rid,)).fetchone()
    assert row is not None
    return True, member_view(_row_view(row), user_id)


# --- the staff queue ------------------------------------------------------------------------------


def staff_list(
    tx: Tx, *, status: str, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """``OPEN`` first (oldest first), then the decided ones (``status=ALL``). Keyset ``[rank, created_at, id]``."""
    rows = tx.execute(
        f"""SELECT {_COLUMNS}, (r.status <> 'OPEN')::int AS rank FROM report r
             WHERE (%s = 'ALL' OR r.status = 'OPEN')
               AND (%s::text IS NULL OR ((r.status <> 'OPEN')::int, r.created_at, r.id::text)
                                        > (%s::int, %s::timestamptz, %s))
             ORDER BY rank, r.created_at, r.id LIMIT %s""",
        (
            status,
            None if after is None else after[0],
            None if after is None else after[0],
            None if after is None else after[1],
            None if after is None else after[2],
            limit + 1,
        ),
    ).fetchall()
    page = rows[:limit]
    nxt = None
    if len(rows) > limit:
        last = page[-1]
        nxt = [str(last[10]), last[8].isoformat(), str(last[0])]
    return [_row_view(tuple(r[:10])) for r in page], nxt


def _snapshot(tx: Tx, ttype: str, tid: UUID) -> dict[str, Any]:
    """The reported content as it is now (SEC-ST6: opening it is audited). Names-hidden: a pseudonym at most — never an
    account, a side, a stake or a vote."""
    if ttype == "MARKET":
        row = tx.execute(
            """SELECT m.status, m.visibility,
                      (SELECT r.question FROM market_rules r WHERE r.market_id = m.id AND r.version = 1)
                 FROM market m WHERE m.id = %s""",
            (tid,),
        ).fetchone()
        return {} if row is None else {"status": row[0], "visibility": row[1], "question": row[2]}
    if ttype == "CHALLENGE":
        row = tx.execute("SELECT status, claim FROM challenge WHERE id = %s", (tid,)).fetchone()
        return {} if row is None else {"status": row[0], "claim": row[1]}
    if ttype == "COMMENT":
        row = tx.execute(
            """SELECT c.body, m.visibility, (SELECT p.label FROM market_pseudonym p
                                              WHERE p.market_id = c.market_id AND p.user_id = c.user_id)
                 FROM market_comment c JOIN market m ON m.id = c.market_id WHERE c.id = %s""",
            (tid,),
        ).fetchone()
        if row is None:
            return {}
        snap: dict[str, Any] = {"body": row[0], "visibility": row[1]}
        if row[1] == "NAMES_HIDDEN" and row[2] is not None:
            snap["author_pseudonym"] = int(row[2])
        return snap
    row = tx.execute("SELECT kind, url, note, erased_at FROM evidence_item WHERE id = %s", (tid,)).fetchone()
    if row is None:
        return {}
    snap = {"kind": row[0], "erased": row[3] is not None}
    if row[1] is not None:
        snap["url"] = row[1]
    if row[2] is not None:
        snap["note"] = row[2]
    return snap


def staff_get(tx: Tx, report_id: UUID, *, staff_user_id: UUID) -> dict[str, Any]:
    """``staffGetReport``: the report with a snapshot of the content; audited ``STAFF_VIEWED`` (SEC-ST6)."""
    row = tx.execute(f"SELECT {_COLUMNS} FROM report r WHERE r.id = %s", (report_id,)).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    view = _row_view(row)
    view["target_snapshot"] = _snapshot(tx, str(row[3]), UUID(str(row[4])))
    audit.append(
        tx, actor_kind="STAFF", actor_id=staff_user_id, action="STAFF_VIEWED", target_type="report",
        target_id=report_id,
        community_id=UUID(str(row[1])), details={"target_type": str(row[3])},
    )  # fmt: skip
    return view


# --- decisions and removals -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Moderated:
    audit_seq: int
    log_index: int | None


def _audit_id(tx: Tx, seq: int) -> str:
    row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (seq,)).fetchone()
    assert row is not None
    return str(audit_event_id(bytes(row[0])))


def _hide(
    tx: Tx, ctx: Ctx, *, staff_user_id: UUID, target: Target, reason: str, report_id: UUID | None, category: str | None
) -> Moderated:  # fmt: skip
    """The comment/evidence hide: ``moderation_action`` + ``hidden_content`` + ``MODERATION_ACTION`` entry + audit
    event.
    ``InvalidState`` if the target is already hidden (nothing written)."""
    if _is_hidden(tx, target.type, target.id):
        raise InvalidState("The content is already hidden.")
    t: datetime = tx.now()
    action_id = uuid7()
    tx.execute(
        """INSERT INTO moderation_action (id, community_id, actor_user_id, action, target_type, target_id, report_id,
                                          reason, t)
           VALUES (%s, %s, %s, 'HIDE', %s, %s, %s, %s, %s)""",
        (action_id, target.community_id, staff_user_id, target.type, target.id, report_id, reason, t),
    )
    inserted = tx.execute(
        """INSERT INTO hidden_content (target_type, target_id, community_id, moderation_action_id, hidden_at)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING target_id""",
        (target.type, target.id, target.community_id, action_id, t),
    ).fetchone()
    if inserted is None:
        raise InvalidState("The content is already hidden.")  # a concurrent hide won: this transaction rolls back
    case_id = report_id or uuid7()
    entry = log.append(
        tx, ctx.signer, community_id=target.community_id, entry_type="MODERATION_ACTION", source_id=action_id,
        payload=build_payload("MODERATION_ACTION", case_id=str(case_id), target_type=target.type,
                              target_id=str(target.id), action="HIDE", reason_code=category or DEFAULT_REASON_CODE),
    )  # fmt: skip
    seq = audit.append(
        tx, actor_kind="STAFF", actor_id=staff_user_id, action="MODERATION_ACTION",
        target_type=_AUDIT_TARGET[target.type],
        target_id=target.id, community_id=target.community_id, reason=reason, case_id=str(case_id),
        details={"decision": "HIDDEN", "log_index": str(entry.index),
                 **({} if report_id is None else {"report_id": str(report_id)})},
    )  # fmt: skip
    if target.author_id is not None:
        inbox.content_removed(
            tx,
            author_id=target.author_id,
            community_id=target.community_id,
            target_type=target.type,
            target_id=target.id,
            category=category or DEFAULT_REASON_CODE,
        )  # the author learns the category only
    return Moderated(seq, entry.index)


def _lock_report(tx: Tx, report_id: UUID) -> tuple[Any, ...]:
    row = tx.lock(
        LockLevel.ITEM,
        f"SELECT {_COLUMNS} FROM report r WHERE r.id = %s FOR UPDATE",
        (report_id,),
        key=f"report:{report_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return tuple(row)


def _close(tx: Tx, report_id: UUID, status: str, staff_user_id: UUID) -> None:
    tx.execute(
        "UPDATE report SET status = %s, handled_by_user_id = %s, handled_at = yb_now() WHERE id = %s",
        (status, staff_user_id, report_id),
    )


def _already(report_status: str) -> InvalidState:
    return InvalidState(f"The report is already {report_status.lower()}.", params={"reason": "ALREADY_DECIDED"})


def staff_decide(
    tx: Tx, ctx: Ctx, *, staff_user_id: UUID, report_id: UUID, action: str, reason: str
) -> tuple[dict[str, Any], str, int | None]:  # fmt: skip
    """``staffDecideReport``: ``DISMISS`` or ``MARK_ACTIONED`` (module doc). Returns ``(StaffReport, audit_event_id,
    log_index)``; ``409 INVALID_STATE`` (``ALREADY_DECIDED``) for a decided report."""
    head = tx.execute("SELECT community_id, target_type FROM report WHERE id = %s", (report_id,)).fetchone()
    if head is None:
        raise NotFound("No such resource.")
    lock_community(tx, UUID(str(head[0])))
    if head[1] in ("MARKET", "CHALLENGE") and action != "DISMISS":
        # The item remover (stream B) takes the item's own ``ITEM`` lock and the ledger and log locks after the
        # community lock (§5.1), and the tracker admits one ``ITEM`` lock per transaction. The report row is a leaf of
        # this flow (nothing that holds an item lock ever waits for a report row), so it is locked directly, before
        # the remover runs: two decisions of one report still serialise here and the second sees it decided.
        locked = tx.execute(f"SELECT {_COLUMNS} FROM report r WHERE r.id = %s FOR UPDATE", (report_id,)).fetchone()
        assert locked is not None
        row: tuple[Any, ...] = tuple(locked)
    else:
        row = _lock_report(tx, report_id)
    if row[7] != "OPEN":
        raise _already(str(row[7]))
    ttype, tid, category = str(row[3]), UUID(str(row[4])), str(row[5])
    if action == "DISMISS":
        _close(tx, report_id, "DISMISSED", staff_user_id)
        seq = audit.append(
            tx, actor_kind="STAFF", actor_id=staff_user_id, action="MODERATION_ACTION", target_type="report",
            target_id=report_id, community_id=UUID(str(row[1])), reason=reason, case_id=str(report_id),
            details={"decision": "DISMISSED", "target_type": ttype},
        )  # fmt: skip
        log_index = None
    else:
        try:
            t = resolve_target(tx, ttype, tid)
        except NotFound:
            raise InvalidState("The reported content no longer exists.") from None
        if _is_hidden(tx, ttype, tid):
            raise InvalidState("The content is already hidden or removed.")
        if ttype in ("COMMENT", "EVIDENCE"):
            done = _hide(
                tx, ctx, staff_user_id=staff_user_id, target=t, reason=reason, report_id=report_id, category=category
            )
            seq, log_index = done.audit_seq, done.log_index
        else:
            remover = _REMOVERS.get(ttype)
            if remover is None:
                raise InvalidState("Removing this kind of content is not available in this version.",
                                   params={"reason": "NOT_IN_THIS_VERSION"})  # fmt: skip
            removal = remover(tx, ctx, staff_user_id=staff_user_id, target_id=tid, reason=reason, report_id=report_id,
                              category=category)  # fmt: skip
            seq, log_index = removal.audit_seq, removal.log_index
            if t.author_id is not None:
                inbox.content_removed(tx, author_id=t.author_id, community_id=t.community_id, target_type=ttype,
                                      target_id=tid, category=category)  # fmt: skip
        _close(tx, report_id, "ACTIONED", staff_user_id)
    fresh = tx.execute(f"SELECT {_COLUMNS} FROM report r WHERE r.id = %s", (report_id,)).fetchone()
    assert fresh is not None
    return _row_view(fresh), _audit_id(tx, seq), log_index


def _remove(
    tx: Tx, ctx: Ctx, *, staff_user_id: UUID, target_type: str, target_id: UUID, reason: str, report_id: UUID | None
) -> dict[str, Any]:  # fmt: skip
    t = resolve_target(tx, target_type, target_id)
    lock_community(tx, t.community_id)
    category: str | None = None
    if report_id is not None:
        row = _lock_report(tx, report_id)
        if (row[3], UUID(str(row[4]))) != (target_type, target_id):
            raise validation_failed(
                [{"pointer": "/report_id", "code": "NOT_ALLOWED", "message": "the report is about another target"}]
            )
        category = str(row[5])
    else:
        key = f"moderation:{target_type}:{target_id}"
        tx.lock(LockLevel.ITEM, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,), key=key)
    done = _hide(tx, ctx, staff_user_id=staff_user_id, target=t, reason=reason, report_id=report_id, category=category)
    if report_id is not None and row[7] == "OPEN":
        _close(tx, report_id, "ACTIONED", staff_user_id)
    return {
        "target": {"type": target_type, "id": str(target_id)}, "action": "REMOVED",
        "audit_event_id": _audit_id(tx, done.audit_seq), "log_index": done.log_index, "at": _ts(tx.now()),
    }  # fmt: skip


def remove_comment(
    tx: Tx, ctx: Ctx, *, staff_user_id: UUID, comment_id: UUID, reason: str, report_id: UUID | None
) -> dict[str, Any]:
    """``staffRemoveComment`` (hide only; a deleted comment has nothing to hide)."""
    row = tx.execute("SELECT body FROM market_comment WHERE id = %s", (comment_id,)).fetchone()
    if row is not None and row[0] is None:
        raise InvalidState("The comment was deleted by its author.")
    return _remove(
        tx,
        ctx,
        staff_user_id=staff_user_id,
        target_type="COMMENT",
        target_id=comment_id,
        reason=reason,
        report_id=report_id,
    )


def remove_evidence(
    tx: Tx, ctx: Ctx, *, staff_user_id: UUID, evidence_id: UUID, reason: str, report_id: UUID | None
) -> dict[str, Any]:
    """``staffRemoveEvidence`` (SEC-EV11: hide only; the hash stays in the resolution record and the log)."""
    return _remove(
        tx,
        ctx,
        staff_user_id=staff_user_id,
        target_type="EVIDENCE",
        target_id=evidence_id,
        reason=reason,
        report_id=report_id,
    )
