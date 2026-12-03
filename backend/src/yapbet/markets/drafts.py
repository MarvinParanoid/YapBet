"""The consent-draft hash (D69; revision 0009 g; M1.6 integration contracts §5.7). Pure; owned by stream A after the
foundation (A writes ``market_draft`` and ``market_consent`` in ``markets/lifecycle.py``).

``draft_hash = SHA-256("yapbet/v1/market-draft" ‖ JCS(fields))`` over everything the subject consents to: the draft
text and every term of the market that the rules record will commit at opening. It is an internal binding value
(``market_draft.draft_hash``, ``market_consent.draft_hash``), not a canonical record: no canonical format changes.
A consent request must echo the hash of the version it consents to; a different text or term is a different hash, so
a material change after the subject read the draft invalidates that consent.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from yapbet_canonical import canonicalize

from yapbet.resolution.common import fmt

DOMAIN = b"yapbet/v1/market-draft"


@dataclass(frozen=True, slots=True)
class DraftTerms:
    community_id: UUID
    market_id: UUID
    version: int
    question: str
    yes_means: str
    source_text: str
    close_at: datetime
    resolve_by: datetime
    ambiguity_rule: str
    visibility: str
    creator_id: UUID
    resolver_id: UUID
    reviewer_id: UUID | None
    subject_id: UUID
    policy_version: int
    creator_influence: str  # D76: the creator's declaration YES / NO / UNSURE at this draft version


def draft_hash(terms: DraftTerms) -> bytes:
    fields = {
        "community_id": str(terms.community_id),
        "market_id": str(terms.market_id),
        "version": str(terms.version),
        "question": terms.question,
        "yes_means": terms.yes_means,
        "source": terms.source_text,
        "close_at": fmt(terms.close_at),
        "resolve_by": fmt(terms.resolve_by),
        "ambiguity_rule": terms.ambiguity_rule,
        "visibility": terms.visibility,
        "creator": str(terms.creator_id),
        "resolver": str(terms.resolver_id),
        "reviewer": None if terms.reviewer_id is None else str(terms.reviewer_id),
        "subject": str(terms.subject_id),
        "policy_version": str(terms.policy_version),
        "creator_influence": terms.creator_influence,
    }
    return hashlib.sha256(DOMAIN + canonicalize(fields)).digest()
