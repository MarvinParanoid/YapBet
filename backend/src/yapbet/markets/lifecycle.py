"""Market lifecycle and moderation entry (stream A of M1.6; M1.6 integration contracts §2.1): creation (M1; the
M1.3 Open creation, unchanged by the split), and — added by stream A — screening at creation (D68), held review
requests (D67), subject consent with drafts (M2–M4, D69), clarifications (REQ-M4), creator cancel (M6) and the SEC-MA2
declaration (D71). Admin cancel (M7) is not in this version (D66).

Frozen signatures used by other modules: :func:`create` (API), :func:`expire_consent` (``core.advance`` hook).
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import InternalError, NotFound
from yapbet.ledger import escrow
from yapbet.markets.core import (
    MAX_CLOSE_AHEAD,
    MAX_RESOLVE_AFTER_CLOSE,
    MIN_CLOSE_AHEAD,
    Market,
    append,
    field_error,
    get,
)
from yapbet.resolution.common import (
    Ctx,
    active_member_ids,
    cmid,
    fmt,
    lock_community,
    lock_members,
    policy,
    user_for_member_id,
)
from yapbet.resolution.errors import CommunityTooSmall

# --- M1: create ------------------------------------------------------------------------------------------------------


def create(
    tx: Tx,
    ctx: Ctx,
    *,
    community_id: UUID,
    user_id: UUID,
    question: str,
    yes_criteria: str,
    source: str,
    close_at: datetime,
    resolve_by: datetime,
    ambiguity_rule: str,
    resolver_member_id: UUID | None,
    reviewer_member_id: UUID | None,
) -> tuple[Market, dict[str, Any]]:
    """M1: an ``OPEN`` market with rules v1 committed (C1), its ``MARKET_ESCROW`` account and ``MARKET_OPENED``.

    Returns the market and its rules record. The record's salt is stored in ``market_rules.salt`` (revision 0007,
    contracts §13 G-10) so the record can be re-presented to members; no operation of the slice returns it yet."""
    community = lock_community(tx, community_id, open_required=True)
    now: datetime = tx.now()
    if close_at < now + MIN_CLOSE_AHEAD:
        raise field_error("/close_at", "TOO_EARLY", "close_at must be at least 15 minutes ahead")
    if close_at > now + MAX_CLOSE_AHEAD:
        raise field_error("/close_at", "TOO_LATE", "close_at must be at most 365 days ahead")
    if resolve_by < close_at:
        raise field_error("/resolve_by", "TOO_EARLY", "resolve_by must not be before close_at")
    if resolve_by > close_at + MAX_RESOLVE_AFTER_CLOSE:
        raise field_error("/resolve_by", "TOO_LATE", "resolve_by must be within 30 days of close_at")
    resolver = user_id
    if resolver_member_id is not None:
        found = user_for_member_id(tx, ctx.k_member, community_id, resolver_member_id)
        if found is None:
            raise field_error("/resolver_member_id", "NOT_A_MEMBER", "not an active member of this community")
        resolver = found
    reviewer = None
    if reviewer_member_id is not None:
        reviewer = user_for_member_id(tx, ctx.k_member, community_id, reviewer_member_id)
        if reviewer is None:
            raise field_error("/reviewer_member_id", "NOT_A_MEMBER", "not an active member of this community")
        if reviewer == resolver:
            raise field_error("/reviewer_member_id", "MUST_DIFFER", "the reviewer must differ from the resolver")
    active = lock_members(tx, community_id, {user_id, resolver} | ({reviewer} if reviewer else set()))
    if user_id not in active:
        raise NotFound("No such resource.")
    if resolver not in active:
        raise field_error("/resolver_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if reviewer is not None and reviewer not in active:
        raise field_error("/reviewer_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if len(active_member_ids(tx, community_id)) < 2:
        raise CommunityTooSmall("Markets need at least 2 active members.")
    pol = policy(tx, community_id, community.policy_version)
    market_id = uuid7()
    tx.execute(
        """INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id,
                               reviewer_user_id, visibility, ambiguity_rule, status, close_at, resolve_by, opened_at,
                               last_event_at, last_seq, next_due_at, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, 'OPEN', %s, 'OPEN', %s, %s, %s, %s, 0, %s, %s)""",
        (
            market_id,
            community_id,
            pol.version,
            user_id,
            resolver,
            reviewer,
            ambiguity_rule,
            close_at,
            resolve_by,
            now,
            now,
            close_at,
            now,
        ),
    )
    rules_salt = secrets.token_bytes(32)
    rules = build_record(
        "yapbet.rules/1",
        community_id=str(community_id),
        market_id=str(market_id),
        rules_version="1",
        creator=cmid(ctx, community_id, user_id),
        question=question,
        yes_means=yes_criteria,
        source=source,
        language=community.language,
        close_at=fmt(close_at),
        resolve_by=fmt(resolve_by),
        resolver=cmid(ctx, community_id, resolver),
        reviewer=None if reviewer is None else cmid(ctx, community_id, reviewer),
        ambiguity_rule=ambiguity_rule,
        visibility="OPEN",
        subject=None,
        subject_consented_at=None,
        resolver_may_predict=pol.resolver_may_predict,
        subject_may_predict=pol.subject_may_predict,
        min_stake=str(pol.min_stake),
        stake_cap=str(pol.stake_cap),
        dispute_window_seconds=str(pol.dispute_window_s),
        policy_version=str(pol.version),
        opened_at=fmt(now),
        salt=rules_salt.hex(),
    )
    commitment = record_hash(rules)
    tx.execute(
        """INSERT INTO market_rules (market_id, version, community_id, question, yes_means, source_text,
                                     author_user_id, created_at, commitment_hash, salt)
           VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (market_id, community_id, question, yes_criteria, source, user_id, now, commitment, rules_salt),
    )
    escrow.open_market_escrow(tx, market_id, community_id)
    m = get(tx, market_id)
    assert m is not None
    append(
        tx,
        ctx,
        m,
        "MARKET_OPENED",
        market_id,
        {
            "market_id": str(market_id),
            "rules_hash": commitment.hex(),
            "visibility": "OPEN",
            "creator": cmid(ctx, community_id, user_id),
            "resolver": cmid(ctx, community_id, resolver),
            "close_at": fmt(close_at),
        },
    )
    return m, rules


# --- M4: consent expiry (core.advance hook) --------------------------------------------------------------------------


def expire_consent(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M4 (state machines §3): a ``PENDING_CONSENT`` market whose consent deadline passed becomes ``REJECTED``;
    nothing is logged (no log entry for a market that never opened), the drafts stay for their retention period.
    Called by ``core.advance`` under the market lock. **Stream A implements** (D69); unreachable until A creates
    ``PENDING_CONSENT`` markets."""
    del ctx, t
    raise InternalError(f"market {m.id}: consent expiry is not implemented yet (stream A)")
