"""Market reads (stream C of M1.6; M1.6 integration contracts §2.1): ``getMarket``, ``listMarkets``,
``getMarketSettlement`` and ``getDispute`` as the M1.3 Open slice returns them — unchanged by the split. Stream C adds
the names-hidden variants (read from the stored batch only, never computed on read: PE-6), keyset cursors, the
``PENDING_CONSENT`` view and the own-data fields; every read goes through :mod:`yapbet.markets.visibility`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from yapbet.errors import InternalError, NotFound
from yapbet.markets.core import Market, entry, get, position
from yapbet.markets.resolution_slice import reviewer_eligible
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


def _pool(db: Executor, m: Market, now: datetime) -> dict[str, Any]:
    rows = db.execute(
        """SELECT side, coalesce(sum(stake), 0), count(DISTINCT user_id) FROM prediction
            WHERE market_id = %s GROUP BY side""",
        (m.id,),
    ).fetchall()
    by = {str(r[0]): (int(r[1]), int(r[2])) for r in rows}
    yes, yes_n = by.get("YES", (0, 0))
    no, no_n = by.get("NO", (0, 0))
    total = yes + no
    return {
        "yes_total": str(yes),
        "no_total": str(no),
        "total": str(total),
        "yes_predictors": yes_n,
        "no_predictors": no_n,
        "yes_multiplier": rational(total, yes) if yes else None,
        "no_multiplier": rational(total, no) if no else None,
        "community_probability": None,
        "forecast_count": 0,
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


def _line_outcome(kind: str, side: str, outcome: str, amount: int) -> str:
    if kind != "WINNER":
        return "REFUNDED"
    return "WON" if side == outcome and amount > 0 else "LOST"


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
    out: dict[str, Any] = {
        "side": pos[0],
        "total_stake": str(pos[1]),
        "current_probability": None,
        "outcome": "PENDING",
        "predictions": [
            {"prediction_id": str(p[0]), "stake": str(p[1]), "accepted_at": fmt(p[2]), "receipt_id": str(p[3])}
            for p in preds
        ],
    }
    if settlement is not None:
        line = db.execute(
            "SELECT amount FROM settlement_line WHERE settlement_id = %s AND user_id = %s", (settlement[0], me)
        ).fetchone()
        amount = int(line[0]) if line is not None else 0
        out["outcome"] = _line_outcome(str(settlement[1]), pos[0], str(settlement[3]), amount)
        out["payout"] = str(amount)
        out["net"] = str(amount - pos[1])
    return out


def _actions(db: Executor, m: Market, me: UUID, res: proposals.Resolution | None, now: datetime) -> list[str]:
    actions: list[str] = []
    if m.status == "OPEN" and now < m.close_at:
        actions.append("PREDICT")
    if m.status == "CLOSED" and me == m.resolver_id:
        actions.append("PROPOSE")
    if m.status == "PROPOSED" and res is not None and me != res.proposer_id and position(db, m.id, me):
        actions.append("DISPUTE")
    if m.status == "DISPUTED":
        d = proposals.dispute_of_market(db, m.id)
        if d is not None and d.decider_id == me and d.status == "OPEN":
            actions.append("DECIDE")
    return actions


def resolution_view(db: Executor, ctx: Ctx, m: Market, res: proposals.Resolution, me: UUID) -> dict[str, Any]:
    rows = proposals.evidence_rows(db, resolution_id=res.id)
    refs = member_refs(db, ctx.k_member, m.community_id, {res.proposer_id} | {r["user_id"] for r in rows}, me)
    _, payload = entry(db, m.community_id, "RESOLUTION_PROPOSED", res.id)
    return {
        "proposed_outcome": res.outcome,
        "proposed_at": fmt(res.t),
        "proposed_by": refs[res.proposer_id],
        "proposer_role": "RESOLVER",
        "event_time": None,
        "evidence": proposals.evidence_view(rows, refs, "RESOLUTION", list(payload["evidence_hashes"])),
        "window_ends_at": fmt(res.window_ends_at),
    }


def view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``OpenMarket`` (OpenAPI) as seen by ``me``."""
    now_row = db.execute("SELECT yb_now()").fetchone()
    assert now_row is not None
    now: datetime = now_row[0]
    pol: Policy = policy(db, m.community_id, m.policy_version)
    rules = db.execute(
        """SELECT question, yes_means, source_text, commitment_hash FROM market_rules
            WHERE market_id = %s AND version = 1""",
        (m.id,),
    ).fetchone()
    if rules is None:
        raise InternalError(f"market {m.id} has no rules")
    users = {m.creator_id, m.resolver_id} | ({m.reviewer_id} if m.reviewer_id else set())
    refs = member_refs(db, ctx.k_member, m.community_id, users, me)
    res = proposals.resolution_of(db, market_id=m.id)
    d = proposals.dispute_of_market(db, m.id)
    settlement = _settlement_row(db, m)
    out: dict[str, Any] = {
        "visibility": "OPEN",
        "market_id": str(m.id),
        "community_id": str(m.community_id),
        "status": m.status,
        "question": rules[0],
        "rules": {
            "version": 1,
            "rules_hash": bytes(rules[3]).hex(),
            "yes_criteria": rules[1],
            "source": rules[2],
            "ambiguity_rule": m.ambiguity_rule,
            "close_at": fmt(m.close_at),
            "resolve_by": fmt(m.resolve_by),
            "policy_version": m.policy_version,
            "min_stake": str(pol.min_stake),
            "stake_cap": str(pol.stake_cap),
            "dispute_window": duration(pol.dispute_window_s),
            "resolver_may_predict": pol.resolver_may_predict,
            "subject_may_predict": pol.subject_may_predict,
        },
        "creator": refs[m.creator_id],
        "resolver": refs[m.resolver_id],
        "reviewer": refs[m.reviewer_id] if m.reviewer_id else None,
        "subject": None,
        "created_at": fmt(m.created_at),
        "opened_at": None if m.opened_at is None else fmt(m.opened_at),
        "consent_deadline": None,
        "clarifications": [],
        "resolution": None if res is None else resolution_view(db, ctx, m, res, me),
        "dispute_status": None if d is None else d.status,
        "settlement_summary": None if settlement is None else _summary(settlement),
        "my_position": _my_position(db, m, me, settlement),
        "my_zero_stake_forecast": None,
        "actions": _actions(db, m, me, res, now),
        "pool": _pool(db, m, now),
    }
    if pol.resolver_may_predict:
        out["resolver_has_position"] = position(db, m.id, m.resolver_id) is not None
    return out


FEED_VIEWS = ("OPEN", "CLOSING_SOON", "BEING_RESOLVED", "RESOLVED", "MINE", "PENDING_CONSENT")


def list_view(db: Executor, ctx: Ctx, *, community_id: UUID, me: UUID, feed: str, limit: int) -> list[dict[str, Any]]:
    """``listMarkets`` first page (contracts §3.2): fixed order per view (api.md PG-5)."""
    if feed == "PENDING_CONSENT":
        return []
    rows = db.execute(
        """SELECT m.id FROM market m LEFT JOIN settlement s ON s.market_id = m.id
            WHERE m.community_id = %(c)s AND (
                  (%(v)s = 'OPEN' AND m.status = 'OPEN')
               OR (%(v)s = 'CLOSING_SOON' AND m.status = 'OPEN' AND m.close_at <= yb_now() + interval '24 hours')
               OR (%(v)s = 'BEING_RESOLVED' AND m.status IN ('CLOSED','PROPOSED','DISPUTED'))
               OR (%(v)s = 'RESOLVED' AND m.status = 'SETTLED')
               OR (%(v)s = 'MINE' AND (%(me)s IN (m.created_by_user_id, m.resolver_user_id, m.reviewer_user_id)
                    OR EXISTS (SELECT 1 FROM prediction p WHERE p.market_id = m.id AND p.user_id = %(me)s))))
            ORDER BY CASE WHEN %(v)s IN ('OPEN','CLOSING_SOON') THEN extract(epoch FROM m.close_at) END ASC,
                     CASE WHEN %(v)s = 'BEING_RESOLVED' THEN extract(epoch FROM m.close_at) END DESC,
                     CASE WHEN %(v)s = 'RESOLVED' THEN extract(epoch FROM s.t) END DESC,
                     CASE WHEN %(v)s = 'MINE' THEN extract(epoch FROM m.created_at) END DESC,
                     m.id
            LIMIT %(n)s""",
        {"c": community_id, "v": feed, "me": me, "n": limit},
    ).fetchall()
    out = []
    for (mid,) in rows:
        m = get(db, UUID(str(mid)))
        assert m is not None
        out.append(view(db, ctx, m, me))
    return out


def settlement_view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``MarketSettlementResult``: ``NOT_SETTLED`` or the Open settlement with every line."""
    row = _settlement_row(db, m)
    if row is None:
        return {"state": "NOT_SETTLED", "item_status": m.status}
    lines = db.execute(
        """SELECT l.user_id, l.side, l.stake_total, l.amount, l.late_refund FROM settlement_line l
             JOIN market_position mp ON mp.market_id = %s AND mp.user_id = l.user_id
            WHERE l.settlement_id = %s ORDER BY mp.first_seq""",
        (m.id, row[0]),
    ).fetchall()
    refs = member_refs(db, ctx.k_member, m.community_id, {UUID(str(r[0])) for r in lines}, me)
    pos, _ = entry(db, m.community_id, "MARKET_SETTLED", m.id)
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
                "outcome": _line_outcome(str(row[1]), str(r[1]), str(row[3]), int(r[3])),
                "scored": bool(row[5]),
            }
            for r in lines
        ],
        "log_index": int(pos["index"]),
    }


def dispute_view(db: Executor, ctx: Ctx, m: Market, me: UUID) -> dict[str, Any]:
    """``OpenMarketDispute``; ``NotFound`` when the market has no dispute."""
    d = proposals.dispute_of_market(db, m.id)
    res = proposals.resolution_of(db, market_id=m.id)
    if d is None or res is None:
        raise NotFound("No such resource.")
    claims = db.execute(
        "SELECT id, user_id, criterion, reason, t FROM dispute_claim WHERE dispute_id = %s ORDER BY t, id", (d.id,)
    ).fetchall()
    evidence = {UUID(str(c[0])): proposals.evidence_rows(db, claim_id=UUID(str(c[0]))) for c in claims}
    verdict = proposals.verdict(db, d.id)
    users = {UUID(str(c[1])) for c in claims} | {r["user_id"] for rows in evidence.values() for r in rows}
    users |= {d.decider_id} if d.decider_id else set()
    refs = member_refs(db, ctx.k_member, m.community_id, users, me)
    active = set(active_member_ids(db, m.community_id))
    eligible = (
        d.status == "OPEN"
        and d.decider_id == me
        and reviewer_eligible(db, m, me, active, proposer=res.proposer_id, claimants={UUID(str(c[1])) for c in claims})
    )
    decision = None
    if verdict is not None:
        decision = {
            "decision": verdict["decision"],
            "outcome": verdict["outcome"],
            "decided_at": fmt(verdict["t"]),
            "decided_by_kind": "REVIEWER",
            "decided_by": None if verdict["decider"] is None else refs.get(verdict["decider"]),
        }
        if verdict["reason"] is not None:
            decision["reason"] = verdict["reason"]
    return {
        "visibility": "OPEN",
        "market_id": str(m.id),
        "status": d.status,
        "opened_at": fmt(d.opened_at),
        "window_ends_at": fmt(res.window_ends_at),
        "decider": {
            "step": "NAMED_REVIEWER",
            "reviewer": refs.get(d.decider_id) if d.decider_id else None,
            "step_deadline": None if d.decider_deadline is None else fmt(d.decider_deadline),
            "i_am_eligible": eligible,
        },
        "claims": [
            {
                "claimant": {"author_kind": "MEMBER", "member": refs[UUID(str(c[1]))]},
                "ground": c[2],
                "reason": c[3] or "",
                "claimed_at": fmt(c[4]),
                "is_mine": UUID(str(c[1])) == me,
                "evidence": proposals.evidence_view(evidence[UUID(str(c[0]))], refs, "DISPUTE_CLAIM", None),
            }
            for c in claims
        ],
        "my_vote": None,
        "decision": decision,
    }
