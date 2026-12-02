"""Verification procedures (a)-(j) of canonical formats §10.

Every procedure takes parsed JSON values (use :func:`yapbet_canonical.encoding.parse_json` on received text
first), runs the profile checks, the structure checks and then its own steps in the order of §10, and either
returns a typed result or raises :class:`yapbet_canonical.errors.VerificationError` with the first failing
§12 code. :func:`yapbet_canonical.errors.run_check` turns that into an :class:`~yapbet_canonical.errors.Outcome`.
"""

from __future__ import annotations

from ..keys import KeySetVerification, verify_key_chain, verify_key_set
from .accounts import (
    AccountReceiptVerification,
    AddressesVerification,
    BalanceStatementVerification,
    ReserveReportVerification,
    verify_account_receipt,
    verify_addresses,
    verify_balance_statement,
    verify_reserve_report,
)
from .anchors import (
    AnchorComparison,
    AnchorContext,
    AnchoredPeriod,
    AnchorScan,
    AnchorVerification,
    compare_anchors,
    scan_anchors,
    verify_anchor,
)
from .export import ExportVerification, check_export_order, verify_export
from .log import HeadComparison, LogVerification, compare_heads, verify_log
from .receipt import ReceiptVerification, verify_receipt
from .settlement import SettlementVerification, verify_settlement
from .trees import (
    InclusionContext,
    InclusionVerification,
    MerkleRootResult,
    PaddedTreeVerification,
    merkle_root_of_items,
    verify_inclusion,
    verify_padded_tree,
)

__all__ = [
    "AccountReceiptVerification",
    "AddressesVerification",
    "AnchorComparison",
    "AnchorContext",
    "AnchorScan",
    "AnchorVerification",
    "AnchoredPeriod",
    "BalanceStatementVerification",
    "ExportVerification",
    "HeadComparison",
    "InclusionContext",
    "InclusionVerification",
    "KeySetVerification",
    "LogVerification",
    "MerkleRootResult",
    "PaddedTreeVerification",
    "ReceiptVerification",
    "ReserveReportVerification",
    "SettlementVerification",
    "check_export_order",
    "compare_anchors",
    "compare_heads",
    "merkle_root_of_items",
    "scan_anchors",
    "verify_account_receipt",
    "verify_addresses",
    "verify_anchor",
    "verify_balance_statement",
    "verify_export",
    "verify_inclusion",
    "verify_key_chain",
    "verify_key_set",
    "verify_log",
    "verify_padded_tree",
    "verify_receipt",
    "verify_reserve_report",
    "verify_settlement",
]
