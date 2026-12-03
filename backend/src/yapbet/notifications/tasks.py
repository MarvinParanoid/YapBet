"""``listMyTasks`` (M1.8 integration contracts §7.3, D111, D101; stream C): what is waiting for the caller,
**derived from state at read time** — nothing is stored, so the list is always right after a crash, a replay or a
worker outage.

Every task carries the deadline that bounds it (``due_at``; ``null`` for the staff queue). Time comes from the database
clock (``tx.now()``): a task whose action window has ended is gone even if the worker has not advanced the item yet, and
an item that is still ``OPEN`` past ``close_at`` already asks its resolver (the instant at which M5 closes it).

=============================  ================================================  ===================================
kind                           who (own facts and public roles only)             while / ``due_at``
=============================  ================================================  ===================================
``CONSENT_TO_MARKET``          the subject of a ``PENDING_CONSENT`` market        ``consent_deadline``
``RESOLVE_MARKET``             the resolver                                      from ``close_at`` to ``void_at``
``FALLBACK_RESOLVE_MARKET``    an OWNER/ADMIN without a position, not subject    ``resolve_by + 72 h`` to ``void_at``
``DECIDE_DISPUTE``             the named reviewer                                ``decider_deadline``
``VOTE``                       a member of the electorate who has not voted      ``vote_ends_at``
``ACCEPT_CHALLENGE``           the opponent of an ``OPEN`` challenge             ``accept_deadline``
``PROPOSE_CHALLENGE_OUTCOME``  a party of a closed challenge                     ``close_at + 14 d``
``RESPOND_CHALLENGE``          the party who did not propose                     ``window_ends_at``
``CONFIRM_CHALLENGE_CANCEL``   a party whose opponent consented to cancel        ``close_at``
``NOMINATE_DECIDER``           a party of a disputed challenge without a decider ``agreement_deadline``
``DECIDE_CHALLENGE``           the arbiter or the assigned nominee               ``decider_deadline``
``HANDLE_REPORT``              staff: every ``OPEN`` report                      none
=============================  ================================================  ===================================

``CLAIM_DISPUTE`` is never produced (D107). A removed item (``hidden_content``) and a closed community produce no task;
the title is the item's question or claim, which every member sees anyway. Nothing here depends on another member's
position, side, stake, vote or probability, and a task never carries a dispute reason, so the privacy of names-hidden
markets and of challenges is the privacy of the item reads.

Order: ``due_at`` ascending, undated last, then kind and id; keyset position ``[due_at or "infinity", kind, id]``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, LiteralString
from uuid import UUID

from yapbet.db.tx import Tx

_TITLE: LiteralString = """left(coalesce(
    (SELECT r.question FROM market_rules r WHERE r.market_id = {m} AND r.version = 1),
    (SELECT d.question FROM market_draft d WHERE d.market_id = {m} ORDER BY d.version DESC LIMIT 1), ''), 200)"""

# the membership of the caller in the item's community, which must still be open
_MEMBER: LiteralString = """JOIN membership mem ON mem.community_id = {x}.community_id AND mem.user_id = %(me)s
                                                AND mem.status = 'ACTIVE'
               JOIN community c ON c.id = {x}.community_id AND c.closed_at IS NULL"""
_CF: LiteralString = "(%(cf)s::uuid IS NULL OR {x}.community_id = %(cf)s::uuid)"


def _not_hidden(kind: str, col: str) -> LiteralString:
    if kind == "MARKET":
        return f"NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'MARKET' AND h.target_id = {col})"
    return f"NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'CHALLENGE' AND h.target_id = {col})"


def _market_task(kind: str, due: str, where: str, *, alias: str = "m") -> str:
    return f"""
SELECT '{kind}' AS kind, m.community_id, 'MARKET' AS ref_type, m.id AS ref_id,
       {_TITLE.format(m="m.id")} AS title, {due} AS due_at
  FROM market m {_MEMBER.format(x="m")}
 WHERE {_CF.format(x="m")} AND {_not_hidden("MARKET", "m.id")} AND {where}"""


def _dispute_market_task(kind: str, due: str, where: str) -> str:
    return f"""
SELECT '{kind}' AS kind, m.community_id, 'MARKET' AS ref_type, m.id AS ref_id,
       {_TITLE.format(m="m.id")} AS title, {due} AS due_at
  FROM dispute d JOIN market m ON m.id = d.market_id {_MEMBER.format(x="m")}
 WHERE {_CF.format(x="m")} AND {_not_hidden("MARKET", "m.id")} AND {where}"""


def _challenge_task(kind: str, due: str, where: str, *, joins: str = "") -> str:
    return f"""
SELECT '{kind}' AS kind, ch.community_id, 'CHALLENGE' AS ref_type, ch.id AS ref_id, left(ch.claim, 200) AS title,
       {due} AS due_at
  FROM challenge ch {joins} {_MEMBER.format(x="ch")}
 WHERE {_CF.format(x="ch")} AND {_not_hidden("CHALLENGE", "ch.id")} AND {where}"""


_NO_POSITION = """NOT EXISTS (SELECT 1 FROM market_position p WHERE p.market_id = m.id AND p.user_id = %(me)s)
   AND NOT EXISTS (SELECT 1 FROM forecast_revision f WHERE f.market_id = m.id AND f.user_id = %(me)s)"""
_PARTY = "%(me)s IN (ch.proposer_user_id, ch.opponent_user_id)"


def _queries() -> list[str]:
    q = [
        _market_task(
            "CONSENT_TO_MARKET",
            "m.consent_deadline",
            "m.status = 'PENDING_CONSENT' AND m.subject_user_id = %(me)s AND m.consent_deadline > %(now)s",
        ),
        # M5 is due at close_at; the task exists from then, whether or not the worker has closed the market yet
        _market_task(
            "RESOLVE_MARKET",
            "m.resolve_by + interval '144 hours'",
            """m.status IN ('OPEN', 'CLOSED') AND m.resolver_user_id = %(me)s AND m.close_at <= %(now)s
                        AND m.resolve_by + interval '144 hours' > %(now)s""",
        ),
        _market_task(
            "FALLBACK_RESOLVE_MARKET",
            "m.resolve_by + interval '144 hours'",
            f"""m.status IN ('OPEN', 'CLOSED') AND mem.role IN ('OWNER', 'ADMIN') AND m.resolver_user_id <> %(me)s
                        AND (m.subject_user_id IS NULL OR m.subject_user_id <> %(me)s)
                        AND m.close_at <= %(now)s AND m.resolve_by + interval '72 hours' <= %(now)s
                        AND m.resolve_by + interval '144 hours' > %(now)s AND {_NO_POSITION}""",
        ),
        _dispute_market_task(
            "DECIDE_DISPUTE",
            "d.decider_deadline",
            """d.status = 'OPEN' AND d.decider_step = 'NAMED_REVIEWER' AND d.decider_user_id = %(me)s
                                AND d.decider_deadline > %(now)s AND m.status = 'DISPUTED'""",
        ),
        # the electorate predicate of markets.decider.electorate, for the caller only (and no vote cast yet)
        _dispute_market_task(
            "VOTE",
            "d.vote_ends_at",
            f"""d.status = 'VOTING' AND d.vote_ends_at > %(now)s AND m.status = 'DISPUTED'
                                AND %(me)s <> m.resolver_user_id
                                AND %(me)s <> (SELECT r.proposer_user_id FROM resolution r WHERE r.id = d.resolution_id)
                                AND (m.subject_user_id IS NULL OR m.subject_user_id <> %(me)s)
                                AND NOT EXISTS (SELECT 1 FROM dispute_claim cl WHERE cl.dispute_id = d.id
                                                 AND cl.user_id = %(me)s)
                                AND {_NO_POSITION}
                                AND NOT EXISTS (SELECT 1 FROM dispute_vote v WHERE v.dispute_id = d.id
                                                 AND v.user_id = %(me)s)""",
        ),
        _challenge_task(
            "ACCEPT_CHALLENGE",
            "ch.accept_deadline",
            "ch.status = 'OPEN' AND ch.opponent_user_id = %(me)s AND ch.accept_deadline > %(now)s",
        ),
        _challenge_task(
            "PROPOSE_CHALLENGE_OUTCOME",
            "ch.close_at + interval '14 days'",
            f"""ch.status IN ('ACCEPTED', 'CLOSED') AND ch.close_at <= %(now)s
                            AND ch.close_at + interval '14 days' > %(now)s AND {_PARTY}""",
        ),
        _challenge_task(
            "RESPOND_CHALLENGE",
            "rs.window_ends_at",
            f"""ch.status = 'PROPOSED' AND rs.proposer_user_id <> %(me)s AND rs.window_ends_at > %(now)s
                            AND {_PARTY}""",
            joins="JOIN resolution rs ON rs.challenge_id = ch.id",
        ),
        _challenge_task(
            "CONFIRM_CHALLENGE_CANCEL",
            "ch.close_at",
            f"""ch.status = 'ACCEPTED' AND ch.close_at > %(now)s AND {_PARTY}
                            AND EXISTS (SELECT 1 FROM challenge_cancel_consent cc WHERE cc.challenge_id = ch.id
                                         AND cc.user_id <> %(me)s)
                            AND NOT EXISTS (SELECT 1 FROM challenge_cancel_consent cc WHERE cc.challenge_id = ch.id
                                             AND cc.user_id = %(me)s)""",
        ),
        _challenge_task(
            "NOMINATE_DECIDER",
            "dp.agreement_deadline",
            f"""ch.status = 'DISPUTED' AND dp.status = 'OPEN' AND dp.decider_user_id IS NULL
                            AND dp.agreement_deadline > %(now)s AND {_PARTY}
                            AND NOT EXISTS (SELECT 1 FROM challenge_decider_nomination nm
                                             WHERE nm.dispute_id = dp.id AND nm.by_user_id = %(me)s)""",
            joins="JOIN dispute dp ON dp.challenge_id = ch.id",
        ),
        _challenge_task(
            "DECIDE_CHALLENGE",
            "dp.decider_deadline",
            """ch.status = 'DISPUTED' AND dp.status = 'OPEN' AND dp.decider_user_id = %(me)s
                           AND dp.decider_deadline > %(now)s""",
            joins="JOIN dispute dp ON dp.challenge_id = ch.id",
        ),
        # staff: the one report queue (no membership, no community-admin routing, D113)
        """
SELECT 'HANDLE_REPORT' AS kind, r.community_id, 'REPORT' AS ref_type, r.id AS ref_id, r.category AS title,
       NULL::timestamptz AS due_at
  FROM report r
 WHERE r.status = 'OPEN' AND (%(cf)s::uuid IS NULL OR r.community_id = %(cf)s::uuid)
   AND EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = %(me)s AND g.revoked_at IS NULL)""",
    ]
    return q


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def list_page(
    tx: Tx, user_id: UUID, *, community_id: UUID | None, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """One page of the caller's tasks, ordered by ``due_at`` (undated last)."""
    union = " UNION ALL ".join(_queries())
    params: dict[str, Any] = {
        "me": user_id, "cf": community_id, "now": tx.now(),
        "a": None if after is None else after[0], "k": None if after is None else after[1],
        "i": None if after is None else after[2], "n": limit + 1,
    }  # fmt: skip
    rows = tx.execute(
        f"""SELECT kind, community_id, ref_type, ref_id, title, due_at FROM (
              SELECT t.*, coalesce(t.due_at, 'infinity'::timestamptz) AS sort_due FROM ({union}) t) s
             WHERE (%(a)s::timestamptz IS NULL
                    OR (s.sort_due, s.kind, s.ref_id::text) > (%(a)s::timestamptz, %(k)s, %(i)s))
             ORDER BY s.sort_due, s.kind, s.ref_id::text LIMIT %(n)s""",
        params,
    ).fetchall()
    page = rows[:limit]
    out: list[dict[str, Any]] = []
    for kind, cid, ref_type, ref_id, title, due in page:
        out.append({
            "kind": kind, "community_id": str(cid), "ref": {"type": ref_type, "id": str(ref_id)}, "title": str(title),
            "due_at": None if due is None else _iso(due),
        })  # fmt: skip
    nxt = None
    if len(rows) > limit:
        last = page[-1]
        nxt = ["infinity" if last[5] is None else last[5].isoformat(), str(last[0]), str(last[3])]
    return out, nxt
