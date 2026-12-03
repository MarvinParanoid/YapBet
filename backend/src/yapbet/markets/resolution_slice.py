"""The M1.3 resolution slice of markets (stream B of M1.6; M1.6 integration contracts §2.1): the resolver's proposal
(M9), one dispute path with the named reviewer (M11, M14) and the decision that settles in its transaction. Stream B
made these paths names-hidden-safe (D63: ``pmid`` claimants in ``DISPUTE_OPENED`` and in the claim/evidence
descriptors; settlement through :mod:`yapbet.markets.commitments` via ``core.settle``) and counts every forecast
revision, zero-stake included, against reviewer eligibility (PRV-ZF7). Full disputes stay in M1.8.

Frozen signature used by stream C's views: :func:`reviewer_eligible`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import InvalidState, NotFound
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.markets import decider, pseudonyms
from yapbet.markets.core import (
    Frozen,
    Market,
    action_time,
    advance,
    append,
    begin,
    field_error,
    lock_settlement_accounts,
    position,
    settle,
)
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, cmid, fmt, policy
from yapbet.resolution.errors import AlreadyClaimant, DisputeWindowClosed, NotEligible, NotParticipant

# --- M9: propose -----------------------------------------------------------------------------------------------------


def propose(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    outcome: str,
    evidence: list[proposals.EvidenceIn],
    event_time: datetime | None = None,
) -> Market:
    """M9 by the named resolver (eligibility §6.1), ``CLOSED`` only; ``window_ends_at = t + dispute_window``.
    An optional ``event_time`` (REQ-R1; M1.8 A5, plumbing at S0: the route still rejects it until stream A mounts it)
    must be before ``close_at`` and is never given with ``INVALID``."""
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)
    pol = policy(tx, m.community_id, m.policy_version)
    if user_id != m.resolver_id or (position(tx, m.id, user_id) is not None and not pol.resolver_may_predict):
        raise NotEligible("Only the eligible resolver of this market may propose its outcome.")
    if m.status != "CLOSED":
        raise InvalidState("The market is not closed or already has a proposal.")
    t = action_time(tx, m)
    if t >= m.void_at:  # M10 wins at the instant itself, also while a frozen void waits (D114; contracts §3.4)
        raise InvalidState("The proposal window has ended; the market is void.")
    if event_time is not None:
        if outcome == "INVALID":
            raise field_error("/event_time", "NOT_ALLOWED", "an INVALID proposal has no event time")
        if event_time >= m.close_at:
            raise field_error("/event_time", "INVALID_VALUE", "the event time must be before the market closed")
    window_ends_at = t + timedelta(seconds=pol.dispute_window_s)
    resolution_id = proposals.insert_resolution(
        tx,
        community_id=m.community_id,
        proposer_id=user_id,
        outcome=outcome,
        t=t,
        window_ends_at=window_ends_at,
        market_id=m.id,
        event_time=event_time,
    )
    me = cmid(ctx, m.community_id, user_id)
    hashes = proposals.add_evidence(
        tx,
        evidence,
        community_id=m.community_id,
        item_type="MARKET",
        item_id=m.id,
        user_id=user_id,
        added_by=me,
        t=t,
        resolution_id=resolution_id,
    )
    tx.execute(
        "UPDATE market SET status = 'PROPOSED', last_event_at = %s, next_due_at = %s WHERE id = %s",
        (t, window_ends_at, m.id),
    )
    append(
        tx,
        ctx,
        m,
        "RESOLUTION_PROPOSED",
        resolution_id,
        {
            "market_id": str(m.id),
            "proposer": me,
            "proposer_role": "RESOLVER",
            "outcome": outcome,
            "event_time": None if event_time is None else fmt(event_time),
            "evidence_hashes": hashes,
            "window_ends_at": fmt(window_ends_at),
        },
    )
    return replace(m, status="PROPOSED", last_event_at=t, next_due_at=window_ends_at)


# --- M11: dispute (named reviewer) -----------------------------------------------------------------------------------


def reviewer_eligible(
    db: Executor, m: Market, reviewer: UUID | None, active: set[UUID], *, proposer: UUID, claimants: set[UUID]
) -> bool:
    """§6.1 reviewer: active member, no position and no forecast revision of any kind (PRV-ZF7: zero-stake forecasts
    included), not resolver, proposer, subject or claimant. Depends only on the reviewer's own facts and public roles
    (PRV-E2); in a names-hidden market the named reviewer can neither predict nor forecast (PRV-R2)."""
    return (
        reviewer is not None
        and reviewer in active
        and reviewer not in (m.resolver_id, proposer)
        and (m.subject_id is None or reviewer != m.subject_id)
        and reviewer not in claimants
        and position(db, m.id, reviewer) is None
        and db.execute(
            "SELECT 1 FROM forecast_revision WHERE market_id = %s AND user_id = %s LIMIT 1", (m.id, reviewer)
        ).fetchone()
        is None
    )


def open_dispute(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    ground: str,
    reason: str,
    evidence: list[proposals.EvidenceIn],
) -> Market:
    """M11 (D107). With an eligible named reviewer: decider step ``NAMED_REVIEWER`` (72 h). Without one the dispute goes
    straight to the vote (``decider.start_without_reviewer``); with fewer than two eligible voters the next ``advance``
    voids the market (``NO_ELIGIBLE_REVIEWER``). Joining an open dispute (M13) is stream A's."""
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.RAISE)
    res = proposals.resolution_of(tx, market_id=m.id)
    if res is not None and user_id == res.proposer_id:
        raise NotEligible("The proposer cannot dispute the proposal.")
    if position(tx, m.id, user_id) is None:
        raise NotParticipant("Only participants can dispute.")
    t = action_time(tx, m)
    if m.status == "DISPUTED":
        d = proposals.dispute_of_market(tx, m.id)
        if d is not None and user_id in proposals.claimants(tx, d.id):
            raise AlreadyClaimant("You already joined this dispute.")
        raise InvalidState("Joining an open dispute is not available yet.")
    if m.status == "SETTLED" and res is not None:
        raise DisputeWindowClosed("The dispute window has closed.")
    if m.status != "PROPOSED" or res is None:
        raise InvalidState("The market has no proposal to dispute.")
    if t >= res.window_ends_at:
        raise DisputeWindowClosed("The dispute window has closed.")
    reviewer = (
        m.reviewer_id
        if reviewer_eligible(tx, m, m.reviewer_id, active, proposer=res.proposer_id, claimants={user_id})
        else None
    )  # D107: no eligible named reviewer → the dispute goes straight to the vote (or the void, M16)
    claim_salt = proposals.new_salt()
    dispute_id, claim_id, deadline = proposals.open_market_dispute(
        tx,
        community_id=m.community_id,
        market_id=m.id,
        resolution_id=res.id,
        reviewer_id=reviewer,
        claimant_id=user_id,
        ground=ground,
        reason=reason,
        t=t,
        claim_salt=claim_salt,
    )
    # D63: a names-hidden claimant is named by their pmid (canonical §6.4), never the cmid — in the log entry and in
    # the claim and evidence descriptors served to members
    me = (
        pseudonyms.assign(
            tx, k_member=ctx.k_member, market_id=m.id, community_id=m.community_id, user_id=user_id, t=t
        ).pmid
        if m.names_hidden
        else cmid(ctx, m.community_id, user_id)
    )
    proposals.add_evidence(
        tx,
        evidence,
        community_id=m.community_id,
        item_type="MARKET",
        item_id=m.id,
        user_id=user_id,
        added_by=me,
        t=t,
        claim_id=claim_id,
    )
    claim_hash = proposals.descriptor_hash(
        community_id=m.community_id,
        item_type="MARKET",
        item_id=m.id,
        kind="CLAIM",
        content=reason,
        added_by=me,
        added_at=t,
        salt=claim_salt,
    )
    due = deadline if deadline is not None else t  # no decider step yet: the vote opens below or M16 voids at once
    tx.execute(
        "UPDATE market SET status = 'DISPUTED', last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, m.id)
    )
    append(
        tx,
        ctx,
        m,
        "DISPUTE_OPENED",
        dispute_id,
        {"market_id": str(m.id), "dispute_id": str(dispute_id), "claimant": me, "claim_hash": claim_hash},
    )
    disputed = replace(m, status="DISPUTED", last_event_at=t, next_due_at=due)
    if reviewer is None:
        return decider.start_without_reviewer(
            tx, ctx, disputed, dispute_id, proposer=res.proposer_id, claimants=[user_id], t=t
        )
    assert deadline is not None  # a named reviewer always has the 72 h deadline
    # the assignment shares the dispute's source id: unique per (community, entry type, source)
    append(
        tx,
        ctx,
        m,
        "DISPUTE_DECIDER_ASSIGNED",
        dispute_id,
        {
            "market_id": str(m.id),
            "dispute_id": str(dispute_id),
            "step": "REVIEWER",
            "decider": cmid(ctx, m.community_id, reviewer),
            "deadline": fmt(deadline),
        },
    )
    return disputed


# --- M14: decide -----------------------------------------------------------------------------------------------------


def decide(
    tx: Tx,
    ctx: Ctx,
    *,
    market_id: UUID,
    user_id: UUID,
    decision: str,
    outcome: str | None,
    reason: str,
) -> Market:
    """M14 by the named reviewer, eligible at decision time and before the deadline; settles in this transaction
    with the decided outcome (``CONFIRM`` → proposed, ``CHANGE`` → ``outcome``, ``INVALID`` → event void)."""
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.RAISE)
    d = proposals.dispute_of_market(tx, m.id)
    res = proposals.resolution_of(tx, market_id=m.id)
    if (
        d is None
        or res is None
        or d.decider_id != user_id
        or not reviewer_eligible(
            tx, m, user_id, active, proposer=res.proposer_id, claimants=set(proposals.claimants(tx, d.id))
        )
    ):
        raise NotEligible("Only the eligible named reviewer may decide this dispute.")
    t = action_time(tx, m)
    if m.status != "DISPUTED" or d.status != "OPEN" or (d.decider_deadline is not None and t >= d.decider_deadline):
        raise InvalidState("The dispute cannot be decided now.")
    if decision == "CHANGE":
        if outcome is None:
            raise field_error("/outcome", "REQUIRED", "outcome is required for CHANGE")
        if outcome == "INVALID":
            raise field_error("/outcome", "NOT_ALLOWED", "use decision INVALID")
        if outcome == res.outcome:
            raise field_error("/outcome", "MUST_DIFFER", "outcome must differ from the proposed outcome")
        final = outcome
    else:
        if outcome is not None:
            raise field_error("/outcome", "NOT_ALLOWED", "outcome is given only with CHANGE")
        if decision == "CONFIRM" and res.outcome == "INVALID":
            # a verdict row pairs INVALID with the decision INVALID only (DDL dispute_verdict check; D114)
            raise field_error("/decision", "NOT_ALLOWED", "the proposed outcome is INVALID: decide INVALID")
        final = res.outcome if decision == "CONFIRM" else "INVALID"
    refuse_if_frozen(tx)  # SETTLEMENT_FROZEN before anything is written
    event_time = res.event_time if final == res.outcome else None  # kept only while the proposed outcome stands
    lock_settlement_accounts(tx, m)  # step 4 before DISPUTE_DECIDED (step 5), whose position C4 names
    proposals.decide(
        tx,
        community_id=m.community_id,
        dispute_id=d.id,
        decider_id=user_id,
        decision=decision,
        outcome=final,
        reason=reason,
        t=t,
    )
    entry = append(
        tx,
        ctx,
        m,
        "DISPUTE_DECIDED",
        d.id,
        {
            "market_id": str(m.id),
            "dispute_id": str(d.id),
            "decided_by": "REVIEWER",
            "decider": cmid(ctx, m.community_id, user_id),
            "decision": decision,
            "outcome": final,
            "event_time": None if event_time is None else fmt(event_time),
            "votes": [],
            "tally": None,
            "votes_root": None,
            "reason_hash": None,
        },
    )
    return settle(
        tx,
        ctx,
        m,
        outcome=final,
        basis="DISPUTE_DECISION",
        resolution=res,
        dispute_id=d.id,
        decision_entry=entry.position,
        event_time=event_time,
        t=t,
    )
