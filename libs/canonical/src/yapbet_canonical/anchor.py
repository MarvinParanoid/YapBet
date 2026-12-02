"""Anchor memo version 1 and anchor periods (canonical formats §5.12)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .errors import ErrorCode, fail

MEMO_PREFIX = b"YB"
MEMO_VERSION_1 = 0x01
MEMO_V1_LENGTH = 43
MAX_MEMO_BYTES = 128
"""YapChain ``max_memo_bytes`` (testnet-2, YapChain S5)."""
UINT_MAX = 2**63 - 1
PERIOD_SECONDS = 86_400
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


@dataclass(frozen=True, slots=True)
class AnchorMemo:
    """A decoded version-1 anchor memo."""

    version: int
    period: int
    root: bytes


def encode_anchor_memo(period: int, root: bytes) -> bytes:
    """``"YB" || 0x01 || u64be(period) || root`` = 43 bytes."""
    if not 0 <= period <= UINT_MAX:
        raise ValueError("period out of range")
    if len(root) != 32:
        raise ValueError("root must be 32 bytes")
    return MEMO_PREFIX + bytes([MEMO_VERSION_1]) + period.to_bytes(8, "big") + root


def decode_anchor_memo(memo: bytes) -> AnchorMemo:
    """Decode an anchor memo; every deviation of §5.12 raises ``E_ANCHOR_MEMO``.

    Checked in this order: longer than ``max_memo_bytes``; shorter than 3 bytes or prefix other than ``"YB"``;
    version other than 1; a version-1 memo of a length other than 43; a period above 2^63 - 1.
    """
    if len(memo) > MAX_MEMO_BYTES:
        raise fail(ErrorCode.E_ANCHOR_MEMO, f"{len(memo)} bytes > max_memo_bytes")
    if len(memo) < 3 or memo[:2] != MEMO_PREFIX:
        raise fail(ErrorCode.E_ANCHOR_MEMO, "not an anchor memo")
    if memo[2] != MEMO_VERSION_1:
        raise fail(ErrorCode.E_ANCHOR_MEMO, f"unsupported version {memo[2]}")
    if len(memo) != MEMO_V1_LENGTH:
        raise fail(ErrorCode.E_ANCHOR_MEMO, "version 1 memo must be 43 bytes")
    period = int.from_bytes(memo[3:11], "big")
    if period > UINT_MAX:
        raise fail(ErrorCode.E_ANCHOR_MEMO, "period out of range")
    return AnchorMemo(version=1, period=period, root=bytes(memo[11:43]))


def period_end(period: int) -> str:
    """End of UTC-day period ``p``: the timestamp ``(p + 1) * 86 400 s`` after the Unix epoch.

    A period whose end is not representable as a four-digit-year timestamp raises ``E_BAD_VALUE``.
    """
    try:
        t = _EPOCH + timedelta(seconds=(period + 1) * PERIOD_SECONDS)
    except OverflowError:
        raise fail(ErrorCode.E_BAD_VALUE, "period out of range") from None
    return t.strftime(TIMESTAMP_FORMAT)


def period_of(timestamp: datetime) -> int:
    """UTC day number of an aware datetime (the period it falls in)."""
    return int((timestamp - _EPOCH).total_seconds()) // PERIOD_SECONDS
