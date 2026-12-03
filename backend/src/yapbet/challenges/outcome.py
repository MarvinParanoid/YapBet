"""Outcome proposal and confirmation (state machines §5; M1.7 integration contracts §3.2): H8 either party's
proposal after close and H10 the other party's confirmation, moved unchanged out of
:mod:`yapbet.challenges.service` (removed at the M1.7 integration; M1.3 behaviour unchanged), plus the receipts of §7.2
(:mod:`yapbet.challenges.receipts`, the one receipt module).

H8 is refused at or after the H9 deadline (``close_at + 14 d``, also while a ``settlement_frozen`` keeps H9 waiting);
H10 is refused at or after ``window_ends_at`` and, like every settling step, while ``settlement_frozen``. The
disagreement (H12) and the arbiter's decision (H14) are in :mod:`yapbet.challenges.disputes`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from yapbet.challenges import core, notify, receipts
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, cmid, fmt, policy
from yapbet.resolution.errors import DisputeWindowClosed, NotParticipant


def propose(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, outcome: str, evidence: list[proposals.EvidenceIn]
) -> Challenge:
    """H8 by either party after close: the resolution, its evidence and ``CHALLENGE_OUTCOME_PROPOSED``."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)
    if user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party can propose the outcome.")
    if ch.status != "CLOSED":
        raise InvalidState("The challenge is not closed or already has a proposal.")
    t = core.action_time(tx, ch)
    if t >= ch.no_proposal_deadline:  # H9 is due but waits (settlement_frozen): a proposal is accepted iff t < deadline
        raise InvalidState("The no-proposal deadline has passed; the challenge ends as an event void.")
    pol = policy(tx, ch.community_id, ch.policy_version)
    window_ends_at = t + timedelta(seconds=pol.dispute_window_s)
    resolution_id = proposals.insert_resolution(
        tx,
        community_id=ch.community_id,
        proposer_id=user_id,
        outcome=outcome,
        t=t,
        window_ends_at=window_ends_at,
        challenge_id=ch.id,
    )
    me = cmid(ctx, ch.community_id, user_id)
    hashes = proposals.add_evidence(
        tx,
        evidence,
        community_id=ch.community_id,
        item_type="CHALLENGE",
        item_id=ch.id,
        user_id=user_id,
        added_by=me,
        t=t,
        resolution_id=resolution_id,
    )
    tx.execute(
        "UPDATE challenge SET status = 'PROPOSED', last_event_at = %s, next_due_at = %s WHERE id = %s",
        (t, window_ends_at, ch.id),
    )
    entry = core.append(
        tx,
        ctx,
        ch,
        "CHALLENGE_OUTCOME_PROPOSED",
        resolution_id,
        {
            "challenge_id": str(ch.id),
            "proposer": me,
            "outcome": outcome,
            "event_time": None,
            "evidence_hashes": hashes,
            "window_ends_at": fmt(window_ends_at),
        },
    )
    receipts.issue_fact(tx, ctx, ch, user_id, resolution_id, entry, t)  # §7.2: source = resolution.id
    notify.outcome_proposed(tx, ch.id, proposed_by=user_id, proposer_id=ch.proposer_id, outcome=outcome)
    return replace(ch, status="PROPOSED", last_event_at=t, next_due_at=window_ends_at)


def confirm(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID) -> Challenge:
    """H10 by the other party, ``t < window_ends_at``: settle with the proposed outcome."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    res_before = proposals.resolution_of(tx, challenge_id=ch.id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.RAISE)
    if user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party can confirm the outcome.")
    res = proposals.resolution_of(tx, challenge_id=ch.id)
    if res is not None and res.proposer_id == user_id:
        raise Forbidden("The party who proposed the outcome cannot confirm it.")
    if ch.status == "SETTLED" and res_before is not None:
        raise DisputeWindowClosed("The confirmation window has closed; the proposal settled.")
    if ch.status != "PROPOSED" or res is None:
        raise InvalidState("The challenge has no proposal to confirm.")
    t = core.action_time(tx, ch)
    if t >= res.window_ends_at:
        raise DisputeWindowClosed("The confirmation window has closed.")
    settled = core.settle_proposal(tx, ctx, ch, res, t)
    receipts.issue_confirmed(tx, ctx, ch, user_id, core.settled_position(tx, ch), t)  # both settlement receipts: core
    return settled
