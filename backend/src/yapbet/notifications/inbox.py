"""The in-app inbox (``notification``; M1.8 integration contracts §7.3, D111; stream C): the **only** writer of it.

In-app only: no e-mail, no push, no preferences (D111, D38). A notification is a row inserted in the transaction of the
effect that caused it, so it exists exactly when the effect committed and a replayed effect never writes it twice:
``dedupe_key`` is unique and every writer is ``INSERT … ON CONFLICT (dedupe_key) DO NOTHING`` (concurrent writers of
one key serialise on the unique index; the loser inserts nothing).

``dedupe_key = "{kind}:{item}:{recipient}"`` plus ``":{variant}"`` for a second notification of the same kind about the
same item (a reminder, a refusal). ``item`` is the market, challenge, dispute, community, report or removed-target id.

**Privacy (PRV-N1–N3, D111).** Recipients are decided by public roles, active membership or the recipient's **own**
eligibility — never by a hidden fact such as a position, a side, a stake or a vote. A recipient set for a names-hidden
market is therefore the same as for an Open one. No kind states or implies that another member predicted, disputed or
voted; ``params`` carry the item's public title, an outcome and the recipient's own figures only. A challenge
notification never carries a probability or a dispute reason. Identities never appear here, except the
``IDENTITY_REVEALED`` notice, which tells the affected member (and only that member) that a reveal happened, why
(the ground category) and which field categories were released — never the values (D116).

**Removed and closed.** A notification about an item with a ``hidden_content`` row is never written, and
:func:`list_page` leaves existing ones out (the author's ``CONTENT_REMOVED`` keeps its reference: it *is* the removal
notice). ``notification.payload`` is ``{"ref": {"type", "id"} | null, "params": {…}}``; ``params`` values are strings,
integers, booleans or ``null`` (OpenAPI ``Notification``).

**Reminders** (:func:`write_due_reminders`) are idempotent by key and can be run by the worker or on read for one user
(:func:`list_page` does the latter): the resolver 24 h before ``void_at``, the named reviewer or the challenge decider
24 h before the decider deadline, and every eligible voter who has not voted 12 h before ``vote_ends_at``. They
depend on the database clock only.

The writers below take ids and read the state themselves, so a call site only says *what happened*; the call sites are
listed in the stream C report (the effect modules call the writer in their own transaction).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID, uuid7

from psycopg.types.json import Jsonb

from yapbet.db.tx import Tx

VOID_AFTER_RESOLVE_BY = timedelta(hours=144)  # M10 (markets.core): the resolver's last day
RESOLVER_REMINDER = timedelta(hours=24)
REVIEWER_REMINDER = timedelta(hours=24)
VOTER_REMINDER = timedelta(hours=12)
TITLE_MAX = 200

# The public title of a market: its question (rules v1, or the latest draft while it awaits consent).
_TITLE: LiteralString = """coalesce((SELECT r.question FROM market_rules r WHERE r.market_id = {m} AND r.version = 1),
                            (SELECT d.question FROM market_draft d WHERE d.market_id = {m}
                              ORDER BY d.version DESC LIMIT 1), '')"""


def _key(kind: str, item: UUID, recipient: UUID, variant: str | None = None) -> str:
    return f"{kind}:{item}:{recipient}" + (f":{variant}" if variant else "")


def _title(text: str | None) -> str:
    return (text or "")[:TITLE_MAX]


def hidden(tx: Tx, target_type: str, target_id: UUID) -> bool:
    """Whether moderation has hidden the item (a removed item leaves every notification and task, §7.3)."""
    return (
        tx.execute(
            "SELECT 1 FROM hidden_content WHERE target_type = %s AND target_id = %s", (target_type, target_id)
        ).fetchone()
        is not None
    )


def write(
    tx: Tx,
    *,
    user_id: UUID,
    kind: str,
    dedupe_key: str,
    community_id: UUID | None = None,
    ref: tuple[str, UUID] | None = None,
    params: dict[str, Any] | None = None,
    allow_hidden_ref: bool = False,
) -> bool:
    """Insert one notification in the caller's transaction; ``False`` if ``dedupe_key`` already exists or the referenced
    item is hidden (``allow_hidden_ref`` is for ``CONTENT_REMOVED``, the removal notice itself)."""
    if ref is not None and not allow_hidden_ref and ref[0] in ("MARKET", "CHALLENGE", "COMMENT", "EVIDENCE") \
            and hidden(tx, ref[0], ref[1]):  # fmt: skip
        return False
    payload = {"ref": None if ref is None else {"type": ref[0], "id": str(ref[1])}, "params": params or {}}
    row = tx.execute(
        """INSERT INTO notification (id, user_id, community_id, kind, payload, dedupe_key, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, yb_now())
           ON CONFLICT (dedupe_key) DO NOTHING RETURNING id""",
        (uuid7(), user_id, community_id, kind, Jsonb(payload), dedupe_key),
    ).fetchone()
    return row is not None


def active_members(tx: Tx, community_id: UUID) -> list[UUID]:
    rows = tx.execute(
        "SELECT user_id FROM membership WHERE community_id = %s AND status = 'ACTIVE' ORDER BY user_id",
        (community_id,),
    ).fetchall()
    return [UUID(str(r[0])) for r in rows]


def _market(tx: Tx, market_id: UUID) -> tuple[UUID, UUID, str, str] | None:
    """``(community_id, resolver_id, visibility, title)`` or ``None``."""
    row = tx.execute(
        f"""SELECT m.community_id, m.resolver_user_id, m.visibility, {_TITLE.format(m="m.id")}
              FROM market m WHERE m.id = %s""",
        (market_id,),
    ).fetchone()
    if row is None:
        return None
    return UUID(str(row[0])), UUID(str(row[1])), str(row[2]), _title(row[3])


def _notify(
    tx: Tx, kind: str, item: UUID, user_id: UUID, *, community_id: UUID, ref: tuple[str, UUID], title: str
) -> bool:
    """One recipient, the default key (``kind:item:recipient``) and the item's public title."""
    return write(tx, user_id=user_id, kind=kind, dedupe_key=_key(kind, item, user_id), community_id=community_id,
                 ref=ref, params={"title": title})  # fmt: skip


def _to_members(tx: Tx, market_id: UUID, kind: str, item: UUID) -> int:
    """The same notification for every active member of the market's community: the set never depends on a position,
    a side or a vote (names-hidden markets: identical recipients, T-PRV-15)."""
    m = _market(tx, market_id)
    if m is None:
        return 0
    cid, _resolver, _vis, title = m
    return sum(
        _notify(tx, kind, item, member, community_id=cid, ref=("MARKET", market_id), title=title)
        for member in active_members(tx, cid)
    )


# --- markets --------------------------------------------------------------------------------------


def market_needs_consent(tx: Tx, market_id: UUID) -> None:
    """``MARKET_NEEDS_CONSENT`` to the subject (a public role) when the market awaits its consent."""
    row = tx.execute("SELECT subject_user_id FROM market WHERE id = %s", (market_id,)).fetchone()
    m = _market(tx, market_id)
    if row is None or row[0] is None or m is None:
        return
    subject = UUID(str(row[0]))
    _notify(tx, "MARKET_NEEDS_CONSENT", market_id, subject, community_id=m[0], ref=("MARKET", market_id), title=m[3])


def market_draft_revised(tx: Tx, market_id: UUID, version: int) -> None:
    """``MARKET_DRAFT_REVISED`` to the subject (D86): the draft they are asked to consent to changed, so a consent
    to what they read before is no longer possible. One per draft version (replays write nothing twice); the
    notification carries the public title only, never the changed text or hash."""
    row = tx.execute("SELECT subject_user_id FROM market WHERE id = %s", (market_id,)).fetchone()
    m = _market(tx, market_id)
    if row is None or row[0] is None or m is None:
        return
    subject = UUID(str(row[0]))
    write(tx, user_id=subject, kind="MARKET_DRAFT_REVISED",
          dedupe_key=_key("MARKET_DRAFT_REVISED", market_id, subject, f"v{version}"), community_id=m[0],
          ref=("MARKET", market_id), params={"title": m[3]})  # fmt: skip


def market_closed_resolve(tx: Tx, market_id: UUID) -> None:
    """M5: the resolver is asked to propose the outcome (``MARKET_CLOSED_RESOLVE``)."""
    m = _market(tx, market_id)
    if m is None:
        return
    cid, resolver, _vis, title = m
    _notify(tx, "MARKET_CLOSED_RESOLVE", market_id, resolver, community_id=cid, ref=("MARKET", market_id), title=title)


def resolution_proposed(tx: Tx, market_id: UUID) -> None:
    """M9/M9b: every active member is told that an outcome was proposed (names-hidden: the same set)."""
    _to_members(tx, market_id, "RESOLUTION_PROPOSED", market_id)


def dispute_opened(tx: Tx, market_id: UUID) -> None:
    """M11: every active member is told that the proposal is disputed — never by whom (names-hidden: same set)."""
    _to_members(tx, market_id, "DISPUTE_OPENED", market_id)


def dispute_needs_decider(tx: Tx, market_id: UUID, dispute_id: UUID, reviewer_id: UUID) -> None:
    """M11: the named reviewer (a public role) must decide before the decider deadline."""
    m = _market(tx, market_id)
    if m is None:
        return
    _notify(
        tx, "DISPUTE_NEEDS_DECIDER", dispute_id, reviewer_id, community_id=m[0], ref=("MARKET", market_id), title=m[3]
    )


def vote_opened(tx: Tx, market_id: UUID, dispute_id: UUID) -> int:
    """M14a / M11 without a reviewer: every member of the electorate is told that voting is open. The recipient set is
    each member's **own** eligibility (:func:`electorate`); nobody is shown a list or a count."""
    m = _market(tx, market_id)
    if m is None:
        return 0
    cid, _resolver, _vis, title = m
    made = 0
    for voter in electorate(tx, dispute_id):
        made += write(
            tx, user_id=voter, kind="VOTE_OPENED", dedupe_key=_key("VOTE_OPENED", dispute_id, voter), community_id=cid,
            ref=("MARKET", market_id), params={"title": title},
        )  # fmt: skip
    return made


def market_settled(tx: Tx, market_id: UUID) -> int:
    """Settlement or void: every active member gets the public result; a member with a settlement line gets their own
    payout appended (the participant's own result, for the participant only; names-hidden markets show no other
    line)."""
    m = _market(tx, market_id)
    s = tx.execute(
        """SELECT s.id, s.outcome, s.void_cause FROM settlement s WHERE s.market_id = %s""", (market_id,)
    ).fetchone()
    if m is None or s is None:
        return 0
    cid, _resolver, _vis, title = m
    lines = {
        UUID(str(r[0])): int(r[1])
        for r in tx.execute("SELECT user_id, amount FROM settlement_line WHERE settlement_id = %s", (s[0],)).fetchall()
    }
    made = 0
    for member in active_members(tx, cid):
        params: dict[str, Any] = {"title": title, "outcome": str(s[1]), "void": s[2] is not None}
        if member in lines:
            params["own_amount"] = str(lines[member])
        made += write(
            tx, user_id=member, kind="MARKET_SETTLED", dedupe_key=_key("MARKET_SETTLED", market_id, member),
            community_id=cid, ref=("MARKET", market_id), params=params,
        )  # fmt: skip
    return made


# --- challenges -----------------------------------------------------------------------------------


def _challenge(tx: Tx, challenge_id: UUID) -> tuple[UUID, UUID, UUID, UUID | None, str] | None:
    row = tx.execute(
        "SELECT community_id, proposer_user_id, opponent_user_id, arbiter_user_id, claim FROM challenge WHERE id = %s",
        (challenge_id,),
    ).fetchone()
    if row is None:
        return None
    arbiter = None if row[3] is None else UUID(str(row[3]))
    return UUID(str(row[0])), UUID(str(row[1])), UUID(str(row[2])), arbiter, _title(row[4])


CHALLENGE_KINDS = (
    "CHALLENGE_RECEIVED", "CHALLENGE_ACCEPTED", "CHALLENGE_DECLINED", "CHALLENGE_EXPIRED", "CHALLENGE_CANCEL_REQUESTED",
    "CHALLENGE_OUTCOME_PROPOSED", "CHALLENGE_DISPUTED", "CHALLENGE_SETTLED",
)  # fmt: skip


def challenge_event(
    tx: Tx, challenge_id: UUID, kind: str, *, to: str, variant: str | None = None, params: dict[str, Any] | None = None
) -> int:
    """A challenge transition (``kind`` of :data:`CHALLENGE_KINDS`) to ``to``: ``PROPOSER``, ``OPPONENT``, ``BOTH`` or
    ``ARBITER`` (public role named at creation). Parties only — the community never gets a challenge notification, and
    the payload holds the claim (visible to every member anyway), never a probability or a dispute reason."""
    if kind not in CHALLENGE_KINDS and kind != "INVITED_TO_DECIDE":
        raise ValueError(f"not a challenge notification kind: {kind}")
    ch = _challenge(tx, challenge_id)
    if ch is None:
        return 0
    cid, proposer, opponent, arbiter, title = ch
    recipients = {
        "PROPOSER": [proposer], "OPPONENT": [opponent], "BOTH": [proposer, opponent],
        "ARBITER": [] if arbiter is None else [arbiter],
    }[to]  # fmt: skip
    safe = {k: v for k, v in (params or {}).items() if k in {"outcome", "void", "own_amount", "needs_nomination"}}
    made = 0
    for r in recipients:
        made += write(
            tx, user_id=r, kind=kind, dedupe_key=_key(kind, challenge_id, r, variant), community_id=cid,
            ref=("CHALLENGE", challenge_id), params={"title": title, **safe},
        )  # fmt: skip
    return made


def challenge_decider_invited(tx: Tx, challenge_id: UUID, decider_id: UUID) -> None:
    """H12 (accepted arbiter) or H13 (the assigned nominee): ``INVITED_TO_DECIDE`` to the decider, after assignment
    only — a nominee learns nothing before."""
    ch = _challenge(tx, challenge_id)
    if ch is None:
        return
    _notify(
        tx,
        "INVITED_TO_DECIDE",
        challenge_id,
        decider_id,
        community_id=ch[0],
        ref=("CHALLENGE", challenge_id),
        title=ch[4],
    )


def challenge_arbiter_declined(tx: Tx, challenge_id: UUID) -> int:
    """The arbiter refused: both parties are told the dispute now needs a joint decider (variant ``declined``). The kind
    is ``CHALLENGE_DISPUTED`` (both parties already know it is disputed); the refusal names no reason."""
    return challenge_event(tx, challenge_id, "CHALLENGE_DISPUTED", to="BOTH", variant="declined",
                           params={"needs_nomination": True})  # fmt: skip


# --- community, moderation, identity --------------------------------------------------------------


def community_closed(tx: Tx, community_id: UUID) -> int:
    """Staff or owner closure: every active member."""
    row = tx.execute("SELECT name FROM community WHERE id = %s", (community_id,)).fetchone()
    if row is None:
        return 0
    made = 0
    for member in active_members(tx, community_id):
        made += write(
            tx, user_id=member, kind="COMMUNITY_CLOSED", dedupe_key=_key("COMMUNITY_CLOSED", community_id, member),
            community_id=community_id, ref=("COMMUNITY", community_id), params={"title": _title(str(row[0]))},
        )  # fmt: skip
    return made


def content_removed(tx: Tx, *, author_id: UUID, community_id: UUID, target_type: str, target_id: UUID,
                    category: str) -> bool:  # fmt: skip
    """``CONTENT_REMOVED`` to the author: the removed target's type and the report category only — never the text,
    the reporter, the staff member or the reason."""
    return write(
        tx, user_id=author_id, kind="CONTENT_REMOVED", dedupe_key=_key("CONTENT_REMOVED", target_id, author_id),
        community_id=community_id, ref=(target_type, target_id), params={"category": category}, allow_hidden_ref=True,
    )  # fmt: skip


def report_filed(tx: Tx, *, report_id: UUID, community_id: UUID, category: str) -> int:
    """``REPORT_FILED`` to every active staff account (the queue); never to a member, and without the reporter."""
    rows = tx.execute(
        """SELECT g.user_id FROM staff_grant g JOIN app_user u ON u.id = g.user_id
            WHERE g.revoked_at IS NULL AND u.status = 'ACTIVE' ORDER BY g.user_id"""
    ).fetchall()
    made = 0
    for (staff_id,) in rows:
        made += write(
            tx, user_id=UUID(str(staff_id)), kind="REPORT_FILED", dedupe_key=_key("REPORT_FILED", report_id, staff_id),
            community_id=community_id, ref=("REPORT", report_id), params={"category": category},
        )  # fmt: skip
    return made


def identity_revealed(tx: Tx, *, user_id: UUID, community_id: UUID, market_id: UUID, ground: str,
                      fields: list[str], recipient_category: str, reveal_id: UUID) -> bool:  # fmt: skip
    """D116 / D42 §9.1: the affected member is told in-app that their identity in a market was revealed — why (the
    ground), to whom (a category) and which field categories; never the values and never the operator."""
    return write(
        tx, user_id=user_id, kind="IDENTITY_REVEALED", dedupe_key=_key("IDENTITY_REVEALED", reveal_id, user_id),
        community_id=community_id, ref=("MARKET", market_id),
        params={"ground": ground, "recipient": recipient_category, "fields": ",".join(fields)},
    )  # fmt: skip


# --- the electorate (parity with markets.decider.electorate; this layer cannot import it) ---------


ELECTORATE_SQL = """
SELECT mem.user_id
  FROM dispute d
  JOIN market m ON m.id = d.market_id
  JOIN resolution r ON r.id = d.resolution_id
  JOIN membership mem ON mem.community_id = m.community_id AND mem.status = 'ACTIVE'
 WHERE d.id = %s
   AND mem.user_id <> m.resolver_user_id AND mem.user_id <> r.proposer_user_id
   AND (m.subject_user_id IS NULL OR mem.user_id <> m.subject_user_id)
   AND NOT EXISTS (SELECT 1 FROM dispute_claim c WHERE c.dispute_id = d.id AND c.user_id = mem.user_id)
   AND NOT EXISTS (SELECT 1 FROM market_position p WHERE p.market_id = m.id AND p.user_id = mem.user_id)
   AND NOT EXISTS (SELECT 1 FROM forecast_revision f WHERE f.market_id = m.id AND f.user_id = mem.user_id)
   AND NOT EXISTS (SELECT 1 FROM market_exclusion x WHERE x.market_id = m.id AND x.user_id = mem.user_id)
 ORDER BY mem.user_id"""


def electorate(tx: Tx, dispute_id: UUID) -> list[UUID]:
    """The members who may vote now (§6.1): active, not the resolver, the proposer, a claimant or the subject, and
    without a position or a zero-stake forecast. Depends only on each member's own facts and public roles."""
    return [UUID(str(r[0])) for r in tx.execute(ELECTORATE_SQL, (dispute_id,)).fetchall()]


# --- reminders (by the database clock) ------------------------------------------------------------


def write_due_reminders(tx: Tx, *, user_id: UUID | None = None) -> int:
    """Write every reminder that is due by ``yb_now()`` (idempotent by key; ``user_id`` limits it to one recipient, so
    :func:`list_page` can run it on read). Returns the number of notifications created."""
    now: datetime = tx.now()
    made = 0
    # the resolver, 24 h before void_at (= resolve_by + 144 h), while no proposal exists
    for mid, cid, resolver, title in tx.execute(
        f"""SELECT m.id, m.community_id, m.resolver_user_id, {_TITLE.format(m="m.id")}
              FROM market m JOIN community c ON c.id = m.community_id
             WHERE m.status IN ('OPEN', 'CLOSED') AND m.close_at <= %s AND c.closed_at IS NULL
               AND m.resolve_by + interval '144 hours' - interval '24 hours' <= %s
               AND m.resolve_by + interval '144 hours' > %s
               AND (%s::uuid IS NULL OR m.resolver_user_id = %s::uuid)""",
        (now, now, now, user_id, user_id),
    ).fetchall():
        key = _key("MARKET_CLOSED_RESOLVE", mid, resolver, "void-soon")
        made += write(tx, user_id=resolver, kind="MARKET_CLOSED_RESOLVE", dedupe_key=key, community_id=cid,
                      ref=("MARKET", mid), params={"title": _title(title), "reminder": True})  # fmt: skip
    # the named reviewer and the challenge decider, 24 h before the decider deadline
    for did, cid, decider, market_id, challenge_id, title in tx.execute(
        f"""SELECT d.id, d.community_id, d.decider_user_id, d.market_id, d.challenge_id,
                   coalesce({_TITLE.format(m="d.market_id")},
                            (SELECT ch.claim FROM challenge ch WHERE ch.id = d.challenge_id))
              FROM dispute d JOIN community c ON c.id = d.community_id
             WHERE d.status = 'OPEN' AND d.decider_user_id IS NOT NULL AND c.closed_at IS NULL
               AND d.decider_deadline - interval '24 hours' <= %s AND d.decider_deadline > %s
               AND (%s::uuid IS NULL OR d.decider_user_id = %s::uuid)""",
        (now, now, user_id, user_id),
    ).fetchall():
        kind = "DISPUTE_NEEDS_DECIDER" if market_id is not None else "INVITED_TO_DECIDE"
        ref = ("MARKET", market_id) if market_id is not None else ("CHALLENGE", challenge_id)
        made += write(
            tx, user_id=decider, kind=kind, dedupe_key=_key(kind, did, decider, "remind"), community_id=cid, ref=ref,
            params={"title": _title(title), "reminder": True},
        )  # fmt: skip
    # eligible voters who have not voted, 12 h before vote_ends_at
    for did, cid, market_id, title in tx.execute(
        f"""SELECT d.id, d.community_id, d.market_id, {_TITLE.format(m="d.market_id")}
              FROM dispute d JOIN community c ON c.id = d.community_id
             WHERE d.status = 'VOTING' AND d.market_id IS NOT NULL AND c.closed_at IS NULL
               AND d.vote_ends_at - interval '12 hours' <= %s AND d.vote_ends_at > %s""",
        (now, now),
    ).fetchall():
        for voter in electorate(tx, did):
            if user_id is not None and voter != user_id:
                continue
            if tx.execute("SELECT 1 FROM dispute_vote WHERE dispute_id = %s AND user_id = %s", (did, voter)).fetchone():
                continue
            made += write(
                tx, user_id=voter, kind="VOTE_OPENED", dedupe_key=_key("VOTE_OPENED", did, voter, "remind"),
                community_id=cid, ref=("MARKET", market_id), params={"title": _title(title), "reminder": True},
            )  # fmt: skip
    return made


# --- reads ----------------------------------------------------------------------------------------


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    nid, kind, created_at, read_at, cid, payload = row
    ref = payload.get("ref")
    out: dict[str, Any] = {
        "notification_id": str(nid), "kind": kind, "created_at": _ts(created_at),
        "read_at": None if read_at is None else _ts(read_at), "community_id": None if cid is None else str(cid),
        "ref": None if ref is None else {"type": ref["type"], "id": ref["id"]},
        "params": dict(payload.get("params", {})),
    }  # fmt: skip
    return out


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def unread_count(tx: Tx, user_id: UUID) -> int:
    row = tx.execute(
        f"SELECT count(*) FROM notification n WHERE n.user_id = %s AND n.read_at IS NULL AND {_VISIBLE}",
        (user_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


# a notification about a hidden item is left out (CONTENT_REMOVED is the removal notice and stays)
_VISIBLE: LiteralString = """(n.kind = 'CONTENT_REMOVED' OR n.payload->'ref' IS NULL OR NOT EXISTS (
        SELECT 1 FROM hidden_content h WHERE h.target_type = n.payload->'ref'->>'type'
           AND h.target_id::text = n.payload->'ref'->>'id'))"""


def list_page(tx: Tx, user_id: UUID, *, limit: int, after: list[str] | None, unread_only: bool
              ) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``listNotifications``: newest first, keyset ``[created_at, id]``. Due reminders of the caller are written first
    (idempotent), so the list is correct even if the worker has not run."""
    write_due_reminders(tx, user_id=user_id)
    rows = tx.execute(
        f"""SELECT n.id, n.kind, n.created_at, n.read_at, n.community_id, n.payload FROM notification n
             WHERE n.user_id = %s AND {_VISIBLE}
               AND (NOT %s OR n.read_at IS NULL)
               AND (%s::timestamptz IS NULL OR (n.created_at, n.id) < (%s::timestamptz, %s::uuid))
             ORDER BY n.created_at DESC, n.id DESC LIMIT %s""",
        (
            user_id,
            unread_only,
            None if after is None else after[0],
            None if after is None else after[0],
            None if after is None else after[1],
            limit + 1,
        ),
    ).fetchall()
    page = rows[:limit]
    nxt = [page[-1][2].isoformat(), str(page[-1][0])] if len(rows) > limit else None
    return [_view(tuple(r)) for r in page], nxt


def mark_read(tx: Tx, user_id: UUID, *, ids: Iterable[UUID] | None, up_to: datetime | None) -> tuple[int, int]:
    """``markNotificationsRead``: naturally idempotent (already read rows are not counted again). Returns
    ``(marked, unread_count)``. Only the caller's own rows are touched; an unknown or foreign id is ignored."""
    if ids is not None:
        cur = tx.execute(
            """UPDATE notification SET read_at = yb_now()
                WHERE user_id = %s AND read_at IS NULL AND id = ANY(%s)""",
            (user_id, list(ids)),
        )
    else:
        cur = tx.execute(
            "UPDATE notification SET read_at = yb_now() WHERE user_id = %s AND read_at IS NULL AND created_at <= %s",
            (user_id, up_to),
        )
    return cur.rowcount, unread_count(tx, user_id)
