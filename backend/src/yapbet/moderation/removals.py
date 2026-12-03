"""``staffRemoveChallenge`` and ``staffRemoveMarket`` (M1.8 contracts §3.2 M8, §3.9, §7.5; D108, D115) and the
hidden-content masking helpers.

One transaction per removal, in the lock order of §5.1: community ``FOR SHARE``, the item, the settlement accounts, the
community-log head (``MODERATION_ACTION``, then the item's settlement entry), the audit chain. A non-terminal item is
**voided** through the settlement engine with exact refunds (the item's own void function; the deciding entry of a
challenge is the ``MODERATION_ACTION`` entry, D108) and **hidden**; a terminal item is only hidden. **No path here can
select a winner**: neither function has an outcome argument and the only outcome the void functions produce is
``CANCELLED``. Under ``settlement_frozen`` a removal that would settle is refused (503, nothing committed).

The ``MODERATION_ACTION`` entry names the item, never a participant, a reporter or the staff account (canonical formats
§6.3). The result carries no participant identity or line, in either market visibility (§7.1).

Masking: a hidden item stays in the database (the hashes stay in the log) and is replaced by a removal notice in every
view; readers ask :func:`is_hidden` / :func:`hidden_ids`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid7

from yapbet_canonical import build_payload

from yapbet.audit import events as audit
from yapbet.challenges import moderation as challenge_moderation
from yapbet.db.tx import Tx
from yapbet.errors import InvalidState, NotFound
from yapbet.evidence import log
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.markets import core as market_core
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx, Executor, lock_community

DEFAULT_REASON_CODE = "STAFF_REMOVAL"  # MODERATION_ACTION reason_code of a removal without a report
HIDDEN_TEXT_TYPES = ("MARKET", "CHALLENGE", "COMMENT", "EVIDENCE")


@dataclass(frozen=True, slots=True)
class Removal:
    target_type: str  # MARKET | CHALLENGE
    target_id: UUID
    action: str  # REMOVE (voided if funded, hidden) | HIDE (an ended item: only hidden)
    log_index: int
    audit_seq: int
    at: datetime
    voided: bool


# --- masking helpers ----------------------------------


def is_hidden(db: Executor, target_type: str, target_id: UUID) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM hidden_content WHERE target_type = %s AND target_id = %s", (target_type, target_id)
        ).fetchone()
        is not None
    )


def hidden_ids(db: Executor, target_type: str, ids: Iterable[UUID]) -> set[UUID]:
    """The ids among ``ids`` that moderation hid (one statement, for lists)."""
    wanted = list(ids)
    if not wanted:
        return set()
    rows = db.execute(
        "SELECT target_id FROM hidden_content WHERE target_type = %s AND target_id = ANY(%s)", (target_type, wanted)
    ).fetchall()
    return {UUID(str(r[0])) for r in rows}


def record_action(
    tx: Tx,
    *,
    community_id: UUID,
    staff_user_id: UUID,
    action: str,
    target_type: str,
    target_id: UUID,
    reason: str,
    report_id: UUID | None,
    t: datetime,
) -> UUID:
    """The ``moderation_action`` fact and the ``hidden_content`` row of ``target`` (REQ-S3: hidden, never edited)."""
    action_id = uuid7()
    tx.execute(
        """INSERT INTO moderation_action (id, community_id, actor_user_id, action, target_type, target_id, report_id,
                                          reason, t)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (action_id, community_id, staff_user_id, action, target_type, target_id, report_id, reason, t),
    )
    tx.execute(
        """INSERT INTO hidden_content (target_type, target_id, community_id, moderation_action_id, hidden_at)
           VALUES (%s, %s, %s, %s, %s)""",
        (target_type, target_id, community_id, action_id, t),
    )
    return action_id


def _reason_code(tx: Tx, community_id: UUID, target_type: str, target_id: UUID, report_id: UUID | None) -> str:
    if report_id is None:
        return DEFAULT_REASON_CODE
    row = tx.execute(
        "SELECT category FROM report WHERE id = %s AND community_id = %s AND target_type = %s AND target_id = %s",
        (report_id, community_id, target_type, target_id),
    ).fetchone()
    if row is None:
        raise validation_failed(
            [{"pointer": "/report_id", "code": "NOT_ALLOWED", "message": "no such report for this item"}]
        )
    return str(row[0])


def _log(
    tx: Tx,
    ctx: Ctx,
    *,
    community_id: UUID,
    target_type: str,
    target_id: UUID,
    action: str,
    action_id: UUID,
    reason_code: str,
    case_id: UUID,
) -> int:
    """The ``MODERATION_ACTION`` entry (source = the action id); its index. The audit event follows the item's own
    entries (lock order: the community-log head before the audit-chain head, §5.1)."""
    entry = log.append(
        tx,
        ctx.signer,
        community_id=community_id,
        entry_type="MODERATION_ACTION",
        source_id=action_id,
        payload=build_payload(
            "MODERATION_ACTION", case_id=str(case_id), target_type=target_type, target_id=str(target_id),
            action=action, reason_code=reason_code,
        ),
    )  # fmt: skip
    return int(entry.index)


def _audit(  # noqa: PLR0917
    tx: Tx, staff_user_id: UUID, community_id: UUID, action: str, target: str, target_id: UUID, reason: str,
    case_id: UUID, index: int,
) -> int:  # fmt: skip
    return audit.append(
        tx, actor_kind="STAFF", actor_id=staff_user_id, action=action, target_type=target, target_id=target_id,
        community_id=community_id, reason=reason, case_id=str(case_id), details={"log_index": str(index)},
    )  # fmt: skip


# --- staffRemoveChallenge ----------------------------------


def remove_challenge(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, staff_user_id: UUID, reason: str, report_id: UUID | None = None
) -> Removal:
    """Void and hide a challenge (``OPEN``: ``a`` released; accepted and later: ``A`` and ``F`` refunded; a dispute is
    closed without a verdict). An ended challenge is only hidden. A challenge that is already hidden is
    ``INVALID_STATE``."""
    ch, t = challenge_moderation.prepare(tx, ctx, challenge_id)
    if is_hidden(tx, "CHALLENGE", ch.id):
        raise InvalidState("The challenge was already removed.")
    action = "HIDE" if ch.terminal else "REMOVE"
    reason_code = _reason_code(tx, ch.community_id, "CHALLENGE", ch.id, report_id)
    action_id = record_action(
        tx, community_id=ch.community_id, staff_user_id=staff_user_id, action=action, target_type="CHALLENGE",
        target_id=ch.id, reason=reason, report_id=report_id, t=t,
    )  # fmt: skip
    case_id = report_id or uuid7()
    index = _log(
        tx, ctx, community_id=ch.community_id, target_type="CHALLENGE", target_id=ch.id, action=action,
        action_id=action_id, reason_code=reason_code, case_id=case_id,
    )  # fmt: skip
    if not ch.terminal:
        challenge_moderation.void(tx, ctx, ch, action_id=action_id, t=t)
    seq = _audit(
        tx, staff_user_id, ch.community_id, "STAFF_CHALLENGE_REMOVED", "challenge", ch.id, reason, case_id, index
    )
    return Removal("CHALLENGE", ch.id, action, index, seq, t, voided=not ch.terminal)


# --- staffRemoveMarket ----------------------------------


def remove_market(
    tx: Tx, ctx: Ctx, *, market_id: UUID, staff_user_id: UUID, reason: str, report_id: UUID | None = None
) -> Removal:
    """M8: event void ``MODERATION_REMOVED`` of a funded, non-terminal market (exact refunds, no scores, the market
    contract's void function) and hide. A ``PENDING_CONSENT`` market (nothing staked) is rejected; an ended one is only
    hidden. Refused under ``settlement_frozen`` when it would settle (comments, evidence and members can still be
    moderated, §3.6)."""
    first = market_core.get(tx, market_id)
    if first is None:
        raise NotFound("No such resource.")
    lock_community(tx, first.community_id)
    m = market_core.lock_market(tx, market_id)
    funded = m.status in ("OPEN", "CLOSED", "PROPOSED", "DISPUTED")
    if funded:
        market_core.lock_settlement_accounts(tx, m)  # before any log append (§5.1)
    m = market_core.advance(tx, ctx, m, frozen=market_core.Frozen.SKIP)
    if is_hidden(tx, "MARKET", m.id):
        raise InvalidState("The market was already removed.")
    funded = m.status in ("OPEN", "CLOSED", "PROPOSED", "DISPUTED")
    if funded:
        refuse_if_frozen(tx)
    t = market_core.action_time(tx, m)
    action = "REMOVE" if not m.terminal else "HIDE"
    reason_code = _reason_code(tx, m.community_id, "MARKET", m.id, report_id)
    action_id = record_action(
        tx, community_id=m.community_id, staff_user_id=staff_user_id, action=action, target_type="MARKET",
        target_id=m.id, reason=reason, report_id=report_id, t=t,
    )  # fmt: skip
    case_id = report_id or uuid7()
    index = _log(
        tx, ctx, community_id=m.community_id, target_type="MARKET", target_id=m.id, action=action,
        action_id=action_id, reason_code=reason_code, case_id=case_id,
    )  # fmt: skip
    if funded:
        market_core.void(tx, ctx, m, void_cause="MODERATION_REMOVED", t=t)
    elif m.status == "PENDING_CONSENT":
        from yapbet.markets import lifecycle  # noqa: PLC0415 - imports this layer's core

        lifecycle.expire_consent(tx, ctx, m, t)  # nothing is staked: the market is rejected
    seq = _audit(tx, staff_user_id, m.community_id, "STAFF_MARKET_REMOVED", "market", m.id, reason, case_id, index)
    return Removal("MARKET", m.id, action, index, seq, t, voided=funded)


__all__ = ["Removal", "hidden_ids", "is_hidden", "record_action", "remove_challenge", "remove_market"]
