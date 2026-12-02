"""Wallet e-mails (auth SEC-W3; M1.5 contracts §6, §7.1): enqueued in the transaction of the action through the
transactional outbox, so a notice exists iff the effect committed and a retried action never sends twice
(``dedupe_key`` per event).

Templates live under ``yapbet/notifications/templates/yap/`` (rendered by stream A's renderer; RU and EN). Payloads
carry only what the template shows: the member's own address shortened to its first 10 and last 6 characters,
amounts as yip decimal strings, the reason *category* of a rejection (never a staff reason). Never a deposit code, a
full balance, a token, another member's address or a link that performs an action (SEC-W3, SEC-DC3, T-PRV-25).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.notifications import outbox

TEMPLATES = frozenset(
    {
        "wallet_address_added",
        "wallet_address_verified",
        "withdrawal_requested",
        "withdrawal_approved",
        "withdrawal_final",
        "withdrawal_rejected",
        "deposit_credited",
        "grant_credited",
    }
)


def yap(yip: int) -> str:
    """An amount for display: YAP with six decimals (1 YAP = 10^6 yip), e.g. ``40.000000``."""
    whole, frac = divmod(int(yip), 1_000_000)
    return f"{whole}.{frac:06d}"


def short_address(address: str) -> str:
    """SEC-W3: the first 10 and the last 6 characters."""
    return address if len(address) <= 16 else f"{address[:10]}…{address[-6:]}"


def notify(tx: Tx, user_id: UUID, template: str, payload: dict[str, Any], *, dedupe_key: str) -> UUID | None:
    """One e-mail to the member's current address (``None`` if this event was already enqueued)."""
    if template not in TEMPLATES:
        raise ValueError(f"unknown wallet template {template!r}")
    row = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (user_id,)).fetchone()
    if row is None or row[0] is None:
        return None  # an erased account has no address (deletion, M1.9)
    body = {"to": str(row[0]), "locale": str(row[1] or "en"), **payload}
    return outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template=template, payload=body,
                          dedupe_key=f"wallet:{dedupe_key}")  # fmt: skip


def withdrawal(tx: Tx, w: Any, template: str, **extra: str) -> UUID | None:
    """A withdrawal notice (requested, approved, final, rejected) of ``w`` (a ``Withdrawal``)."""
    payload = {
        "withdrawal_id": str(w.id),
        "amount": str(w.gross),
        "amount_display": yap(w.gross),
        "net_amount": str(w.net),
        "net_display": yap(w.net),
        "address_short": short_address(w.address),
        **extra,
    }
    return notify(tx, w.user_id, template, payload, dedupe_key=f"withdrawal:{w.id}:{template}")
