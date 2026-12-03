"""Held challenges: the review request and its approval (stream A of M1.7; M1.7 integration contracts §7.5, §2.4; D96,
D79, D84).

A challenge whose text screening **holds** (a keyword, the name of a third member) creates nothing: :func:`hold` stores
a ``review_request`` of ``item_type CHALLENGE`` (the validated, normalised request as payload, the matched categories,
the screening version, ``expires_at = created + 72 h``, at most 3 pending per member and community) — no challenge row,
no YAP, no log entry, no feed item, no counter, invisible to the opponent and the arbiter (D79). The queue, the
listing and the expiry are the market module's (``markets.review_requests``, the request row is shared); the API layer
(``staff_moderation``) dispatches the decision of a ``CHALLENGE`` request to :func:`decide`.

:func:`decide` mirrors the market decision (lock order community ``FOR SHARE`` → the request ``FOR UPDATE`` →
memberships → ledger → log head → audit chain; a request is decided once, ``409 INVALID_STATE``
``ALREADY_DECIDED``):

* **Approval** re-runs the whole creation (:func:`yapbet.challenges.lifecycle.create_approved`) at the approval's
  ``now``: dates (``TIMES_NO_LONGER_VALID``), opponent and arbiter still active (``ROLE_NOT_AVAILABLE``), the
  community and its policy (``COMMUNITY_RULES_CHANGED``), SEC-MA1/CH3/CH4/CH5 (``SUBMITTER_NOT_ELIGIBLE``), personal
  data (``CONTENT_NOT_ALLOWED``), anything else including an insufficient balance (``NO_LONGER_VALID``); on success
  ``a`` is locked, ``CHALLENGE_CREATED`` is appended and ``review_request.challenge_id`` is set in one transaction. A
  failed re-validation is stored as ``APPROVAL_FAILED`` (the savepoint leaves nothing of the creation behind);
  ``exposure_frozen`` refuses the approval like a creation (``503 RESERVE_FROZEN``, the request stays pending).
* **Rejection** writes nothing member-visible: no log entry, no feed item, no counter. Three rejections in 30 days
  pause creation (SEC-MA1, existing).
* **Reasons (D84):** the submitter sees only author-facing reasons (the category of a rejection and/or the moderator's
  message; the failure class of a failed approval). The staff note, the matched categories and terms, the internal
  failure detail and staff identities never reach the author; the staff note is stored only in the restricted audit
  log (``audit_event.reason``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from psycopg.types.json import Jsonb

from yapbet.audit import events as audit
from yapbet.challenges import lifecycle
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InvalidState, NotFound, YapbetError
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.resolution.common import Ctx, lock_community

MAX_PENDING = 3
EXPIRY = timedelta(hours=72)

# Author-facing classes of a failed approval (the same fixed set as the market requests; ``review_request`` CHECK).
_TIMES = ("/accept_deadline", "/close_at")
_ROLES = ("/opponent_member_id", "/arbiter_member_id")
_COMMUNITY = ("COMMUNITY_CLOSED", "POLICY_DISALLOWS", "OVER_STAKE_CAP")
_SUBMITTER = ("NOT_FOUND", "CREATION_RESTRICTED", "FORBIDDEN", "NOT_ELIGIBLE")
_BY_CODE = {
    **dict.fromkeys(_COMMUNITY, "COMMUNITY_RULES_CHANGED"),
    **dict.fromkeys(_SUBMITTER, "SUBMITTER_NOT_ELIGIBLE"),
    "PROHIBITED_TOPIC": "CONTENT_NOT_ALLOWED",
}
_RETHROWN = ("INTERNAL_ERROR", "SERVICE_UNAVAILABLE", "RESERVE_FROZEN")


def hold(tx: Tx, held: lifecycle.Held) -> UUID:
    """Store a held submission (H1h); refuse a fourth pending one (RL-4: ``400 VALIDATION_FAILED`` ``TOO_MANY``)."""
    now: datetime = tx.now()
    row = tx.execute(
        """SELECT count(*) FROM review_request WHERE submitter_user_id = %s AND community_id = %s
              AND status = 'PENDING' AND expires_at > %s""",
        (held.user_id, held.community_id, now),
    ).fetchone()
    if row is not None and int(row[0]) >= MAX_PENDING:
        raise validation_failed(
            [
                {
                    "pointer": "",
                    "code": "TOO_MANY",
                    "message": "at most 3 of your submissions may await review in a community",
                }
            ]
        )
    rid = uuid7()
    tx.execute(
        """INSERT INTO review_request (id, community_id, submitter_user_id, item_type, payload, matched_categories,
                                       status, created_at, expires_at, screening_version)
           VALUES (%s, %s, %s, 'CHALLENGE', %s, %s, 'PENDING', %s, %s, %s)""",
        (rid, held.community_id, held.user_id, Jsonb(held.payload), list(held.categories), now, now + EXPIRY,
         held.screening_version),
    )  # fmt: skip
    return rid


def _failure_detail(exc: Exception) -> str:
    """The internal detail of a failed approval (restricted audit details only)."""
    if isinstance(exc, ProblemError) and exc.errors:
        parts = [f"{e.get('pointer') or '/'} {e.get('code')}" for e in exc.errors]
        return "The submission no longer passes creation validation: " + ", ".join(parts) + "."
    return f"The submission no longer passes creation validation: {getattr(exc, 'code', 'INVALID_STATE')}."


def failure_class(exc: Exception) -> str:
    """The author-facing class of a failed approval."""
    if isinstance(exc, ProblemError) and exc.errors:
        pointers = {str(e.get("pointer") or "") for e in exc.errors}
        if pointers & set(_TIMES):
            return "TIMES_NO_LONGER_VALID"
        return "ROLE_NOT_AVAILABLE" if pointers & set(_ROLES) else "NO_LONGER_VALID"
    return _BY_CODE.get(str(getattr(exc, "code", None)), "NO_LONGER_VALID")


def _lock(tx: Tx, request_id: UUID) -> tuple[UUID, UUID, dict[str, Any], str, datetime, str | None]:
    row = tx.lock(
        LockLevel.ITEM,
        """SELECT community_id, submitter_user_id, payload, status, expires_at, screening_version
             FROM review_request WHERE id = %s AND item_type = 'CHALLENGE' FOR UPDATE""",
        (request_id,),
        key=f"review_request:{request_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return UUID(str(row[0])), UUID(str(row[1])), dict(row[2]), str(row[3]), row[4], row[5]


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
) -> UUID | None:
    """Approve or reject a pending ``CHALLENGE`` request (module docstring); returns the created challenge's id
    (``None`` for a rejection or a failed approval). ``staff_note`` is internal (audit only)."""
    found = tx.execute(
        "SELECT community_id FROM review_request WHERE id = %s AND item_type = 'CHALLENGE'", (request_id,)
    ).fetchone()
    if found is None:
        raise NotFound("No such resource.")
    community_id_ = UUID(str(found[0]))
    community = lock_community(tx, community_id_)
    community_id, submitter, payload, status, expires_at, screening_version = _lock(tx, request_id)
    now: datetime = tx.now()
    if status != "PENDING" or now >= expires_at:
        raise InvalidState("The request was already decided or has expired.", params={"reason": "ALREADY_DECIDED"})
    created: UUID | None = None
    if decision == "APPROVE":
        failure: Exception | None = None
        try:
            with tx.conn.transaction():  # a savepoint: a failed re-validation leaves nothing of the creation behind
                ch = lifecycle.create_approved(
                    tx, ctx, community, submitter, lifecycle.ChallengeInput.from_payload(payload)
                )
                created = ch.id
        except (YapbetError, ProblemError) as exc:
            if getattr(exc, "code", None) in _RETHROWN:
                raise  # exposure_frozen refuses the approval like a creation; the request stays pending
            failure = exc
        if created is None:
            assert failure is not None
            cls = failure_class(failure)
            tx.execute(
                """UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = %s, decided_by_user_id = %s,
                          approval_failure = %s WHERE id = %s""",
                (now, staff_user_id, cls, request_id),
            )
            action = "STAFF_REVIEW_REQUEST_APPROVAL_FAILED"
            details: dict[str, Any] = {"decision": "APPROVE", "approval_failure": cls,
                                       "failure": _failure_detail(failure)[:500]}  # fmt: skip
        else:
            tx.execute(
                """UPDATE review_request SET status = 'APPROVED', decided_at = %s, decided_by_user_id = %s,
                          challenge_id = %s WHERE id = %s""",
                (now, staff_user_id, created, request_id),
            )
            action = "STAFF_REVIEW_REQUEST_APPROVED"
            details = {"decision": "APPROVE", "challenge_id": str(created)}
    else:
        if rejection_category is None and author_message is None:
            raise ValueError("a rejection needs a rejection_category or an author_message")
        tx.execute(
            """UPDATE review_request SET status = 'REJECTED', decided_at = %s, decided_by_user_id = %s,
                      rejection_category = %s, author_message = %s WHERE id = %s""",
            (now, staff_user_id, rejection_category, author_message, request_id),
        )
        action = "STAFF_REVIEW_REQUEST_REJECTED"
        details = {"decision": "REJECT", "rejection_category": rejection_category, "author_message": author_message}
    audit.append(
        tx,
        actor_kind="STAFF",
        actor_id=staff_user_id,
        action=action,
        target_type="review_request",
        target_id=request_id,
        community_id=community_id,
        reason=staff_note,
        details={**details, "screening_version": screening_version},
    )
    return created
