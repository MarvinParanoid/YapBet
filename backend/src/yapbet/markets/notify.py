"""The one place where a market effect writes its in-app notifications (M1.8 integration; contracts §7.3, D111).

Every function runs in the transaction of the effect that calls it, after the effect's own writes, so the notification
exists exactly when the effect committed; the writers of :mod:`yapbet.notifications.inbox` are idempotent by
``dedupe_key`` (a replayed effect writes nothing twice) and leave out an item moderation has hidden. Recipients are
decided by public roles, membership or each member's own eligibility only (PRV-N1–N3)."""

from __future__ import annotations

from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.notifications import inbox


def needs_consent(tx: Tx, market_id: UUID) -> None:
    """The market awaits its subject's consent (M2)."""
    inbox.market_needs_consent(tx, market_id)


def draft_revised(tx: Tx, market_id: UUID, version: int) -> None:
    """D86: a new draft version (a text revision or the creator's declaration correction) invalidates the subject's
    earlier read: the subject is told once per version (no text, no hash in the notification)."""
    inbox.market_draft_revised(tx, market_id, version)


def closed(tx: Tx, market_id: UUID) -> None:
    """M5: the resolver is asked to propose the outcome."""
    inbox.market_closed_resolve(tx, market_id)


def proposed(tx: Tx, market_id: UUID) -> None:
    """M9 (resolver) or M9b (fallback admin): every active member."""
    inbox.resolution_proposed(tx, market_id)


def disputed(tx: Tx, market_id: UUID, dispute_id: UUID, reviewer_id: UUID | None) -> None:
    """M11: every active member; the named reviewer is asked to decide (no reviewer: the vote opens in the same
    transaction and :func:`vote_opened` follows)."""
    inbox.dispute_opened(tx, market_id)
    if reviewer_id is not None:
        inbox.dispute_needs_decider(tx, market_id, dispute_id, reviewer_id)


def vote_opened(tx: Tx, market_id: UUID, dispute_id: UUID) -> None:
    """M14a or M11 without a reviewer: the members of the electorate (their own eligibility)."""
    inbox.vote_opened(tx, market_id, dispute_id)


def settled(tx: Tx, market_id: UUID) -> None:
    """Settlement or void (every path ends in one of the two ``MARKET_SETTLED`` writers)."""
    inbox.market_settled(tx, market_id)
