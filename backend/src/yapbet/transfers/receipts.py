"""Account receipts of the wallet flows (stream C; canonical formats §5.11, M1.5 contracts §5.3).

The shared primitive ``yapbet.evidence.account_receipts.issue`` signs and stores a receipt; this module builds the
schema fields of the two wallet receipts from the rows of the balance-changing transaction and calls it **inside that
transaction**, after the domain locks, so the receipt commits with the change or not at all:

* ``yapbet.deposit-receipt/1`` when a deposit becomes ``CREDITED`` — at ingestion (``DEPOSIT_CODE`` or
  ``VERIFIED_ADDRESS``) and at the staff attribution of a suspense deposit (``STAFF``); the deposit code is never
  part of it;
* ``yapbet.withdrawal-receipt/1`` at ``REQUESTED`` (request), ``FINAL`` (finalisation of the executed transfer) and
  ``REJECTED`` (member cancellation, staff rejection, address revocation, completion after a non-execution proof).

Identities (canonical formats §5.11, ``E_BAD_VALUE`` otherwise): ``REQUESTED``: ``gross = net + fee``,
``returned = 0``; ``FINAL``: ``gross = net + fee + returned``; ``REJECTED``: ``gross = net + fee = returned``. A
fee-free final withdrawal (WD-6) charges the member no fee, so its receipts carry ``fee = 0``.

Issuance is idempotent per ``(user, type, source, stage)``: a retried request, a worker re-run or a racing transaction
returns the stored receipt. The signer is the application log-signing key (never a YapChain key).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from yapbet.config import Settings
from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.evidence import account_receipts
from yapbet.evidence.account_receipts import AccountReceipt
from yapbet.evidence.log import format_timestamp
from yapbet.evidence.log_signing import LogSigner

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
ATTRIBUTIONS = frozenset({"DEPOSIT_CODE", "VERIFIED_ADDRESS", "STAFF"})


@dataclass(frozen=True, slots=True)
class ReceiptIssuer:
    """What signing an account receipt needs: the application log-signing key, ``k_member`` and ``operator_id``."""

    signer: LogSigner
    k_member: bytes | None
    operator_id: str

    @classmethod
    def from_settings(cls, settings: Settings, signer: LogSigner | None) -> ReceiptIssuer | None:
        """The issuer of a process (API: ``app.state.log_signer``; worker: the signer it loads for
        ``advance_due``), or ``None`` when no log-signing key is configured (development without secrets)."""
        return None if signer is None else cls(signer, settings.member_id_key, settings.operator_id)

    def issue(self, tx: Tx, *, user_id: UUID, receipt_type: str, source_id: UUID,
              fields: dict[str, Any]) -> AccountReceipt:  # fmt: skip
        return account_receipts.issue(
            tx, self.signer, k_member=self.k_member, operator_id=self.operator_id, user_id=user_id,
            receipt_type=receipt_type, source_id=source_id, fields=fields,
        )  # fmt: skip


def block_time(ms: int) -> str:
    """A consensus block time (ms since the epoch) in the canonical timestamp form (no float rounding)."""
    return format_timestamp(_EPOCH + timedelta(milliseconds=int(ms)))


def deposit_credited(tx: Tx, issuer: ReceiptIssuer | None, deposit_id: UUID, *,
                     attribution: str) -> AccountReceipt | None:  # fmt: skip
    """``yapbet.deposit-receipt/1`` of a ``CREDITED`` member deposit (``None`` without an issuer)."""
    if issuer is None:
        return None
    if attribution not in ATTRIBUTIONS:
        raise InternalError(f"unknown deposit attribution {attribution!r}")
    row = tx.execute(
        """SELECT d.user_id, t.yap_tx_id, t.height, t.block_time_ms, t.sender, t.recipient, t.amount
             FROM deposit d JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id
            WHERE d.id = %s AND d.status = 'CREDITED' AND d.purpose = 'MEMBER'""",
        (deposit_id,),
    ).fetchone()
    if row is None or row[0] is None:
        raise InternalError(f"deposit {deposit_id} is not a credited member deposit")
    fields = {
        "deposit_id": str(deposit_id),
        "tx_id": bytes(row[1]).hex(),
        "height": str(int(row[2])),
        "block_time": block_time(int(row[3])),
        "sender": str(row[4]),
        "reserve_address": str(row[5]),
        "amount": str(int(row[6])),
        "attribution": attribution,
    }
    return issuer.issue(tx, user_id=UUID(str(row[0])), receipt_type="DEPOSIT", source_id=deposit_id, fields=fields)


@dataclass(frozen=True, slots=True)
class WithdrawalFacts:
    """The withdrawal row fields a receipt needs (``transfers.withdrawals.service.Withdrawal`` satisfies it)."""

    id: UUID
    user_id: UUID
    address: str
    gross: int
    fee_reserved: int
    net: int
    fee_waived: bool
    requested_at: datetime


def _facts(w: Any) -> WithdrawalFacts:
    return WithdrawalFacts(w.id, w.user_id, w.address, w.gross, w.fee_reserved, w.net, w.fee_waived, w.requested_at)


def withdrawal_stage(tx: Tx, issuer: ReceiptIssuer | None, withdrawal: Any, stage: str, *,
                     executed: bytes | None = None) -> AccountReceipt | None:  # fmt: skip
    """``yapbet.withdrawal-receipt/1`` for ``stage`` (``REQUESTED``, ``FINAL`` with the executed ``yap_tx_id``,
    ``REJECTED``); ``None`` without an issuer."""
    if issuer is None:
        return None
    w = _facts(withdrawal)
    member_fee = 0 if w.fee_waived else w.fee_reserved
    fields: dict[str, Any] = {
        "withdrawal_id": str(w.id),
        "stage": stage,
        "to_address": w.address,
        "from_address": None,
        "gross": str(w.gross),
        "net": str(w.net),
        "fee": str(member_fee),
        "returned": "0",
        "tx_id": None,
        "height": None,
        "block_time": None,
        "requested_at": format_timestamp(w.requested_at),
    }
    if stage == "REJECTED":
        fields["returned"] = str(w.gross)
    elif stage == "FINAL":
        if executed is None:
            raise InternalError("a FINAL withdrawal receipt names the executed transaction")
        row = tx.execute(
            "SELECT sender, height, block_time_ms, fee FROM chain_tx WHERE yap_tx_id = %s", (executed,)
        ).fetchone()
        if row is None:
            raise InternalError(f"withdrawal {w.id}: the executed transaction is not recorded")
        signed_fee = 0 if w.fee_waived else int(row[3])
        fields |= {
            "from_address": str(row[0]),
            "fee": str(signed_fee),
            "returned": str(w.gross - w.net - signed_fee),
            "tx_id": executed.hex(),
            "height": str(int(row[1])),
            "block_time": block_time(int(row[2])),
        }
    elif stage != "REQUESTED":
        raise InternalError(f"unknown withdrawal receipt stage {stage!r}")
    return issuer.issue(tx, user_id=w.user_id, receipt_type="WITHDRAWAL", source_id=w.id, fields=fields)
