"""Procedures (h), (i), (j): reserve reports and balance statements, account receipts, address publications
(canonical formats §10.9-§10.11)."""

from __future__ import annotations

from dataclasses import dataclass

from ..encoding import Record, check_profile
from ..errors import ErrorCode, fail
from ..hashing import record_hash
from ..keys import KeyTimeline
from ..merkle import verify_inclusion_path
from ..records import ACCOUNT_RECEIPT_SCHEMAS, check_chain_tx, check_envelope, check_record


# --------------------------------------------------------------------------------------------------------------
# (h) reserve report and balance statement
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ReserveReportVerification:
    """Figures of a verified report (decimal strings as signed; ``operator_equity`` may be negative)."""

    reserve_total: str
    liabilities_total: str
    operator_equity: str
    balances_tree_size: int
    record_hash: str
    record: Record


def _report_core(env: object, timeline: KeyTimeline, operator_id: str, chain_id: str, path: str) -> Record:
    e = check_envelope(env, "yapbet.reserve-report/1", path)
    r: Record = e["record"]
    timeline.verify_signed(e, r["signed_at"])
    if r["operator_id"] != operator_id or r["chain_id"] != chain_id:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "operator or chain")
    return r


def verify_reserve_report(
    envelope: object, timeline: KeyTimeline, *, operator_id: str, chain_id: str
) -> ReserveReportVerification:
    """§10.9 step 1: structure (identity, sorted reserves, padded size), signature, key validity, context.

    A valid report is a signed consistency claim, **not a proof of solvency** (§5.13).
    """
    check_profile(envelope)
    r = _report_core(envelope, timeline, operator_id, chain_id, "$.envelope")
    return ReserveReportVerification(
        reserve_total=r["reserve_total"],
        liabilities_total=r["liabilities_total"],
        operator_equity=r["operator_equity"],
        balances_tree_size=int(r["balances_tree_size"]),
        record_hash=record_hash(r).hex(),
        record=r,
    )


@dataclass(frozen=True, slots=True)
class BalanceStatementVerification:
    """The member's verified line total and its item hash (hex)."""

    total: str
    item_hash: str
    line: Record


def verify_balance_statement(
    statement: object, timeline: KeyTimeline, *, operator_id: str, chain_id: str, account: str
) -> BalanceStatementVerification:
    """§10.9 steps 1-2: the report, then the member's own line and its inclusion under ``balances_root``."""
    check_profile(statement)
    st = check_record(statement, "yapbet.balance-statement/1", "$.statement")
    r = _report_core(st["report"], timeline, operator_id, chain_id, "$.report")
    ln: Record = st["line"]
    if ln["operator_id"] != r["operator_id"] or ln["period"] != r["period"]:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "line of another report")
    if ln["account"] != account:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "line of another member")
    if st["tree_size"] != r["balances_tree_size"]:
        raise fail(ErrorCode.E_PADDING_INVALID, "tree_size differs from the committed padded size")
    ih = record_hash(ln)
    if not verify_inclusion_path(
        int(st["leaf_index"]),
        int(st["tree_size"]),
        ih,
        [bytes.fromhex(x) for x in st["path"]],
        bytes.fromhex(r["balances_root"]),
    ):
        raise fail(ErrorCode.E_MERKLE_PROOF_INVALID, "balance line")
    return BalanceStatementVerification(total=ln["total"], item_hash=ih.hex(), line=ln)


# --------------------------------------------------------------------------------------------------------------
# (i) account receipt
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AccountReceiptVerification:
    """A verified account receipt: record hash (hex), record, and whether a transaction was compared."""

    record_hash: str
    record: Record
    on_chain: bool


def verify_account_receipt(
    schema: str,
    envelope: object,
    timeline: KeyTimeline,
    *,
    operator_id: str,
    chain_id: str,
    account: str,
    chain_tx: object | None = None,
) -> AccountReceiptVerification:
    """§10.10: a deposit, grant or withdrawal receipt of the expected type (``schema``), optionally against the
    YapChain transfer it names as observed on a trusted node."""
    check_profile(envelope)
    check_profile(chain_tx)
    if schema not in ACCOUNT_RECEIPT_SCHEMAS:
        raise fail(ErrorCode.E_SCHEMA_MISMATCH, schema)
    env = check_envelope(envelope, schema)
    rec: Record = env["record"]
    timeline.verify_signed(env, rec["issued_at"])
    if rec["operator_id"] != operator_id or rec["chain_id"] != chain_id or rec["account"] != account:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "operator, chain or account")
    if chain_tx is not None:
        tx = check_chain_tx(chain_tx)
        if tx["chain_id"] != rec["chain_id"]:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, "transaction on another chain")
        if rec["schema"] == "yapbet.deposit-receipt/1":
            want = (
                rec["tx_id"],
                rec["height"],
                rec["block_time"],
                "TRANSFER",
                rec["sender"],
                rec["reserve_address"],
                rec["amount"],
                tx["fee"],
            )
        elif rec["schema"] == "yapbet.withdrawal-receipt/1" and rec["stage"] == "FINAL":
            want = (
                rec["tx_id"],
                rec["height"],
                rec["block_time"],
                "TRANSFER",
                rec["from_address"],
                rec["to_address"],
                rec["net"],
                rec["fee"],
            )
        else:
            raise fail(ErrorCode.E_CHAIN_MISMATCH, "no chain transaction belongs to this receipt")
        got = tuple(tx[k] for k in ("tx_id", "height", "block_time", "type", "sender", "to", "amount", "fee"))
        if rec["schema"] == "yapbet.withdrawal-receipt/1" and tx["memo"] != "":
            raise fail(ErrorCode.E_CHAIN_MISMATCH, "YapBet-signed transfers carry an empty memo")
        if got != want or tx["code"] != "0":
            raise fail(ErrorCode.E_CHAIN_MISMATCH, "transaction differs from the receipt")
    return AccountReceiptVerification(record_hash=record_hash(rec).hex(), record=rec, on_chain=chain_tx is not None)


# --------------------------------------------------------------------------------------------------------------
# (j) address publication
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AddressesVerification:
    """The published addresses by role, and the publication's record hash (hex)."""

    anchor_address: str
    hot: tuple[str, ...]
    cold: tuple[str, ...]
    record_hash: str
    record: Record


def verify_addresses(
    envelope: object,
    timeline: KeyTimeline,
    *,
    operator_id: str,
    chain_id: str,
    genesis_hash: str,
    previous: object | None = None,
) -> AddressesVerification:
    """§10.11: a publication, optionally against the previous publication the verifier holds.

    Without ``previous`` the publication must be the first (``prev_publication_hash`` null, ``E_CHAIN_LINK``).
    """
    check_profile(envelope)
    check_profile(previous)
    env = check_envelope(envelope, "yapbet.addresses/1", "$.envelope")
    r: Record = env["record"]
    timeline.verify_signed(env, r["valid_from"])
    if r["operator_id"] != operator_id or r["chain_id"] != chain_id or r["genesis_hash"] != genesis_hash:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "operator, chain or genesis")
    if previous is None:
        if r["prev_publication_hash"] is not None:
            raise fail(ErrorCode.E_CHAIN_LINK, "previous publication missing")
    else:
        prev = check_envelope(previous, "yapbet.addresses/1", "$.previous")
        q: Record = prev["record"]
        timeline.verify_signed(prev, q["valid_from"])
        if any(q[k] != r[k] for k in ("operator_id", "chain_id", "genesis_hash")):
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, "previous publication of another deployment")
        if r["prev_publication_hash"] != record_hash(q).hex() or r["valid_from"] <= q["valid_from"]:
            raise fail(ErrorCode.E_CHAIN_LINK, "publication chain")
    by: dict[str, list[str]] = {}
    for a in r["addresses"]:
        by.setdefault(a["role"], []).append(a["address"])
    return AddressesVerification(
        anchor_address=by["ANCHOR"][0],
        hot=tuple(by["HOT"]),
        cold=tuple(by.get("COLD", [])),
        record_hash=record_hash(r).hex(),
        record=r,
    )
