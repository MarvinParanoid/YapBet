"""Posting and obligation keys (accounting §4.3, state machines §9.2). One effect has exactly one key.

``{yap_tx_id}`` is the lower-case hex of the 32-byte YapChain transaction id; UUIDs are lower-case canonical text.
Use these builders; never format keys by hand. Shared file (contract §12).
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from yapbet.ledger.contracts import ObligationKind


def tx_hex(yap_tx_id: bytes) -> str:
    if len(yap_tx_id) != 32:
        raise ValueError("a yap_tx_id is 32 bytes")
    return yap_tx_id.hex()


def deposit_arrival(yap_tx_id: bytes) -> str:
    """DEPOSIT_CREDIT (arrival), DEPOSIT_SUSPENSE, GRANT_BUDGET_FUNDING, OPERATOR_FUNDING."""
    return f"deposit:{tx_hex(yap_tx_id)}"


def deposit_attribution(yap_tx_id: bytes) -> str:
    """DEPOSIT_CREDIT of a suspense deposit attributed by staff."""
    return f"deposit:{tx_hex(yap_tx_id)}:attribute"


def deposit_return(yap_tx_id: bytes) -> str:
    """DEPOSIT_RETURN posting (at the return obligation's FINAL)."""
    return f"deposit:{tx_hex(yap_tx_id)}:return"


def grant(user_id: UUID) -> str:
    return f"grant:{user_id}"


def stake(prediction_id: UUID) -> str:
    return f"stake:{prediction_id}"


def challenge(challenge_id: UUID, step: str) -> str:
    if step not in ("lock", "accept", "release", "settle"):
        raise ValueError(f"unknown challenge step {step!r}")
    return f"challenge:{challenge_id}:{step}"


def settle_market(market_id: UUID) -> str:
    return f"settle:{market_id}"


def withdrawal(withdrawal_id: UUID, step: str) -> str:
    """WITHDRAWAL_REQUEST (request), FEE_WAIVER (fee-waiver), WITHDRAWAL_FINAL (final), WITHDRAWAL_REJECT (reject)."""
    if step not in ("request", "fee-waiver", "final", "reject"):
        raise ValueError(f"unknown withdrawal step {step!r}")
    return f"withdrawal:{withdrawal_id}:{step}"


def reserve_loss(yap_tx_id: bytes) -> str:
    return f"loss:{tx_hex(yap_tx_id)}"


def operator_transfer(transfer_id: UUID) -> str:
    return f"operator-transfer:{transfer_id}"


def issuance_funding(issuance_id: UUID) -> str:
    """ISSUANCE_FUNDING (STANDALONE): one internal-currency issuance into the grant budget."""
    return f"issuance:{issuance_id}"


def correction(correction_id: UUID) -> str:
    return f"correction:{correction_id}"


def unclaimed_sweep(user_id: UUID) -> str:
    return f"unclaimed:{user_id}:forfeit"


def unclaimed_claim(claim_id: UUID) -> str:
    return f"unclaimed-claim:{claim_id}"


def obligation(kind: ObligationKind, ref: str) -> str:
    """``obligation:{kind}:{ref}`` (chain_obligation.key). A return or anchor re-created after a cancellation gets a
    new ``ref``. Refs: WITHDRAWAL → withdrawal id; DEPOSIT_RETURN → ``{yap_tx_id hex}:{n}``; ANCHOR → the period
    (``YYYY-MM-DD``, ``:{n}`` after a cancellation); RESERVE_TRANSFER → a fresh UUID. ANCHOR_FEE and
    RESERVE_TRANSFER_FEE postings use the obligation key as their posting key."""
    if not ref:
        raise ValueError("empty ref")
    return f"obligation:{kind.value}:{ref}"


def withdrawal_obligation(withdrawal_id: UUID) -> str:
    return obligation(ObligationKind.WITHDRAWAL, str(withdrawal_id))


def deposit_return_obligation(yap_tx_id: bytes, attempt: int = 1) -> str:
    return obligation(ObligationKind.DEPOSIT_RETURN, f"{tx_hex(yap_tx_id)}:{attempt}")


def anchor_obligation(period: date, attempt: int = 1) -> str:
    return obligation(ObligationKind.ANCHOR, period.isoformat() if attempt == 1 else f"{period.isoformat()}:{attempt}")
