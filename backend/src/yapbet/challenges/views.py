"""The ``Challenge`` read model and the lists (stream A of M1.7; M1.7 integration contracts §7.1, §8.4; D94, D99, D101).

:func:`view` renders one challenge for the member ``me`` (reads never advance a challenge and write nothing):

* the terms, both names and the **named arbiter** are visible to every active member (REQ-H6, PRV-G5);
* ``my_probability`` is the caller's **own** private forecast (parties only, D94) — the other party's, the arbiter's and
  every other member's view carry no probability at all;
* ``actions`` are computed with the guards of the transitions, from the server time of the read (D101): ``ACCEPT``
  (opponent, ``OPEN``, before the deadline, not ``exposure_frozen``), ``DECLINE``, ``WITHDRAW``, ``CONSENT_TO_CANCEL``
  (omitted while ``settlement_frozen``), ``PROPOSE_OUTCOME``, ``CONFIRM`` (omitted while ``settlement_frozen``),
  ``DISAGREE``, ``DECIDE`` (the arbiter or the nominee; omitted while ``settlement_frozen``), ``DECLINE_ARBITRATION``
  (the named arbiter before ``decider_deadline``, D118; also while frozen), ``NOMINATE_DECIDER`` (a
  party of a disputed challenge without a decider before ``agreement_deadline``, M1.8 H13). After a deadline has
  passed and the time
  transition is waiting (a settlement during a freeze, or the worker's next cycle) the status stays and ``actions`` is
  empty, so a client can say "waiting for the settlement to be processed";
* deadlines are absolute: ``accept_deadline``, ``close_at``, ``no_proposal_deadline`` (``CLOSED`` only),
  ``proposal.window_ends_at`` and the dispute's ``agreement_deadline``/``decider_deadline``;
* the dispute reason and the dispute's evidence texts (D99) are shown to the two parties and to the arbiter once the
  dispute names them decider; everyone else gets the empty string and ``[]`` (they still see that a dispute exists,
  who decides and the deadlines). The arbiter's decision is reported as ``ARBITER`` (coordinator decision O4, added
  to the enum; a jointly selected nominee's is ``DECIDER``, D115) and follows the reason's visibility; after the H15
  void ``decision`` is ``null``.

Lists (``ACTIVE`` by next deadline, ``ENDED`` newest first, ``MINE`` = party or arbiter; ``listMyChallenges`` across
communities) are keyset-paged: the position is ``[sort key, id]``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from yapbet.challenges import core
from yapbet.challenges.core import TERMINAL, Challenge
from yapbet.errors import InternalError
from yapbet.freeze import flags
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, fmt, member_refs, rational

LIST_VIEWS = ("ACTIVE", "ENDED", "MINE")
MY_STATES = ("ACTIVE", "ENDED", "ALL")


def snapshot(db: Executor) -> None:
    """Make the read one snapshot: the read model is assembled from several statements (challenge, proposal, dispute,
    settlement, consents), so under ``READ COMMITTED`` a concurrent transition could show a reader a status with another
    state's facts (a ``CLOSED`` challenge that already has its proposal). Call it as the **first** statement of a read
    transaction (``SET TRANSACTION`` is refused after any query); reads write nothing and never conflict."""
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")


def _summary(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "kind": row[1],
        "reason": row[2],
        "outcome": row[3],
        "void_cause": row[4],
        "scored": bool(row[5]),
        "event_time": None,
        "settled_at": fmt(row[6]),
    }


def _settlement_row(db: Executor, ch: Challenge) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT id, settlement_kind, settlement_reason, outcome, void_cause, scored, t
             FROM settlement WHERE challenge_id = %s""",
        (ch.id,),
    ).fetchone()


def server_now(db: Executor) -> datetime:
    row = db.execute("SELECT yb_now()").fetchone()
    assert row is not None
    now: datetime = row[0]
    return now


def actions(
    ch: Challenge,
    me: UUID,
    now: datetime,
    *,
    frozen: frozenset[flags.FreezeFlag],
    consented: set[UUID],
    window_ends_at: datetime | None,
    proposed_by: UUID | None,
    decider: UUID | None,
    decider_deadline: datetime | None,
    agreement_deadline: datetime | None = None,
) -> list[str]:
    """The ``ChallengeAction`` values for ``me`` — the guards of H2–H14 (contracts §8.4)."""
    out: list[str] = []
    party = me in (ch.proposer_id, ch.opponent_id)
    settlement_frozen = flags.FreezeFlag.SETTLEMENT_FROZEN in frozen
    if ch.status == "OPEN" and now < ch.accept_deadline:
        if me == ch.opponent_id:
            if flags.FreezeFlag.EXPOSURE_FROZEN not in frozen:
                out.append("ACCEPT")
            out.append("DECLINE")
        if me == ch.proposer_id:
            out.append("WITHDRAW")
    if ch.status == "ACCEPTED" and party and me not in consented and now < ch.close_at and not settlement_frozen:
        out.append("CONSENT_TO_CANCEL")
    if ch.status == "CLOSED" and party and now < ch.no_proposal_deadline:
        out.append("PROPOSE_OUTCOME")
    if ch.status == "PROPOSED" and party and me != proposed_by and window_ends_at is not None and now < window_ends_at:
        if not settlement_frozen:
            out.append("CONFIRM")
        out.append("DISAGREE")
    deciding = (
        ch.status == "DISPUTED"
        and decider is not None
        and me == decider
        and decider_deadline is not None
        and now < decider_deadline
    )
    if deciding and not settlement_frozen:
        out.append("DECIDE")
    if deciding and ch.arbiter_accepted and me == ch.arbiter_id:
        out.append("DECLINE_ARBITRATION")  # D118: the named arbiter only; moves no YAP, offered also while frozen
    if (
        ch.status == "DISPUTED"
        and party
        and decider is None
        and agreement_deadline is not None
        and now < agreement_deadline
    ):
        out.append("NOMINATE_DECIDER")  # H13 moves no YAP: offered also while settlement_frozen
    return out


def view(  # noqa: PLR0912, PLR0915 - one block per part of the read model
    db: Executor,
    ctx: Ctx,
    ch: Challenge,
    me: UUID,
    *,
    now: datetime | None = None,
    frozen: frozenset[flags.FreezeFlag] | None = None,
) -> dict[str, Any]:
    """``Challenge`` (OpenAPI) as seen by the active member ``me``."""
    now = server_now(db) if now is None else now
    frozen = flags.active(db) if frozen is None else frozen
    res = proposals.resolution_of(db, challenge_id=ch.id)
    dispute = core.dispute_of(db, ch.id)
    settlement = _settlement_row(db, ch)
    consent_rows = db.execute(
        "SELECT user_id FROM challenge_cancel_consent WHERE challenge_id = %s ORDER BY t, user_id", (ch.id,)
    ).fetchall()
    consent_order = [UUID(str(r[0])) for r in consent_rows]
    consented = set(consent_order)
    shown = consent_order if ch.status in ("ACCEPTED", "CANCELLED_MUTUAL") else []
    claim: tuple[UUID, UUID, str | None, datetime] | None = None
    verdict: dict[str, Any] | None = None
    if dispute is not None:
        crow = db.execute(
            "SELECT id, user_id, reason, t FROM dispute_claim WHERE dispute_id = %s ORDER BY t, id LIMIT 1",
            (dispute.id,),
        ).fetchone()
        if crow is not None:
            claim = (UUID(str(crow[0])), UUID(str(crow[1])), crow[2], crow[3])
        verdict = proposals.verdict(db, dispute.id)
    parties = {ch.proposer_id, ch.opponent_id}
    wanted = parties | set(shown)
    if ch.arbiter_id is not None:
        wanted.add(ch.arbiter_id)
    evidence_rows: list[dict[str, Any]] = []
    if res is not None:
        evidence_rows = proposals.evidence_rows(db, resolution_id=res.id)
        wanted |= {res.proposer_id} | {r["user_id"] for r in evidence_rows}
    if dispute is not None and dispute.decider_user_id is not None:
        wanted.add(dispute.decider_user_id)
    claim_rows: list[dict[str, Any]] = []
    sees_reason = me in parties or (dispute is not None and dispute.decider_user_id == me)
    if claim is not None and sees_reason:
        claim_rows = proposals.evidence_rows(db, claim_id=claim[0])
        wanted |= {r["user_id"] for r in claim_rows} | {claim[1]}
    if verdict is not None and verdict["decider"] is not None:
        wanted.add(verdict["decider"])
    refs = member_refs(db, ctx.k_member, ch.community_id, wanted, me)

    removed = (
        db.execute(
            "SELECT 1 FROM hidden_content WHERE target_type = 'CHALLENGE' AND target_id = %s", (ch.id,)
        ).fetchone()
        is not None
    )
    out: dict[str, Any] = {
        "challenge_id": str(ch.id),
        "community_id": str(ch.community_id),
        "status": ch.status,
        "claim": ch.claim,
        "yes_criteria": ch.yes_means,
        "source": ch.source,
        "proposer": refs[ch.proposer_id],
        "opponent": refs[ch.opponent_id],
        "arbiter": None if ch.arbiter_id is None else refs[ch.arbiter_id],
        "proposer_side": ch.proposer_side,
        "proposer_stake": str(ch.a),
        "asked_stake": str(ch.c),
        "implied_probability": rational(ch.a, ch.a + ch.c),
        "terms_version": ch.terms_version,
        "created_at": fmt(ch.created_at),
        "accept_deadline": fmt(ch.accept_deadline),
        "close_at": fmt(ch.close_at),
        "cancel_consents": [refs[u] for u in shown],
        "proposal": None,
        "dispute": None,
        "settlement_summary": None if settlement is None else _summary(settlement),
        "actions": [],
    }
    if ch.arbiter_accepted is not None:
        out["arbiter_accepted"] = ch.arbiter_accepted
    if me == ch.proposer_id:
        out["my_probability"] = ch.proposer_probability  # own only (D94)
    elif me == ch.opponent_id:
        out["my_probability"] = ch.opponent_probability
    if ch.f is not None and ch.a_matched is not None:
        out.update(
            accepted_amount=str(ch.f), matched_stake=str(ch.a_matched), released_to_proposer=str(ch.a - ch.a_matched)
        )
    if ch.accepted_at is not None:
        out["accepted_at"] = fmt(ch.accepted_at)
    if ch.ended_at is not None:
        out["ended_at"] = fmt(ch.ended_at)
    if ch.status == "CLOSED":
        out["no_proposal_deadline"] = fmt(ch.no_proposal_deadline)
    if res is not None:
        _, _, payload = core.entry(db, ch.community_id, "CHALLENGE_OUTCOME_PROPOSED", res.id)
        response = "PENDING"
        if dispute is not None:
            response = "DISAGREED"
        elif settlement is not None:
            response = "CONFIRMED" if settlement[6] < res.window_ends_at else "CONFIRMED_BY_SILENCE"
        out["proposal"] = {
            "proposed_by": refs[res.proposer_id],
            "proposed_at": fmt(res.t),
            "outcome": res.outcome,
            "evidence": proposals.evidence_view(
                evidence_rows, refs, "CHALLENGE_PROPOSAL", list(payload["evidence_hashes"])
            ),
            "window_ends_at": fmt(res.window_ends_at),
            "response": response,
        }
    if dispute is not None:
        nominations = proposals.latest_nominations(db, dispute.id) if dispute.decider_user_id is None else {}
        if nominations and me in parties:
            wanted_nominees = set(nominations.values())
            refs |= member_refs(db, ctx.k_member, ch.community_id, wanted_nominees - set(refs), me)
        out["dispute"] = _dispute(
            ch, dispute, claim, claim_rows, verdict, refs, sees_reason, nominations, me, core.is_nominee(ch, dispute)
        )
    out["actions"] = actions(
        ch,
        me,
        now,
        frozen=frozen,
        consented=consented,
        window_ends_at=None if res is None else res.window_ends_at,
        proposed_by=None if res is None else res.proposer_id,
        decider=None if dispute is None else dispute.decider_user_id,
        decider_deadline=None if dispute is None else dispute.decider_deadline,
        agreement_deadline=None if dispute is None else dispute.agreement_deadline,
    )
    if removed:
        _mask(out)
    return out


def _decider_source(d: core.Dispute, joint: bool) -> str:
    if d.decider_user_id is None:
        return "NONE_YET"
    return "JOINT_NOMINATION" if joint else "ARBITER"


def _mask(view_: dict[str, Any]) -> None:
    """Hidden content (REQ-S3): the texts are replaced by the removal notice the client localizes (``removed`` true and
    empty texts, as for markets); the money facts, deadlines and parties stay."""
    view_["removed"] = True
    view_["claim"] = view_["yes_criteria"] = view_["source"] = ""
    if view_["proposal"] is not None:
        view_["proposal"]["evidence"] = []
    if view_["dispute"] is not None:
        view_["dispute"]["reason"] = ""
        view_["dispute"]["evidence"] = []
        if view_["dispute"]["decision"] is not None:
            view_["dispute"]["decision"]["reason"] = ""


def _dispute(  # noqa: PLR0917
    ch: Challenge,
    d: core.Dispute,
    claim: tuple[UUID, UUID, str | None, datetime] | None,
    claim_rows: list[dict[str, Any]],
    verdict: dict[str, Any] | None,
    refs: dict[UUID, dict[str, Any]],
    sees_reason: bool,
    nominations: dict[UUID, UUID] | None = None,
    me: UUID | None = None,
    joint: bool = False,
) -> dict[str, Any]:
    """``ChallengeDisputeView``; ``reason`` and ``evidence`` only for ``sees_reason`` (D99). H13: a party sees its own
    current nomination and whether the other party has nominated (``other_party_nominated``), never the other's nominee
    and never anything of a non-party's view (contracts §8.4); the decider is public once assigned."""
    out: dict[str, Any] = {
        "disagreed_at": fmt(claim[3] if claim is not None else d.opened_at),
        "reason": (claim[2] or "") if (claim is not None and sees_reason) else "",
        "evidence": proposals.evidence_view(claim_rows, refs, "CHALLENGE_DISAGREEMENT", None) if sees_reason else [],
        "decider_source": _decider_source(d, joint),
        "decider": None if d.decider_user_id is None else refs[d.decider_user_id],
        "agreement_deadline": None if d.agreement_deadline is None else fmt(d.agreement_deadline),
        "decider_deadline": None if d.decider_deadline is None else fmt(d.decider_deadline),
        "decision": None,
    }
    if me is not None and core.arbiter_declined(ch, d) and me in (ch.proposer_id, ch.opponent_id, ch.arbiter_id):
        out["arbiter_declined"] = True  # D118: the refusal is not in the community log; parties and the arbiter see it
    if me is not None and me in (ch.proposer_id, ch.opponent_id) and d.decider_user_id is None and d.status == "OPEN":
        given = nominations or {}
        other = ch.opponent_id if me == ch.proposer_id else ch.proposer_id
        out["nominations"] = [{"by": refs[me], "nominee": refs[given[me]]}] if me in given else []
        out["other_party_nominated"] = other in given
    if verdict is not None:
        if verdict["decider"] is None:
            raise InternalError(f"challenge {ch.id}: verdict without a decider")
        decision: dict[str, Any] = {
            "decision": verdict["decision"],
            "outcome": verdict["outcome"],
            "decided_at": fmt(verdict["t"]),
            "decided_by_kind": "DECIDER" if joint else "ARBITER",  # a jointly selected nominee is a DECIDER (D115)
            "decided_by": refs[verdict["decider"]],
        }
        decision["reason"] = (verdict["reason"] or "") if sees_reason else ""  # follows the dispute reason (D99, §7.1)
        out["decision"] = decision
    return out


# --- lists ------------------------------------------------------------------------------------------------------------

_TERMINAL_SQL = "('SETTLED', 'DECLINED', 'WITHDRAWN', 'EXPIRED', 'CANCELLED_MUTUAL')"
assert set(TERMINAL) == {"SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL"}

_MINE_SQL = (
    """
SELECT c.id, c.created_at AS k FROM challenge c
  JOIN membership m ON m.community_id = c.community_id AND m.user_id = %(me)s AND m.status = 'ACTIVE'
 WHERE (c.proposer_user_id = %(me)s OR c.opponent_user_id = %(me)s OR c.arbiter_user_id = %(me)s)
   AND ({VISIBLE}
        OR c.proposer_user_id = %(me)s OR c.opponent_user_id = %(me)s)
   AND (%(c)s::uuid IS NULL OR c.community_id = %(c)s::uuid)
   AND (%(state)s = 'ALL' OR (%(state)s = 'ENDED') = (c.status IN """
    + _TERMINAL_SQL
    + """))
   AND (%(k)s::timestamptz IS NULL OR (c.created_at, c.id) < (%(k)s::timestamptz, %(kid)s::uuid))
 ORDER BY c.created_at DESC, c.id DESC LIMIT %(n)s
"""
)

_ACTIVE_SQL = (
    """
SELECT c.id, c.next_due_at AS k FROM challenge c
 WHERE c.community_id = %(c)s AND {VISIBLE} AND c.status NOT IN """
    + _TERMINAL_SQL
    + """ AND c.next_due_at IS NOT NULL
   AND (%(k)s::timestamptz IS NULL OR (c.next_due_at, c.id) > (%(k)s::timestamptz, %(kid)s::uuid))
 ORDER BY c.next_due_at, c.id LIMIT %(n)s
"""
)

_ENDED_SQL = (
    """
SELECT c.id, c.ended_at AS k FROM challenge c
 WHERE c.community_id = %(c)s AND {VISIBLE} AND c.status IN """
    + _TERMINAL_SQL
    + """
   AND (%(k)s::timestamptz IS NULL OR (c.ended_at, c.id) < (%(k)s::timestamptz, %(kid)s::uuid))
 ORDER BY c.ended_at DESC, c.id DESC LIMIT %(n)s
"""
)

_MINE_COMMUNITY_SQL = """
SELECT c.id, c.created_at AS k FROM challenge c
 WHERE c.community_id = %(c)s AND (c.proposer_user_id = %(me)s OR c.opponent_user_id = %(me)s
                                   OR c.arbiter_user_id = %(me)s)
   AND ({VISIBLE}
        OR c.proposer_user_id = %(me)s OR c.opponent_user_id = %(me)s)
   AND (%(k)s::timestamptz IS NULL OR (c.created_at, c.id) < (%(k)s::timestamptz, %(kid)s::uuid))
 ORDER BY c.created_at DESC, c.id DESC LIMIT %(n)s
"""

# Removed challenges (REQ-S3, contract §14.1) leave every ordinary list before the keyset, so pages and cursors run over
# filtered set. A party keeps their own entry in their own lists (their financial outcome), masked by ``view``.
_NOT_REMOVED = "NOT EXISTS (SELECT 1 FROM hidden_content h WHERE h.target_type = 'CHALLENGE' AND h.target_id = c.id)"
_MINE_SQL = _MINE_SQL.replace("{VISIBLE}", _NOT_REMOVED)
_ACTIVE_SQL = _ACTIVE_SQL.replace("{VISIBLE}", _NOT_REMOVED)
_ENDED_SQL = _ENDED_SQL.replace("{VISIBLE}", _NOT_REMOVED)
_MINE_COMMUNITY_SQL = _MINE_COMMUNITY_SQL.replace("{VISIBLE}", _NOT_REMOVED)

_COMMUNITY_SQL = {"ACTIVE": _ACTIVE_SQL, "ENDED": _ENDED_SQL, "MINE": _MINE_COMMUNITY_SQL}


def _position(after: list[str] | None) -> tuple[datetime | None, UUID | None]:
    if after is None:
        return None, None
    if len(after) != 2:
        raise InternalError("malformed challenge list position")
    return datetime.fromisoformat(after[0]), UUID(after[1])


def _page(
    db: Executor, ctx: Ctx, sql: Any, params: dict[str, Any], *, me: UUID, limit: int
) -> tuple[list[dict[str, Any]], list[str] | None]:
    rows = db.execute(sql, {**params, "n": limit + 1}).fetchall()
    now, frozen = server_now(db), flags.active(db)
    out = []
    for cid, _ in rows[:limit]:
        ch = core.get(db, UUID(str(cid)))
        assert ch is not None
        out.append(view(db, ctx, ch, me, now=now, frozen=frozen))
    position = None
    if len(rows) > limit:
        cid, k = rows[limit - 1]
        position = [k.isoformat(), str(cid)]
    return out, position


def list_page(
    db: Executor, ctx: Ctx, *, community_id: UUID, me: UUID, view_name: str, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """One ``listChallenges`` page (community-scoped; the caller is an active member) and the keyset position of its
    last row when more rows exist."""
    k, kid = _position(after)
    return _page(db, ctx, _COMMUNITY_SQL[view_name], {"c": community_id, "me": me, "k": k, "kid": kid}, me=me,
                 limit=limit)  # fmt: skip


def list_mine(
    db: Executor, ctx: Ctx, *, me: UUID, community_id: UUID | None, state: str, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """One ``listMyChallenges`` page: the caller's own (party or arbiter) across the communities they are an active
    member of, newest first."""
    k, kid = _position(after)
    return _page(db, ctx, _MINE_SQL, {"me": me, "c": community_id, "state": state, "k": k, "kid": kid}, me=me,
                 limit=limit)  # fmt: skip
