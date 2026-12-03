"""SEC-MA1 creation restriction, shared by market creation (``markets.lifecycle``) and challenge creation
(``challenges.lifecycle``) — moved here at the M1.6 integration (CR-A10) because the two item packages may not import
each other (layers contract): a rejection that completed 3 rejected submissions within 30 days pauses the
submitter's market **and challenge** creation for 7 days from that rejection (platform-wide; actioned reports join in
M1.8). Failed approvals (``APPROVAL_FAILED``) and expiries do not count."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from yapbet.errors import DomainError
from yapbet.resolution.common import Executor

RESTRICTION_REJECTIONS = 3  # SEC-MA1: 3 rejected submissions within 30 days ...
RESTRICTION_WINDOW = timedelta(days=30)
RESTRICTION_PERIOD = timedelta(days=7)  # ... pause creation for 7 days


class CreationRestricted(DomainError):  # noqa: N818 - named after its API code
    """SEC-MA1: market and challenge creation paused after 3 rejected submissions within 30 days."""

    code = "CREATION_RESTRICTED"
    http_status = 403


def creation_restricted(db: Executor, user_id: UUID, now: datetime) -> bool:
    """Whether SEC-MA1 pauses ``user_id``'s creation at ``now`` (read under the caller's community lock)."""
    row = db.execute(
        """SELECT EXISTS (
             SELECT 1 FROM review_request r
              WHERE r.submitter_user_id = %(u)s AND r.status = 'REJECTED' AND r.decided_at > %(since)s
                AND r.decided_at <= %(now)s
                AND (SELECT count(*) FROM review_request x
                      WHERE x.submitter_user_id = %(u)s AND x.status = 'REJECTED'
                        AND x.decided_at > r.decided_at - %(window)s AND x.decided_at <= r.decided_at) >= %(n)s)""",
        {"u": user_id, "since": now - RESTRICTION_PERIOD, "now": now, "window": RESTRICTION_WINDOW,
         "n": RESTRICTION_REJECTIONS},
    ).fetchone()  # fmt: skip
    return bool(row and row[0])
