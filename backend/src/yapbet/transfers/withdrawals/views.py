"""Read helpers of the withdrawal API (M1.3 contracts §3.1, §9.4; owner: stream E): the OpenAPI ``Withdrawal``,
``WithdrawalAddress``, ``WithdrawalQuote`` and ``StaffWithdrawalReview`` views, the SEC-W7 review rules and the fee
preview without a node call.

* Fee preview (§9.4, OC-8, WD-2): the destination counts as **existing on chain** iff YapBet's own-node facts show it —
  a ``chain_tx`` row with the address as sender or recipient. Otherwise the account-creation surcharge is included;
  if the address appears before signing, the surcharge returns at ``FINAL``. ``CHAIN_UNAVAILABLE`` is never produced.
* Review (SEC-W7, SEC-GR5): a withdrawal waits for staff review when it is above the configured threshold
  (``settings.withdrawal_review_yip``, D51: 100 YAP — M1.5 defect D-8 fixed the former 250 YAP constant), when it is
  the first withdrawal of an account younger than 7 days, when it is above 10 YAP to an address that was verified
  within 24 h of its registration, or while the account carries an anomaly flag (``app_user.anomaly_flagged_at``,
  M1.5 DEC-9).
* Only the caller's own rows are returned to members (PRV-T5); unknown and foreign ids are the same ``NOT_FOUND``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from yapbet.errors import (
    InsufficientBalance,
    InvalidState,
    NotFound,
    WithdrawalBelowFee,
    WithdrawalLimitExceeded,
)
from yapbet.ledger.accounts import member_balances
from yapbet.transfers.withdrawals.service import _W_COLUMNS, COOLING_OFF, DAILY_LIMIT_YIP, Withdrawal, _w, quote_fee

DEFAULT_REVIEW_YIP = 100 * 1_000_000  # SEC-W7 / D51 default; the API passes settings.withdrawal_review_yip
REVIEW_RECENT_ADDRESS_YIP = 10 * 1_000_000  # SEC-W7: above 10 YAP to an address verified within 24 h of registration
NEW_ACCOUNT_AGE = timedelta(days=7)  # SEC-GR5
_OPEN = ("REQUESTED", "COOLING_OFF", "APPROVED")
_NIL = "00000000-0000-0000-0000-000000000000"


def ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _opt(value: datetime | None) -> str | None:
    return None if value is None else ts(value)


# --- addresses ------------------------------------------------------------------------------------------------------

_A_COLUMNS = "id, address, label, status, created_at, verified_at, revoked_at"


def address_view(row: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    cooling = row[4] + COOLING_OFF if row[3] == "UNVERIFIED" else None
    out: dict[str, Any] = {
        "address_id": str(row[0]),
        "address": row[1],
        "status": row[3],
        "registered_at": ts(row[4]),
        "verified_at": _opt(row[5]),
        "revoked_at": _opt(row[6]),
        "cooling_off_until": ts(cooling) if cooling is not None and cooling > now else None,
    }
    if row[2] is not None:
        out["label"] = row[2]
    return out


def address_of(db: Any, user_id: UUID, address_id: UUID) -> tuple[Any, ...]:
    row = db.execute(
        f"SELECT {_A_COLUMNS} FROM withdrawal_address WHERE id = %s AND user_id = %s", (address_id, user_id)
    ).fetchone()
    if row is None:
        raise NotFound("no such withdrawal address")
    return tuple(row)


def active_address_count(db: Any, user_id: UUID) -> int:
    row = db.execute(
        "SELECT count(*) FROM withdrawal_address WHERE user_id = %s AND status <> 'REVOKED'", (user_id,)
    ).fetchone()
    return int(row[0]) if row is not None else 0


def list_addresses(db: Any, user_id: UUID, *, limit: int, after: list[str] | None,
                   now: datetime) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """Active first, then revoked; newest first within each (api.md PG-5)."""
    a_rev, a_time, a_id = (
        (after[0] == "1", after[1], after[2]) if after else (False, "infinity", "ffffffff-ffff-ffff-ffff-ffffffffffff")
    )
    rows = db.execute(
        f"""SELECT {_A_COLUMNS}, status = 'REVOKED' AS rev FROM withdrawal_address
             WHERE user_id = %s
               AND ((status = 'REVOKED') > %s
                    OR ((status = 'REVOKED') = %s AND (created_at, id) < (%s::timestamptz, %s::uuid)))
             ORDER BY rev, created_at DESC, id DESC LIMIT %s""",
        (user_id, a_rev, a_rev, a_time, a_id, limit + 1),
    ).fetchall()
    page = [address_view(tuple(r), now) for r in rows[:limit]]
    last = rows[limit - 1] if len(rows) > limit else None
    nxt = None if last is None else ["1" if last[7] else "0", last[4].isoformat(), str(last[0])]
    return page, nxt


# --- fees, limits, review ---------------------------------------------------------------------------------------------


def address_exists_on_chain(db: Any, address: str) -> bool:
    row = db.execute(
        "SELECT EXISTS (SELECT 1 FROM chain_tx WHERE sender = %s OR recipient = %s)", (address, address)
    ).fetchone()
    return bool(row and row[0])


def chain_height(db: Any) -> int:
    row = db.execute("SELECT cursor_height FROM chain_network").fetchone()
    return 0 if row is None else int(row[0])


def min_fee(db: Any) -> int:
    row = db.execute("SELECT min_fee FROM chain_network").fetchone()
    if row is None:
        raise InvalidState("chain_network is not configured")
    return int(row[0])


def fees_view(db: Any, fee: int, *, waived: bool = False) -> dict[str, str]:
    network = min(min_fee(db), fee)
    return {
        "network_fee": str(network),
        "account_creation_fee": str(fee - network),
        "operator_paid_fee": str(fee if waived else 0),
        "fee": "0" if waived else str(fee),
    }


def withdrawn_24h(db: Any, user_id: UUID) -> int:
    row = db.execute(
        """SELECT coalesce(sum(gross), 0) FROM withdrawal WHERE user_id = %s AND status <> 'REJECTED'
              AND requested_at > yb_now() - interval '24 hours'""",
        (user_id,),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def limit_error(db: Any, user_id: UUID, *, used: int | None = None) -> WithdrawalLimitExceeded:
    """``WITHDRAWAL_LIMIT_EXCEEDED`` with the caller's ``daily_limit`` and what ``remaining`` (``used``: the amount
    already withdrawn in the window, read before the refused request's own row)."""
    already = withdrawn_24h(db, user_id) if used is None else used
    remaining = max(DAILY_LIMIT_YIP - already, 0)
    return WithdrawalLimitExceeded(
        "the 24-hour withdrawal limit would be exceeded",
        params={"daily_limit": str(DAILY_LIMIT_YIP), "remaining": str(remaining)},
    )


def review_reasons(db: Any, *, user_id: UUID, gross: int, address: tuple[Any, ...], at: datetime,
                   before: UUID | None = None, threshold: int = DEFAULT_REVIEW_YIP) -> list[str]:  # fmt: skip
    """SEC-W7 / SEC-GR5 reasons that apply to a withdrawal of ``gross`` to ``address`` requested at ``at``
    (``before``: an existing withdrawal, whose own row is excluded from "first withdrawal"; ``threshold``: review
    strictly above this many yip, ``settings.withdrawal_review_yip``)."""
    reasons: list[str] = []
    if gross > threshold:
        reasons.append("AMOUNT_ABOVE_THRESHOLD")
    row = db.execute(
        """SELECT u.created_at > %s::timestamptz - %s,
                  NOT EXISTS (SELECT 1 FROM withdrawal w WHERE w.user_id = u.id AND w.status <> 'REJECTED'
                                 AND w.id IS DISTINCT FROM %s AND w.requested_at < %s::timestamptz),
                  u.anomaly_flagged_at IS NOT NULL
             FROM app_user u WHERE u.id = %s""",
        (at, NEW_ACCOUNT_AGE, before, at, user_id),
    ).fetchone()
    if row is not None and row[0] and row[1]:
        reasons.append("NEW_ACCOUNT")
    verified_at, created_at = address[5], address[4]
    if (gross > REVIEW_RECENT_ADDRESS_YIP and address[3] == "VERIFIED" and verified_at is not None
            and verified_at - created_at < timedelta(hours=24)):  # fmt: skip
        reasons.append("RECENTLY_VERIFIED_ADDRESS")
    if row is not None and row[2]:
        reasons.append("ANOMALY_FLAG")
    return reasons


def quote(db: Any, *, user_id: UUID, address_id: UUID, gross: int, now: datetime,
          threshold: int = DEFAULT_REVIEW_YIP) -> dict[str, Any]:  # fmt: skip
    """``quoteWithdrawal`` (a preview; errors mirror ``createWithdrawal`` except step-up and the fee echo)."""
    addr = address_of(db, user_id, address_id)
    if addr[3] == "REVOKED":
        raise InvalidState("the address is revoked")
    exists = address_exists_on_chain(db, addr[1])
    fee = quote_fee(db, address_exists=exists)
    if gross - fee < 1:
        raise WithdrawalBelowFee("the amount does not cover the network fee", params={"fee": str(fee)})
    available = member_balances(db, user_id).available
    if available < gross:
        raise InsufficientBalance("the available balance does not cover the amount")
    used = withdrawn_24h(db, user_id)
    if used + gross > DAILY_LIMIT_YIP:
        raise limit_error(db, user_id)
    cooling = addr[4] + COOLING_OFF if addr[3] == "UNVERIFIED" else None
    hold = security_hold(db, user_id, now)
    if hold is not None:
        cooling = hold if cooling is None else max(cooling, hold)
    return {
        "preview": True,
        "address_id": str(address_id),
        "amount": str(gross),
        "fees": fees_view(db, fee),
        "net_amount": str(gross - fee),
        "address_exists_on_chain": exists,
        "checked_at_height": chain_height(db),
        "cooling_off_until": ts(cooling) if cooling is not None and cooling > now else None,
        "review_expected": bool(
            review_reasons(db, user_id=user_id, gross=gross, address=addr, at=now, threshold=threshold)
        ),
        "limits": {
            "available": str(available),
            "daily_limit": str(DAILY_LIMIT_YIP),
            "remaining": str(max(DAILY_LIMIT_YIP - used, 0)),
        },
        "as_of": ts(now),
    }


def security_hold(db: Any, user_id: UUID, now: datetime) -> datetime | None:
    """The end of the account's SEC-W8 security hold if it is active at ``now``."""
    row = db.execute("SELECT security_hold_until FROM app_user WHERE id = %s", (user_id,)).fetchone()
    hold: datetime | None = None if row is None else row[0]
    return hold if hold is not None and hold > now else None


# --- withdrawals ------------------------------------------------------------------------------------------------------


def _chain_ids(db: Any, withdrawal_id: UUID) -> tuple[str | None, str | None]:
    row = db.execute(
        """SELECT t.yap_tx_id, t.cometbft_tx_hash
             FROM chain_obligation o JOIN chain_intent i ON i.obligation_id = o.id
             JOIN chain_intent_attempt t ON t.intent_id = i.id
            WHERE o.withdrawal_id = %s
            ORDER BY (t.yap_tx_id = i.final_yap_tx_id) DESC NULLS LAST, t.attempt_no DESC LIMIT 1""",
        (withdrawal_id,),
    ).fetchone()
    if row is None:
        return None, None
    return bytes(row[0]).hex(), bytes(row[1]).hex()


def _fee_charged(db: Any, w: Withdrawal) -> str | None:
    if w.status.value != "FINAL":
        return None
    if w.fee_waived:
        return "0"
    row = db.execute(
        """SELECT coalesce(sum(e.amount), 0) FROM posting p JOIN entry e ON e.posting_id = p.id
             JOIN ledger_account a ON a.id = e.account_id
            WHERE p.withdrawal_id = %s AND p.kind = 'WITHDRAWAL_FINAL' AND a.kind = 'MEMBER'""",
        (w.id,),
    ).fetchone()
    released = int(row[0]) if row is not None else 0
    return str(w.gross - w.net - released)


def _cooling_reason(w: Withdrawal, registered_at: datetime | None) -> str | None:
    """``UNVERIFIED_ADDRESS`` when the cooling-off is the address's own 24 h, else ``SECURITY_HOLD`` (SEC-W8)."""
    if w.cooling_off_until is None:
        return None
    if registered_at is not None and w.cooling_off_until == registered_at + COOLING_OFF:
        return "UNVERIFIED_ADDRESS"
    return "SECURITY_HOLD"


def withdrawal_view(db: Any, w: Withdrawal, *, frozen: bool) -> dict[str, Any]:
    label_row = db.execute("SELECT label, created_at FROM withdrawal_address WHERE id = %s", (w.address_id,)).fetchone()
    address: dict[str, Any] = {"address_id": str(w.address_id), "address": w.address}
    if label_row is not None and label_row[0] is not None:
        address["label"] = label_row[0]
    status = w.status.value
    yap_tx_id, comet = _chain_ids(db, w.id) if status in ("SENT", "CANCEL_PENDING_PROOF", "FINAL") else (None, None)
    delay: str | None = None
    if w.review_required and w.review_decision is None and status in ("REQUESTED", "COOLING_OFF"):
        delay = "AWAITING_REVIEW"
    elif frozen and status in _OPEN:
        delay = "WITHDRAWALS_PAUSED"
    return {
        "withdrawal_id": str(w.id),
        "address": address,
        "amount": str(w.gross),
        "fees": fees_view(db, w.fee_reserved, waived=w.fee_waived),
        "fee_charged": _fee_charged(db, w),
        "net_amount": str(w.net),
        "status": status,
        "requested_at": ts(w.requested_at),
        "cooling_off_until": _opt(w.cooling_off_until),
        "cooling_off_reason": _cooling_reason(w, None if label_row is None else label_row[1]),
        "review_required": w.review_required,
        "approved_at": _opt(w.approved_at),
        "sent_at": _opt(w.sent_at),
        "final_at": _opt(w.final_at),
        "ended_at": _opt(w.rejected_at),
        "end_reason": w.reject_reason,
        "cancel_requested_at": _opt(w.cancel_requested_at),
        "cancel_reason": w.cancel_reason,
        "yap_tx_id": yap_tx_id,
        "cometbft_tx_hash": comet,
        "explorer_url": None,
        "delay": delay,
    }


def withdrawals_frozen(db: Any) -> bool:
    row = db.execute("SELECT active FROM system_flag WHERE name = 'withdrawals_frozen'").fetchone()
    return bool(row and row[0])


def own(db: Any, user_id: UUID, withdrawal_id: UUID) -> Withdrawal:
    row = db.execute(
        f"SELECT {_W_COLUMNS} FROM withdrawal WHERE id = %s AND user_id = %s", (withdrawal_id, user_id)
    ).fetchone()
    if row is None:
        raise NotFound("no such withdrawal")
    return _w(tuple(row))


def list_own(db: Any, user_id: UUID, *, limit: int,
             after: list[str] | None) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """Newest first (api.md PG-5)."""
    a_time, a_id = (after[0], after[1]) if after else ("infinity", "ffffffff-ffff-ffff-ffff-ffffffffffff")
    rows = db.execute(
        f"""SELECT {_W_COLUMNS} FROM withdrawal WHERE user_id = %s
              AND (requested_at, id) < (%s::timestamptz, %s::uuid)
            ORDER BY requested_at DESC, id DESC LIMIT %s""",
        (user_id, a_time, a_id, limit + 1),
    ).fetchall()
    frozen = withdrawals_frozen(db)
    items = [_w(tuple(r)) for r in rows]
    page = [withdrawal_view(db, w, frozen=frozen) for w in items[:limit]]
    last = items[limit - 1] if len(items) > limit else None
    return page, (None if last is None else [last.requested_at.isoformat(), str(last.id)])


def pending_reviews(db: Any, *, limit: int, after: list[str] | None,
                    threshold: int = DEFAULT_REVIEW_YIP) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``staffListWithdrawalReviews``: withdrawals waiting for a review decision, oldest first (SEC-W7)."""
    a_time, a_id = (after[0], after[1]) if after else ("-infinity", _NIL)
    rows = db.execute(
        f"""SELECT {_W_COLUMNS} FROM withdrawal
             WHERE review_required AND review_decision IS NULL AND status IN ('REQUESTED','COOLING_OFF')
               AND (requested_at, id) > (%s::timestamptz, %s::uuid)
             ORDER BY requested_at, id LIMIT %s""",
        (a_time, a_id, limit + 1),
    ).fetchall()
    frozen = withdrawals_frozen(db)
    items = [_w(tuple(r)) for r in rows]
    out = []
    for w in items[:limit]:
        user = db.execute("SELECT created_at FROM app_user WHERE id = %s", (w.user_id,)).fetchone()
        addr = db.execute(f"SELECT {_A_COLUMNS} FROM withdrawal_address WHERE id = %s", (w.address_id,)).fetchone()
        assert user is not None and addr is not None
        reasons = review_reasons(db, user_id=w.user_id, gross=w.gross, address=tuple(addr), at=w.requested_at,
                                 before=w.id, threshold=threshold) or ["ANOMALY_FLAG"]  # fmt: skip
        out.append(
            {
                "withdrawal": withdrawal_view(db, w, frozen=frozen),
                "user_id": str(w.user_id),
                "account_created_at": ts(user[0]),
                "review_reasons": reasons,
                "address_status": addr[3],
                "amount_withdrawn_24h": str(withdrawn_24h(db, w.user_id)),
            }
        )
    last = items[limit - 1] if len(items) > limit else None
    return out, (None if last is None else [last.requested_at.isoformat(), str(last.id)])
