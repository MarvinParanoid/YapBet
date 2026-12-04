"""Market reads (stream C of M1.6; M1.6 integration contracts §2.1, §8): ``getMarket``, ``listMarkets``,
``getMarketSettlement`` and ``getDispute`` for both visibilities, every read through
:mod:`yapbet.markets.visibility`.

* ``OPEN`` markets: the M1.3 Open slice (identities, exact pool, every settlement line) plus the caller's own
  forecasts.
* ``NAMES_HIDDEN`` markets (D63, PRV-API1, api.md §8.3): ``NamesHiddenMarket`` with ``HiddenAggregates`` read from the
  stored batch only (:func:`yapbet.markets.aggregates.published`, never computed on read: PE-6); the only per-person
  data is the caller's own (``my_position``, ``my_zero_stake_forecast``, own settlement line); public roles (creator,
  resolver, reviewer, subject) stay named; dispute claimants and claimant evidence appear by pseudonym.
* ``PENDING_CONSENT``/``REJECTED`` markets (D69): only the creator and the subject reach them (``member_access``); the
  view shows the latest draft — no rules record exists before opening — with ``rules.rules_hash`` = the draft hash
  the subject consents to (contracts §5.7) and ``consent_deadline``.
* Lists (``listMarkets``): keyset pages on an immutable sort key per view (api.md PG-1…PG-5): ``close_at``,
  ``created_at`` or the settlement time — never prediction activity (PRV-T1); markets awaiting consent appear only to
  their creator and subject, in every view including ``MINE`` (consistent visibility across views, cursors and pages,
  D72). No list carries a count.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from yapbet.errors import InternalError, NotFound
from yapbet.markets import aggregates, decider, declarations, exclusions, pseudonyms, visibility, votes
from yapbet.markets.core import Market, entry, get, position
from yapbet.markets.resolution_slice import fallback_eligible, reviewer_eligible
from yapbet.resolution import proposals
from yapbet.resolution.common import (
    Ctx,
    Executor,
    Policy,
    active_member_ids,
    duration,
    fmt,
    member_refs,
    policy,
    rational,
)
from yapbet.resolution.hidden import hidden_ids, is_hidden

UNOPENED = visibility.HIDDEN_UNTIL_OPEN


def _now(db: Executor) -> datetime:
    row = db.execute("SELECT yb_now()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def _pool(db: Executor, m: Market, now: datetime) -> dict[str, Any]:
    """``OpenPool`` (Open markets only: exact live figures are public there)."""
    visibility.require_open(m, "open pool")
    rows = db.execute(
        """SELECT side, coalesce(sum(stake), 0), count(DISTINCT user_id) FROM prediction
            WHERE market_id = %s GROUP BY side""",
        (m.id,),
    ).fetchall()
    by = {str(r[0]): (int(r[1]), int(r[2])) for r in rows}
    yes, yes_n = by.get("YES", (0, 0))
    no, no_n = by.get("NO", (0, 0))
    total = yes + no
    # community probability (OpenPool, B's review finding, D64/PRV-ZF3 for Open markets): the exact mean of every
    # member's *current* forecast — the latest revision by seq, stakers' probabilities and zero-stake forecasts alike;
    # a withdrawn (null) latest revision counts for nobody. Stakes never weigh it and it never moves the pool.
    current = db.execute(
        """SELECT count(*), coalesce(sum(probability), 0) FROM (
               SELECT DISTINCT ON (user_id) probability FROM forecast_revision
                WHERE market_id = %s ORDER BY user_id, seq DESC) latest
            WHERE probability IS NOT NULL""",
        (m.id,),
    ).fetchone()
    assert current is not None
    forecasters, prob_sum = int(current[0]), int(current[1])
    return {
        "yes_total": str(yes),
        "no_total": str(no),
        "total": str(total),
        "yes_predictors": yes_n,
        "no_predictors": no_n,
        "yes_multiplier": rational(total, yes) if yes else None,
        "no_multiplier": rational(total, no) if no else None,
        "community_probability": rational(prob_sum, forecasters) if forecasters else None,
        "forecast_count": forecasters,
        "as_of": fmt(now),
    }


def _settlement_row(db: Executor, m: Market) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT id, settlement_kind, settlement_reason, outcome, void_cause, scored, event_time, t, total, residual
             FROM settlement WHERE market_id = %s""",
        (m.id,),
    ).fetchone()


def _summary(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "kind": row[1],
        "reason": row[2],
        "outcome": row[3],
        "void_cause": row[4],
        "scored": bool(row[5]),
        "event_time": None if row[6] is None else fmt(row[6]),
        "settled_at": fmt(row[7]),
    }


def _line_outcome(kind: str, side: str | None, outcome: str, amount: int, *, staked: int = 0, late: int = 0) -> str:
    """``PredictionOutcome`` of a settlement line (state machines §4): a member whose whole stake was refunded because
    of the event-time cutoff has ``LATE_REFUNDED`` (as ``listMyPredictions`` says), never ``WON`` or ``LOST``."""
    if staked > 0 and late == staked:
        return "LATE_REFUNDED"
    if kind != "WINNER":
        return "REFUNDED"
    return "WON" if side == outcome and amount > 0 else "LOST"


# --- the caller's own data (both visibilities) ----------------------------------------------------------------------


def _own_revisions(db: Executor, m: Market, me: UUID) -> list[tuple[Any, ...]]:
    """The caller's forecast revisions in ``seq`` order:
    ``(id, probability, t, stake_free, prediction_id, receipt)``."""
    return db.execute(
        """SELECT f.id, f.probability, f.t, f.stake_free, f.prediction_id, r.id FROM forecast_revision f
             LEFT JOIN receipt r ON r.user_id = f.user_id AND r.source_id = f.id
            WHERE f.market_id = %s AND f.user_id = %s ORDER BY f.seq""",
        (m.id, me),
    ).fetchall()


def _revision_items(revs: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    return [
        {"probability": None if r[1] is None else int(r[1]), "accepted_at": fmt(r[2]), "receipt_id": str(r[5])}
        for r in revs
        if r[4] is None and r[5] is not None  # revisions given with a prediction are covered by its receipt
    ]


def _current(revs: list[tuple[Any, ...]]) -> int | None:
    return None if not revs or revs[-1][1] is None else int(revs[-1][1])


def _my_position(db: Executor, m: Market, me: UUID, settlement: tuple[Any, ...] | None) -> dict[str, Any] | None:
    pos = position(db, m.id, me)
    if pos is None:
        return None
    preds = db.execute(
        """SELECT p.id, p.stake, p.t, r.id FROM prediction p
             LEFT JOIN receipt r ON r.source_id = p.id AND r.user_id = p.user_id AND r.receipt_type = 'PREDICTION'
            WHERE p.market_id = %s AND p.user_id = %s ORDER BY p.seq""",
        (m.id, me),
    ).fetchall()
    revs = _own_revisions(db, m, me)
    out: dict[str, Any] = {
        "side": pos[0],
        "total_stake": str(pos[1]),
        "current_probability": _current(revs),
        "outcome": "PENDING",
        "predictions": [
            {"prediction_id": str(p[0]), "stake": str(p[1]), "accepted_at": fmt(p[2]), "receipt_id": str(p[3])}
            for p in preds
            if p[3] is not None
        ],
    }
    if items := _revision_items(revs):
        out["forecast_revisions"] = items
    if settlement is not None:
        line = db.execute(
            "SELECT amount, late_refund FROM settlement_line WHERE settlement_id = %s AND user_id = %s",
            (settlement[0], me),
        ).fetchone()
        amount = int(line[0]) if line is not None else 0
        out["outcome"] = _line_outcome(
            str(settlement[1]), pos[0], str(settlement[3]), amount, staked=int(pos[1]), late=int(line[1]) if line else 0
        )
        out["payout"] = str(amount)
        out["net"] = str(amount - pos[1])
    return out


def _my_zero_stake_forecast(db: Executor, m: Market, me: UUID, has_position: bool) -> dict[str, Any] | None:
    if has_position:
        return None
    revs = _own_revisions(db, m, me)
    if not revs:
        return None
    return {"current_probability": _current(revs), "forecast_revisions": _revision_items(revs)}


def _resolution_actions(  # noqa: PLR0917 - one input per public fact the hint depends on
    db: Executor, m: Market, me: UUID, pol: Policy, res: proposals.Resolution | None, now: datetime, has_position: bool
) -> list[str]:
    """``PROPOSE`` (the resolver, or an eligible admin from the fallback instant), ``DISPUTE``, ``JOIN_DISPUTE``,
    ``DECIDE`` and ``VOTE``: only while the action can still succeed, from the caller's own facts and public state."""
    actions: list[str] = []
    if m.status == "CLOSED" and now < m.void_at:
        if me == m.resolver_id:
            if not has_position or pol.resolver_may_predict:
                actions.append("PROPOSE")
        elif now >= m.fallback_at and fallback_eligible(db, m, me):  # M9b: own facts only (PRV-R6)
            actions.append("PROPOSE")
    open_window = res is not None and me != res.proposer_id and has_position and now < res.window_ends_at
    if m.status == "PROPOSED" and open_window:
        actions.append("DISPUTE")
    if m.status == "DISPUTED":
        d = proposals.dispute_of_market(db, m.id)
        if d is not None and res is not None:
            claimants = proposals.claimants(db, d.id)
            if d.decider_id == me and d.status == "OPEN":
                actions.append("DECIDE")
            if open_window and me not in claimants:
                actions.append("JOIN_DISPUTE")
            if (
                d.status == "VOTING"
                and d.vote_ends_at is not None
                and now < d.vote_ends_at
                and decider.voter_eligible(db, m, me, proposer=res.proposer_id, claimants=claimants)
                and votes.my_vote(db, d.id, me) is None
            ):
                actions.append("VOTE")
    return actions


def _actions(  # noqa: PLR0917 - one input per public fact the hint depends on
    db: Executor, m: Market, me: UUID, pol: Policy, res: proposals.Resolution | None, now: datetime
) -> list[str]:
    """``MarketAction`` hints from public state and the caller's own facts only (api.md §8)."""
    actions: list[str] = []
    if m.status == "PENDING_CONSENT":
        if me == m.subject_id:
            actions += ["CONSENT", "DECLINE"]
        if me == m.creator_id:
            actions.append("WITHDRAW")
        return actions
    if m.status in UNOPENED:
        return actions
    mine = position(db, m.id, me)
    if m.status == "OPEN" and now < m.close_at:
        barred = (
            (me == m.resolver_id and not pol.resolver_may_predict)
            or (me == m.subject_id and not pol.subject_may_predict)
            or (m.names_hidden and me == m.reviewer_id)
            or exclusions.is_excluded(db, m.id, me)  # PF-02: the creator's exclusion bars stakes and forecasts
        )
        if not barred:
            actions.append("PREDICT")
            own_forecast = db.execute(
                "SELECT 1 FROM forecast_revision WHERE market_id = %s AND user_id = %s LIMIT 1", (m.id, me)
            ).fetchone()
            actions.append("REVISE_FORECAST" if mine is not None or own_forecast is not None else "FORECAST")
    actions += _resolution_actions(db, m, me, pol, res, now, mine is not None)
    actions.append("COMMENT")
    return actions


def resolution_view(db: Executor, ctx: Ctx, m: Market, res: proposals.Resolution, me: UUID) -> dict[str, Any]:
    """``ResolutionView``: the proposer is the resolver or a fallback admin — public roles in both visibilities."""
    rows = proposals.evidence_rows(db, resolution_id=res.id)
    refs = member_refs(db, ctx.k_member, m.community_id, {res.proposer_id} | {r["user_id"] for r in rows}, me)
    _, payload = entry(db, m.community_id, "RESOLUTION_PROPOSED", res.id)
    return {
        "proposed_outcome": res.outcome,
        "proposed_at": fmt(res.t),
        "proposed_by": refs[res.proposer_id],
        "proposer_role": "RESOLVER" if res.proposer_id == m.resolver_id else "FALLBACK_ADMIN",
        "event_time": None if res.event_time is None else fmt(res.event_time),
        "evidence": proposals.evidence_view(rows, refs, "RESOLUTION", list(payload["evidence_hashes"])),
        "window_ends_at": fmt(res.window_ends_at),
    }


# --- getMarket ------------------------------------------------------------------------------------------------------


def _rules(db: Executor, m: Market, pol: Policy) -> tuple[str, dict[str, Any]]:
    """The question and ``MarketRules``: rules v1 of an opened market, else the latest consent draft (D69)."""
    common = {
        "ambiguity_rule": m.ambiguity_rule,
        "close_at": fmt(m.close_at),
        "resolve_by": fmt(m.resolve_by),
        "policy_version": m.policy_version,
        "min_stake": str(pol.min_stake),
        "stake_cap": str(pol.stake_cap),
        "dispute_window": duration(pol.dispute_window_s),
        "resolver_may_predict": pol.resolver_may_predict,
        "subject_may_predict": pol.subject_may_predict,
    }
    rules = db.execute(
        """SELECT question, yes_means, source_text, commitment_hash,
                  (SELECT max(version) FROM market_rules x WHERE x.market_id = r.market_id)
             FROM market_rules r WHERE market_id = %s AND version = 1""",
        (m.id,),
    ).fetchone()
    if rules is not None:
        version = int(rules[4])
        return str(rules[0]), {
            "version": version,
            "rules_hash": bytes(rules[3]).hex(),
            "yes_criteria": rules[1],
            "source": rules[2],
            **common,
        }
    if m.status not in UNOPENED:
        raise InternalError(f"market {m.id} has no rules")
    draft = db.execute(
        """SELECT question, yes_means, source_text, draft_hash FROM market_draft WHERE market_id = %s
            ORDER BY version DESC LIMIT 1""",
        (m.id,),
    ).fetchone()
    if draft is None:  # a REJECTED market whose drafts were deleted by retention: nothing left to show
        raise NotFound("No such resource.")
    return str(draft[0]), {
        "version": 1,
        "rules_hash": bytes(draft[3]).hex(),
        "yes_criteria": draft[1],
        "source": draft[2],
        **common,
    }


def _clarifications(db: Executor, ctx: Ctx, m: Market, me: UUID) -> list[dict[str, Any]]:
    """Rules versions 2… (REQ-M4): by the creator or the resolver — public roles in both visibilities."""
    rows = db.execute(
        """SELECT version, clarification, author_user_id, created_at FROM market_rules
            WHERE market_id = %s AND version > 1 ORDER BY version""",
        (m.id,),
    ).fetchall()
    refs = member_refs(db, ctx.k_member, m.community_id, {UUID(str(r[2])) for r in rows}, me)
    return [
        {"version": int(r[0]), "text": r[1], "added_by": refs[UUID(str(r[2]))], "added_at": fmt(r[3])} for r in rows
    ]


def _value(v: declarations.Value | None) -> str | None:
    return None if v is None else v.value


def _consent_draft(db: Executor, m: Market) -> dict[str, Any] | None:
    """``ConsentDraft`` while ``PENDING_CONSENT`` (only the creator and the subject reach the market then, D69)."""
    if m.status != "PENDING_CONSENT":
        return None
    row = db.execute(
        "SELECT version, draft_hash, created_at FROM market_draft WHERE market_id = %s ORDER BY version DESC LIMIT 1",
        (m.id,),
    ).fetchone()
    if row is None:
        raise InternalError(f"market {m.id} awaits consent without a draft")
    return {"version": int(row[0]), "draft_hash": bytes(row[1]).hex(), "created_at": fmt(row[2])}


def view(db: Executor, ctx: Ctx, m: Market, me: UUID, *, hidden: bool | None = None) -> dict[str, Any]:
    """``Market`` (``OpenMarket`` or ``NamesHiddenMarket``) as seen by ``me``; the caller has passed
    ``visibility.member_access`` (or is the market's creator in the response of a write). A market moderation removed
    is shown with ``removed`` true and its texts replaced by the removal notice the client localizes (REQ-S3: the
    question, the rules texts, the clarifications and the proposal's evidence); the money facts, the deadlines and the
    roles stay. ``hidden`` is the caller's batch answer (``hidden_ids``) for lists."""
    out = _view(db, ctx, m, me)
    if is_hidden(db, "MARKET", m.id) if hidden is None else hidden:
        out["removed"] = True
        out["question"] = ""
        out["rules"]["yes_criteria"] = out["rules"]["source"] = ""
        for clarification in out["clarifications"]:
            clarification["text"] = ""
        if out["resolution"] is not None:
            out["resolution"]["evidence"] = []
    return out


def _participation(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """PF-01/PF-02 (M1.9 contracts §2): ``you_are_excluded`` about the caller only; ``excluded_members`` for the creator
    only. Nobody else learns who or how many are excluded, in either visibility."""
    out: dict[str, Any] = {"you_are_excluded": exclusions.is_excluded(db, m.id, me)}
    if me == m.creator_id:
        users = set(exclusions.excluded_users(db, m.id))
        refs = member_refs(db, ctx.k_member, m.community_id, users, me)
        out["excluded_members"] = sorted((refs[u] for u in users if u in refs), key=lambda r: str(r["cmid"]))
    return out


def _view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    now = _now(db)
    pol = policy(db, m.community_id, m.policy_version)
    question, rules = _rules(db, m, pol)
    users = {m.creator_id, m.resolver_id} | {u for u in (m.reviewer_id, m.subject_id) if u is not None}
    refs = member_refs(db, ctx.k_member, m.community_id, users, me)
    res = proposals.resolution_of(db, market_id=m.id)
    d = proposals.dispute_of_market(db, m.id)
    settlement = _settlement_row(db, m)
    mine = _my_position(db, m, me, settlement)
    out: dict[str, Any] = {
        "visibility": m.visibility,
        "market_id": str(m.id),
        "community_id": str(m.community_id),
        "status": m.status,
        "question": question,
        "rules": rules,
        "creator": refs[m.creator_id],
        "resolver": refs[m.resolver_id],
        "reviewer": refs[m.reviewer_id] if m.reviewer_id else None,
        "subject": refs[m.subject_id] if m.subject_id else None,
        "created_at": fmt(m.created_at),
        "opened_at": None if m.opened_at is None else fmt(m.opened_at),
        "resolve_fallback_at": fmt(m.fallback_at),  # public: derived from resolve_by (M9b opens, no new fact)
        "resolve_void_at": fmt(m.void_at),  # M10 (REQ-R2)
        "consent_deadline": None
        if m.status != "PENDING_CONSENT" or m.consent_deadline is None
        else fmt(m.consent_deadline),
        "clarifications": _clarifications(db, ctx, m, me),
        "resolution": None if res is None else resolution_view(db, ctx, m, res, me),
        "dispute_status": None if d is None else d.status,
        "settlement_summary": None if settlement is None else _summary(settlement),
        "my_position": mine,
        "my_zero_stake_forecast": _my_zero_stake_forecast(db, m, me, mine is not None),
        "actions": _actions(db, m, me, pol, res, now),
        # D76: the creator's declaration follows the creator's visibility (a public role) in both visibilities; no
        # participant declaration is ever part of a names-hidden view (own: getMyInfluenceDeclaration)
        "creator_influence_declaration": _value(declarations.creator_declaration(db, m)),
        "consent_draft": _consent_draft(db, m),
        "participation": _participation(db, ctx, m, me),
    }
    if m.names_hidden:
        pub = aggregates.published(db, m, now)
        out["aggregates"] = pub.aggregates
        if pol.resolver_may_predict:
            out["resolver_has_position"] = bool(pub.resolver_has_position)  # from the batch, never live (PRV-API3)
        if m.subject_id is not None and pol.subject_may_predict:
            out["subject_has_position"] = bool(pub.subject_has_position)
        return out
    out["pool"] = _pool(db, m, now)
    if pol.resolver_may_predict:
        out["resolver_has_position"] = position(db, m.id, m.resolver_id) is not None
    if m.subject_id is not None and pol.subject_may_predict:
        out["subject_has_position"] = position(db, m.id, m.subject_id) is not None
    return out


# --- listMarkets ----------------------------------------------------------------------------------------------------

FEED_VIEWS = ("OPEN", "CLOSING_SOON", "BEING_RESOLVED", "RESOLVED", "MINE", "PENDING_CONSENT")
_ASCENDING = ("OPEN", "CLOSING_SOON")

_LIST_SQL = """
SELECT m.id, k FROM (
  SELECT m.id, CASE WHEN %(v)s IN ('OPEN','CLOSING_SOON','BEING_RESOLVED') THEN m.close_at
                    WHEN %(v)s = 'RESOLVED' THEN s.t ELSE m.created_at END AS k
    FROM market m LEFT JOIN settlement s ON s.market_id = m.id
   WHERE m.community_id = %(c)s
     AND (m.status NOT IN ('PENDING_CONSENT','REJECTED') OR %(me)s IN (m.created_by_user_id, m.subject_user_id))
     AND (NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'MARKET' AND h.target_id = m.id)
          OR (%(v)s = 'MINE' AND EXISTS (SELECT 1 FROM prediction p WHERE p.market_id = m.id AND p.user_id = %(me)s)))
     AND ((%(v)s = 'OPEN' AND m.status = 'OPEN')
       OR (%(v)s = 'CLOSING_SOON' AND m.status = 'OPEN' AND m.close_at <= yb_now() + interval '24 hours')
       OR (%(v)s = 'BEING_RESOLVED' AND m.status IN ('CLOSED','PROPOSED','DISPUTED'))
       OR (%(v)s = 'RESOLVED' AND m.status = 'SETTLED')
       OR (%(v)s = 'PENDING_CONSENT' AND m.status = 'PENDING_CONSENT')
       OR (%(v)s = 'MINE'
           AND (%(me)s IN (m.created_by_user_id, m.resolver_user_id, m.reviewer_user_id, m.subject_user_id)
            OR EXISTS (SELECT 1 FROM prediction p WHERE p.market_id = m.id AND p.user_id = %(me)s)
            OR EXISTS (SELECT 1 FROM forecast_revision f WHERE f.market_id = m.id AND f.user_id = %(me)s))))
) m
WHERE %(after_k)s::timestamptz IS NULL
   OR (%(asc)s AND (k, m.id) > (%(after_k)s::timestamptz, %(after_id)s::uuid))
   OR (NOT %(asc)s AND (k, m.id) < (%(after_k)s::timestamptz, %(after_id)s::uuid))
ORDER BY CASE WHEN %(asc)s THEN k END ASC, CASE WHEN %(asc)s THEN m.id END ASC,
         CASE WHEN NOT %(asc)s THEN k END DESC, CASE WHEN NOT %(asc)s THEN m.id END DESC
LIMIT %(n)s
"""


def list_page(
    db: Executor, ctx: Ctx, *, community_id: UUID, me: UUID, feed: str, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """One ``listMarkets`` page and the keyset position of its last row when more rows exist (PG-1…PG-5).
    Every market in it passes the same visibility rule as ``getMarket`` (``member_access``)."""
    after_k = after_id = None
    if after is not None:
        if len(after) != 2:
            raise InternalError("malformed market list position")
        after_k, after_id = datetime.fromisoformat(after[0]), UUID(after[1])
    rows = db.execute(
        _LIST_SQL,
        {
            "c": community_id,
            "v": feed,
            "me": me,
            "asc": feed in _ASCENDING,
            "after_k": after_k,
            "after_id": after_id,
            "n": limit + 1,
        },
    ).fetchall()
    page = [UUID(str(mid)) for mid, _ in rows[:limit]]
    hidden_set = hidden_ids(db, "MARKET", page)  # one statement for the page
    out = []
    for mid in page:
        m = get(db, mid)
        assert m is not None
        out.append(view(db, ctx, m, me, hidden=mid in hidden_set))
    position_ = None
    if len(rows) > limit:
        mid, k = rows[limit - 1]
        position_ = [k.isoformat(), str(mid)]
    return out, position_


def list_view(db: Executor, ctx: Ctx, *, community_id: UUID, me: UUID, feed: str, limit: int) -> list[dict[str, Any]]:
    """The first page only (kept for callers of the M1.3 signature)."""
    return list_page(db, ctx, community_id=community_id, me=me, feed=feed, limit=limit, after=None)[0]


# --- getMarketSettlement --------------------------------------------------------------------------------------------


def settlement_view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``MarketSettlementResult``: ``NOT_SETTLED``; the Open settlement with every line; or, names hidden, the
    caller's own line plus the frozen close batch (PRV-S1, PRV-A6, D63)."""
    row = _settlement_row(db, m)
    if row is None:
        return {"state": "NOT_SETTLED", "item_status": m.status}
    pos, _ = entry(db, m.community_id, "MARKET_SETTLED", m.id)
    if m.names_hidden:
        line = db.execute(
            """SELECT side, stake_total, amount, late_refund FROM settlement_line
                WHERE settlement_id = %s AND user_id = %s""",
            (row[0], me),
        ).fetchone()
        my_line = None
        if line is not None:
            my_line = {
                "side": line[0],
                "staked": str(line[1]),
                "payout": str(line[2]),
                "late_refund": str(line[3]),
                "net": str(int(line[2]) - int(line[1])),
                "outcome": _line_outcome(
                    str(row[1]),
                    None if line[0] is None else str(line[0]),
                    str(row[3]),
                    int(line[2]),
                    staked=int(line[1]),
                    late=int(line[3]),
                ),
                "scored": bool(row[5]),
            }
        return {
            "state": "SETTLED",
            "visibility": "NAMES_HIDDEN",
            "summary": _summary(row),
            "my_line": my_line,
            "aggregates": aggregates.published(db, m, _now(db)).aggregates,
            "log_index": int(pos["index"]),
        }
    lines = db.execute(
        """SELECT l.user_id, l.side, l.stake_total, l.amount, l.late_refund FROM settlement_line l
             JOIN market_position mp ON mp.market_id = %s AND mp.user_id = l.user_id
            WHERE l.settlement_id = %s ORDER BY mp.first_seq""",
        (m.id, row[0]),
    ).fetchall()
    refs = member_refs(db, ctx.k_member, m.community_id, {UUID(str(r[0])) for r in lines}, me)
    return {
        "state": "SETTLED",
        "visibility": "OPEN",
        "summary": _summary(row),
        "totals": {
            "pool_total": str(row[8]),
            "payout_total": str(sum(int(r[3]) for r in lines)),
            "residual": str(row[9]),
        },
        "lines": [
            {
                "member": refs[UUID(str(r[0]))],
                "side": r[1],
                "staked": str(r[2]),
                "payout": str(r[3]),
                "late_refund": str(r[4]),
                "net": str(int(r[3]) - int(r[2])),
                "outcome": _line_outcome(
                    str(row[1]), str(r[1]), str(row[3]), int(r[3]), staked=int(r[2]), late=int(r[4])
                ),
                "scored": bool(row[5]),
            }
            for r in lines
        ],
        "log_index": int(pos["index"]),
    }


# --- getDispute -----------------------------------------------------------------------------------------------------


def dispute_view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``OpenMarketDispute`` or ``NamesHiddenMarketDispute`` (claimants and their evidence by pseudonym, no voter
    list); ``NotFound`` when the market has no dispute."""
    d = proposals.dispute_of_market(db, m.id)
    res = proposals.resolution_of(db, market_id=m.id)
    if d is None or res is None:
        raise NotFound("No such resource.")
    claims = db.execute(
        "SELECT id, user_id, criterion, reason, t FROM dispute_claim WHERE dispute_id = %s ORDER BY t, id", (d.id,)
    ).fetchall()
    claimants = {UUID(str(c[1])) for c in claims}
    evidence = {UUID(str(c[0])): proposals.evidence_rows(db, claim_id=UUID(str(c[0]))) for c in claims}
    verdict = proposals.verdict(db, d.id)
    named = {d.decider_id} if d.decider_id else set()
    # a closed vote is public: the individual votes in Open markets, only the tally when names are hidden (PRV-R4)
    tallied = proposals.votes_of(db, d.id) if verdict is not None and verdict["decider"] is None else None
    if not m.names_hidden:
        named |= claimants | {r["user_id"] for rows in evidence.values() for r in rows}
        named |= {v.user_id for v in tallied or []}
    refs = member_refs(db, ctx.k_member, m.community_id, named, me)
    authors = claimants | {r["user_id"] for rows in evidence.values() for r in rows}
    labels = pseudonyms.labels_of(db, m.id, authors) if m.names_hidden else {}

    def author(user: UUID) -> dict[str, Any]:
        return visibility.participant_ref(m, member_ref=refs.get(user), label=labels.get(user))

    def claim_evidence(claim_id: UUID) -> list[dict[str, Any]]:
        rows = evidence[claim_id]
        if not m.names_hidden:
            return proposals.evidence_view(rows, refs, "DISPUTE_CLAIM", None)
        return proposals.evidence_view(rows, {}, "DISPUTE_CLAIM", None, pseudonyms=labels)

    active = set(active_member_ids(db, m.community_id))
    mine_vote = votes.my_vote(db, d.id, me)
    if d.status == "VOTING":  # the electorate test is the caller's own fact; no list or count is ever shown
        eligible = mine_vote is None and decider.voter_eligible(
            db, m, me, proposer=res.proposer_id, claimants=list(claimants)
        )
    else:
        eligible = (
            d.status == "OPEN"
            and d.decider_id == me
            and reviewer_eligible(db, m, me, active, proposer=res.proposer_id, claimants=claimants)
        )
    decision = None
    if verdict is not None:
        decision = {
            "decision": verdict["decision"],
            "outcome": verdict["outcome"],
            "decided_at": fmt(verdict["t"]),
            "decided_by_kind": "REVIEWER" if verdict["decider"] is not None else "VOTE",  # a vote has no decider row
            "decided_by": None if verdict["decider"] is None else refs.get(verdict["decider"]),
        }
        if verdict["reason"] is not None:
            decision["reason"] = verdict["reason"]
    step_deadline = d.vote_ends_at if d.status == "VOTING" else d.decider_deadline
    out: dict[str, Any] = {
        "visibility": m.visibility,
        "market_id": str(m.id),
        "status": d.status,
        "opened_at": fmt(d.opened_at),
        "window_ends_at": fmt(res.window_ends_at),
        "decider": {
            "step": d.decider_step or "NONE",  # NAMED_REVIEWER, VOTE; NONE: no decider (the next advance voids, M16)
            "reviewer": refs.get(d.decider_id) if d.decider_id else None,
            "step_deadline": None if step_deadline is None else fmt(step_deadline),
            "i_am_eligible": eligible,
        },
        "vote_ends_at": None if d.vote_ends_at is None else fmt(d.vote_ends_at),
        "claims": [],
        "my_vote": mine_vote,  # the caller's own vote only; nobody else's is ever shown before the vote closes
        "decision": decision,
    }
    if tallied is not None:
        if m.names_hidden:
            out["vote_tally"] = {k: sum(1 for v in tallied if v.vote == k) for k in ("YES", "NO", "INVALID")}
        else:
            ordered = sorted((v.t, refs[v.user_id]["cmid"], v) for v in tallied)  # the log's order (CF §5.9)
            out["votes"] = [{"voter": refs[v.user_id], "vote": v.vote} for _, _, v in ordered]
    for c in claims:
        user = UUID(str(c[1]))
        ref = author(user)
        claimant = {"author_kind": "PSEUDONYM", "pseudonym": ref["pseudonym"]} if m.names_hidden else ref
        out["claims"].append(
            {
                "claimant": claimant,
                "ground": c[2],
                "reason": c[3] or "",
                "claimed_at": fmt(c[4]),
                "is_mine": user == me,
                "evidence": claim_evidence(UUID(str(c[0]))),
            }
        )
    if is_hidden(db, "MARKET", m.id):  # the texts of a removed market are replaced by the removal notice
        out["removed"] = True
        for claim in out["claims"]:
            claim["reason"], claim["evidence"] = "", []
        if out["decision"] is not None:
            out["decision"].pop("reason", None)
    return out


# --- getEvidence (read-only; D112: links and notes, never fetched by the backend) -------------------------------------


def evidence_item_view(db: Executor, ctx: Ctx, evidence_id: UUID, me: UUID) -> dict[str, Any]:
    """``Evidence`` of one item attached to a market proposal or dispute claim, through the same visibility guard as
    the market (``member_access``: the byte-identical ``404`` for everyone else, and for items of challenges, which
    are shown inside their own views). Claim evidence of a names-hidden market is attributed by pseudonym only; the
    proposal's author (resolver or fallback admin) is a public role. An item hidden by moderation
    or erased by retention is ``REMOVED`` without its URL or text; its hash stays. The URL is plain data: nothing
    here fetches it and the client renders it as text."""
    row = db.execute(
        """SELECT e.resolution_id, e.dispute_claim_id, e.erased_at IS NOT NULL OR EXISTS (
                      SELECT 1 FROM hidden_content h WHERE h.target_type = 'EVIDENCE' AND h.target_id = e.id)
             FROM evidence_item e WHERE e.id = %s""",
        (evidence_id,),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    removed = bool(row[2])
    if row[0] is not None:
        res_row = db.execute("SELECT market_id FROM resolution WHERE id = %s", (row[0],)).fetchone()
        market_id = None if res_row is None or res_row[0] is None else UUID(str(res_row[0]))
        kind, rows = "RESOLUTION", proposals.evidence_rows(db, resolution_id=UUID(str(row[0])))
    else:
        claim = db.execute("SELECT dispute_id FROM dispute_claim WHERE id = %s", (row[1],)).fetchone()
        mk = (
            None if claim is None else db.execute("SELECT market_id FROM dispute WHERE id = %s", (claim[0],)).fetchone()
        )
        market_id = None if mk is None or mk[0] is None else UUID(str(mk[0]))
        kind, rows = "DISPUTE_CLAIM", proposals.evidence_rows(db, claim_id=UUID(str(row[1])))
    if market_id is None:
        raise NotFound("No such resource.")
    m = visibility.member_access(db, market_id, me)
    removed = removed or is_hidden(db, "MARKET", m.id)  # the evidence of a removed market goes with it
    logged = None
    if kind == "RESOLUTION":
        res = proposals.resolution_of(db, market_id=m.id)
        assert res is not None
        _, payload = entry(db, m.community_id, "RESOLUTION_PROPOSED", res.id)
        logged = list(payload["evidence_hashes"])
    authors = {r["user_id"] for r in rows}
    if m.names_hidden and kind == "DISPUTE_CLAIM":  # claimants hold positions: pseudonym only (D63)
        shown = proposals.evidence_view(rows, {}, kind, logged, pseudonyms=pseudonyms.labels_of(db, m.id, authors))
    else:  # a proposal's author is the resolver or a fallback admin: a public role in both visibilities
        refs = member_refs(db, ctx.k_member, m.community_id, authors, me)
        shown = proposals.evidence_view(rows, refs, kind, logged)
    item = next(i for r, i in zip(rows, shown, strict=True) if r["id"] == evidence_id)
    if removed:
        item["state"] = "REMOVED"
        item.pop("url", None)
        item.pop("text", None)
    return item
