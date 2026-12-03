"""Comments (REQ-M7, PRV-C1…C4, SEC-MO4 as amended by D78; auth §7.2 rows 23 and 42): ``postComment``,
``listComments``, ``deleteComment``, ``hideComment``. Stream C of M1.6 (M1.6 integration contracts §2.1) — the only
writer of ``market_comment`` and of the comment hides in ``moderation_action``/``hidden_content``.

* **Authorship** (PRV-C1/C2, D70): in an ``OPEN`` market every comment names its author (``NamedComment``); in a
  ``NAMES_HIDDEN`` market every commenter but the named resolver appears as "Participant n" — the member's random
  market-scoped label from :func:`yapbet.markets.pseudonyms.assign`, assigned at the first comment if the member has
  no label yet (the space is shared with predictions and zero-stake forecasts, PRV-ZF6), so a label says nothing
  about having a position. The resolver's comments are named with ``author_role: RESOLVER`` (a public role). A label
  is never returned together with a member reference, user id, cmid or display name.
* **No market lock** (gap analysis R6, contracts §6.1): a comment takes the rate counters, the community ``FOR SHARE``
  and the author's membership ``FOR SHARE`` only — never the market row — so its latency never depends on a
  concurrent hidden prediction; pseudonym assignment is lock-free (``INSERT … ON CONFLICT``).
* **Screening** (D78): no pre-publication keyword hold and no keyword rejection; only the reliable personal-data
  patterns of the screening configuration reject (``422 PROHIBITED_TOPIC`` with ``params.categories``). Reporting and
  post-publication moderation stay (``hideComment``).
* **Moderation** (row 42, SEC-ST5): the community owner or an admin hides a comment: ``moderation_action`` +
  ``hidden_content`` + the ``MODERATION_ACTION`` log entry (target ``COMMENT``, action ``HIDE``; never the author or
  the reporter) + the audit event ``COMMENT_HIDDEN`` (actor, reason, case) in one transaction.
* **Comments are not activity of names-hidden markets** (PRV-F1): :mod:`yapbet.markets.activity` lists ``COMMENTED``
  for Open markets only. Comments create no notification and no audit event (except hides).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_payload

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, NotFound
from yapbet.evidence import log
from yapbet.markets import pseudonyms, visibility
from yapbet.markets.core import Market
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.screening import Context, Outcome, screen
from yapbet.resolution.common import Ctx, Executor, fmt, lock_community, lock_members, member_refs
from yapbet.resolution.hidden import is_hidden

MAX_TEXT = 2000
UNCOMMENTABLE = visibility.HIDDEN_UNTIL_OPEN  # a market awaiting consent or rejected before opening
DEFAULT_REASON_CODE = "OTHER"  # MODERATION_ACTION reason_code of a hide without a report (ReportCategory)


# --- screening (D78) ------------------------------------------------------------------------------------------------


def screen_text(text: str) -> None:
    """``422 PROHIBITED_TOPIC`` only for a reliable personal-data pattern (a pattern rule of the configuration with
    action ``REJECT``); keyword matches never hold or reject a comment (D78)."""
    result = screen({"text": text}, context=Context.COMMENT)
    hits = sorted({m.category for m in result.matches if m.action is Outcome.REJECT and m.term == "<pattern>"})
    if hits:
        raise ProblemError(
            422, "PROHIBITED_TOPIC", "The comment contains personal data that may not be posted.",
            params={"categories": hits},
        )  # fmt: skip


# --- the Comment view -----------------------------------------------------------------------------------------------

_COLUMNS = """c.id, c.user_id, c.body, c.created_at, c.edited_at, c.deleted_at,
              EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'COMMENT' AND h.target_id = c.id)"""


def _views(db: Executor, ctx: Ctx, m: Market, rows: list[tuple[Any, ...]], me: UUID) -> list[dict[str, Any]]:
    authors = {UUID(str(r[1])) for r in rows}
    named = authors if not m.names_hidden else authors & {m.resolver_id}
    refs = member_refs(db, ctx.k_member, m.community_id, named, me)
    labels = pseudonyms.labels_of(db, m.id, authors - named) if m.names_hidden else {}
    removed_market = is_hidden(db, "MARKET", m.id)  # a removed market's comments are removal notices too (contract 7.1)
    out = []
    for cid, user, body, created, edited, deleted, hidden in rows:
        uid = UUID(str(user))
        state = "REMOVED" if hidden or removed_market else "DELETED" if deleted is not None else "VISIBLE"
        item: dict[str, Any] = {
            "comment_id": str(cid),
            "market_id": str(m.id),
            "state": state,
            "created_at": fmt(created),
            "edited_at": None if edited is None else fmt(edited),
            "is_mine": uid == me,
        }
        if state == "VISIBLE":
            item["text"] = body
        if uid in named:
            item |= {"author_kind": "MEMBER", "author": refs[uid]}
            if m.names_hidden:
                item["author_role"] = "RESOLVER"
        else:
            ref = visibility.participant_ref(m, member_ref=None, label=labels.get(uid))
            item |= {"author_kind": "PSEUDONYM", "author_pseudonym": ref["pseudonym"]}
        out.append(item)
    return out


def _row(db: Executor, m: Market, comment_id: UUID) -> tuple[Any, ...]:
    row = db.execute(
        f"SELECT {_COLUMNS} FROM market_comment c WHERE c.id = %s AND c.market_id = %s",
        (comment_id, m.id),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return tuple(row)


def comment_view(db: Executor, ctx: Ctx, m: Market, comment_id: UUID, me: UUID) -> dict[str, Any]:
    return _views(db, ctx, m, [_row(db, m, comment_id)], me)[0]


def list_page(
    db: Executor, ctx: Ctx, m: Market, me: UUID, *, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """Oldest first, keyset on ``(created_at, id)`` (immutable)."""
    after_t = None if after is None else datetime.fromisoformat(after[0])
    after_id = None if after is None else UUID(after[1])
    rows = db.execute(
        f"""SELECT {_COLUMNS} FROM market_comment c WHERE c.market_id = %s
              AND (%s::timestamptz IS NULL OR (c.created_at, c.id) > (%s::timestamptz, %s::uuid))
            ORDER BY c.created_at, c.id LIMIT %s""",
        (m.id, after_t, after_t, after_id, limit + 1),
    ).fetchall()
    page = [tuple(r) for r in rows[:limit]]
    position = None
    if len(rows) > limit:
        position = [page[-1][3].isoformat(), str(page[-1][0])]
    return _views(db, ctx, m, page, me), position


# --- writes ---------------------------------------------------------------------------------------------------------


def _member(tx: Tx, m: Market, user_id: UUID, *, open_required: bool) -> None:
    """Lock order steps 1 and 3 (no market lock, R6): community ``FOR SHARE`` and the caller's membership."""
    lock_community(tx, m.community_id, open_required=open_required)
    if user_id not in lock_members(tx, m.community_id, {user_id}):
        raise NotFound("No such resource.")


def post(tx: Tx, ctx: Ctx, rate_limits: limits.RateLimits, m: Market, *, user_id: UUID, text: str) -> dict[str, Any]:
    """``postComment`` effects after existence, validation and screening (in the ``Idempotency-Key`` transaction)."""
    limits.consume(
        tx,
        [
            rate_limits.limit("comment.user_minute", f"comment:user-min:{user_id}"),
            rate_limits.limit("comment.user_day", f"comment:user-day:{user_id}"),
            rate_limits.limit("comment.user_item_hour", f"comment:user-item-h:{user_id}:{m.id}"),
        ],
    )
    _member(tx, m, user_id, open_required=True)
    if m.status in UNCOMMENTABLE:
        raise InvalidState("Comments open with the market.")
    t = tx.now()
    if m.names_hidden and user_id != m.resolver_id:
        pseudonyms.assign(tx, k_member=ctx.k_member, market_id=m.id, community_id=m.community_id, user_id=user_id, t=t)
    comment_id = uuid7()
    tx.execute(
        """INSERT INTO market_comment (id, market_id, community_id, user_id, body, created_at)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (comment_id, m.id, m.community_id, user_id, text, t),
    )
    return comment_view(tx, ctx, m, comment_id, user_id)


def delete(tx: Tx, m: Market, *, comment_id: UUID, user_id: UUID) -> None:
    """``deleteComment``: the author only (row 23); naturally idempotent (an already deleted comment stays deleted)."""
    row = tx.execute(
        "SELECT user_id, deleted_at FROM market_comment WHERE id = %s AND market_id = %s FOR UPDATE",
        (comment_id, m.id),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    if UUID(str(row[0])) != user_id:
        raise Forbidden("Only the author can delete a comment.")
    if row[1] is None:
        tx.execute("UPDATE market_comment SET body = NULL, deleted_at = %s WHERE id = %s", (tx.now(), comment_id))


def hide(
    tx: Tx, ctx: Ctx, m: Market, *, comment_id: UUID, user_id: UUID, reason: str, report_id: UUID | None
) -> dict[str, Any]:
    """``hideComment`` (row 42: owner or admin; SEC-ST5): moderation action, hidden content, ``MODERATION_ACTION``
    log entry and ``COMMENT_HIDDEN`` audit event in one transaction. The log entry names the comment, never its
    author or a reporter."""
    lock_community(tx, m.community_id)
    if user_id not in lock_members(tx, m.community_id, {user_id}):
        raise NotFound("No such resource.")
    role = tx.execute(
        "SELECT role FROM membership WHERE community_id = %s AND user_id = %s", (m.community_id, user_id)
    ).fetchone()
    if role is None or role[0] not in ("OWNER", "ADMIN"):
        raise Forbidden("Only the community owner or an admin can hide comments.")
    _row(tx, m, comment_id)
    reason_code = DEFAULT_REASON_CODE
    if report_id is not None:
        rep = tx.execute(
            """SELECT category FROM report WHERE id = %s AND community_id = %s AND target_type = 'COMMENT'
                  AND target_id = %s""",
            (report_id, m.community_id, comment_id),
        ).fetchone()
        if rep is None:
            raise validation_failed([{"pointer": "/report_id", "code": "NOT_FOUND", "message": "no such report"}])
        reason_code = str(rep[0])
    if tx.execute(
        "SELECT 1 FROM hidden_content WHERE target_type = 'COMMENT' AND target_id = %s", (comment_id,)
    ).fetchone():
        raise InvalidState("The comment is already hidden.")
    t = tx.now()
    action_id = uuid7()
    tx.execute(
        """INSERT INTO moderation_action (id, community_id, actor_user_id, action, target_type, target_id, report_id,
                                          reason, t)
           VALUES (%s, %s, %s, 'HIDE', 'COMMENT', %s, %s, %s, %s)""",
        (action_id, m.community_id, user_id, comment_id, report_id, reason, t),
    )
    tx.execute(
        """INSERT INTO hidden_content (target_type, target_id, community_id, moderation_action_id, hidden_at)
           VALUES ('COMMENT', %s, %s, %s, %s)""",
        (comment_id, m.community_id, action_id, t),
    )
    case_id = report_id or uuid7()
    entry = log.append(
        tx, ctx.signer, community_id=m.community_id, entry_type="MODERATION_ACTION", source_id=action_id,
        payload=build_payload("MODERATION_ACTION", case_id=str(case_id), target_type="COMMENT",
                              target_id=str(comment_id), action="HIDE", reason_code=reason_code),
    )  # fmt: skip
    audit.append(
        tx, actor_kind="USER", actor_id=user_id, action="COMMENT_HIDDEN", target_type="market_comment",
        target_id=comment_id, community_id=m.community_id, reason=reason, case_id=str(case_id),
        details={"log_index": str(entry.index)},
    )  # fmt: skip
    return comment_view(tx, ctx, m, comment_id, user_id)
