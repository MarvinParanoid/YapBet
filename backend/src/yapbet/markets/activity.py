"""``listCommunityActivity`` (D72, PRV-F1/F2, api.md §8.3): the community feed, newest first, derived on read from
the community log and from comments — no activity table, so the feed can never hold more than those sources.
Stream C of M1.6 (M1.6 integration contracts §2.1).

What the feed lists (``ActivityKind``):

* community: ``MEMBER_JOINED`` (the member);
* **Open** markets: ``MARKET_OPENED`` (the creator), ``PREDICTED`` (member and side), ``COMMENTED``, ``CLARIFIED``,
  ``RESOLUTION_PROPOSED`` (the proposer), ``DISPUTE_OPENED`` (the claimant), ``MARKET_CLOSED``, ``MARKET_SETTLED`` /
  ``MARKET_CANCELLED``;
* **names-hidden** markets (PRV-F1): only ``MARKET_OPENED``, ``MARKET_CLOSED`` and ``MARKET_SETTLED`` /
  ``MARKET_CANCELLED``, all as ``SystemActivity`` without an actor — no prediction, forecast, comment, clarification,
  dispute, vote or result item and no "N people predicted";
* challenges (always named, REQ-H6): ``CHALLENGE_OFFERED`` (the proposer), ``CHALLENGE_ACCEPTED``,
  ``CHALLENGE_ENDED``, ``CHALLENGE_SETTLED``; the proposal of an outcome is ``RESOLUTION_PROPOSED`` (the proposing
  party, never the outcome) and a disagreement is ``DISPUTE_OPENED`` (the disagreeing party, never a reason, evidence
  or the decider's identity beyond the challenge's own page; M1.7 integration contracts §7.3). ``CHALLENGE_CLOSED`` (a
  pure time transition) has no item; a held challenge has no log entry and never appears (D79). Probabilities are in
  no log entry.

**Removed content (owner requirement, M1.8 fix):** every item of a market or challenge moderation removed (Open or
names-hidden, whatever its kind) and every comment on it is left out of the feed: no actor, side, title or reference.
So are comments hidden one by one. The filter is in the query, before the keyset, so pages and cursors run over the
filtered set and cannot show a gap. The community log itself is never edited: it stays the signed, append-only record.

Times are those of public events only: a market's ``opened_at``, its ``close_at`` for ``MARKET_CLOSED``
(time-determined, not the moment some request or the worker applied it) and the settlement time; ``activity_id``
is an opaque deterministic id. Markets awaiting consent and held or rejected submissions (D79) have no log entry
and no comment, so they never appear. The caller's own hidden actions appear only in their own views
(``getMarket``, ``listMyPredictions``), never here (PRV-F2). Keyset on ``(at, activity_id)`` descending.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from yapbet.resolution.common import Ctx, Executor, fmt, member_refs

_KINDS = {
    "MEMBER_JOINED": "MEMBER_JOINED",
    "MARKET_OPENED": "MARKET_OPENED",
    "PREDICTION_ACCEPTED": "PREDICTED",
    "RULES_CLARIFIED": "CLARIFIED",
    "RESOLUTION_PROPOSED": "RESOLUTION_PROPOSED",
    "DISPUTE_OPENED": "DISPUTE_OPENED",
    "MARKET_CLOSED": "MARKET_CLOSED",
    "MARKET_SETTLED": "MARKET_SETTLED",
    "CHALLENGE_CREATED": "CHALLENGE_OFFERED",
    "CHALLENGE_ACCEPTED": "CHALLENGE_ACCEPTED",
    "CHALLENGE_OUTCOME_PROPOSED": "RESOLUTION_PROPOSED",
    "CHALLENGE_DISPUTED": "DISPUTE_OPENED",
    "CHALLENGE_DECLINED": "CHALLENGE_ENDED",
    "CHALLENGE_WITHDRAWN": "CHALLENGE_ENDED",
    "CHALLENGE_EXPIRED": "CHALLENGE_ENDED",
    "CHALLENGE_CANCELLED": "CHALLENGE_ENDED",
    "CHALLENGE_SETTLED": "CHALLENGE_SETTLED",
}
PUBLIC_MARKET_EVENTS = ("MARKET_OPENED", "MARKET_CLOSED", "MARKET_SETTLED")  # PRV-F1: all a names-hidden market shows

_SQL = """
WITH e AS (
  SELECT l.community_id, l.idx, l.entry_type, l.source_id, l.logged_at, convert_from(l.payload, 'UTF8')::jsonb AS p
    FROM log_entry l WHERE l.community_id = %(c)s AND l.entry_type = ANY(%(types)s)
), items AS (
  SELECT md5('yapbet/activity/' || e.community_id::text || '/' || e.idx::text)::uuid AS activity_id,
         e.entry_type AS source,
         CASE e.entry_type WHEN 'MARKET_OPENED' THEN coalesce(m.opened_at, e.logged_at)
                           WHEN 'MARKET_CLOSED' THEN m.close_at
                           WHEN 'MARKET_SETTLED' THEN coalesce(s.t, e.logged_at)
                           ELSE e.logged_at END AS at,
         m.id AS market_id, m.visibility::text AS visibility, s.outcome::text AS outcome,
         CASE e.entry_type WHEN 'MEMBER_JOINED' THEN e.p->>'member'
                           WHEN 'MARKET_OPENED' THEN e.p->>'creator'
                           WHEN 'PREDICTION_ACCEPTED' THEN e.p->'leaf'->>'participant'
                           WHEN 'RESOLUTION_PROPOSED' THEN e.p->>'proposer'
                           WHEN 'DISPUTE_OPENED' THEN e.p->>'claimant'
                           WHEN 'CHALLENGE_CREATED' THEN e.p->>'proposer'
                           WHEN 'CHALLENGE_OUTCOME_PROPOSED' THEN e.p->>'proposer'
                           WHEN 'CHALLENGE_DISPUTED' THEN e.p->>'disputed_by' END AS actor_cmid,
         CASE WHEN e.entry_type = 'PREDICTION_ACCEPTED' THEN e.p->'leaf'->>'side' END AS side,
         (e.p->>'challenge_id')::uuid AS challenge_id
    FROM e
    LEFT JOIN market m ON m.community_id = e.community_id AND m.id = CASE
         WHEN e.entry_type IN ('MARKET_OPENED','MARKET_CLOSED','MARKET_SETTLED') THEN e.source_id
         WHEN e.entry_type = 'PREDICTION_ACCEPTED' THEN (e.p->'leaf'->>'market_id')::uuid
         ELSE (e.p->>'market_id')::uuid END
    LEFT JOIN settlement s ON s.market_id = m.id AND e.entry_type = 'MARKET_SETTLED'
   WHERE (e.entry_type IN ('MEMBER_JOINED')
          OR (e.entry_type LIKE 'CHALLENGE%%'
              AND NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'CHALLENGE'
                                 AND h.target_id = (e.p->>'challenge_id')::uuid)))
      OR (m.id IS NOT NULL
          AND (m.visibility = 'OPEN' OR e.entry_type IN ('MARKET_OPENED','MARKET_CLOSED','MARKET_SETTLED'))
          AND NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'MARKET' AND h.target_id = m.id))
  UNION ALL
  SELECT c.id, 'COMMENT', c.created_at, m.id, 'OPEN', NULL, mc.cmid, NULL, NULL
    FROM market_comment c JOIN market m ON m.id = c.market_id
    JOIN LATERAL (SELECT cmid FROM membership_cmid x WHERE x.community_id = c.community_id AND x.user_id = c.user_id
                   ORDER BY key_version DESC LIMIT 1) mc ON true
   WHERE c.community_id = %(c)s AND m.visibility = 'OPEN' AND m.status NOT IN ('PENDING_CONSENT','REJECTED')
     AND c.deleted_at IS NULL
     AND NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'COMMENT' AND h.target_id = c.id)
     AND NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'MARKET' AND h.target_id = m.id)
)
SELECT i.activity_id, i.source, i.at, i.market_id, i.visibility, i.outcome, i.side, i.challenge_id, u.user_id,
       (SELECT question FROM market_rules r WHERE r.market_id = i.market_id AND r.version = 1)
  FROM items i LEFT JOIN membership_cmid u ON u.community_id = %(c)s AND u.cmid = i.actor_cmid
 WHERE %(after_t)s::timestamptz IS NULL OR (i.at, i.activity_id) < (%(after_t)s::timestamptz, %(after_id)s::uuid)
 ORDER BY i.at DESC, i.activity_id DESC
 LIMIT %(n)s
"""


def list_page(
    db: Executor, ctx: Ctx, *, community_id: UUID, me: UUID, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """One page of ``ActivityItem`` and the keyset position of its last item when more exist."""
    after_t = None if after is None else datetime.fromisoformat(after[0])
    after_id = None if after is None else UUID(after[1])
    rows = db.execute(
        _SQL,
        {"c": community_id, "types": list(_KINDS), "after_t": after_t, "after_id": after_id, "n": limit + 1},
    ).fetchall()
    page = rows[:limit]
    actors = {UUID(str(r[8])) for r in page if r[8] is not None}
    refs = member_refs(db, ctx.k_member, community_id, actors, me)
    out: list[dict[str, Any]] = []
    for activity_id, source, at, market_id, vis, outcome, side, challenge_id, user, question in page:
        if source == "COMMENT":
            kind = "COMMENTED"
            ref = {"type": "COMMENT", "id": str(activity_id)}
        else:
            kind = _KINDS[str(source)]
            if kind == "MARKET_SETTLED" and outcome == "CANCELLED":
                kind = "MARKET_CANCELLED"
            if market_id is not None:
                ref = {"type": "MARKET", "id": str(market_id)}
            elif challenge_id is not None:
                ref = {"type": "CHALLENGE", "id": str(challenge_id)}
            else:
                ref = {"type": "COMMUNITY", "id": str(community_id)}
        item: dict[str, Any] = {"activity_id": str(activity_id), "kind": kind, "at": fmt(at), "ref": ref}
        named = vis != "NAMES_HIDDEN" and user is not None and UUID(str(user)) in refs
        if named:
            item["actor"] = refs[UUID(str(user))]
            if kind == "PREDICTED" and side is not None:
                item["side"] = side
        if question is not None:
            item["title"] = str(question)[:200]
        out.append(item)
    position = None
    if len(rows) > limit:
        last = page[-1]
        position = [last[2].isoformat(), str(last[0])]
    return out, position
