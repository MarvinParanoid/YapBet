"""M1.6 retention parts (privacy §5 rows 18, 41, 42; M1.6 integration contracts §12 item 2), run by the worker's
retention step as ``yapbet_maintenance`` in one transaction each (idempotent; a rerun deletes nothing new):

* consent drafts and decisions (row 41): 30 days after the market opened (rules v1 then holds the text) or was
  rejected; decisions first (they reference their draft);
* review requests (row 18): 30 days after the decision or the expiry (``decided_at``; ``APPROVED``, ``REJECTED``,
  ``EXPIRED``, ``APPROVAL_FAILED``).

(The promoted provisional grant e-mail identifiers of row 42 are purged by ``identity.retention``.)

Only counts are logged (PRV-D3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

RETENTION_DAYS = 30  # rows 18 and 41 (the SQL below spells it out: statements are literal)


@dataclass(frozen=True, slots=True)
class MarketsPurge:
    consents: int
    drafts: int
    review_requests: int

    @property
    def total(self) -> int:
        return self.consents + self.drafts + self.review_requests


def run(conn: Any) -> MarketsPurge:
    """The parts above on a maintenance-role connection (the caller commits)."""
    ended = """SELECT id FROM market
                WHERE (opened_at IS NOT NULL AND opened_at < yb_now() - interval '30 days')
                   OR (status = 'REJECTED' AND ended_at < yb_now() - interval '30 days')"""
    consents = conn.execute(f"DELETE FROM market_consent WHERE market_id IN ({ended})").rowcount
    drafts = conn.execute(f"DELETE FROM market_draft WHERE market_id IN ({ended})").rowcount
    requests = conn.execute(
        """DELETE FROM review_request
            WHERE status <> 'PENDING' AND decided_at < yb_now() - interval '30 days'"""
    ).rowcount
    return MarketsPurge(int(consents), int(drafts), int(requests))
