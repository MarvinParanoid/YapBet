"""``getChallengeSettlement`` and the settlement proof (M1.7 integration contracts §7.4, §8.4; D90): the read model of a
settled challenge — both lines (``scored = false``), the summary with ``void_cause``, and ``log_index`` of the
``CHALLENGE_SETTLED`` entry — and :func:`proof`, the facts a verifier needs for the two commitments: ``decided_by`` and
``decision`` (from the logged ``CHALLENGE_SETTLED`` payload, which is what the output commitment covers), the deciding
entry of the path and both commitments of the settlement row.

A mutual cancel (H6) has no settlement row (``NOT_SETTLED`` with ``item_status`` ``CANCELLED_MUTUAL``).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from yapbet.challenges import core
from yapbet.challenges.core import Challenge
from yapbet.errors import InternalError
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, fmt, member_refs


def summary(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "kind": row[1],
        "reason": row[2],
        "outcome": row[3],
        "void_cause": row[4],
        "scored": bool(row[5]),
        "event_time": None,
        "settled_at": fmt(row[6]),
    }


def settlement_row(db: Executor, ch: Challenge) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT id, settlement_kind, settlement_reason, outcome, void_cause, scored, t
             FROM settlement WHERE challenge_id = %s""",
        (ch.id,),
    ).fetchone()


def _line_outcome(kind: str, amount: int) -> str:
    if kind != "WINNER":
        return "REFUNDED"
    return "WON" if amount > 0 else "LOST"


def _staked(line: tuple[Any, ...]) -> int:
    """What the member had locked: the matched stake; the line of an ``OPEN`` challenge voided by moderation or closure
    carries ``stake_total = 0`` (vector ``CH-E12``) and its refund is the whole locked ``a``."""
    return int(line[2]) or int(line[3])


def settlement_view(db: Executor, ctx: Ctx, ch: Challenge, me: UUID) -> dict[str, Any]:
    """``ChallengeSettlementResult``: ``NOT_SETTLED`` or the settlement with both lines (proposer first)."""
    row = settlement_row(db, ch)
    if row is None:
        return {"state": "NOT_SETTLED", "item_status": ch.status}
    lines = db.execute(
        "SELECT user_id, side, stake_total, amount FROM settlement_line WHERE settlement_id = %s", (row[0],)
    ).fetchall()
    order = {ch.proposer_id: 0, ch.opponent_id: 1}
    lines = sorted(lines, key=lambda r: order.get(UUID(str(r[0])), 2))
    refs = member_refs(db, ctx.k_member, ch.community_id, {ch.proposer_id, ch.opponent_id}, me)
    idx, _, _ = core.entry(db, ch.community_id, "CHALLENGE_SETTLED", ch.id)
    p = proof(db, ch)
    return {
        "state": "SETTLED",
        "summary": summary(row),
        "lines": [
            {
                "member": refs[UUID(str(r[0]))],
                "side": r[1],
                "staked": str(_staked(r)),
                "payout": str(r[3]),
                "late_refund": "0",
                "net": str(int(r[3]) - _staked(r)),
                "outcome": _line_outcome(str(row[1]), int(r[3])),
                "scored": False,
            }
            for r in lines
        ],
        "log_index": idx,
        "decided_by": p["decided_by"],
        "decision": p["decision"],
        "input_commitment": p["input_commitment"],
        "output_commitment": p["output_commitment"],
        "deciding_entry": {"entry_type": p["deciding_entry"], "entry_hash": p["deciding_hash"]},
    }


def deciding_entry(db: Executor, ch: Challenge) -> tuple[str, UUID]:
    """The ``(entry type, source id)`` of the deciding entry of the settled path (contracts §7.4): the proposal
    (confirmation, silence), ``CHALLENGE_CLOSED`` (H9), the dispute (arbiter decision, H15) or its H13 assignment, the
    ``MODERATION_ACTION`` entry of a removal or of a staff closure (``target_type COMMUNITY``), or
    ``COMMUNITY_CLOSED`` (D108, D117, canonical formats §5.8a)."""
    row = db.execute(
        "SELECT resolution_id, dispute_id, void_cause FROM settlement WHERE challenge_id = %s", (ch.id,)
    ).fetchone()
    if row is None:
        raise InternalError(f"challenge {ch.id} has no settlement")
    if row[2] == "COMMUNITY_CLOSED":  # D108/D117: the closure entry of the community
        closure = core.closure_entry(db, ch.community_id)
        if closure is None:
            raise InternalError(f"challenge {ch.id} was voided by a closure without a closure entry")
        return closure
    if row[2] == "MODERATION_REMOVED":  # D108: the MODERATION_ACTION entry (target CHALLENGE, REMOVE) of this challenge
        action = db.execute(
            """SELECT id FROM moderation_action
                WHERE target_type = 'CHALLENGE' AND target_id = %s AND action = 'REMOVE'""",
            (ch.id,),
        ).fetchone()
        if action is None:
            raise InternalError(f"challenge {ch.id} was voided by moderation without a moderation action")
        return "MODERATION_ACTION", UUID(str(action[0]))
    if row[1] is not None:
        d = core.dispute_of(db, ch.id)
        if d is not None and core.is_nominee(ch, d):  # H13 (§5.8a): the joint-decider entry
            return "CHALLENGE_DECIDER_ASSIGNED", d.id
        return "CHALLENGE_DISPUTED", UUID(str(row[1]))
    if row[0] is not None:
        return "CHALLENGE_OUTCOME_PROPOSED", UUID(str(row[0]))
    return "CHALLENGE_CLOSED", ch.id


def proof(db: Executor, ch: Challenge) -> dict[str, Any]:
    """What a verifier of the settlement needs: the logged ``CHALLENGE_SETTLED`` payload (``decided_by``, ``decision``,
    ``void_cause``, payouts), the ``terms_hash`` of ``CHALLENGE_CREATED``, the deciding entry's type and hash and both
    commitments of the settlement row (hex). ``decided_by`` is read from the log entry the output commitment covers, so
    it can never differ from what a verifier recomputes."""
    row = db.execute(
        """SELECT encode(input_commitment, 'hex'), encode(output_commitment, 'hex')
             FROM settlement WHERE challenge_id = %s""",
        (ch.id,),
    ).fetchone()
    if row is None:
        raise InternalError(f"challenge {ch.id} has no settlement")
    deciding_type, deciding_source = deciding_entry(db, ch)
    _, deciding_hash, _ = core.entry(db, ch.community_id, deciding_type, deciding_source)
    _, _, settled = core.entry(db, ch.community_id, "CHALLENGE_SETTLED", ch.id)
    resolution = proposals.resolution_of(db, challenge_id=ch.id)
    return {
        "decided_by": settled["decided_by"],
        "decision": settled["decision"],
        "void_cause": settled["void_cause"],
        "outcome": settled["outcome"],
        "terms_hash": core.created_terms_hash(db, ch),
        "deciding_entry": deciding_type,
        "deciding_hash": deciding_hash,
        "input_commitment": str(row[0]),
        "output_commitment": str(row[1]),
        "proposed_outcome": None if resolution is None else resolution.outcome,
    }
