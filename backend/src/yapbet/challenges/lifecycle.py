"""Challenge creation and acceptance (stream A of M1.7; M1.7 integration contracts §3.2 H1/H1h/H2, §4, §5.1, §7.5, §7.6,
§8.5). The M1.3 functions of ``service.py`` moved here unchanged in behaviour, extended by D88–D101.

* **H1 create** (:func:`submit`, :func:`create`): community ``FOR SHARE`` → SEC-MA1 → opponent and the optional
  **arbiter** (named by the proposer, never asked: P4) → dates (D98: ``accept_deadline ≥ now + 15 min``) → the
  proposer's, opponent's and arbiter's membership rows ``FOR NO KEY UPDATE`` in one acquisition (D100) → SEC-CH3/CH4/CH5
  (one byte-identical ``NOT_ELIGIBLE``, :mod:`.eligibility`) → policy and stake cap → screening (D96: personal data →
  ``422 PROHIBITED_TOPIC``; any keyword or the name of a *third* member, the arbiter included → :class:`Held`; the two
  parties' names are exempt because the challenge is about them, SEC-CH1) → the proposer's balance and the lock of
  ``a``. Text is already SEC-X4-normalised by the request model (``item_common.Text``); the probability is private
  (D94): stored on the row, echoed to the proposer only, never logged.
* **H1h hold**: a screening hold creates nothing (no row, no YAP, no log entry); the router stores a review request
  (:mod:`.review`), approved or rejected by staff with the creation re-validated (:func:`create_approved`).
* **H2 accept** (:func:`accept`): ``A = floor(a·F/c)`` in unbounded integers, ``TOO_SMALL`` before ``TERMS_CHANGED``,
  ``a − A`` released in the same transaction, ``accept_arbiter`` required iff an arbiter is named (``false`` is not a
  terms change), the opponent's private probability. A block never applies here (D93).

Layers: this module imports ``challenges.core`` (frozen) and the shared layers below; the review module and the
routers call it.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.challenges import core, eligibility
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.errors import DomainError, Forbidden, InsufficientBalance, InternalError, InvalidState, NotFound
from yapbet.evidence import log, receipts
from yapbet.ledger import escrow
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.platform import screening
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import (
    Community,
    Ctx,
    Executor,
    cmid,
    fmt,
    lock_community,
    lock_members,
    policy,
    user_for_member_id,
)
from yapbet.resolution.errors import (
    ChallengeExpired,
    CommunityClosed,
    NotParticipant,
    OverStakeCap,
    PolicyDisallows,
    TermsChanged,
    TooSmall,
)
from yapbet.resolution.restrictions import CreationRestricted, creation_restricted


class ProhibitedTopic(DomainError):  # noqa: N818 - named after its API code
    """``422 PROHIBITED_TOPIC`` with ``params.categories`` (personal-data patterns only, D96)."""

    code = "PROHIBITED_TOPIC"
    http_status = 422


def _field_error(pointer: str, code: str, message: str) -> Exception:
    return validation_failed([{"pointer": pointer, "code": code, "message": message}])


def _receipt(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: Challenge, user_id: UUID, entry: log.LogAppend, t: datetime, probability: int | None
) -> dict[str, Any]:
    """A ``CHALLENGE`` receipt for the party's action (``log_entry`` = ``head`` = the action's entry);
    ``party_probability`` is the recipient's **own** value (D94, contracts §7.2)."""
    receipt_id = uuid7()
    return receipts.issue(
        tx,
        ctx.signer,
        community_id=ch.community_id,
        user_id=user_id,
        source_id=ch.id,
        created_at=t,
        record={
            "community_id": str(ch.community_id),
            "receipt_id": str(receipt_id),
            "kind": "CHALLENGE",
            "item_type": "CHALLENGE",
            "item_id": str(ch.id),
            "recipient": cmid(ctx, ch.community_id, user_id),
            "issued_at": fmt(t),
            "leaf": None,
            "leaf_hash": None,
            "log_entry": entry.position,
            "head": entry.position,
            "party_probability": None if probability is None else str(probability),  # canonical: decimal string
        },
    )


# --- input ------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChallengeInput:
    """A validated ``CreateChallengeRequest`` (also the stored payload of a held submission)."""

    opponent_member_id: UUID
    claim: str
    yes_criteria: str
    source: str
    proposer_side: str
    a: int
    c: int
    accept_deadline: datetime
    close_at: datetime
    arbiter_member_id: UUID | None = None
    probability: int | None = None

    @property
    def text(self) -> dict[str, str]:
        return {"claim": self.claim, "yes_criteria": self.yes_criteria, "source": self.source}

    def payload(self) -> dict[str, Any]:
        """The ``review_request.payload``: the ``CreateChallengeRequest`` as submitted, normalised. The private
        probability is kept for the approval but never shown to staff (``review_requests.staff_view`` drops it)."""
        return {
            "opponent_member_id": str(self.opponent_member_id),
            "claim": self.claim,
            "yes_criteria": self.yes_criteria,
            "source": self.source,
            "proposer_side": self.proposer_side,
            "proposer_stake": str(self.a),
            "asked_stake": str(self.c),
            "accept_deadline": fmt(self.accept_deadline),
            "close_at": fmt(self.close_at),
            "arbiter_member_id": None if self.arbiter_member_id is None else str(self.arbiter_member_id),
            "probability": self.probability,
            "prohibited_categories_confirmed": True,
        }

    @classmethod
    def from_payload(cls, p: dict[str, Any]) -> ChallengeInput:
        arbiter = p.get("arbiter_member_id")
        prob = p.get("probability")
        return cls(
            opponent_member_id=UUID(str(p["opponent_member_id"])),
            claim=str(p["claim"]),
            yes_criteria=str(p["yes_criteria"]),
            source=str(p["source"]),
            proposer_side=str(p["proposer_side"]),
            a=int(p["proposer_stake"]),
            c=int(p["asked_stake"]),
            accept_deadline=datetime.fromisoformat(str(p["accept_deadline"])),
            close_at=datetime.fromisoformat(str(p["close_at"])),
            arbiter_member_id=None if arbiter is None else UUID(str(arbiter)),
            probability=None if prob is None else int(prob),
        )


@dataclass(frozen=True, slots=True)
class Held:
    """A submission screening held for review (H1h): nothing created; the router stores a review request."""

    community_id: UUID
    user_id: UUID
    payload: dict[str, Any]
    categories: tuple[str, ...]
    screening_version: str


@dataclass(frozen=True, slots=True)
class _Resolved:
    opponent: UUID
    arbiter: UUID | None
    policy_version: int


# --- screening --------------------------------------------------------------------------------------------------------


def member_names(db: Executor, community_id: UUID, parties: set[UUID]) -> list[str]:
    """Display names of the community's active members **except the parties** (contracts §7.5: a challenge is about
    them; a third member's name — the arbiter's included — holds)."""
    rows = db.execute(
        """SELECT u.display_name FROM membership m JOIN app_user u ON u.id = m.user_id
            WHERE m.community_id = %s AND m.status = 'ACTIVE' AND u.display_name IS NOT NULL
              AND NOT (m.user_id = ANY(%s))""",
        (community_id, sorted(parties, key=str)),
    ).fetchall()
    return [str(r[0]) for r in rows]


def screen_text(db: Executor, community_id: UUID, inp: ChallengeInput, parties: set[UUID]) -> screening.Result:
    return screening.screen(inp.text, member_names=member_names(db, community_id, parties))


def refuse_personal_data(result: screening.Result) -> None:
    if result.outcome is screening.Outcome.REJECT:
        raise ProhibitedTopic(
            "The text contains personal data that challenges may not contain.",
            params={"categories": [c for c in result.categories if c.startswith("X")]},
        )


# --- H1: create -------------------------------------------------------------------------------------------------------


def _validate(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, community: Community, user_id: UUID, inp: ChallengeInput, now: datetime
) -> _Resolved:
    """Guards shared by creation and approval, under the community lock (the caller consumed any rate limit)."""
    cid = community.id
    if creation_restricted(tx, user_id, now):  # SEC-MA1 covers challenges too (M1.6 integration CR-A10)
        raise CreationRestricted("Challenge creation is paused for your account after rejected submissions.")
    opponent = user_for_member_id(tx, ctx.k_member, cid, inp.opponent_member_id)
    if opponent is None:
        raise _field_error("/opponent_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if opponent == user_id:
        raise _field_error("/opponent_member_id", "MUST_DIFFER", "you cannot challenge yourself")
    arbiter: UUID | None = None
    if inp.arbiter_member_id is not None:
        arbiter = user_for_member_id(tx, ctx.k_member, cid, inp.arbiter_member_id)
        if arbiter is None:
            raise _field_error("/arbiter_member_id", "NOT_A_MEMBER", "not an active member of this community")
        if arbiter in (user_id, opponent):
            raise _field_error("/arbiter_member_id", "MUST_DIFFER", "the arbiter must differ from both parties")
    eligibility.validate_times(now, inp.accept_deadline, inp.close_at)
    # D100: one acquisition, ascending user_id, FOR NO KEY UPDATE — serialises the pair cap and the cooldown
    active = lock_members(tx, cid, {user_id, opponent} | ({arbiter} if arbiter else set()), exclusive=True)
    if user_id not in active:
        raise NotFound("No such resource.")
    if opponent not in active:
        raise _field_error("/opponent_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if arbiter is not None and arbiter not in active:
        raise _field_error("/arbiter_member_id", "NOT_A_MEMBER", "not an active member of this community")
    eligibility.check_creation(tx, proposer=user_id, opponent=opponent, now=now)  # SEC-CH3/CH4/CH5
    pol = policy(tx, cid, community.policy_version)
    if not pol.challenges_enabled:
        raise PolicyDisallows("Challenges are disabled in this community.")
    if inp.a > pol.stake_cap or inp.c > pol.stake_cap:
        raise OverStakeCap("Stakes above the stake cap of this community.", params={"stake_cap": str(pol.stake_cap)})
    return _Resolved(opponent, arbiter, pol.version)


def submit(tx: Tx, ctx: Ctx, *, community_id: UUID, user_id: UUID, inp: ChallengeInput) -> Challenge | Held:
    """``createChallenge`` after the router consumed the rate limit: everything of the module docstring; a keyword or
    third-member-name match returns :class:`Held` (nothing created)."""
    community = lock_community(tx, community_id, open_required=True)
    now: datetime = tx.now()
    resolved = _validate(tx, ctx, community, user_id, inp, now)
    result = screen_text(tx, community_id, inp, {user_id, resolved.opponent})
    refuse_personal_data(result)
    if result.outcome is screening.Outcome.HOLD:
        return Held(community_id, user_id, inp.payload(), result.categories, result.version)
    return _insert(tx, ctx, community, user_id, inp, resolved, now, result.version)


def create_approved(tx: Tx, ctx: Ctx, community: Community, user_id: UUID, inp: ChallengeInput) -> Challenge:
    """Approval of a held challenge (contracts §7.5): the normal H1 with every guard re-run at the approval's ``now`` —
    dates, members, SEC-MA1/CH3/CH4/CH5, policy, personal-data screening (a newer version may know more; a keyword hold
    is what staff approved), the balance and the lock of ``a`` — in the caller's transaction (it holds the community
    lock and the review request)."""
    if community.closed:
        raise CommunityClosed("The community is closed.")
    now: datetime = tx.now()
    resolved = _validate(tx, ctx, community, user_id, inp, now)
    result = screen_text(tx, community.id, inp, {user_id, resolved.opponent})
    refuse_personal_data(result)
    return _insert(tx, ctx, community, user_id, inp, resolved, now, result.version)


def create(
    tx: Tx,
    ctx: Ctx,
    *,
    community_id: UUID,
    user_id: UUID,
    opponent_member_id: UUID,
    claim: str,
    yes_criteria: str,
    source: str,
    proposer_side: str,
    a: int,
    c: int,
    accept_deadline: datetime,
    close_at: datetime,
    arbiter_member_id: UUID | None = None,
    probability: int | None = None,
) -> Challenge:
    """H1 without screening or holds (the M1.3 entry, kept for direct callers); all other guards apply. The API uses
    :func:`submit`."""
    community = lock_community(tx, community_id, open_required=True)
    now: datetime = tx.now()
    inp = ChallengeInput(opponent_member_id, claim, yes_criteria, source, proposer_side, a, c, accept_deadline,
                         close_at, arbiter_member_id, probability)  # fmt: skip
    resolved = _validate(tx, ctx, community, user_id, inp, now)
    return _insert(tx, ctx, community, user_id, inp, resolved, now, screening.CURRENT_VERSION)


def _insert(  # noqa: PLR0917
    tx: Tx,
    ctx: Ctx,
    community: Community,
    user_id: UUID,
    inp: ChallengeInput,
    r: _Resolved,
    now: datetime,
    screening_version: str,
) -> Challenge:
    """The challenge row, its escrow, ``CHALLENGE_LOCK`` of ``a``, ``CHALLENGE_CREATED`` and the proposer's receipt."""
    community_id = community.id
    challenge_id = uuid7()
    terms_salt = secrets.token_bytes(32)  # stored (revision 0007) so the terms record can be re-presented
    tx.execute(
        """INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id,
                                  arbiter_user_id, claim, yes_means, source_text, proposer_side, a, c,
                                  proposer_probability, terms_version, status, accept_deadline, close_at,
                                  last_event_at, next_due_at, created_at, terms_salt, screening_version)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 'OPEN', %s, %s, %s, %s, %s, %s, %s)""",
        (
            challenge_id,
            community_id,
            r.policy_version,
            user_id,
            r.opponent,
            r.arbiter,
            inp.claim,
            inp.yes_criteria,
            inp.source,
            inp.proposer_side,
            inp.a,
            inp.c,
            inp.probability,
            inp.accept_deadline,
            inp.close_at,
            now,
            inp.accept_deadline,
            now,
            terms_salt,
            screening_version,
        ),
    )
    escrow.open_challenge_escrow(tx, challenge_id, community_id)
    member = find_account(tx, AccountKind.MEMBER, user_id)
    ch_escrow = find_account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id)
    if member is None or ch_escrow is None:
        raise InternalError("member or challenge escrow account missing")
    locked = lock_accounts(tx, (member, ch_escrow))
    if locked[member].balance < inp.a:
        raise InsufficientBalance(
            "The proposer stake exceeds your available balance.", params={"available": str(locked[member].balance)}
        )
    escrow.challenge_lock(tx, challenge_id=challenge_id, community_id=community_id, proposer_id=user_id, a=inp.a)
    me, them = cmid(ctx, community_id, user_id), cmid(ctx, community_id, r.opponent)
    arbiter = None if r.arbiter is None else cmid(ctx, community_id, r.arbiter)
    pol = policy(tx, community_id, r.policy_version)
    terms = build_record(
        "yapbet.challenge-terms/1",
        community_id=str(community_id),
        challenge_id=str(challenge_id),
        terms_version="1",
        proposer=me,
        opponent=them,
        arbiter=arbiter,
        claim=inp.claim,
        yes_means=inp.yes_criteria,
        source=inp.source,
        language=community.language,
        proposer_side=inp.proposer_side,
        a=str(inp.a),
        c=str(inp.c),
        accept_deadline=fmt(inp.accept_deadline),
        close_at=fmt(inp.close_at),
        dispute_window_seconds=str(pol.dispute_window_s),
        policy_version=str(pol.version),
        created_at=fmt(now),
        salt=terms_salt.hex(),
    )
    ch = core.get(tx, challenge_id)
    assert ch is not None
    entry = core.append(
        tx,
        ctx,
        ch,
        "CHALLENGE_CREATED",
        challenge_id,
        {
            "challenge_id": str(challenge_id),
            "terms_hash": record_hash(terms).hex(),
            "proposer": me,
            "opponent": them,
            "arbiter": arbiter,
            "proposer_side": inp.proposer_side,
            "a": str(inp.a),
            "c": str(inp.c),
            "accept_deadline": fmt(inp.accept_deadline),
            "close_at": fmt(inp.close_at),
        },
    )
    _receipt(tx, ctx, ch, user_id, entry, now, inp.probability)
    return ch


# --- H2: quote and accept ---------------------------------------------------------------------------------------------


def matched(a: int, c: int, f: int) -> int:
    """``A = floor(a·F/c)`` with unbounded integers (accounting §6)."""
    return (a * f) // c


def quote(ch: Challenge, f: int) -> dict[str, Any]:
    """``ChallengeAcceptQuote`` for ``F`` (OC-3); ``INVALID_STATE`` unless ``OPEN``, ``TOO_SMALL`` if ``A < 1``."""
    if ch.status != "OPEN":
        raise InvalidState("The challenge is not open for acceptance.")
    if f > ch.c:
        raise _field_error("#query/amount", "OUT_OF_RANGE", "amount must be at most the asked stake")
    a_m = matched(ch.a, ch.c, f)
    if a_m < 1:
        raise TooSmall("The matched stake would be below 1 yip.")
    return {
        "amount": str(f),
        "matched_stake": str(a_m),
        "released_to_proposer": str(ch.a - a_m),
        "opponent_max_loss": str(f),
        "opponent_gross_payout": str(a_m + f),
        "opponent_net_gain": str(a_m),
        "terms": {"terms_version": ch.terms_version, "matched_stake": str(a_m)},
    }


def accept(
    tx: Tx,
    ctx: Ctx,
    *,
    challenge_id: UUID,
    user_id: UUID,
    f: int,
    terms_version: int,
    matched_stake: int,
    accept_arbiter: bool | None = None,
    probability: int | None = None,
) -> Challenge:
    """H2 by the opponent: ``CHALLENGE_ACCEPT`` of ``F`` and ``CHALLENGE_RELEASE`` of ``a − A`` (one escrow call).
    ``accept_arbiter`` is required iff an arbiter is named (``false``: the challenge continues without one, not a
    terms change); ``probability`` is the opponent's own private forecast."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)
    if user_id == ch.proposer_id:
        raise Forbidden("The proposer cannot accept their own challenge.")
    if user_id != ch.opponent_id:
        raise NotParticipant("Only the opponent can accept this challenge.")
    t = core.action_time(tx, ch)
    if ch.status == "EXPIRED" or (ch.status == "OPEN" and t >= ch.accept_deadline):
        raise ChallengeExpired("The acceptance deadline has passed.")
    if ch.status != "OPEN":
        raise InvalidState("The challenge is not open for acceptance.")
    if ch.arbiter_id is not None and accept_arbiter is None:
        raise _field_error("/accept_arbiter", "REQUIRED", "accept_arbiter is required: an arbiter is named")
    if ch.arbiter_id is None and accept_arbiter is not None:
        raise _field_error("/accept_arbiter", "NOT_ALLOWED", "this challenge names no arbiter")
    if f > ch.c:
        raise _field_error("/amount", "OUT_OF_RANGE", "amount must be at most the asked stake")
    a_m = matched(ch.a, ch.c, f)
    if a_m < 1:  # before TERMS_CHANGED: with A < 1 no echo can match, so the informative code comes first
        raise TooSmall("The matched stake would be below 1 yip.")
    current = {"terms_version": ch.terms_version, "matched_stake": str(a_m)}
    if terms_version != ch.terms_version or matched_stake != a_m:
        raise TermsChanged("The confirmed terms differ from the current ones.", params={"current_terms": current})
    opponent = find_account(tx, AccountKind.MEMBER, user_id)
    proposer = find_account(tx, AccountKind.MEMBER, ch.proposer_id)
    ch_escrow = find_account(tx, AccountKind.CHALLENGE_ESCROW, ch.id)
    if opponent is None or proposer is None or ch_escrow is None:
        raise InternalError("challenge accounts missing")
    locked = lock_accounts(tx, (opponent, proposer, ch_escrow))
    if locked[opponent].balance < f:
        raise InsufficientBalance(
            "The amount exceeds your available balance.", params={"available": str(locked[opponent].balance)}
        )
    tx.execute(
        """UPDATE challenge SET status = 'ACCEPTED', f = %s, a_matched = %s, accepted_at = %s, last_event_at = %s,
                                next_due_at = close_at, arbiter_accepted = %s, opponent_probability = %s
            WHERE id = %s""",
        (f, a_m, t, t, accept_arbiter, probability, ch.id),
    )
    escrow.challenge_accept(
        tx,
        challenge_id=ch.id,
        community_id=ch.community_id,
        opponent_id=user_id,
        proposer_id=ch.proposer_id,
        f=f,
        release=ch.a - a_m,
    )
    entry = core.append(
        tx,
        ctx,
        ch,
        "CHALLENGE_ACCEPTED",
        ch.id,
        {
            "challenge_id": str(ch.id),
            "accepted": str(f),
            "matched": str(a_m),
            "released": str(ch.a - a_m),
        },
    )
    _receipt(tx, ctx, ch, user_id, entry, t, probability)
    return replace(
        ch,
        status="ACCEPTED",
        f=f,
        a_matched=a_m,
        accepted_at=t,
        last_event_at=t,
        next_due_at=ch.close_at,
        arbiter_accepted=accept_arbiter,
        opponent_probability=probability,
    )
