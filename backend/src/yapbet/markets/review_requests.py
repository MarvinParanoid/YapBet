"""Held review requests (SEC-MO6/MO7, D67, D79; stream A of M1.6, contracts §2.1).

* :func:`hold` — ``createMarket``'s ``202`` path: a ``review_request`` row (submitter, community, normalised payload,
  matched categories, screening version, ``expires_at = created + 72 h``); no market, no YAP, no log entry, nothing
  any other member sees. At most 3 pending per member and community (RL-4: ``400 VALIDATION_FAILED`` ``TOO_MANY``,
  not ``429``); the caller already consumed the creation rate limits, whose counter rows serialise concurrent
  submissions of one member in one community.
* :func:`decide` — ``staffDecideReviewRequest`` (OPERATOR/MODERATOR, row 44): lock order community ``FOR SHARE`` →
  the request ``FOR UPDATE`` (item level) → memberships → ledger → log head → audit chain. A request is decided once
  (``409 INVALID_STATE`` ``ALREADY_DECIDED``). **Approval** runs the normal M1/M2 transition with validation re-run
  (``lifecycle.create_approved``): a subject still needs consent (``PENDING_CONSENT``, never ``OPEN``); a past close
  time or a lost membership fails — the creation is rolled back to a savepoint and the request is decided
  ``APPROVAL_FAILED`` (stored, decided once; M1.6 integration CR-A6) with a fixed author-facing failure class
  (:data:`APPROVAL_FAILURES`; the internal detail — pointers and codes — goes to the audit details only); the staff
  member gets the decided request (``200``). **Rejection** writes nothing member-visible. Both are audit-only (D79,
  SEC-ST5): ``STAFF_REVIEW_REQUEST_APPROVED`` / ``_REJECTED`` / ``_APPROVAL_FAILED`` with the **staff note** as the
  audit reason, target ``review_request``; no ``MODERATION_ACTION`` entry and no ``moderation_action`` row. An
  approved market appears through its own ``MARKET_OPENED`` (with a subject: only after consent).
* **Reasons (owner decision 5 of the M1.6 acceptance):** the submitter sees only author-facing reasons — for a
  rejection the category (X1–X16, optional) and/or the moderator's ``author_message`` (at least one of them); for a
  failed approval the failure class. The staff note, the matched screening categories and terms, the internal failure
  detail, reporter identities and staff identities never reach the submitter; the staff note is stored only in the
  restricted audit log (``audit_event.reason``, visible to operators and moderators, SEC-AL6).
* :func:`expire_one` / :func:`due` — the 72 h expiry (a decision request's own pre-step; the worker hook I wires).
* :func:`list_for_staff` (oldest pending first), :func:`list_for_user` (the submitter's own, newest first, with the
  private decision status and the author-facing reason, D79).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from psycopg.types.json import Jsonb

from yapbet.audit import events as audit
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InvalidState, NotFound, YapbetError
from yapbet.markets import lifecycle
from yapbet.markets.core import Market, field_error
from yapbet.platform.errors import ProblemError
from yapbet.resolution.common import Ctx, Executor, fmt, lock_community

MAX_PENDING = 3
EXPIRY = timedelta(hours=72)


@dataclass(frozen=True, slots=True)
class ReviewRequest:
    id: UUID
    community_id: UUID
    submitter_id: UUID
    item_type: str
    payload: dict[str, Any]
    categories: tuple[str, ...]
    status: str
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    decided_by: UUID | None
    screening_version: str | None
    market_id: UUID | None
    rejection_category: str | None
    author_message: str | None
    approval_failure: str | None
    challenge_id: UUID | None = None  # M1.7: the challenge created by approving a held CHALLENGE request

    def status_at(self, now: datetime) -> str:
        """The status as the submitter and staff see it: an untouched request past its expiry is ``EXPIRED`` even
        before the expiry job wrote it."""
        return "EXPIRED" if self.status == "PENDING" and now >= self.expires_at else self.status


def _row(r: tuple[Any, ...]) -> ReviewRequest:
    return ReviewRequest(
        UUID(str(r[0])), UUID(str(r[1])), UUID(str(r[2])), str(r[3]), dict(r[4]), tuple(r[5]), str(r[6]), r[7], r[8],
        r[9], None if r[10] is None else UUID(str(r[10])), r[11], None if r[12] is None else UUID(str(r[12])),
        None if r[13] is None else str(r[13]), r[14], r[15], None if r[16] is None else UUID(str(r[16])),
    )  # fmt: skip


def get(db: Executor, request_id: UUID) -> ReviewRequest | None:
    row = db.execute(
        """SELECT id, community_id, submitter_user_id, item_type, payload, matched_categories, status, created_at,
                  expires_at, decided_at, decided_by_user_id, screening_version, market_id, rejection_category,
                  author_message, approval_failure, challenge_id
             FROM review_request WHERE id = %s""",
        (request_id,),
    ).fetchone()
    return None if row is None else _row(row)


def _lock(tx: Tx, request_id: UUID) -> ReviewRequest:
    row = tx.lock(
        LockLevel.ITEM,
        """SELECT id, community_id, submitter_user_id, item_type, payload, matched_categories, status, created_at,
                  expires_at, decided_at, decided_by_user_id, screening_version, market_id, rejection_category,
                  author_message, approval_failure, challenge_id
             FROM review_request WHERE id = %s FOR UPDATE""",
        (request_id,),
        key=f"review_request:{request_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return _row(row)


# --- the held path of createMarket ------------------------------------------------------------------------------------


def hold(tx: Tx, held: lifecycle.Held) -> ReviewRequest:
    """Store a held submission (SEC-MO6); refuse a fourth pending one (SEC-MO7, RL-4)."""
    now: datetime = tx.now()
    row = tx.execute(
        """SELECT count(*) FROM review_request WHERE submitter_user_id = %s AND community_id = %s
              AND status = 'PENDING' AND expires_at > %s""",
        (held.user_id, held.community_id, now),
    ).fetchone()
    if row is not None and int(row[0]) >= MAX_PENDING:
        raise field_error("", "TOO_MANY", "at most 3 of your submissions may await review in a community")
    rid = uuid7()
    tx.execute(
        """INSERT INTO review_request (id, community_id, submitter_user_id, item_type, payload, matched_categories,
                                       status, created_at, expires_at, screening_version)
           VALUES (%s, %s, %s, 'MARKET', %s, %s, 'PENDING', %s, %s, %s)""",
        (rid, held.community_id, held.user_id, Jsonb(held.payload), list(held.categories), now, now + EXPIRY,
         held.screening_version),
    )  # fmt: skip
    rr = get(tx, rid)
    assert rr is not None
    return rr


# --- expiry -----------------------------------------------------------------------------------------------------------


def expire_one(tx: Tx, request_id: UUID) -> bool:
    """An untouched request past ``expires_at`` becomes ``EXPIRED`` (nothing else is written); used as a decision
    request's own committed pre-step and by the worker (one transaction per id from :func:`due`)."""
    rr = get(tx, request_id)
    if rr is None or rr.status != "PENDING" or tx.now() < rr.expires_at:
        return False
    lock_community(tx, rr.community_id)
    rr = _lock(tx, request_id)
    if rr.status != "PENDING" or tx.now() < rr.expires_at:
        return False
    tx.execute("UPDATE review_request SET status = 'EXPIRED', decided_at = %s WHERE id = %s", (tx.now(), rr.id))
    return True


def due(db: Executor, limit: int = 50) -> list[UUID]:
    """Expiry candidates for the worker (read without locks)."""
    rows = db.execute(
        """SELECT id FROM review_request WHERE status = 'PENDING' AND expires_at <= yb_now()
            ORDER BY expires_at, id LIMIT %s""",
        (limit,),
    ).fetchall()
    return [UUID(str(r[0])) for r in rows]


# --- staffDecideReviewRequest -----------------------------------------------------------------------------------------


# Author-facing classes of a failed approval (owner decision 5): what the submitter can understand and correct, never
# the internal detail (which member, which rule pointer, which screening category).
APPROVAL_FAILURES = (
    "TIMES_NO_LONGER_VALID",  # the close or resolve time no longer fits (e.g. now in the past)
    "ROLE_NOT_AVAILABLE",  # a member named as resolver, reviewer or subject can no longer take that role
    "COMMUNITY_RULES_CHANGED",  # the community closed, shrank or no longer allows this kind of market
    "SUBMITTER_NOT_ELIGIBLE",  # the submitter can no longer create markets there
    "CONTENT_NOT_ALLOWED",  # the current screening refuses the text (personal data)
    "NO_LONGER_VALID",  # any other creation rule
)
_TIMES = ("/close_at", "/resolve_by")
_ROLES = ("/resolver_member_id", "/reviewer_member_id", "/subject_member_id")
_COMMUNITY = ("COMMUNITY_CLOSED", "COMMUNITY_TOO_SMALL", "NAMES_HIDDEN_NEEDS_4_MEMBERS", "POLICY_DISALLOWS")
_SUBMITTER = ("NOT_FOUND", "CREATION_RESTRICTED", "FORBIDDEN", "NOT_ELIGIBLE")
_BY_CODE = {
    **dict.fromkeys(_COMMUNITY, "COMMUNITY_RULES_CHANGED"),
    **dict.fromkeys(_SUBMITTER, "SUBMITTER_NOT_ELIGIBLE"),
    "PROHIBITED_TOPIC": "CONTENT_NOT_ALLOWED",
}


def _failure_detail(exc: Exception) -> str:
    """The internal detail of a failed approval (restricted audit details only)."""
    if isinstance(exc, ProblemError) and exc.errors:
        parts = [f"{e.get('pointer') or '/'} {e.get('code')}" for e in exc.errors]
        return "The submission no longer passes creation validation: " + ", ".join(parts) + "."
    return f"The submission no longer passes creation validation: {getattr(exc, 'code', 'INVALID_STATE')}."


def failure_class(exc: Exception) -> str:
    """The author-facing class (:data:`APPROVAL_FAILURES`) of a failed approval."""
    if isinstance(exc, ProblemError) and exc.errors:
        pointers = {str(e.get("pointer") or "") for e in exc.errors}
        if pointers & set(_TIMES):
            return "TIMES_NO_LONGER_VALID"
        return "ROLE_NOT_AVAILABLE" if pointers & set(_ROLES) else "NO_LONGER_VALID"
    return _BY_CODE.get(str(getattr(exc, "code", None)), "NO_LONGER_VALID")


def decide(
    tx: Tx,
    ctx: Ctx,
    *,
    request_id: UUID,
    staff_user_id: UUID,
    decision: str,
    staff_note: str,
    rejection_category: str | None,
    author_message: str | None,
) -> tuple[ReviewRequest, Market | None]:
    """Approve or reject a pending request (module docstring). ``staff_note`` is internal (audit only);
    ``rejection_category`` and ``author_message`` are the author-facing reason of a rejection (the API refuses them on
    an approval and requires one of them on a rejection). Returns the decided request and the created market."""
    found = get(tx, request_id)
    if found is None:
        raise NotFound("No such resource.")
    community = lock_community(tx, found.community_id)
    rr = _lock(tx, request_id)
    now: datetime = tx.now()
    if rr.status_at(now) != "PENDING":
        raise InvalidState("The request was already decided or has expired.", params={"reason": "ALREADY_DECIDED"})
    market: Market | None = None
    if decision == "APPROVE":
        failure: Exception | None = None
        try:
            with tx.conn.transaction():  # a savepoint: a failed re-validation leaves nothing of the creation behind
                market = lifecycle.create_approved(
                    tx, ctx, community, rr.submitter_id, lifecycle.MarketInput.from_payload(rr.payload)
                )
        except (YapbetError, ProblemError) as exc:
            if getattr(exc, "code", None) in ("INTERNAL_ERROR", "SERVICE_UNAVAILABLE"):
                raise
            failure = exc
        if market is None:
            # CR-A6: APPROVAL_FAILED is stored (decided once) with the author-facing failure class only (decision 5)
            assert failure is not None
            cls = failure_class(failure)
            tx.execute(
                """UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = %s, decided_by_user_id = %s,
                          approval_failure = %s WHERE id = %s""",
                (now, staff_user_id, cls, rr.id),
            )
            action = "STAFF_REVIEW_REQUEST_APPROVAL_FAILED"
            details: dict[str, Any] = {"decision": "APPROVE", "approval_failure": cls,
                                       "failure": _failure_detail(failure)[:500]}  # fmt: skip
        else:
            tx.execute(
                """UPDATE review_request SET status = 'APPROVED', decided_at = %s, decided_by_user_id = %s,
                          market_id = %s WHERE id = %s""",
                (now, staff_user_id, market.id, rr.id),
            )
            action = "STAFF_REVIEW_REQUEST_APPROVED"
            details = {"decision": "APPROVE", "market_id": str(market.id), "market_status": market.status}
    else:
        if rejection_category is None and author_message is None:
            raise ValueError("a rejection needs a rejection_category or an author_message")
        tx.execute(
            """UPDATE review_request SET status = 'REJECTED', decided_at = %s, decided_by_user_id = %s,
                      rejection_category = %s, author_message = %s WHERE id = %s""",
            (now, staff_user_id, rejection_category, author_message, rr.id),
        )
        action = "STAFF_REVIEW_REQUEST_REJECTED"
        details = {"decision": "REJECT", "rejection_category": rejection_category, "author_message": author_message}
    audit.append(
        tx,
        actor_kind="STAFF",
        actor_id=staff_user_id,
        action=action,
        target_type="review_request",
        target_id=rr.id,
        community_id=rr.community_id,
        reason=staff_note,
        details={**details, "screening_version": rr.screening_version},
    )
    decided = get(tx, rr.id)
    assert decided is not None
    return decided, market


# --- views and lists --------------------------------------------------------------------------------------------------


def _created_item(rr: ReviewRequest) -> dict[str, str] | None:
    if rr.market_id is not None:
        return {"type": "MARKET", "id": str(rr.market_id)}
    if rr.challenge_id is not None:
        return {"type": "CHALLENGE", "id": str(rr.challenge_id)}
    return None


def view(rr: ReviewRequest, now: datetime) -> dict[str, Any]:
    """``ReviewRequest`` (OpenAPI) — the submitter's private decision status (D79) with author-facing reasons only
    (owner decision 5): ``rejection_category`` and ``author_message`` of a rejection, ``approval_failure`` of a failed
    approval. Never the staff note, the deciding staff member, the matched categories or terms, or any internal
    failure detail (those stay in the restricted audit log and the staff queue)."""
    status = rr.status_at(now)
    return {
        "review_request_id": str(rr.id),
        "community_id": str(rr.community_id),
        "kind": rr.item_type,
        "status": status,
        "title": str(rr.payload.get("claim" if rr.item_type == "CHALLENGE" else "question", ""))[:200],
        "created_at": fmt(rr.created_at),
        "expires_at": fmt(rr.expires_at),
        "decided_at": None if rr.decided_at is None else fmt(rr.decided_at),
        "created_item": _created_item(rr),
        "rejection_category": rr.rejection_category,
        "author_message": rr.author_message,
        "approval_failure": rr.approval_failure,
    }


def staff_view(rr: ReviewRequest, now: datetime) -> dict[str, Any]:
    """``StaffReviewRequest``: the submission as submitted and the matched categories (``MEMBER_NAMED`` included)."""
    return {
        "review_request": view(rr, now),
        "submitter_user_id": str(rr.submitter_id),
        # a held challenge's private probability (D94) is kept for the approval but never shown to staff
        "payload": {k: v for k, v in rr.payload.items() if k != "probability"},
        "matched_categories": list(rr.categories),
        "screening_version": rr.screening_version,
    }


def _position(after: list[str] | None) -> tuple[datetime | None, UUID | None]:
    return (None, None) if after is None else (datetime.fromisoformat(after[0]), UUID(after[1]))


def list_for_staff(
    db: Executor, *, limit: int, after: list[str] | None, now: datetime
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """The queue: pending, not yet expired, oldest first; keyset ``(created_at, id)``."""
    t, last = _position(after)
    rows = db.execute(
        """SELECT id, community_id, submitter_user_id, item_type, payload, matched_categories, status, created_at,
                  expires_at, decided_at, decided_by_user_id, screening_version, market_id, rejection_category,
                  author_message, approval_failure, challenge_id
             FROM review_request
            WHERE status = 'PENDING' AND expires_at > %(now)s
              AND (%(t)s::timestamptz IS NULL OR (created_at, id) > (%(t)s::timestamptz, %(id)s::uuid))
            ORDER BY created_at, id LIMIT %(n)s""",
        {"now": now, "t": t, "id": last, "n": limit + 1},
    ).fetchall()
    page = [_row(r) for r in rows[:limit]]
    nxt = [page[-1].created_at.isoformat(), str(page[-1].id)] if len(rows) > limit else None
    return [staff_view(rr, now) for rr in page], nxt


def list_for_user(
    db: Executor, user_id: UUID, *, community_id: UUID | None, limit: int, after: list[str] | None, now: datetime
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """The submitter's own requests, newest first; keyset ``(created_at, id)`` descending."""
    t, last = _position(after)
    rows = db.execute(
        """SELECT id, community_id, submitter_user_id, item_type, payload, matched_categories, status, created_at,
                  expires_at, decided_at, decided_by_user_id, screening_version, market_id, rejection_category,
                  author_message, approval_failure, challenge_id
             FROM review_request
            WHERE submitter_user_id = %(u)s AND (%(c)s::uuid IS NULL OR community_id = %(c)s::uuid)
              AND (%(t)s::timestamptz IS NULL OR (created_at, id) < (%(t)s::timestamptz, %(id)s::uuid))
            ORDER BY created_at DESC, id DESC LIMIT %(n)s""",
        {"u": user_id, "c": community_id, "t": t, "id": last, "n": limit + 1},
    ).fetchall()
    page = [_row(r) for r in rows[:limit]]
    nxt = [page[-1].created_at.isoformat(), str(page[-1].id)] if len(rows) > limit else None
    return [view(rr, now) for rr in page], nxt
