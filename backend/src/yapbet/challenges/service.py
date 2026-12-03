"""Two-person challenges, the M1.3 paths that stream C (H8, H10) and stream B (the settlement read) still have to move
(M1.7 integration contracts §2.1): either party's outcome proposal, the other party's confirmation and the settlement
result view.

Stream A moved creation, quote and acceptance into :mod:`yapbet.challenges.lifecycle` and the ``Challenge`` read model
into :mod:`yapbet.challenges.views`; ``create``, ``accept``, ``quote`` and ``matched`` stay importable from here for
the M1.3 callers (tests, vector replay) — a re-export, no behaviour of its own.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

from yapbet.challenges import core
from yapbet.challenges.core import Challenge, Frozen
from yapbet.challenges.lifecycle import accept, create, matched, quote
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, cmid, fmt, member_refs, policy
from yapbet.resolution.errors import DisputeWindowClosed, NotParticipant

__all__ = ["accept", "confirm", "create", "matched", "propose", "quote", "settlement_view"]


# --- H8: propose, H10: confirm ---------------------------------------------------------------------------------------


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
    core.append(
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
    return core.settle_proposal(tx, ctx, ch, res, t)


# --- views -----------------------------------------------------------------------------------------------------------


def _summary(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "kind": row[1],
        "reason": row[2],
        "outcome": row[3],
        "void_cause": row[4],
        "scored": bool(row[5]),
        "event_time": None,
        "settled_at": fmt(row[6]),
    }


def _settlement_row(db: Executor, ch: Challenge) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT id, settlement_kind, settlement_reason, outcome, void_cause, scored, t
             FROM settlement WHERE challenge_id = %s""",
        (ch.id,),
    ).fetchone()


def settlement_view(db: Executor, ctx: Ctx, ch: Challenge, me: UUID) -> dict[str, Any]:
    """``ChallengeSettlementResult``: ``NOT_SETTLED`` or the settlement with both lines."""
    row = _settlement_row(db, ch)
    if row is None:
        return {"state": "NOT_SETTLED", "item_status": ch.status}
    lines = db.execute(
        "SELECT user_id, side, stake_total, amount FROM settlement_line WHERE settlement_id = %s", (row[0],)
    ).fetchall()
    order = {ch.proposer_id: 0, ch.opponent_id: 1}
    lines = sorted(lines, key=lambda r: order.get(UUID(str(r[0])), 2))
    refs = member_refs(db, ctx.k_member, ch.community_id, {ch.proposer_id, ch.opponent_id}, me)
    idx, _, _ = core.entry(db, ch.community_id, "CHALLENGE_SETTLED", ch.id)

    def outcome(amount: int) -> str:
        if row[1] != "WINNER":
            return "REFUNDED"
        return "WON" if amount > 0 else "LOST"

    return {
        "state": "SETTLED",
        "summary": _summary(row),
        "lines": [
            {
                "member": refs[UUID(str(r[0]))],
                "side": r[1],
                "staked": str(r[2]),
                "payout": str(r[3]),
                "late_refund": "0",
                "net": str(int(r[3]) - int(r[2])),
                "outcome": outcome(int(r[3])),
                "scored": False,
            }
            for r in lines
        ],
        "log_index": idx,
    }
