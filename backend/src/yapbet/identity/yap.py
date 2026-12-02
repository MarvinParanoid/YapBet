"""The member's own YAP views (``getYapBalance``, ``listYapHistory``, ``getDepositInstructions``; REQ-W1, REQ-W2,
PRV-T5, SEC-DC3). The module is named after the asset because no backend module is named like a wallet (D16).

* Balance: ``ledger.accounts.member_balances`` (available, locked, withdrawals in progress); ``pending_deposits`` are
  executed deposits attributed to the member and not yet credited (``deposit.status = SEEN``).
* History: one row per posting that moved the member's account, newest first, ``available_after`` the running
  balance of the account after that posting; ``reason`` maps the posting kind (accounting §4.2).
* Deposit instructions: the member's active deposit code (created lazily, ``transfers.deposits.codes.ensure_code``),
  the active hot reserve address and the network identity. The code is shown only here (SEC-DC3).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import TransientError
from yapbet.identity.users import ts
from yapbet.ledger.accounts import member_balances
from yapbet.transfers.deposits import codes

MIN_DEPOSIT_YIP = 10_000  # DEP-3: smaller deposits are credited with a warning
CHAIN_DELAY_AFTER = timedelta(minutes=10)

_REASON = {
    "DEPOSIT_CREDIT": "DEPOSIT",
    "GRANT": "WELCOME_GRANT",
    "WITHDRAWAL_REQUEST": "WITHDRAWAL_REQUEST",
    "WITHDRAWAL_REJECT": "WITHDRAWAL_RELEASE",
    "WITHDRAWAL_FINAL": "WITHDRAWAL_FEE_RELEASE",
    "STAKE": "PREDICTION_STAKE",
    "CHALLENGE_LOCK": "CHALLENGE_STAKE",
    "CHALLENGE_ACCEPT": "CHALLENGE_STAKE",
    "CHALLENGE_RELEASE": "CHALLENGE_RELEASE",
}


def _reason(kind: str, market: bool) -> str:
    if kind == "SETTLEMENT":
        return "MARKET_PAYOUT" if market else "CHALLENGE_PAYOUT"
    if kind == "REFUND":
        return "MARKET_REFUND" if market else "CHALLENGE_REFUND"
    return _REASON.get(kind, "CORRECTION")


def chain_delayed(db: Any) -> bool:
    """REQ-N12: deposits and withdrawals wait while the watcher has not advanced recently (or no chain is set up)."""
    row = db.execute(
        "SELECT cursor_updated_at IS NULL OR cursor_updated_at < yb_now() - %s FROM chain_network",
        (CHAIN_DELAY_AFTER,),
    ).fetchone()
    return True if row is None else bool(row[0])


def balance(db: Any, user_id: UUID) -> dict[str, str]:
    b = member_balances(db, user_id)
    pending = db.execute(
        """SELECT coalesce(sum(t.amount), 0) FROM deposit d JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id
            WHERE d.user_id = %s AND d.status = 'SEEN'""",
        (user_id,),
    ).fetchone()
    return {
        "available": str(b.available),
        "locked": str(b.locked),
        "pending_deposits": str(int(pending[0]) if pending is not None else 0),
        "pending_withdrawals": str(b.withdrawals_in_progress),
        "total": str(b.holdings),
    }


def history(db: Any, user_id: UUID, *, limit: int,
            after: list[str] | None) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``listYapHistory``: the member's postings, newest first; keyset ``(t, posting id)``."""
    a_time, a_id = (after[0], after[1]) if after else ("infinity", "ffffffff-ffff-ffff-ffff-ffffffffffff")
    rows = db.execute(
        """WITH mine AS (
             SELECT p.id, p.kind, p.t, p.market_id, p.challenge_id, p.community_id, p.deposit_id, p.withdrawal_id,
                    p.grant_id, p.correction_id, p.yap_tx_id, e.amount,
                    sum(e.amount) OVER (ORDER BY p.t, p.id) AS after_balance
               FROM entry e JOIN ledger_account a ON a.id = e.account_id AND a.kind = 'MEMBER' AND a.user_id = %s
               JOIN posting p ON p.id = e.posting_id)
           SELECT m.*, (SELECT f.yap_tx_id FROM posting f
                          WHERE m.kind = 'WITHDRAWAL_REQUEST' AND f.withdrawal_id = m.withdrawal_id
                            AND f.kind = 'WITHDRAWAL_FINAL')
             FROM mine m WHERE (m.t, m.id) < (%s::timestamptz, %s::uuid)
            ORDER BY m.t DESC, m.id DESC LIMIT %s""",
        (user_id, a_time, a_id, limit + 1),
    ).fetchall()
    out = []
    for r in rows[:limit]:
        kind = str(r[1])
        if r[3] is not None:
            ref = {"type": "MARKET", "id": str(r[3])}
        elif r[4] is not None:
            ref = {"type": "CHALLENGE", "id": str(r[4])}
        elif r[6] is not None:
            ref = {"type": "DEPOSIT", "id": str(r[6])}
        elif r[7] is not None:
            ref = {"type": "WITHDRAWAL", "id": str(r[7])}
        elif r[8] is not None:
            ref = {"type": "WELCOME_GRANT", "id": str(r[8])}
        elif r[9] is not None:
            ref = {"type": "CORRECTION", "id": str(r[9])}
        else:
            ref = {"type": "USER", "id": str(user_id)}
        tx_id = r[10] if kind == "DEPOSIT_CREDIT" else r[13]
        out.append(
            {
                "entry_id": str(r[0]),
                "posted_at": ts(r[2]),
                "delta": str(int(r[11])),
                "available_after": str(int(r[12])),
                "reason": _reason(kind, r[3] is not None),
                "ref": ref,
                "community_id": None if r[5] is None else str(r[5]),
                "yap_tx_id": None if tx_id is None else bytes(tx_id).hex(),
            }
        )
    last = rows[limit - 1] if len(rows) > limit else None
    return out, (None if last is None else [last[2].isoformat(), str(last[0])])


def deposit_instructions(tx: Tx, user_id: UUID) -> dict[str, Any]:
    """``getDepositInstructions``: creates the member's deposit code on first use (contracts §3.1)."""
    net = tx.execute("SELECT chain_id, address_hrp, genesis_hash, min_fee FROM chain_network").fetchone()
    hot = tx.execute("SELECT address FROM reserve_address WHERE role = 'HOT' AND retired_at IS NULL").fetchone()
    if net is None or hot is None:
        raise TransientError("the chain network or the hot reserve address is not configured")
    code = codes.ensure_code(tx, user_id)
    previous = tx.execute(
        """SELECT max(revoked_at) FROM deposit_code WHERE user_id = %s AND revoked_at IS NOT NULL
              AND revoked_at > yb_now() - %s""",
        (user_id, codes.REVOKED_GRACE),
    ).fetchone()
    prev_until: datetime | None = None if previous is None or previous[0] is None else previous[0] + codes.REVOKED_GRACE
    return {
        "network": {
            "chain_id": net[0],
            "address_hrp": net[1],
            "genesis_hash": bytes(net[2]).hex(),
            "testnet": True,
        },
        "reserve_address": hot[0],
        "deposit_code": code.code,
        "code_created_at": ts(code.created_at),
        "previous_code_valid_until": None if prev_until is None else ts(prev_until),
        "min_deposit": str(MIN_DEPOSIT_YIP),
        "network_fee": str(int(net[3])),
        "cli_example": (f"yap network transfer --from KEY --to {hot[0]} --amount 10YAP --memo {code.code} --wait")[
            :300
        ],
    }
