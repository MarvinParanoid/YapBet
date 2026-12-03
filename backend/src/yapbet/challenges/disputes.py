"""Disagreement and the arbiter's decision (state machines §5; M1.7 integration contracts §3.2, §3.3, §3.4, §7, §8):

* **H12** :func:`disagree` — the party who did not propose, while ``t < window_ends_at``. The dispute row and its
  claim (the reason, kept outside the log under a salted ``CLAIM`` evidence descriptor whose record hash is the log's
  ``claim_hash``), the disagreement's evidence, ``CHALLENGE_DISPUTED``, status ``DISPUTED``. With an accepted arbiter
  the arbiter is the decider (``decider_deadline = t + 72 h``); otherwise ``agreement_deadline = t + 48 h`` and, in
  M1.7, only the H15 timeout (:mod:`yapbet.challenges.core`) ends the dispute (H13 is M1.8).
* **H14** :func:`decide` — the arbiter only (named at creation, accepted at H2, still an active member), while
  ``t < decider_deadline`` (also while ``settlement_frozen`` delays the H15 void) and not while ``settlement_frozen``
  (``503 SETTLEMENT_FROZEN``, nothing committed; a freeze that outlasts ``decider_deadline`` ends as an H15 void,
  contracts §11 O3). ``CONFIRM`` settles the proposed outcome, ``CHANGE`` another one, ``INVALID`` refunds; the
  settlement is the core's (``decided_by ARBITER``, ``decision``; deciding entry ``CHALLENGE_DISPUTED``).
* the **dispute part of the read model** (:func:`dispute_view`, :func:`actions`, D99, D101): the reason, the evidence
  and the decision reason are visible only to the two parties and the decider; everyone else sees that a dispute
  exists, who decides and the deadlines.

Lock order (contracts §5.1): the caller's :func:`yapbet.challenges.core.begin` (community, challenge, memberships);
H14 then takes the settlement accounts (one call) before the community-log head, exactly like every settling path.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet.challenges import core, outcome_receipts
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, SettlementFrozen
from yapbet.failpoints import hit
from yapbet.freeze import flags as freeze
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.screening import Context, Outcome, screen
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, cmid, fmt, member_refs
from yapbet.resolution.errors import DisputeWindowClosed, NotParticipant

DISAGREEMENT_CRITERION = "OUTCOME_DISAGREEMENT"  # ``dispute_claim.criterion`` of a challenge disagreement
DECISIONS = ("CONFIRM", "CHANGE", "INVALID")


# --- screening (D96, D78) ---------------------------------------------------------------------------------------------


def screen_text(text: str) -> None:
    """``422 PROHIBITED_TOPIC`` for a reliable personal-data pattern in a dispute or decision text (``Context.COMMENT``:
    reject rules only; a keyword never holds or rejects a reason, §7.5)."""
    result = screen({"text": text}, context=Context.COMMENT)
    hits = sorted({m.category for m in result.matches if m.action is Outcome.REJECT and m.term == "<pattern>"})
    if hits:
        raise ProblemError(
            422, "PROHIBITED_TOPIC", "The text contains personal data that may not be posted.",
            params={"categories": hits},
        )  # fmt: skip


def screen_texts(reason: str, evidence: list[proposals.EvidenceIn]) -> None:
    """The reason and the notes of a disagreement's evidence, before anything is locked."""
    screen_text(reason)
    for item in evidence:
        if item.kind == "NOTE":
            screen_text(item.content)


# --- H12: disagree ---------------------------------------------------------------------------------------------------


def _field_error(pointer: str, code: str, message: str) -> Exception:
    return validation_failed([{"pointer": pointer, "code": code, "message": message}])


def _settled_at(db: Executor, ch: Challenge) -> datetime | None:
    row = db.execute("SELECT t FROM settlement WHERE challenge_id = %s", (ch.id,)).fetchone()
    return None if row is None else row[0]


def disagree(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, reason: str, evidence: list[proposals.EvidenceIn]
) -> Challenge:
    """H12 by the party who did not propose, ``t < window_ends_at``: the dispute, the claim, ``CHALLENGE_DISPUTED``."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)  # H11 first; a due frozen settlement waits
    if user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party can disagree with the proposed outcome.")
    res = proposals.resolution_of(tx, challenge_id=ch.id)
    if res is not None and res.proposer_id == user_id:
        raise Forbidden("The party who proposed the outcome cannot disagree with it.")
    if res is not None and core.dispute_of(tx, ch.id) is not None:
        raise InvalidState("The proposed outcome is already disputed.")
    if ch.status == "SETTLED" and res is not None:
        settled_at = _settled_at(tx, ch)  # confirmed in time (first lock won) vs. settled by the window's end
        if settled_at is not None and settled_at >= res.window_ends_at:
            raise DisputeWindowClosed("The dispute window has closed; the proposal settled.")
        raise InvalidState("The proposed outcome was already confirmed.")
    if ch.status != "PROPOSED" or res is None:
        raise InvalidState("The challenge has no proposal to disagree with.")
    t = core.action_time(tx, ch)
    if t >= res.window_ends_at:  # also while a frozen H11 waits: the deadline passed, only the settling step waits
        raise DisputeWindowClosed("The dispute window has closed.")
    decider = ch.arbiter_id if ch.arbiter_accepted and ch.arbiter_id is not None else None
    decider_deadline = t + core.DECISION_WINDOW if decider is not None else None
    agreement_deadline = None if decider is not None else t + core.NO_AGREEMENT_WINDOW
    dispute_id, claim_id, claim_salt = uuid7(), uuid7(), proposals.new_salt()
    tx.execute(
        """INSERT INTO dispute (id, community_id, resolution_id, challenge_id, status, opened_at, decider_step,
                                decider_user_id, decider_deadline, agreement_deadline)
           VALUES (%s, %s, %s, %s, 'OPEN', %s, %s, %s, %s, %s)""",
        (
            dispute_id,
            ch.community_id,
            res.id,
            ch.id,
            t,
            "ARBITER" if decider is not None else None,
            decider,
            decider_deadline,
            agreement_deadline,
        ),
    )
    tx.execute(
        """INSERT INTO dispute_claim (id, dispute_id, community_id, user_id, criterion, reason, t, claim_salt)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (claim_id, dispute_id, ch.community_id, user_id, DISAGREEMENT_CRITERION, proposals.nfc(reason), t, claim_salt),
    )
    me = cmid(ctx, ch.community_id, user_id)
    proposals.add_evidence(
        tx,
        evidence,
        community_id=ch.community_id,
        item_type="CHALLENGE",
        item_id=ch.id,
        user_id=user_id,
        added_by=me,
        t=t,
        claim_id=claim_id,
    )
    claim_hash = proposals.descriptor_hash(
        community_id=ch.community_id,
        item_type="CHALLENGE",
        item_id=ch.id,
        kind="CLAIM",
        content=proposals.nfc(reason),
        added_by=me,
        added_at=t,
        salt=claim_salt,
    )
    disputed = replace(ch, status="DISPUTED", last_event_at=t)
    dispute = core.Dispute(dispute_id, res.id, "OPEN", t, decider, decider_deadline, agreement_deadline)
    due = core.next_due(disputed, dispute=dispute)
    tx.execute(
        "UPDATE challenge SET status = 'DISPUTED', last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, ch.id)
    )
    entry = core.append(
        tx,
        ctx,
        ch,
        "CHALLENGE_DISPUTED",
        dispute_id,
        {
            "challenge_id": str(ch.id),
            "disputed_by": me,
            "claim_hash": claim_hash,
            "decider": None if decider is None else cmid(ctx, ch.community_id, decider),
            "agreement_deadline": None if agreement_deadline is None else fmt(agreement_deadline),
        },
    )
    outcome_receipts.issue_once(tx, ctx, ch, user_id, dispute_id, entry.position, t)  # §7.2: source = dispute.id
    return replace(disputed, next_due_at=due)


# --- H14: decide -----------------------------------------------------------------------------------------------------


def decide(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, decision: str, outcome: str | None, reason: str
) -> Challenge:
    """H14 by the accepted arbiter, ``t < decider_deadline``: the verdict and the settlement in one transaction."""
    ch, _ = core.begin(tx, challenge_id, user_id)  # NOT_FOUND unless the caller is an active member (arbiter removed)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)  # H15 first; a due frozen void waits (but see below)
    d = core.dispute_of(tx, ch.id)
    if d is None or d.decider_user_id != user_id or user_id in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only the arbiter named for this challenge can decide it.")
    res = proposals.resolution_of(tx, challenge_id=ch.id)
    if res is None:
        raise InvalidState("The challenge has no proposal to decide.")
    if ch.status == "SETTLED":
        if proposals.verdict(tx, d.id) is None:  # the arbitration window ended (H15 voided it)
            raise DisputeWindowClosed("The decision window has closed; the dispute ended as a void.")
        raise InvalidState("The dispute was already decided.")
    if ch.status != "DISPUTED" or d.status != "OPEN":
        raise InvalidState("The challenge is not disputed.")
    t = core.action_time(tx, ch)
    if t >= d.deadline:  # the deadline passed: refused even while a frozen H15 waits
        raise DisputeWindowClosed("The decision window has closed.")
    if decision == "CHANGE":
        if outcome is None:
            raise _field_error("/outcome", "REQUIRED", "outcome is required for CHANGE")
        if outcome == "INVALID":
            raise _field_error("/outcome", "NOT_ALLOWED", "use decision INVALID")
        if outcome == res.outcome:
            raise _field_error("/outcome", "MUST_DIFFER", "outcome must differ from the proposed outcome")
        final = outcome
    else:
        if outcome is not None:
            raise _field_error("/outcome", "NOT_ALLOWED", "outcome is given only with CHANGE")
        if decision == "CONFIRM" and res.outcome == "INVALID":
            # a verdict row pairs INVALID with the decision INVALID only (DDL dispute_verdict check)
            raise _field_error("/decision", "NOT_ALLOWED", "the proposed outcome is INVALID: decide INVALID")
        final = res.outcome if decision == "CONFIRM" else "INVALID"
    refuse_if_frozen(tx)  # SETTLEMENT_FROZEN before anything is written
    core.lock_settlement_accounts(tx, ch)  # step 4 before CHALLENGE_SETTLED (step 5)
    proposals.decide(
        tx,
        community_id=ch.community_id,
        dispute_id=d.id,
        decider_id=user_id,
        decision=decision,
        outcome=final,
        reason=reason,
        t=t,
    )
    hit("challenge.decide.before_settle")
    settled = core.settle(
        tx,
        ctx,
        ch,
        outcome=final,
        decided_by="ARBITER",
        decision=decision,
        void_cause=None,
        deciding=("CHALLENGE_DISPUTED", d.id),
        resolution_id=res.id,
        dispute_id=d.id,
        t=t,
    )
    outcome_receipts.settled_action_receipt(tx, ctx, ch, user_id, "decide", t)
    return settled


# --- read model (D99, D101) ------------------------------------------------------------------------------------------


def _now(db: Executor) -> datetime:
    row = db.execute("SELECT yb_now()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def _settlement_frozen(db: Executor) -> bool:
    try:
        freeze.check(db, freeze.Operation.SETTLEMENT)
    except SettlementFrozen:
        return True
    return False


def sees_dispute_text(ch: Challenge, d: core.Dispute, me: UUID) -> bool:
    """D99: the dispute's reason, its evidence and the decision reason are for the two parties and the decider."""
    return me in (ch.proposer_id, ch.opponent_id) or me == d.decider_user_id


def dispute_view(db: Executor, ctx: Ctx, ch: Challenge, me: UUID) -> dict[str, Any] | None:
    """``ChallengeDisputeView`` as seen by ``me`` (``None`` before a disagreement)."""
    d = core.dispute_of(db, ch.id)
    if d is None:
        return None
    claim = db.execute("SELECT id, user_id, reason FROM dispute_claim WHERE dispute_id = %s", (d.id,)).fetchone()
    verdict = proposals.verdict(db, d.id)
    wanted = {d.decider_user_id} if d.decider_user_id is not None else set()
    if claim is not None:
        wanted.add(UUID(str(claim[1])))
    refs = member_refs(db, ctx.k_member, ch.community_id, {u for u in wanted if u is not None}, me)
    private = sees_dispute_text(ch, d, me)
    evidence: list[dict[str, Any]] = []
    if private and claim is not None:
        rows = proposals.evidence_rows(db, claim_id=UUID(str(claim[0])))
        evidence = proposals.evidence_view(rows, refs, "CHALLENGE_DISAGREEMENT", None)
    out: dict[str, Any] = {
        "disagreed_at": fmt(d.opened_at),
        "reason": str(claim[2] or "") if private and claim is not None else "",
        "evidence": evidence,
        "decider_source": "ARBITER" if d.decider_user_id is not None else "NONE_YET",
        "decider": None if d.decider_user_id is None else refs[d.decider_user_id],
        "agreement_deadline": None if d.agreement_deadline is None else fmt(d.agreement_deadline),
        "decider_deadline": None if d.decider_deadline is None else fmt(d.decider_deadline),
        "decision": None,
    }
    if verdict is not None:  # H14 only: an H15 void has no verdict (the cause is in ``settlement_summary``)
        decider = verdict["decider"]
        out["decision"] = {
            "decision": verdict["decision"],
            "outcome": verdict["outcome"],
            "decided_at": fmt(verdict["t"]),
            "decided_by_kind": "ARBITER",
            "decided_by": None if decider is None else refs.get(decider),
            "reason": str(verdict["reason"] or "") if private else "",
        }
    return out


def actions(db: Executor, ch: Challenge, me: UUID) -> list[str]:
    """The outcome-path ``ChallengeAction`` values of ``me`` (guards identical to the transitions, §8.4): a due but
    unprocessed deadline (frozen wait) yields no action."""
    t = max(_now(db), ch.last_event_at)
    party = me in (ch.proposer_id, ch.opponent_id)
    out: list[str] = []
    if ch.status == "CLOSED" and party and t < ch.no_proposal_deadline:
        out.append("PROPOSE_OUTCOME")
    elif ch.status == "PROPOSED" and party:
        res = proposals.resolution_of(db, challenge_id=ch.id)
        if res is not None and res.proposer_id != me and t < res.window_ends_at:
            if not _settlement_frozen(db):
                out.append("CONFIRM")
            out.append("DISAGREE")
    elif ch.status == "DISPUTED":
        d = core.dispute_of(db, ch.id)
        if d is not None and d.decider_user_id == me and t < d.deadline and not _settlement_frozen(db):
            out.append("DECIDE")
    return out
