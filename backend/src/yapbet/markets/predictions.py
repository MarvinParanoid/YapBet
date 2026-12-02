"""Predictions (stream B of M1.6; M1.6 integration contracts §2.1): P1 with the PE-2 precedence, escrow through
``ledger.escrow.stake``, the signed ``PREDICTION`` receipt, and ``listMarketPredictions`` — the M1.3 Open slice,
unchanged by the split except that the member's pseudonym now lives in ``market_pseudonym`` (revision 0009 a,
:mod:`yapbet.markets.pseudonyms`). Stream B adds probabilities, names-hidden leaves and receipts
(:mod:`yapbet.evidence.private_leaves`), ``quotePrediction`` (``markets/quotes.py``), forecasts
(``markets/forecasts.py``) and the own lists.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import InsufficientBalance, InternalError, NotFound
from yapbet.evidence import receipts
from yapbet.ledger import escrow
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.markets import pseudonyms
from yapbet.markets.core import Frozen, Market, action_time, advance, append, begin, position, rules_hash
from yapbet.resolution.common import Ctx, Executor, cmid, fmt, member_refs, policy, yap_balance
from yapbet.resolution.errors import BelowMinStake, MarketClosed, OtherSide, OverStakeCap, ResolverCannotPredict

# --- P1: predict -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PredictionOut:
    prediction_id: UUID
    market: Market
    side: str
    stake: int
    position_total: int
    t: datetime
    receipt: dict[str, Any]


def place_prediction(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, side: str, stake: int) -> PredictionOut:
    """P1 with the PE-2 precedence (api.md §8.4): closed → resolver → other side → min stake → cap → balance."""
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)
    t = action_time(tx, m)
    if m.status != "OPEN" or t >= m.close_at:
        raise MarketClosed("The market does not accept predictions.")
    pol = policy(tx, m.community_id, m.policy_version)
    if user_id == m.resolver_id and not pol.resolver_may_predict:
        raise ResolverCannotPredict("The resolver of this market may not predict.")
    held_position = position(tx, market_id, user_id)
    if held_position is not None and held_position[0] != side:
        raise OtherSide("You already hold a position on the other side.")
    limits = {"min_stake": str(pol.min_stake), "stake_cap": str(pol.stake_cap)}
    held = held_position[1] if held_position is not None else 0
    if stake < pol.min_stake:
        raise BelowMinStake("Stake below the minimum stake of this market.", params=limits)
    if held + stake > pol.stake_cap:
        raise OverStakeCap(
            "Position plus stake exceeds the stake cap of this market.",
            params={**limits, "max_additional_stake": str(max(0, pol.stake_cap - held))},
        )
    member = find_account(tx, AccountKind.MEMBER, user_id)
    market_escrow = find_account(tx, AccountKind.MARKET_ESCROW, market_id)
    if member is None or market_escrow is None:
        raise InternalError("member or market escrow account missing")
    locked = lock_accounts(tx, (member, market_escrow))
    if locked[member].balance < stake:
        raise InsufficientBalance(
            "Stake exceeds your available balance.", params={**limits, "available": str(locked[member].balance)}
        )
    seq = m.last_seq + 1
    if held_position is None:
        # revision 0009 a: the pseudonym (random label, pmid) first, then the position that references it
        pseudonyms.assign(
            tx, k_member=ctx.k_member, market_id=market_id, community_id=m.community_id, user_id=user_id, t=t
        )
        tx.execute(
            """INSERT INTO market_position (market_id, user_id, community_id, side, first_seq, created_at)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (market_id, user_id, m.community_id, side, seq, t),
        )
    prediction_id = uuid7()
    tx.execute(
        """INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (prediction_id, market_id, m.community_id, user_id, seq, t, side, stake),
    )
    tx.execute("UPDATE market SET last_seq = %s, last_event_at = %s WHERE id = %s", (seq, t, market_id))
    escrow.stake(
        tx, market_id=market_id, community_id=m.community_id, user_id=user_id, prediction_id=prediction_id, amount=stake
    )
    me = cmid(ctx, m.community_id, user_id)
    leaf = build_record(
        "yapbet.prediction-leaf/1",
        community_id=str(m.community_id),
        market_id=str(market_id),
        seq=str(seq),
        kind="PREDICTION",
        visibility="OPEN",
        participant=me,
        side=side,
        stake=str(stake),
        probability=None,
        accepted_at=fmt(t),
        rules_hash=rules_hash(tx, market_id),
        salt=secrets.token_bytes(32).hex(),
    )
    entry = append(tx, ctx, m, "PREDICTION_ACCEPTED", prediction_id, {"leaf": leaf})
    receipt_id = uuid7()
    receipts.issue(
        tx,
        ctx.signer,
        community_id=m.community_id,
        user_id=user_id,
        source_id=prediction_id,
        created_at=t,
        record={
            "community_id": str(m.community_id),
            "receipt_id": str(receipt_id),
            "kind": "PREDICTION",
            "item_type": "MARKET",
            "item_id": str(market_id),
            "recipient": me,
            "issued_at": fmt(t),
            "leaf": leaf,
            "leaf_hash": record_hash(leaf).hex(),
            "log_entry": entry.position,
            "head": entry.position,
            "party_probability": None,
        },
    )
    summary = {"receipt_id": str(receipt_id), "kind": "PREDICTION", "issued_at": fmt(t)}
    return PredictionOut(prediction_id, m, side, stake, held + stake, t, summary)


def prediction_response(db: Executor, out: PredictionOut, user_id: UUID) -> dict[str, Any]:
    return {
        "prediction_id": str(out.prediction_id),
        "market_id": str(out.market.id),
        "side": out.side,
        "stake": str(out.stake),
        "position_total": str(out.position_total),
        "probability": None,
        "accepted_at": fmt(out.t),
        "receipt": out.receipt,
        "balance": yap_balance(db, user_id),
    }


# --- listMarketPredictions --------------------------------------------------------------------------------------------


def predictions_view(db: Executor, ctx: Ctx, m: Market, me: UUID, limit: int) -> list[dict[str, Any]]:
    """``OpenPredictionRow`` list, oldest first (first page)."""
    rows = db.execute(
        "SELECT id, user_id, side, stake, t FROM prediction WHERE market_id = %s ORDER BY seq LIMIT %s",
        (m.id, limit),
    ).fetchall()
    refs = member_refs(db, ctx.k_member, m.community_id, {UUID(str(r[1])) for r in rows}, me)
    return [
        {
            "prediction_id": str(r[0]),
            "member": refs[UUID(str(r[1]))],
            "side": r[2],
            "stake": str(r[3]),
            "probability": None,
            "accepted_at": fmt(r[4]),
        }
        for r in rows
    ]
