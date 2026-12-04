"""Market lifecycle and moderation entry (stream A of M1.6; M1.6 integration contracts §2.1, §5.7, §5.10, §7).

* **M1/M2 creation** (:func:`submit`, :func:`create`): REQ-M1/M2 validation, both visibilities (default from the
  policy version read under the community ``FOR SHARE`` lock; ``NAMES_HIDDEN`` needs ≥ 4 active members), an optional
  subject (D6, policy ``member_markets_allowed``), topic screening (D68/D77: personal data → ``422
  PROHIBITED_TOPIC``; any keyword or member-name match → held, :class:`Held`, which the router turns into a review
  request), the screening version (SEC-MO2), the creator's outcome-influence declaration (D76, SEC-MA2) and the
  ``MARKET_ESCROW`` account **for every market**, ``PENDING_CONSENT`` included (ACC-5).
* **M2–M4 consent drafts** (D69): a market about a member is ``PENDING_CONSENT`` with draft v1 (``market_draft``) and
  no rules, no leaf, no log entry; ``consent_deadline = min(created + 72 h, close − 15 min)`` (an impossible deadline
  is refused at creation). :func:`consent` binds the decision to the exact draft hash the subject saw
  (``DRAFT_CHANGED`` otherwise) and writes rules v1 + ``MARKET_OPENED`` atomically with the opening;
  :func:`decline`, :func:`withdraw` and :func:`expire_consent` (the ``core.advance`` hook) end in ``REJECTED`` with
  nothing logged. :func:`revise_draft` (a new draft version) invalidates any earlier view of the draft.
* **Clarifications** (REQ-M4, :func:`add_clarification`): ``yapbet.clarification/1`` chained by ``prev_hash``,
  ``RULES_CLARIFIED``; personal-data screening only (a clarification cannot be held).
* **Creator cancel** (M6, :func:`cancel`): Open markets before the first prediction, names-hidden markets before the
  first batch boundary after ``opened_at`` whatever the predictions (the answer never depends on hidden facts), then
  stream B's ``commitments.void_settlement``; audited ``MARKET_CANCELLED``. **Admin cancel** (M7, M1.8 stream A):
  an active OWNER/ADMIN without a position who is not the subject voids an ``OPEN`` or ``CLOSED`` market
  (``ADMIN_CANCELLED``, exact refunds, same function, same audit action with the reason), refused under
  ``settlement_frozen``.
* **Influence-declaration corrections** (D76, :func:`correct_declaration`): through :mod:`.declarations`; a creator's
  correction while consent is pending is a new draft version (the declaration is a term of the draft hash).

Every write on an existing market locks it first (``core.begin``: community ``FOR SHARE``, market ``FOR NO KEY UPDATE``,
memberships) and runs ``core.advance``; the market row lock serialises consent, draft change, decline, withdrawal,
expiry and cancel (the 0009 guards are the backstop). Times only from ``yb_now()``.

Frozen signatures used by other modules: :func:`create` (tests, approval), :func:`expire_consent` (``core.advance``
hook), :func:`current_draft` and :func:`clarifications` (stream C's views).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import DomainError, Forbidden, InvalidState, NotFound
from yapbet.ledger import escrow
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.markets import declarations, drafts, exclusions, notify
from yapbet.markets.core import (
    MAX_CLOSE_AHEAD,
    MAX_RESOLVE_AFTER_CLOSE,
    MIN_CLOSE_AHEAD,
    Frozen,
    Market,
    action_time,
    advance,
    append,
    begin,
    field_error,
    get,
    rules_hash,
)
from yapbet.platform import screening
from yapbet.resolution.common import (
    Community,
    Ctx,
    Executor,
    active_member_ids,
    cmid,
    fmt,
    lock_community,
    lock_members,
    policy,
    user_for_member_id,
)
from yapbet.resolution.errors import CommunityClosed, CommunityTooSmall, NotEligible, PolicyDisallows
from yapbet.resolution.restrictions import CreationRestricted, creation_restricted

CONSENT_WINDOW = timedelta(hours=72)
BATCH = timedelta(minutes=30)  # names-hidden aggregate batches at :00/:30 UTC (PRV-A3)
NAMES_HIDDEN_MIN_MEMBERS = 4
CLARIFIABLE = ("OPEN", "CLOSED", "PROPOSED", "DISPUTED")


class ProhibitedTopic(DomainError):  # noqa: N818 - named after its API code
    """``422 PROHIBITED_TOPIC`` with ``params.categories`` (personal-data patterns only, D68/D77)."""

    code = "PROHIBITED_TOPIC"
    http_status = 422


class NamesHiddenNeeds4Members(DomainError):  # noqa: N818 - named after its API code
    code = "NAMES_HIDDEN_NEEDS_4_MEMBERS"
    http_status = 422


def _state(detail: str, reason: str | None = None) -> InvalidState:
    return InvalidState(detail, params={"reason": reason} if reason else None)


# --- input -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MarketInput:
    """A validated ``CreateMarketRequest`` (also the stored payload of a held submission)."""

    question: str
    yes_criteria: str
    source: str
    close_at: datetime
    resolve_by: datetime
    ambiguity_rule: str
    resolver_member_id: UUID | None = None
    reviewer_member_id: UUID | None = None
    subject_member_id: UUID | None = None
    visibility: str | None = None
    influence: declarations.Value | None = None
    excluded_member_ids: tuple[UUID, ...] = ()  # PF-01: community-scoped ids of members excluded from taking part

    @property
    def text(self) -> tuple[str, str, str]:
        return self.question, self.yes_criteria, self.source

    def payload(self) -> dict[str, Any]:
        """The ``review_request.payload``: the ``CreateMarketRequest`` as submitted, normalised."""
        return {
            "question": self.question,
            "yes_criteria": self.yes_criteria,
            "source": self.source,
            "close_at": fmt(self.close_at),
            "resolve_by": fmt(self.resolve_by),
            "ambiguity_rule": self.ambiguity_rule,
            "resolver_member_id": None if self.resolver_member_id is None else str(self.resolver_member_id),
            "reviewer_member_id": None if self.reviewer_member_id is None else str(self.reviewer_member_id),
            "subject_member_id": None if self.subject_member_id is None else str(self.subject_member_id),
            "visibility": self.visibility,
            "influence_declaration": None if self.influence is None else self.influence.value,
            "excluded_member_ids": [str(u) for u in self.excluded_member_ids],
            "prohibited_categories_confirmed": True,
        }

    @classmethod
    def from_payload(cls, p: dict[str, Any]) -> MarketInput:
        def uid(v: Any) -> UUID | None:
            return None if v is None else UUID(str(v))

        return cls(
            question=str(p["question"]),
            yes_criteria=str(p["yes_criteria"]),
            source=str(p["source"]),
            close_at=datetime.fromisoformat(str(p["close_at"])),
            resolve_by=datetime.fromisoformat(str(p["resolve_by"])),
            ambiguity_rule=str(p["ambiguity_rule"]),
            resolver_member_id=uid(p.get("resolver_member_id")),
            reviewer_member_id=uid(p.get("reviewer_member_id")),
            subject_member_id=uid(p.get("subject_member_id")),
            visibility=p.get("visibility"),
            influence=declarations.parse(p.get("influence_declaration")),
            excluded_member_ids=tuple(UUID(str(v)) for v in p.get("excluded_member_ids") or ()),
        )


@dataclass(frozen=True, slots=True)
class Held:
    """A submission screening held for review (SEC-MO6): nothing created; the router stores a review request."""

    community_id: UUID
    user_id: UUID
    payload: dict[str, Any]
    categories: tuple[str, ...]
    screening_version: str


@dataclass(frozen=True, slots=True)
class _Resolved:
    resolver: UUID
    reviewer: UUID | None
    subject: UUID | None
    visibility: str
    policy_version: int
    excluded: tuple[UUID, ...] = ()


# --- reads -----------------------------------------------------------------------------------------------------------


def _policy_flags(db: Executor, community_id: UUID, version: int) -> tuple[str, bool]:
    """``default_visibility`` and ``member_markets_allowed`` (not carried by the shared ``Policy``)."""
    row = db.execute(
        """SELECT default_visibility, member_markets_allowed FROM community_policy
            WHERE community_id = %s AND version = %s""",
        (community_id, version),
    ).fetchone()
    assert row is not None
    return str(row[0]), bool(row[1])


def member_names(db: Executor, community_id: UUID) -> list[str]:
    rows = db.execute(
        """SELECT u.display_name FROM membership m JOIN app_user u ON u.id = m.user_id
            WHERE m.community_id = %s AND m.status = 'ACTIVE' AND u.display_name IS NOT NULL""",
        (community_id,),
    ).fetchall()
    return [str(r[0]) for r in rows]


def screen_market(db: Executor, community_id: UUID, text: tuple[str, str, str], *, subject: bool) -> screening.Result:
    """D68/D77, SEC-MO3: question, YES criteria and source; members' display names count only without a subject."""
    names = [] if subject else member_names(db, community_id)
    return screening.screen({"question": text[0], "yes_criteria": text[1], "source": text[2]}, member_names=names)


def _x_categories(result: screening.Result) -> list[str]:
    return [c for c in result.categories if c.startswith("X")]


def _refuse_personal_data(result: screening.Result) -> None:
    if result.outcome is screening.Outcome.REJECT:
        raise ProhibitedTopic(
            "The text contains personal data that markets may not contain.",
            params={"categories": _x_categories(result)},
        )


# --- validation shared by creation and approval ----------------------------------------------------------------------


def _resolve_excluded(tx: Tx, ctx: Ctx, cid: UUID, inp: MarketInput, roles: set[UUID | None]) -> tuple[UUID, ...]:
    """PF-01: the excluded members as user ids, in request order. The creator, the resolver and the reviewer cannot be
    excluded (``MUST_DIFFER``; coordinator decision, M1.9 contracts §2); duplicates and non-members are field errors."""
    out: list[UUID] = []
    for i, member_id in enumerate(inp.excluded_member_ids):
        pointer = f"/excluded_member_ids/{i}"
        who = user_for_member_id(tx, ctx.k_member, cid, member_id)
        if who is None:
            raise field_error(pointer, "NOT_A_MEMBER", "not an active member of this community")
        if who in out:
            raise field_error(pointer, "DUPLICATE", "listed twice")
        if who in roles:  # the creator, resolver and reviewer
            raise field_error(pointer, "MUST_DIFFER", "the creator, resolver and reviewer cannot be excluded")
        out.append(who)
    return tuple(out)


def _require_active(excluded: tuple[UUID, ...], active: set[UUID]) -> None:
    for i, who in enumerate(excluded):
        if who not in active:
            raise field_error(f"/excluded_member_ids/{i}", "NOT_A_MEMBER", "not an active member of this community")


def _validate(tx: Tx, ctx: Ctx, community: Community, user_id: UUID, inp: MarketInput, now: datetime) -> _Resolved:  # noqa: PLR0912, PLR0915, PLR0917 - one guard per rule of REQ-M2/M2
    """REQ-M2 and M2 guards under the community lock: dates, roles, subject, declaration, sizes, policy."""
    cid = community.id
    if inp.close_at < now + MIN_CLOSE_AHEAD:
        raise field_error("/close_at", "TOO_EARLY", "close_at must be at least 15 minutes ahead")
    if inp.close_at > now + MAX_CLOSE_AHEAD:
        raise field_error("/close_at", "TOO_LATE", "close_at must be at most 365 days ahead")
    if inp.resolve_by < inp.close_at:
        raise field_error("/resolve_by", "TOO_EARLY", "resolve_by must not be before close_at")
    if inp.resolve_by > inp.close_at + MAX_RESOLVE_AFTER_CLOSE:
        raise field_error("/resolve_by", "TOO_LATE", "resolve_by must be within 30 days of close_at")
    resolver = user_id
    if inp.resolver_member_id is not None:
        found = user_for_member_id(tx, ctx.k_member, cid, inp.resolver_member_id)
        if found is None:
            raise field_error("/resolver_member_id", "NOT_A_MEMBER", "not an active member of this community")
        resolver = found
    reviewer = None
    if inp.reviewer_member_id is not None:
        reviewer = user_for_member_id(tx, ctx.k_member, cid, inp.reviewer_member_id)
        if reviewer is None:
            raise field_error("/reviewer_member_id", "NOT_A_MEMBER", "not an active member of this community")
        if reviewer == resolver:
            raise field_error("/reviewer_member_id", "MUST_DIFFER", "the reviewer must differ from the resolver")
    subject = None
    if inp.subject_member_id is not None:
        subject = user_for_member_id(tx, ctx.k_member, cid, inp.subject_member_id)
        if subject is None:
            raise field_error("/subject_member_id", "NOT_A_MEMBER", "not an active member of this community")
        if subject in (user_id, resolver, reviewer):
            raise field_error(
                "/subject_member_id", "MUST_DIFFER", "the subject must differ from the creator, resolver and reviewer"
            )
        if inp.close_at - MIN_CLOSE_AHEAD <= now:  # D69: min(now + 72 h, close - 15 min) must lie after creation
            raise field_error("/close_at", "TOO_EARLY", "a market about a member must leave time for consent")
    excluded = _resolve_excluded(tx, ctx, cid, inp, {user_id, resolver, reviewer})
    wanted = {user_id, resolver} | ({reviewer} if reviewer else set()) | ({subject} if subject else set())
    active = lock_members(tx, cid, wanted | set(excluded))
    if user_id not in active:
        raise NotFound("No such resource.")
    for who, pointer in ((resolver, "/resolver_member_id"), (reviewer, "/reviewer_member_id"),
                         (subject, "/subject_member_id")):  # fmt: skip
        if who is not None and who not in active:
            raise field_error(pointer, "NOT_A_MEMBER", "not an active member of this community")
    if inp.influence is None:
        raise declarations.InfluenceDeclarationRequired(
            "Declare whether you can directly influence the outcome (YES, NO or UNSURE)."
        )
    members = len(active_member_ids(tx, cid))
    if members < 2:
        raise CommunityTooSmall("Markets need at least 2 active members.")
    default_visibility, member_markets_allowed = _policy_flags(tx, cid, community.policy_version)
    visibility = inp.visibility or default_visibility
    if visibility == "NAMES_HIDDEN" and members < NAMES_HIDDEN_MIN_MEMBERS:
        raise NamesHiddenNeeds4Members("Names-hidden markets need at least 4 active members.")
    if subject is not None and not member_markets_allowed:
        raise PolicyDisallows("This community does not allow markets about members.")
    _require_active(excluded, active)
    return _Resolved(resolver, reviewer, subject, visibility, community.policy_version, excluded)


# --- M1/M2: create ----------------------------------------------------------------------------------------------------


def submit(tx: Tx, ctx: Ctx, *, community_id: UUID, user_id: UUID, inp: MarketInput) -> Market | Held:
    """``createMarket`` after the router consumed the rate limits: community ``FOR SHARE``, SEC-MA1 (``403``), closed
    community (``409``), validation, screening (personal data → ``422``; a keyword or member-name match →
    :class:`Held`), then M1 (``OPEN``) or M2 (``PENDING_CONSENT``)."""
    community = lock_community(tx, community_id)
    now: datetime = tx.now()
    if creation_restricted(tx, user_id, now):
        raise CreationRestricted("Market creation is paused for your account after rejected submissions.")
    if community.closed:
        raise CommunityClosed("The community is closed.")
    resolved = _validate(tx, ctx, community, user_id, inp, now)
    result = screen_market(tx, community_id, inp.text, subject=resolved.subject is not None)
    _refuse_personal_data(result)
    if result.outcome is screening.Outcome.HOLD:
        return Held(community_id, user_id, inp.payload(), result.categories, result.version)
    return _insert(tx, ctx, community, user_id, inp, resolved, now, result.version)


def create_approved(tx: Tx, ctx: Ctx, community: Community, user_id: UUID, inp: MarketInput) -> Market:
    """SEC-MO7: the normal M1/M2 transition at approval time with validation re-run (the caller holds the community
    lock and the review request). Personal data still refuses (a newer screening version may know more); a keyword
    hold is what the moderator approved. Approval never bypasses consent (a subject → ``PENDING_CONSENT``), closing
    time or eligibility (membership, SEC-MA1, community open)."""
    now: datetime = tx.now()
    if community.closed:
        raise CommunityClosed("The community is closed.")
    if creation_restricted(tx, user_id, now):
        raise CreationRestricted("Market creation is paused for the submitter.")
    resolved = _validate(tx, ctx, community, user_id, inp, now)
    result = screen_market(tx, community.id, inp.text, subject=resolved.subject is not None)
    _refuse_personal_data(result)
    return _insert(tx, ctx, community, user_id, inp, resolved, now, result.version)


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
    subject_member_id: UUID | None = None,
    visibility: str | None = None,
    influence: declarations.Value | None = declarations.Value.NO,
) -> tuple[Market, dict[str, Any] | None]:
    """M1/M2 without screening or holds (the M1.3 service entry, kept for direct callers and the race tests):
    returns the market and its rules record (``None`` for ``PENDING_CONSENT``). The API uses :func:`submit`.

    ``influence`` defaults to ``NO`` only for these direct (test and tooling) callers of the M1.3 signature; the API
    never relies on it — ``createMarket`` refuses a missing declaration with ``422 INFLUENCE_DECLARATION_REQUIRED``."""
    community = lock_community(tx, community_id, open_required=True)
    now: datetime = tx.now()
    inp = MarketInput(question, yes_criteria, source, close_at, resolve_by, ambiguity_rule, resolver_member_id,
                      reviewer_member_id, subject_member_id, visibility, influence)  # fmt: skip
    resolved = _validate(tx, ctx, community, user_id, inp, now)
    m = _insert(tx, ctx, community, user_id, inp, resolved, now, screening.CURRENT_VERSION)
    if m.status == "PENDING_CONSENT":
        return m, None
    row = tx.execute("SELECT salt FROM market_rules WHERE market_id = %s AND version = 1", (m.id,)).fetchone()
    assert row is not None
    return m, _rules_record(tx, ctx, m, inp.text, subject_consented_at=None, opened_at=now, salt=bytes(row[0]))


def _insert(  # noqa: PLR0917 - one creation step
    tx: Tx,
    ctx: Ctx,
    community: Community,
    user_id: UUID,
    inp: MarketInput,
    r: _Resolved,
    now: datetime,
    screening_version: str,
) -> Market:
    assert inp.influence is not None
    market_id = uuid7()
    pending = r.subject is not None
    deadline = min(now + CONSENT_WINDOW, inp.close_at - MIN_CLOSE_AHEAD) if pending else None
    tx.execute(
        """INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id,
                               reviewer_user_id, subject_user_id, visibility, ambiguity_rule, status, close_at,
                               resolve_by, consent_deadline, opened_at, last_event_at, last_seq, next_due_at,
                               created_at, screening_version)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s)""",
        (
            market_id, community.id, r.policy_version, user_id, r.resolver, r.reviewer, r.subject, r.visibility,
            inp.ambiguity_rule, "PENDING_CONSENT" if pending else "OPEN", inp.close_at, inp.resolve_by, deadline,
            None if pending else now, now, deadline if pending else inp.close_at, now, screening_version,
        ),
    )  # fmt: skip
    escrow.open_market_escrow(tx, market_id, community.id)  # ACC-5: every market, PENDING_CONSENT included
    exclusions.record(tx, market_id=market_id, community_id=community.id, user_ids=list(r.excluded), t=now)
    declarations.record(tx, market_id, user_id, declarations.Role.CREATOR, inp.influence)
    m = get(tx, market_id)
    assert m is not None
    if pending:
        _write_draft(tx, m, 1, inp.text, user_id, inp.influence, now)
        notify.needs_consent(tx, m.id)
        return m
    return _open(tx, ctx, m, inp.text, subject_consented_at=None, t=now)


# --- rules v1 and the opening -----------------------------------------------------------------------------------------


def _rules_record(
    db: Executor,
    ctx: Ctx,
    m: Market,
    text: tuple[str, str, str],
    *,
    subject_consented_at: datetime | None,
    opened_at: datetime,
    salt: bytes,
) -> dict[str, Any]:
    pol = policy(db, m.community_id, m.policy_version)
    lang = db.execute("SELECT language FROM community WHERE id = %s", (m.community_id,)).fetchone()
    assert lang is not None
    return build_record(
        "yapbet.rules/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        rules_version="1",
        creator=cmid(ctx, m.community_id, m.creator_id),
        question=text[0],
        yes_means=text[1],
        source=text[2],
        language=str(lang[0]),
        close_at=fmt(m.close_at),
        resolve_by=fmt(m.resolve_by),
        resolver=cmid(ctx, m.community_id, m.resolver_id),
        reviewer=None if m.reviewer_id is None else cmid(ctx, m.community_id, m.reviewer_id),
        ambiguity_rule=m.ambiguity_rule,
        visibility=m.visibility,
        subject=None if m.subject_id is None else cmid(ctx, m.community_id, m.subject_id),
        subject_consented_at=None if subject_consented_at is None else fmt(subject_consented_at),
        resolver_may_predict=pol.resolver_may_predict,
        subject_may_predict=pol.subject_may_predict,
        min_stake=str(pol.min_stake),
        stake_cap=str(pol.stake_cap),
        dispute_window_seconds=str(pol.dispute_window_s),
        policy_version=str(pol.version),
        opened_at=fmt(opened_at),
        salt=salt.hex(),
    )


def _open(tx: Tx, ctx: Ctx, m: Market, text: tuple[str, str, str], *, subject_consented_at: datetime | None,
          t: datetime) -> Market:  # fmt: skip
    """Rules v1 (C1, written once, D69) and ``MARKET_OPENED`` in the opening transaction (M1 or M3)."""
    salt = secrets.token_bytes(32)
    rules = _rules_record(tx, ctx, m, text, subject_consented_at=subject_consented_at, opened_at=t, salt=salt)
    commitment = record_hash(rules)
    tx.execute(
        """INSERT INTO market_rules (market_id, version, community_id, question, yes_means, source_text,
                                     author_user_id, created_at, commitment_hash, salt)
           VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (m.id, m.community_id, text[0], text[1], text[2], m.creator_id, t, commitment, salt),
    )
    if m.status == "PENDING_CONSENT":
        tx.execute(
            """UPDATE market SET status = 'OPEN', opened_at = %s, last_event_at = %s, next_due_at = close_at
                WHERE id = %s""",
            (t, t, m.id),
        )
        m = replace(m, status="OPEN", opened_at=t, last_event_at=t, next_due_at=m.close_at)
    append(
        tx,
        ctx,
        m,
        "MARKET_OPENED",
        m.id,
        {
            "market_id": str(m.id),
            "rules_hash": commitment.hex(),
            "visibility": m.visibility,
            "creator": cmid(ctx, m.community_id, m.creator_id),
            "resolver": cmid(ctx, m.community_id, m.resolver_id),
            "close_at": fmt(m.close_at),
        },
    )
    return m


# --- drafts (D69) ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Draft:
    version: int
    question: str
    yes_means: str
    source_text: str
    draft_hash: bytes
    created_at: datetime


def current_draft(db: Executor, market_id: UUID) -> Draft | None:
    """The latest draft of a market (stream C shows it, with ``draft_hash.hex()``, to the creator and the subject of
    a ``PENDING_CONSENT`` market; the subject echoes the hash in ``consentToMarket``)."""
    row = db.execute(
        """SELECT version, question, yes_means, source_text, draft_hash, created_at FROM market_draft
            WHERE market_id = %s ORDER BY version DESC LIMIT 1""",
        (market_id,),
    ).fetchone()
    if row is None:
        return None
    return Draft(int(row[0]), str(row[1]), str(row[2]), str(row[3]), bytes(row[4]), row[5])


def _terms(m: Market, version: int, text: tuple[str, str, str], influence: declarations.Value) -> drafts.DraftTerms:
    assert m.subject_id is not None
    return drafts.DraftTerms(
        community_id=m.community_id,
        market_id=m.id,
        version=version,
        question=text[0],
        yes_means=text[1],
        source_text=text[2],
        close_at=m.close_at,
        resolve_by=m.resolve_by,
        ambiguity_rule=m.ambiguity_rule,
        visibility=m.visibility,
        creator_id=m.creator_id,
        resolver_id=m.resolver_id,
        reviewer_id=m.reviewer_id,
        subject_id=m.subject_id,
        policy_version=m.policy_version,
        creator_influence=influence.value,
    )


def _write_draft(tx: Tx, m: Market, version: int, text: tuple[str, str, str], author: UUID,  # noqa: PLR0917
                 influence: declarations.Value, t: datetime) -> Draft:  # fmt: skip
    h = drafts.draft_hash(_terms(m, version, text, influence))
    tx.execute(
        """INSERT INTO market_draft (market_id, version, community_id, question, yes_means, source_text, draft_hash,
                                     author_user_id, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (m.id, version, m.community_id, text[0], text[1], text[2], h, author, t),
    )
    return Draft(version, text[0], text[1], text[2], h, t)


def _locked(tx: Tx, ctx: Ctx, market_id: UUID, user_id: UUID, frozen: Frozen = Frozen.SKIP) -> tuple[Market, datetime]:
    """Lock order 1–3, the request's ``advance`` (a due expiry commits with it as ``REJECTED``) and ``t``."""
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=frozen)
    return m, action_time(tx, m)


def _require_pending(m: Market, t: datetime) -> None:
    """``PENDING_CONSENT`` and ``t < consent_deadline``; else ``CONSENT_EXPIRED`` (deadline passed, nobody decided)
    or ``ALREADY_DECIDED`` (declined, withdrawn or opened)."""
    if m.status == "PENDING_CONSENT" and m.consent_deadline is not None and t < m.consent_deadline:
        return
    deadline = m.consent_deadline
    decided_early = m.status == "REJECTED" and m.ended_at is not None and deadline is not None and m.ended_at < deadline
    if deadline is not None and t >= deadline and m.status in ("PENDING_CONSENT", "REJECTED") and not decided_early:
        raise _state("The consent period has ended.", "CONSENT_EXPIRED")
    raise _state("The market is no longer awaiting consent.", "ALREADY_DECIDED")


MAX_DRAFT_REVISIONS = 10  # D86: revisions after the first draft; a creator who needs more withdraws and resubmits


def revise_draft(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, question: str, yes_criteria: str,
                 source: str, base_draft_hash: bytes | None = None) -> Draft:  # fmt: skip
    """A material change of a ``PENDING_CONSENT`` market's text by its creator (D69, D86): a new draft version with
    its own hash, so a consent to the hash of an earlier version is refused (``DRAFT_CHANGED``). Screening as at
    creation: personal data → ``422``; a keyword hold cannot be bypassed by an edit, so it refuses too (the creator
    withdraws and submits again for review).

    D86 properties: **ownership** — only the creator (the subject ``403``, everyone else ``404``); **race safety** —
    everything runs under the market lock (``_locked``), so a concurrent consent either commits first (the market is
    then no longer pending: ``ALREADY_DECIDED``) or reads the new hash (``DRAFT_CHANGED``); when ``base_draft_hash``
    is given and is not the latest draft's hash, the revision is refused (``DRAFT_CHANGED``: a stale editor must not
    overwrite a newer revision); **existing deadlines** — ``consent_deadline`` and ``close_at`` are never touched and
    a revision after the deadline is refused (``CONSENT_EXPIRED``); **no empty revision** — text equal to the latest
    draft's creates no version and keeps the consent-ready hash; **history** — every version stays until retention
    (``draft_history``); at most :data:`MAX_DRAFT_REVISIONS` revisions."""
    m, t = _locked(tx, ctx, market_id, user_id)
    if user_id != m.creator_id:
        if user_id == m.subject_id:
            raise Forbidden("Only the creator may change the text.")
        raise NotFound("No such resource.")
    _require_pending(m, t)
    latest = current_draft(tx, m.id)
    influence = declarations.creator_declaration(tx, m)
    assert latest is not None and influence is not None
    if base_draft_hash is not None and base_draft_hash != latest.draft_hash:
        raise _state("The draft changed after you read it; read it again.", "DRAFT_CHANGED")
    text = (question, yes_criteria, source)
    if text == (latest.question, latest.yes_means, latest.source_text):
        return latest
    if latest.version > MAX_DRAFT_REVISIONS:
        raise _state("This market has reached its revision limit; withdraw it and submit it again.",
                     "DRAFT_REVISION_LIMIT")  # fmt: skip
    result = screen_market(tx, m.community_id, text, subject=True)
    _refuse_personal_data(result)
    if result.outcome is screening.Outcome.HOLD:
        raise ProhibitedTopic("The changed text needs review; withdraw the market and submit it again.",
                              params={"categories": _x_categories(result)})  # fmt: skip
    revised = _write_draft(tx, m, latest.version + 1, text, user_id, influence, t)
    notify.draft_revised(tx, m.id, revised.version)
    return revised


@dataclass(frozen=True, slots=True)
class DraftRevision:
    draft: Draft
    decision: str | None  # the subject's decision on exactly this version: CONSENTED / DECLINED
    decided_at: datetime | None


def draft_history(db: Executor, market_id: UUID) -> list[DraftRevision]:
    """Every retained version, oldest first, with the subject's decision on that exact version (D86)."""
    rows = db.execute(
        """SELECT d.version, d.question, d.yes_means, d.source_text, d.draft_hash, d.created_at, c.decision, c.t
             FROM market_draft d
             LEFT JOIN market_consent c ON c.market_id = d.market_id AND c.draft_version = d.version
            WHERE d.market_id = %s ORDER BY d.version""",
        (market_id,),
    ).fetchall()
    return [
        DraftRevision(Draft(int(r[0]), str(r[1]), str(r[2]), str(r[3]), bytes(r[4]), r[5]), r[6], r[7]) for r in rows
    ]


# --- M3: consent ------------------------------------------------------------------------------------------------------


def _active(db: Executor, community_id: UUID, users: set[UUID]) -> set[UUID]:
    rows = db.execute(
        "SELECT user_id FROM membership WHERE community_id = %s AND user_id = ANY(%s) AND status = 'ACTIVE'",
        (community_id, sorted(users, key=str)),
    ).fetchall()
    return {UUID(str(r[0])) for r in rows}


def consent(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, draft_hash: bytes) -> Market:
    """M3 (subject only; everyone else 404): bound to the latest draft by its hash; rules v1 (with the subject,
    ``subject_consented_at`` and ``opened_at``) and ``MARKET_OPENED`` atomically with ``OPEN``. The roles' memberships
    are locked by ``core.begin``; a role no longer held by an active member refuses (``409``)."""
    m, t = _locked(tx, ctx, market_id, user_id)
    if user_id != m.subject_id:
        raise NotFound("No such resource.")
    _require_pending(m, t)
    draft = current_draft(tx, m.id)
    assert draft is not None
    if draft.draft_hash != draft_hash:
        raise _state("The market text changed after you read it; read it again.", "DRAFT_CHANGED")
    roles = {m.creator_id, m.resolver_id} | ({m.reviewer_id} if m.reviewer_id else set())
    if not roles <= _active(tx, m.community_id, roles):
        raise _state("A role of this market is no longer held by an active member.")
    tx.execute(
        """INSERT INTO market_consent (market_id, draft_version, draft_hash, community_id, subject_user_id, decision, t)
           VALUES (%s, %s, %s, %s, %s, 'CONSENTED', %s)""",
        (m.id, draft.version, draft.draft_hash, m.community_id, user_id, t),
    )
    return _open(tx, ctx, m, (draft.question, draft.yes_means, draft.source_text), subject_consented_at=t, t=t)


# --- M4: decline, withdraw, expiry ------------------------------------------------------------------------------------


def _reject(tx: Tx, m: Market, t: datetime) -> Market:
    tx.execute(
        """UPDATE market SET status = 'REJECTED', ended_at = %s, last_event_at = %s, next_due_at = NULL
            WHERE id = %s""",
        (t, t, m.id),
    )
    return replace(m, status="REJECTED", ended_at=t, last_event_at=t, next_due_at=None)


def decline(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID) -> Market:
    """M4 by the subject: ``DECLINED`` on the latest draft, ``REJECTED``, nothing logged."""
    m, t = _locked(tx, ctx, market_id, user_id)
    if user_id != m.subject_id:
        raise NotFound("No such resource.")
    _require_pending(m, t)
    draft = current_draft(tx, m.id)
    assert draft is not None
    tx.execute(
        """INSERT INTO market_consent (market_id, draft_version, draft_hash, community_id, subject_user_id, decision, t)
           VALUES (%s, %s, %s, %s, %s, 'DECLINED', %s)""",
        (m.id, draft.version, draft.draft_hash, m.community_id, user_id, t),
    )
    return _reject(tx, m, t)


def withdraw(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID) -> Market:
    """M4 by the creator (row 17; the subject gets ``403 FORBIDDEN``): ``REJECTED``, nothing logged."""
    m, t = _locked(tx, ctx, market_id, user_id)
    if user_id != m.creator_id:
        raise Forbidden("Only the creator may withdraw this market.")
    _require_pending(m, t)
    return _reject(tx, m, t)


def expire_consent(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M4 (state machines §3): a ``PENDING_CONSENT`` market whose consent deadline passed becomes ``REJECTED``;
    nothing is logged (no member saw the market except the subject); the drafts stay for their retention period.
    Called by ``core.advance`` under the market lock (a request or the worker's ``advance_due``)."""
    del ctx
    return _reject(tx, m, t)


# --- REQ-M4: clarifications -------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClarificationOut:
    market: Market
    version: int
    text: str
    author: UUID
    t: datetime


def add_clarification(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, text: str) -> ClarificationOut:
    """Creator or resolver (``403 NOT_ELIGIBLE`` otherwise) in ``OPEN`` … ``DISPUTED``: rules version n + 1,
    ``yapbet.clarification/1`` chained to the current rules hash, ``RULES_CLARIFIED``. Personal data → ``422``; a
    clarification is never held (a text addition to a published market; D68/D77 keyword matches only signal)."""
    m, t = _locked(tx, ctx, market_id, user_id)
    if user_id not in (m.creator_id, m.resolver_id):
        raise NotEligible("Only the creator or the resolver may clarify the rules.")
    if m.status not in CLARIFIABLE:
        raise _state("The market cannot be clarified in its current state.")
    _refuse_personal_data(screening.screen({"clarification": text}))
    row = tx.execute("SELECT max(version) FROM market_rules WHERE market_id = %s", (m.id,)).fetchone()
    assert row is not None and row[0] is not None
    version = int(row[0]) + 1
    prev = rules_hash(tx, m.id)
    salt = secrets.token_bytes(32)
    record = build_record(
        "yapbet.clarification/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        rules_version=str(version),
        prev_hash=prev,
        author=cmid(ctx, m.community_id, user_id),
        text=text,
        created_at=fmt(t),
        salt=salt.hex(),
    )
    commitment = record_hash(record)
    tx.execute(
        """INSERT INTO market_rules (market_id, version, community_id, clarification, author_user_id, created_at,
                                     commitment_hash, salt)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (m.id, version, m.community_id, text, user_id, t, commitment, salt),
    )
    tx.execute("UPDATE market SET last_event_at = %s WHERE id = %s", (t, m.id))
    m = replace(m, last_event_at=t)
    payload = {"market_id": str(m.id), "rules_version": str(version), "prev_hash": prev,
               "clarification_hash": commitment.hex()}  # fmt: skip
    append(tx, ctx, m, "RULES_CLARIFIED", uuid7(), payload)
    return ClarificationOut(m, version, text, user_id, t)


def clarifications(db: Executor, market_id: UUID) -> list[tuple[int, str, UUID, datetime]]:
    """``(version, text, author user, added_at)`` of every clarification, oldest first (stream C's view)."""
    rows = db.execute(
        """SELECT version, clarification, author_user_id, created_at FROM market_rules
            WHERE market_id = %s AND version >= 2 ORDER BY version""",
        (market_id,),
    ).fetchall()
    return [(int(r[0]), str(r[1]), UUID(str(r[2])), r[3]) for r in rows]


# --- M6: creator cancel; M7: admin cancel -----------------------------------------------------------------------------


def first_batch_boundary(opened_at: datetime) -> datetime:
    """The first ``:00``/``:30`` UTC boundary strictly after ``opened_at`` (PRV-A3, api.md §8.5, contracts §7.2)."""
    epoch = datetime(1970, 1, 1, tzinfo=opened_at.tzinfo)
    step = int(BATCH.total_seconds())
    elapsed = (opened_at - epoch).total_seconds()
    return epoch + timedelta(seconds=(int(elapsed // step) + 1) * step)


def _role(db: Executor, community_id: UUID, user_id: UUID) -> str | None:
    row = db.execute(
        "SELECT role FROM membership WHERE community_id = %s AND user_id = %s AND status = 'ACTIVE'",
        (community_id, user_id),
    ).fetchone()
    return None if row is None else str(row[0])


def _predicted(db: Executor, market_id: UUID, user_id: UUID | None = None) -> bool:
    if user_id is None:
        row = db.execute("SELECT 1 FROM prediction WHERE market_id = %s LIMIT 1", (market_id,)).fetchone()
    else:
        row = db.execute(
            "SELECT 1 FROM prediction WHERE market_id = %s AND user_id = %s LIMIT 1", (market_id, user_id)
        ).fetchone()
    return row is not None


def cancel(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, reason: str) -> Market:
    """``cancelMarket``. Creator (M6): ``OPEN``, ``t < close_at`` and, for an Open market, no prediction accepted
    yet; for a names-hidden market ``t`` before the first batch boundary after ``opened_at`` whatever the predictions
    (afterwards the same ``409 AFTER_FIRST_BATCH`` with or without predictions, T-PRV-28); then the event void through
    stream B's ``commitments.void_settlement`` and an audited ``MARKET_CANCELLED``. An owner/admin who is not the
    creator (M7, :func:`_admin_cancel`): ``403 NOT_ELIGIBLE`` with an own position or as the subject (own facts only,
    PE-3, PRV-R6), else the void in ``OPEN`` and ``CLOSED``. Anyone else: ``403 FORBIDDEN``."""
    m, t = _locked(tx, ctx, market_id, user_id, Frozen.RAISE)
    if user_id != m.creator_id:
        return _admin_cancel(tx, ctx, m, user_id, reason)
    if m.status != "OPEN" or t >= m.close_at:
        raise _state("The market can no longer be cancelled by its creator.")
    if m.names_hidden:
        assert m.opened_at is not None
        if t >= first_batch_boundary(m.opened_at):
            raise _state("The cancellation period of this market has ended.", "AFTER_FIRST_BATCH")
    elif _predicted(tx, m.id):
        raise _state("The market already has predictions.")
    refuse_if_frozen(tx)
    return _void(tx, ctx, m, user_id=user_id, t=t, reason=reason, void_cause="CREATOR_CANCELLED")


def _void(tx: Tx, ctx: Ctx, m: Market, *, user_id: UUID, t: datetime, reason: str, void_cause: str) -> Market:
    from yapbet.markets import commitments  # noqa: PLC0415 - B's frozen hook (contracts §5.1), resolved at the call

    done = commitments.void_settlement(tx, ctx, m, void_cause=void_cause, t=t)
    audit.append(
        tx,
        actor_kind="USER",
        actor_id=user_id,
        action="MARKET_CANCELLED",
        target_type="market",
        target_id=m.id,
        community_id=m.community_id,
        reason=reason,
        details={"void_cause": void_cause},
    )
    return done


def _admin_cancel(tx: Tx, ctx: Ctx, m: Market, user_id: UUID, reason: str) -> Market:
    """M7: an active OWNER/ADMIN who is not the subject and holds no position (own facts, PRV-R6) stops an ``OPEN`` or
    ``CLOSED`` market (state machines §3.3: after a proposal only moderation may void it). Refused while
    ``settlement_frozen``; no YAP moves except the refund of every stake to its owner (SEC-ST8)."""
    if _role(tx, m.community_id, user_id) not in ("OWNER", "ADMIN"):
        raise Forbidden("Only the creator may cancel this market.")
    if user_id == m.subject_id or _predicted(tx, m.id, user_id):
        raise NotEligible("You are not eligible to cancel this market.")
    if m.status not in ("OPEN", "CLOSED"):
        raise _state("The market can no longer be cancelled by an admin.")
    refuse_if_frozen(tx)
    return _void(tx, ctx, m, user_id=user_id, t=action_time(tx, m), reason=reason, void_cause="ADMIN_CANCELLED")


# --- D76: corrections of the caller's own declaration -----------------------------------------------------------------


def correct_declaration(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, value: declarations.Value) -> Market:
    """``setMyInfluenceDeclaration``: the creator, or a member who already declared (a participant), records a
    correction (idempotent for the current value) while the market is not terminal. A creator's correction while
    consent is pending is also a new draft version (the declaration is a term of the draft hash, so the subject must
    read it again). Everyone else: ``409 INVALID_STATE`` (the first declaration comes with the first prediction or
    forecast, D76)."""
    m, t = _locked(tx, ctx, market_id, user_id)
    if m.status in ("SETTLED", "REJECTED"):
        raise _state("The market is no longer active.")
    role = declarations.role_of(m, user_id)
    if role is declarations.Role.PARTICIPANT and declarations.current(tx, m.id, user_id) is None:
        raise _state("You have no declaration in this market; it is made with your first prediction or forecast.")
    changed = declarations.record(tx, m.id, user_id, role, value)
    if changed and role is declarations.Role.CREATOR and m.status == "PENDING_CONSENT":
        latest = current_draft(tx, m.id)
        assert latest is not None
        corrected = _write_draft(tx, m, latest.version + 1, (latest.question, latest.yes_means, latest.source_text),
                                 user_id, value, t)  # fmt: skip
        notify.draft_revised(tx, m.id, corrected.version)
    return m
