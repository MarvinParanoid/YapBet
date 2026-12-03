"""Disagreement and the arbiter's decision (state machines §5; M1.7 integration contracts §3.2, §3.3, §3.4, §7, §8):

* **H12** :func:`disagree` — the party who did not propose, while ``t < window_ends_at``. The dispute row and its
  claim (the reason, kept outside the log under a salted ``CLAIM`` evidence descriptor whose record hash is the log's
  ``claim_hash``), the disagreement's evidence, ``CHALLENGE_DISPUTED``, status ``DISPUTED``. With an accepted arbiter
  the arbiter is the decider (``decider_deadline = t + 72 h``); otherwise ``agreement_deadline = t + 48 h`` and, in
  M1.7, only the H15 timeout (:mod:`yapbet.challenges.core`) ends the dispute (H13 is M1.8).
* **H13** :func:`nominate` (M1.8, D115) — the two parties of a disputed challenge **without a decider** each name an
  eligible member; the transaction that records the second, matching nomination assigns that member as the decider
  (``decider_deadline = t + 72 h``, ``CHALLENGE_DECIDER_ASSIGNED``). The nominee is not asked and cannot refuse; one who
  does not decide in 72 h voids the challenge (H15). H13 moves no YAP and continues during freezes.
* **H14** :func:`decide` — the arbiter (named at creation, accepted at H2, still an active member) or the nominee, while
  ``t < decider_deadline`` (also while ``settlement_frozen`` delays the H15 void) and not while ``settlement_frozen``
  (``503 SETTLEMENT_FROZEN``, nothing committed; a freeze that outlasts ``decider_deadline`` ends as an H15 void,
  contracts §11 O3). ``CONFIRM`` settles the proposed outcome, ``CHANGE`` another one, ``INVALID`` refunds; the
  settlement is the core's (``decided_by ARBITER``, ``decision``; deciding entry ``CHALLENGE_DISPUTED``).
* the dispute part of the read model is :mod:`yapbet.challenges.views` (D99, D101): the reason, the evidence and the
  decision reason are visible only to the two parties and the decider.

Lock order (contracts §5.1): the caller's :func:`yapbet.challenges.core.begin` (community, challenge, memberships);
H14 then takes the settlement accounts (one call) before the community-log head, exactly like every settling path.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.challenges import core, notify, receipts
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, NotFound
from yapbet.failpoints import hit
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.screening import Context, Outcome, screen
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, cmid, fmt, lock_community, lock_members, user_for_member_id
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


def _void_cause(db: Executor, ch: Challenge) -> str | None:
    row = db.execute("SELECT void_cause FROM settlement WHERE challenge_id = %s", (ch.id,)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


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
    receipts.issue_fact(tx, ctx, ch, user_id, dispute_id, entry, t)  # §7.2: source = dispute.id
    notify.disputed(tx, ch.id, decider_id=decider)
    return replace(disputed, next_due_at=due)


# --- H14: decide -----------------------------------------------------------------------------------------------------


def decide(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, decision: str, outcome: str | None, reason: str
) -> Challenge:
    """H14 by the accepted arbiter or the nominee assigned at H13 (``decided_by`` ``ARBITER`` / ``DECIDER``),
    ``t < decider_deadline``: the verdict and the settlement in one transaction."""
    ch, _ = core.begin(tx, challenge_id, user_id)  # NOT_FOUND unless the caller is an active member (arbiter removed)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)  # H15 first; a due frozen void waits (but see below)
    d = core.dispute_of(tx, ch.id)
    if d is None or d.decider_user_id != user_id or user_id in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only the arbiter named for this challenge can decide it.")
    res = proposals.resolution_of(tx, challenge_id=ch.id)
    if res is None:
        raise InvalidState("The challenge has no proposal to decide.")
    if ch.status == "SETTLED":
        if proposals.verdict(tx, d.id) is None and _void_cause(tx, ch) == "CHALLENGE_NO_AGREEMENT":
            raise DisputeWindowClosed("The decision window has closed; the dispute ended as a void.")  # H15
        raise InvalidState("The dispute has ended.")  # decided, or voided by moderation or closure (races §3.8)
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
        decided_by="DECIDER" if core.is_nominee(ch, d) else "ARBITER",
        decision=decision,
        void_cause=None,
        deciding=core.deciding_entry_of_dispute(ch, d),  # CHALLENGE_DISPUTED, or the H13 assignment (§5.8a)
        resolution_id=res.id,
        dispute_id=d.id,
        t=t,
    )
    receipts.issue_decided(tx, ctx, ch, user_id, core.settled_position(tx, ch), t)  # both settlement receipts: core
    return settled


# --- D118: the named arbiter declines ---------------------------------------------------------------------------------


def decline_arbitration(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID) -> Challenge:
    """``declineChallengeArbitration`` (D118): the arbiter named at creation and accepted at H2, before deciding and
    while ``t < decider_deadline`` (``DISPUTE_WINDOW_CLOSED`` from the deadline on, also while a frozen H15 waits; the
    deadline wins the race). The dispute continues as a dispute without an arbiter: ``decider_user_id``,
    ``decider_step`` and ``decider_deadline`` ``NULL``, ``agreement_deadline = t + 48 h``
    (:data:`core.NO_AGREEMENT_WINDOW`) and ``next_due_at`` follows — H13 applies unchanged with the arbiter
    excluded (:func:`excluded_nominees`), otherwise H15 voids with exact refunds. A refusal can happen once (the
    arbiter is fixed at creation), so the lifecycle is bounded by ``72 h + 48 h + 72 h``. Recorded **only** in the
    restricted audit log (``CHALLENGE_ARBITER_DECLINED``): no community-log entry, no receipt. Moves no YAP and is
    allowed under every freeze. A nominee cannot refuse.

    Lock order (contracts §5.1): community, challenge, memberships (as :func:`decide`); then the audit chain."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)  # H15 first; a due frozen void waits
    d = core.dispute_of(tx, ch.id)
    if d is None or user_id != ch.arbiter_id or not ch.arbiter_accepted or user_id in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only the arbiter named for this challenge can decline to decide it.")
    if ch.status == "SETTLED":
        if proposals.verdict(tx, d.id) is None and _void_cause(tx, ch) == "CHALLENGE_NO_AGREEMENT":
            raise DisputeWindowClosed("The decision window has closed; the dispute ended as a void.")
        raise InvalidState("The dispute has ended.")  # decided, or voided by moderation or closure
    if ch.status != "DISPUTED" or d.status != "OPEN":
        raise InvalidState("The challenge is not disputed.")
    if d.decider_user_id != user_id:
        raise InvalidState("The arbiter already declined to decide this challenge.")
    t = core.action_time(tx, ch)
    if t >= d.deadline:  # the deadline passed: refused even while a frozen H15 waits
        raise DisputeWindowClosed("The decision window has closed.")
    agreement_deadline = t + core.NO_AGREEMENT_WINDOW
    tx.execute(
        """UPDATE dispute SET decider_step = NULL, decider_user_id = NULL, decider_deadline = NULL,
                              agreement_deadline = %s WHERE id = %s""",
        (agreement_deadline, d.id),
    )
    hit("challenge.decline_arbitration.after_dispute")  # crash test: the dispute without the status follow-up
    open_dispute = core.Dispute(d.id, d.resolution_id, d.status, d.opened_at, None, None, agreement_deadline)
    due = core.next_due(ch, dispute=open_dispute)
    tx.execute("UPDATE challenge SET last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, ch.id))
    audit.append(
        tx, actor_kind="USER", actor_id=user_id, action="CHALLENGE_ARBITER_DECLINED", target_type="challenge",
        target_id=ch.id, community_id=ch.community_id,
        details={"dispute_id": str(d.id), "agreement_deadline": fmt(agreement_deadline)},
    )  # fmt: skip
    notify.arbiter_declined(tx, ch.id)
    return replace(ch, last_event_at=t, next_due_at=due)


# --- H13: nominate a decider (D115) ----------------------------------------------------------------------------------


def excluded_nominees(ch: Challenge, d: core.Dispute) -> set[UUID]:
    """Who cannot be nominated: the two parties and the arbiter who declined (D118)."""
    out = {ch.proposer_id, ch.opponent_id}
    if core.arbiter_declined(ch, d) and ch.arbiter_id is not None:
        out.add(ch.arbiter_id)
    return out


def nominee_error() -> Exception:
    return _field_error("/nominee_member_id", "NOT_ALLOWED", "this member cannot decide this challenge")


def nominate(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, nominee_member_id: UUID) -> Challenge:
    """H13 by a party of a ``DISPUTED`` challenge without a decider, ``t < agreement_deadline``. The party's latest
    nomination counts; the nomination that equals the other party's latest one (and names an active member who is no
    party) assigns the decider in the same transaction. After ``agreement_deadline`` (or once the dispute has ended)
    the answer is ``INVALID_STATE`` — the operation documents no other conflict code. A nominee who is not eligible is
    ``VALIDATION_FAILED``
    (``/nominee_member_id``, ``NOT_ALLOWED``), the same for an unknown, former, other-community or party member id.

    Lock order (contracts §5.1): community, challenge, then the memberships of the caller, both parties, the arbiter
    **and the nominee** in one acquisition (the nominee is resolved before any lock); no ledger account is needed."""
    first = core.get(tx, challenge_id)
    if first is None:
        raise NotFound("No such resource.")
    nominee = user_for_member_id(tx, ctx.k_member, first.community_id, nominee_member_id)
    lock_community(tx, first.community_id)
    ch = core.lock_challenge(tx, challenge_id)
    wanted = {user_id, ch.proposer_id, ch.opponent_id} | ({ch.arbiter_id} if ch.arbiter_id else set())
    active = lock_members(tx, ch.community_id, wanted | ({nominee} if nominee else set()))
    if user_id not in active:
        raise NotFound("No such resource.")
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)  # H15 may be due; a frozen one waits
    d = core.dispute_of(tx, ch.id)
    if d is None or user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party of a disputed challenge can nominate a decider.")
    if ch.status == "SETTLED":
        raise InvalidState("The dispute has ended.")  # decided, or voided (H15, moderation, closure)
    if ch.status != "DISPUTED" or d.status != "OPEN":
        raise InvalidState("The challenge is not disputed.")
    if d.decider_user_id is not None:
        raise InvalidState("A decider is already assigned to this challenge.")
    t = core.action_time(tx, ch)
    if d.agreement_deadline is None or t >= d.agreement_deadline:  # also while a frozen H15 waits
        raise InvalidState("The agreement window has closed.")
    if nominee is None or nominee not in active or nominee in excluded_nominees(ch, d):
        raise nominee_error()
    latest = proposals.latest_nominations(tx, d.id)
    if latest.get(user_id) != nominee:  # an identical repeat changes nothing and records nothing
        proposals.nominate(
            tx, dispute_id=d.id, community_id=ch.community_id, by_user_id=user_id, nominee_user_id=nominee, t=t
        )
        latest[user_id] = nominee
    other = ch.opponent_id if user_id == ch.proposer_id else ch.proposer_id
    if latest.get(other) != nominee:
        return ch
    return _assign(tx, ctx, ch, d, nominee, t)


def _assign(tx: Tx, ctx: Ctx, ch: Challenge, d: core.Dispute, nominee: UUID, t: datetime) -> Challenge:  # noqa: PLR0917
    """Both parties named ``nominee``: the decider, ``decider_deadline = t + 72 h`` (the second nomination's recorded
    time), ``next_due_at`` follows and ``CHALLENGE_DECIDER_ASSIGNED`` (the deciding entry of every later path)."""
    deadline = t + core.DECISION_WINDOW
    tx.execute(
        "UPDATE dispute SET decider_step = 'NOMINEE', decider_user_id = %s, decider_deadline = %s WHERE id = %s",
        (nominee, deadline, d.id),
    )
    assigned = core.Dispute(d.id, d.resolution_id, d.status, d.opened_at, nominee, deadline, d.agreement_deadline)
    due = core.next_due(ch, dispute=assigned)
    tx.execute("UPDATE challenge SET last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, ch.id))
    core.append(
        tx,
        ctx,
        ch,
        "CHALLENGE_DECIDER_ASSIGNED",
        d.id,
        {"challenge_id": str(ch.id), "decider": cmid(ctx, ch.community_id, nominee), "decider_deadline": fmt(deadline)},
    )
    notify.decider_assigned(tx, ch.id, nominee)
    return replace(ch, last_event_at=t, next_due_at=due)
