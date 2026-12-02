"""Error codes of canonical formats §12 and the machine-checkable result wrapper.

Every check in this library fails by raising :class:`VerificationError`, whose ``code`` is exactly one
:class:`ErrorCode`. Procedures run their checks in the order of canonical formats §10 and stop at the first
failure, so the code is deterministic and comparable with the reference verifiers and the test vectors.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class ErrorCode(StrEnum):
    """The error codes of canonical formats §12 (the value is the code string itself)."""

    E_JSON_SYNTAX = "E_JSON_SYNTAX"
    E_DUPLICATE_KEY = "E_DUPLICATE_KEY"
    E_JSON_NUMBER = "E_JSON_NUMBER"
    E_INVALID_UNICODE = "E_INVALID_UNICODE"
    E_NOT_NFC = "E_NOT_NFC"
    E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"
    E_UNKNOWN_FIELD = "E_UNKNOWN_FIELD"
    E_MISSING_FIELD = "E_MISSING_FIELD"
    E_BAD_VALUE = "E_BAD_VALUE"
    E_UNKNOWN_KEY = "E_UNKNOWN_KEY"
    E_SIGNATURE_INVALID = "E_SIGNATURE_INVALID"
    E_KEY_NOT_ACTIVE = "E_KEY_NOT_ACTIVE"
    E_KEY_ROTATED_OUT = "E_KEY_ROTATED_OUT"
    E_KEY_COMPROMISED = "E_KEY_COMPROMISED"
    E_ROTATION_INVALID = "E_ROTATION_INVALID"
    E_KEYSET_MISMATCH = "E_KEYSET_MISMATCH"
    E_CONTEXT_MISMATCH = "E_CONTEXT_MISMATCH"
    E_HASH_MISMATCH = "E_HASH_MISMATCH"
    E_CHAIN_INDEX = "E_CHAIN_INDEX"
    E_CHAIN_LINK = "E_CHAIN_LINK"
    E_TIME_ORDER = "E_TIME_ORDER"
    E_HEAD_MISMATCH = "E_HEAD_MISMATCH"
    E_EQUIVOCATION = "E_EQUIVOCATION"
    E_MERKLE_PROOF_INVALID = "E_MERKLE_PROOF_INVALID"
    E_PROOF_MISSING = "E_PROOF_MISSING"
    E_RECEIPT_NOT_IN_LOG = "E_RECEIPT_NOT_IN_LOG"
    E_CHECKPOINT_MISMATCH = "E_CHECKPOINT_MISMATCH"
    E_SETTLEMENT_MISMATCH = "E_SETTLEMENT_MISMATCH"
    E_DOCUMENT_MISSING = "E_DOCUMENT_MISSING"
    E_PADDING_INVALID = "E_PADDING_INVALID"
    E_ROOT_MISMATCH = "E_ROOT_MISMATCH"
    E_ANCHOR_MEMO = "E_ANCHOR_MEMO"
    E_CHAIN_MISMATCH = "E_CHAIN_MISMATCH"
    E_NOT_CANONICAL = "E_NOT_CANONICAL"


class VerificationError(Exception):
    """A check failed. ``code`` is the §12 code; ``detail`` is a human-readable location or reason."""

    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        super().__init__(f"{code.value}: {detail}" if detail else code.value)
        self.code = code
        self.detail = detail


def fail(code: ErrorCode, detail: str = "") -> VerificationError:
    """Build a :class:`VerificationError` (``raise fail(...)`` keeps call sites short)."""
    return VerificationError(code, detail)


@dataclass(frozen=True, slots=True)
class Outcome[T]:
    """Result of :func:`run_check`: either ``ok`` with ``value``, or a failure with ``code`` and ``detail``."""

    ok: bool
    value: T | None = None
    code: ErrorCode | None = None
    detail: str = ""

    @property
    def result(self) -> str:
        """``"OK"`` or the error code string, exactly as in ``expected.result`` of the test vectors."""
        return "OK" if self.ok else str(self.code)


def run_check[**P, T](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> Outcome[T]:
    """Run a verification function and turn a :class:`VerificationError` into a failed :class:`Outcome`."""
    try:
        return Outcome(ok=True, value=fn(*args, **kwargs))
    except VerificationError as e:
        return Outcome(ok=False, code=e.code, detail=e.detail)
