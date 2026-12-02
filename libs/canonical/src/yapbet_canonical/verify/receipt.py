"""Procedure (a): a receipt (canonical formats §10.1, steps 1-6; step 7 needs the log, see export)."""

from __future__ import annotations

from dataclasses import dataclass

from ..encoding import Record, check_profile
from ..errors import ErrorCode, fail
from ..hashing import record_hash
from ..keys import KeyTimeline
from ..records import check_envelope


@dataclass(frozen=True, slots=True)
class ReceiptVerification:
    """A verified receipt: its record hash (hex) and the record itself."""

    record_hash: str
    record: Record


def receipt_core(
    envelope: object, timeline: KeyTimeline, community_id: str, item_id: str, recipient: str | None
) -> ReceiptVerification:
    """Steps 1-6 of §10.1 on a profile-checked envelope."""
    env = check_envelope(envelope, "yapbet.receipt/1")
    rec: Record = env["record"]
    timeline.verify_signed(env, rec["issued_at"])
    if rec["leaf"] is not None:
        lf = rec["leaf"]
        if record_hash(lf).hex() != rec["leaf_hash"]:
            raise fail(ErrorCode.E_HASH_MISMATCH, "leaf_hash")
        if lf["community_id"] != rec["community_id"] or lf["market_id"] != rec["item_id"]:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, "leaf binding")
        if lf["schema"] == "yapbet.vote/1":
            if lf["cast_at"] != rec["issued_at"] or lf["voter"] != rec["recipient"] or rec["log_entry"] is not None:
                raise fail(ErrorCode.E_BAD_VALUE, "vote receipt")
        elif lf["kind"] != rec["kind"] or lf["accepted_at"] != rec["issued_at"]:
            raise fail(ErrorCode.E_BAD_VALUE, "leaf kind/time")
        elif lf["visibility"] == "OPEN":
            if rec["log_entry"] is None or rec["head"] != rec["log_entry"] or lf["participant"] != rec["recipient"]:
                raise fail(ErrorCode.E_BAD_VALUE, "open receipt")
        elif rec["log_entry"] is not None:
            raise fail(ErrorCode.E_BAD_VALUE, "names-hidden receipt has no log entry")
    if rec["community_id"] != community_id or rec["item_id"] != item_id:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "expected context")
    if recipient is not None and rec["recipient"] != recipient:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "recipient")
    return ReceiptVerification(record_hash=record_hash(rec).hex(), record=rec)


def verify_receipt(
    envelope: object,
    timeline: KeyTimeline,
    *,
    community_id: str,
    item_id: str,
    recipient: str | None = None,
) -> ReceiptVerification:
    """Verify a receipt envelope against the expected community, item (and recipient) and the key timeline.

    Order (§10.1): profile; structure incl. kind rules; ``E_UNKNOWN_KEY``; ``E_SIGNATURE_INVALID``; key validity
    at ``issued_at``; leaf hash, binding, kind/time and Open/names-hidden rules; expected context.
    """
    check_profile(envelope)
    return receipt_core(envelope, timeline, community_id, item_id, recipient)
