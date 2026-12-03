"""The operator identity reveal (M1.8 integration contracts §7.7, D116, D42 policy §7–§9; stream C).

The **only** way an identity leaves the pseudonymous model of a names-hidden market: ``staffRevealIdentity``, an HTTP
operation for the OPERATOR role (coordinator decision Q-C1; the route hides it with ``404`` from every other principal),
behind the staff step-up (re-authentication within 5 minutes, SEC-ST3). No ordinary moderation, notification,
settlement or dispute endpoint carries an identity, and there is no bulk form: one request names one case and one
pseudonym of one market and returns that one account's display name and e-mail address.

A request needs (D42 §5.4, §8):

* a **case id** — the id of an existing report (the moderation case); the market named must be the market the reported
  content belongs to (a market, a comment on it or its evidence), in the report's community — so a reveal can never
  reach
  wider than the case (minimal scope; a case about a challenge, which has no pseudonyms, cannot reveal anything);
* a **permitted ground** of ``G1`` (authority request), ``G2`` (serious abuse) or ``G4`` (settlement or dispute
  integrity);
  ``G3`` (own request) is refused here — it never exposes another member (D42 §3) and is handled through the member's
  own data export;
* a **written justification** (20–2000 characters). Only its SHA-256 and length are audited; the text is the operator's
  case file (minimal duplication of sensitive data, D42 §8.2);
* optionally a **notification exception** (a reason and a review date) when notifying the member must be withheld
  (D42 §9.2). Without it the affected member is told in-app, in the same transaction: the ground, the recipient category
  and the field categories (never the values, never the operator).

The audit event ``IDENTITY_REVEALED`` (hash-chained, same transaction) holds references and field categories only: the
operator, the case id, the ground, the justification hash, the market and pseudonym label, the field categories and the
notification status (with the exception's reason and review date when withheld) — **never** the revealed values. Nothing
is written to the community log. At most 3 reveals per operator and day (OpenAPI). A repeated reveal of the same subject
in the same case is a new audited event.

Residual risks stay documented (D116): direct database access by the operator, and the idempotency record of the
request, which stores the response for 24 hours like every other operation (it is deleted by retention).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import InvalidState, NotFound
from yapbet.identity.suspension import audit_event_id
from yapbet.moderation import reports
from yapbet.notifications import inbox
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import lock_community

GROUNDS = ("G1", "G2", "G4")  # G3 never reveals another member (D42 §3)
REVEALS_PER_DAY = 3  # OpenAPI: "At most 3 per day"
FIELDS = ["display_name", "email"]


@dataclass(frozen=True, slots=True)
class NotificationException:
    reason: str
    review_on: date


def reveal(
    tx: Tx, *, staff_user_id: UUID, case_id: UUID, ground: str, justification: str, market_id: UUID, pseudonym: int,
    exception: NotificationException | None
) -> dict[str, Any]:  # fmt: skip
    if ground not in GROUNDS:
        raise validation_failed([{"pointer": "/ground", "code": "NOT_ALLOWED", "message": "G1, G2 or G4"}])
    limits.consume(
        tx,
        [
            limits.Limit(
                f"identity_reveal:staff:{staff_user_id}", limits.DAY, REVEALS_PER_DAY, "identity_reveal.staff_day"
            )
        ],
    )
    now = tx.now()
    if exception is not None and exception.review_on <= now.date():
        raise validation_failed([{"pointer": "/notification_exception/review_on", "code": "OUT_OF_RANGE",
                                  "message": "a future review date"}])  # fmt: skip
    case = tx.execute("SELECT community_id, target_type, target_id FROM report WHERE id = %s", (case_id,)).fetchone()
    if case is None:
        raise NotFound("No such moderation case.")
    community_id = UUID(str(case[0]))
    lock_community(tx, community_id)
    try:
        target = reports.resolve_target(tx, str(case[1]), UUID(str(case[2])))
    except NotFound:  # the reported content may be gone or hidden; the case then names no market
        target = None
    in_case = tx.execute(
        "SELECT 1 FROM market WHERE id = %s AND community_id = %s AND visibility = 'NAMES_HIDDEN'",
        (market_id, community_id),
    ).fetchone()
    if in_case is None or target is None or target.market_id != market_id:
        raise validation_failed([{"pointer": "/market_id", "code": "NOT_ALLOWED",
                                  "message": "the market is not the one the case is about"}])  # fmt: skip
    subject = tx.execute(
        "SELECT user_id FROM market_pseudonym WHERE market_id = %s AND label = %s", (market_id, pseudonym)
    ).fetchone()
    if subject is None:
        raise NotFound("No such pseudonym in this market.")
    user_id = UUID(str(subject[0]))
    ident = tx.execute("SELECT display_name, email FROM app_user WHERE id = %s", (user_id,)).fetchone()
    if ident is None or ident[0] is None or ident[1] is None:
        raise InvalidState("The account holds no identity any more (erased).")
    reveal_id = uuid7()
    notified = False
    details: dict[str, Any] = {
        "ground": ground, "justification_sha256": hashlib.sha256(justification.encode("utf-8")).hexdigest(),
        "justification_length": str(len(justification)), "subject_kind": "PSEUDONYM", "market_id": str(market_id),
        "pseudonym": str(pseudonym), "fields": FIELDS, "recipient": "OPERATOR", "reveal_id": str(reveal_id),
    }  # fmt: skip
    if exception is None:
        notified = inbox.identity_revealed(
            tx, user_id=user_id, community_id=community_id, market_id=market_id, ground=ground, fields=FIELDS,
            recipient_category="OPERATOR", reveal_id=reveal_id,
        )  # fmt: skip
        details["notification"] = "SENT"
    else:
        details.update(
            notification="WITHHELD", exception_reason=exception.reason, review_on=exception.review_on.isoformat()
        )
    seq = audit.append(
        tx, actor_kind="STAFF", actor_id=staff_user_id, action="IDENTITY_REVEALED", target_type="app_user",
        target_id=user_id, community_id=community_id, reason=ground, case_id=str(case_id), details=details,
    )  # fmt: skip
    row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (seq,)).fetchone()
    assert row is not None
    return {
        "reveal_id": str(reveal_id), "report_id": str(case_id), "audit_event_id": str(audit_event_id(bytes(row[0]))),
        "user_notified": notified, "user_id": str(user_id), "display_name": str(ident[0]), "email": str(ident[1]),
    }  # fmt: skip


def reference(result: dict[str, Any]) -> dict[str, Any]:
    """What the idempotency record keeps of a reveal: the reference only (case, reveal, audit event, notification flag),
    never the identity fields (M1.8 contracts §7.7). A replay returns exactly this."""
    return {k: result[k] for k in ("reveal_id", "report_id", "audit_event_id", "user_notified")}
