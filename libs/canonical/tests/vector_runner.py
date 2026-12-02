"""Dispatch of the vector cases (docs/spec/vectors/crypto/README.md "Case format") to the library API.

Each adapter maps a case's ``input`` to library calls and returns the outputs in the vector's shape, so that
``expected`` can be compared member by member. Failures surface as the library's ``VerificationError``.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import yapbet_canonical as yc
from yapbet_canonical import verify as v
from yapbet_canonical.records import (
    OBJECTS,
    check_fields,
    check_log_item,
    check_record,
    check_value,
    require_address,
    validate_record,
)

OPERATOR_ID = "yapbet-test"
"""The deployment of the vectors (``keys.json`` ``context.operator_id``); log, key-set and export checks need it."""

type Case = dict[str, Any]
type Output = dict[str, Any]


def _load(inp: Case, obj_key: str, text_key: str) -> Any:
    if text_key in inp:
        return yc.parse_json(inp[text_key])
    return inp[obj_key]


def _timeline(inp: Case) -> yc.KeyTimeline:
    return yc.KeyTimeline.from_trust(inp["trust"])


def _str_or_none(x: int | None) -> str | None:
    return None if x is None else str(x)


def op_canonicalize(inp: Case) -> Output:
    c = yc.canonicalize(_load(inp, "value", "text"))
    return {"canonical": c.decode("utf-8"), "sha256": yc.sha256(c).hex()}


def op_tagged_hash(inp: Case) -> Output:
    return {"hash": yc.tagged_hash(inp["tag"], bytes.fromhex(inp["msg_hex"])).hex()}


def op_record_hash(inp: Case) -> Output:
    rec = validate_record(_load(inp, "record", "record_text"), inp["schema"])
    return {
        "tag": yc.tag_for_schema(inp["schema"]),
        "canonical": yc.canonicalize(rec).decode("utf-8"),
        "hash": yc.record_hash(rec).hex(),
    }


def op_derive_ids(inp: Case) -> Output:
    k = bytes.fromhex(inp["k_member_hex_TEST_ONLY"])
    return {
        "cmid": yc.derive_cmid(k, inp["community_id"], inp["user_id"]),
        "pmid": yc.derive_pmid(k, inp["market_id"], inp["user_id"]),
        "account": yc.derive_account(k, inp["user_id"]),
    }


def op_key_id(inp: Case) -> Output:
    return {"key_id": yc.key_id(bytes.fromhex(inp["public_key"]))}


def op_signed_bytes(inp: Case) -> Output:
    return {"signed_bytes_hex": yc.signed_bytes(inp["key_id"], bytes.fromhex(inp["record_hash"])).hex()}


def op_parse_address(inp: Case) -> Output:
    yc.check_profile(inp)
    return {"account_id": require_address(inp["address"]).hex()}


def op_verify_receipt(inp: Case) -> Output:
    env = _load(inp, "envelope", "envelope_text")
    exp = inp["expect"]
    r = v.verify_receipt(
        env,
        _timeline(inp),
        community_id=exp["community_id"],
        item_id=exp["item_id"],
        recipient=exp.get("recipient"),
    )
    return {"record_hash": r.record_hash}


def op_verify_log(inp: Case) -> Output:
    entries = _load(inp, "entries", "entries_text")
    tl = _timeline(inp)
    check_fields(inp["start"], OBJECTS["start"], "$.start")
    r = v.verify_log(
        entries,
        inp["heads"],
        tl,
        community_id=inp["community_id"],
        operator_id=OPERATOR_ID,
        start_index=int(inp["start"]["index"]),
        start_prev_hash=inp["start"]["prev_hash"],
    )
    return {"verified_to": _str_or_none(r.verified_to), "last_entry_hash": r.last_entry_hash}


def op_compare_heads(inp: Case) -> Output:
    return {"comparable": v.compare_heads(inp["a"], inp["b"], _timeline(inp)).comparable}


def op_merkle_root(inp: Case) -> Output:
    r = v.merkle_root_of_items(inp["items"])
    return {"item_hashes": list(r.item_hashes), "root": r.root}


def op_verify_inclusion(inp: Case) -> Output:
    exp = inp["expect"]
    ctx = v.InclusionContext(
        tree=exp["tree"],
        community_id=exp["community_id"],
        market_id=exp["market_id"],
        tree_size=None if exp.get("tree_size") is None else int(exp["tree_size"]),
        visibility=exp.get("visibility"),
    )
    return {"item_hash": v.verify_inclusion(inp["proof"], inp["root"], ctx).item_hash}


def op_verify_padded_tree(inp: Case) -> Output:
    yc.check_profile(inp)
    check_value(inp["tree"], "e:ptree", "$.tree")
    check_value(inp["pad_salt_hex_TEST_ONLY"], "h", "$.pad_salt_hex_TEST_ONLY")
    check_fields(inp["claimed"], {"tree_size": "u", "root": "h"}, "$.claimed")
    r = v.verify_padded_tree(
        inp["tree"],
        inp["items"],
        inp["pad_salt_hex_TEST_ONLY"],
        inp["claimed"]["tree_size"],
        inp["claimed"]["root"],
    )
    return {"tree_size": str(r.tree_size), "root": r.root, "item_hashes": list(r.item_hashes)}


def op_verify_settlement(inp: Case) -> Output:
    r = v.verify_settlement(
        rules=inp["rules"],
        leaves=inp["leaves"],
        checkpoint=inp["checkpoint"],
        resolution=inp["resolution"],
        settlement=inp["settlement"],
        lines=inp["lines"],
    )
    return {"output_root": r.output_root, "kind": r.kind}


def op_verify_key_chain(inp: Case) -> Output:
    tl = v.verify_key_chain(inp["trust"])
    return {
        "keys": [
            {
                "key_id": k.key_id,
                "activated_at": k.activated_at,
                "retired_at": k.retired_at,
                "distrust_from": k.compromised_since,
            }
            for k in tl.keys
        ]
    }


def op_verify_key_set(inp: Case) -> Output:
    r = v.verify_key_set(inp["envelope"], _timeline(inp), operator_id=OPERATOR_ID)
    return {"active_key_id": r.active_key_id}


def op_verify_export(inp: Case) -> Output:
    bundle = _load(inp, "bundle", "bundle_text")
    r = v.verify_export(bundle, _timeline(inp), operator_id=OPERATOR_ID)
    return {
        "verified_to": str(r.verified_to),
        "receipts": str(r.receipts),
        "settlements_recomputed": str(r.settlements_recomputed),
    }


def op_encode_anchor_memo(inp: Case) -> Output:
    yc.check_profile(inp)
    check_value(inp["period"], "u", "$.period")
    check_value(inp["root"], "h", "$.root")
    m = yc.encode_anchor_memo(int(inp["period"]), bytes.fromhex(inp["root"]))
    return {"memo": m.hex(), "length": str(len(m))}


def op_decode_anchor_memo(inp: Case) -> Output:
    yc.check_profile(inp)
    check_value(inp["memo"], "hexb", "$.memo")
    m = yc.decode_anchor_memo(bytes.fromhex(inp["memo"]))
    return {"version": str(m.version), "period": str(m.period), "root": m.root.hex()}


def op_verify_anchor(inp: Case) -> Output:
    exp = inp["expect"]
    ctx = v.AnchorContext(
        operator_id=exp["operator_id"],
        chain_id=exp["chain_id"],
        anchor_address=exp["anchor_address"],
        community_id=exp["community_id"],
    )
    r = v.verify_anchor(inp["proof"], _timeline(inp), ctx, chain_tx=inp["chain_tx"], held_head=inp["held_head"])
    return {
        "period": str(r.period),
        "root": r.root,
        "on_chain": r.on_chain,
        "anchored_index": _str_or_none(r.anchored_index),
    }


def op_compare_anchors(inp: Case) -> Output:
    return {"comparable": v.compare_anchors(inp["a"], inp["b"], _timeline(inp)).comparable}


def op_scan_anchors(inp: Case) -> Output:
    r = v.scan_anchors(
        inp["txs"],
        chain_id=inp["chain_id"],
        anchor_address=inp["anchor_address"],
        from_period=int(inp["from_period"]),
        to_period=int(inp["to_period"]),
    )
    return {
        "anchored": [{"period": str(a.period), "root": a.root, "tx_ids": list(a.tx_ids)} for a in r.anchored],
        "gaps": [str(g) for g in r.gaps],
    }


def op_verify_reserve_report(inp: Case) -> Output:
    exp = inp["expect"]
    r = v.verify_reserve_report(
        inp["envelope"], _timeline(inp), operator_id=exp["operator_id"], chain_id=exp["chain_id"]
    )
    return {
        "reserve_total": r.reserve_total,
        "liabilities_total": r.liabilities_total,
        "operator_equity": r.operator_equity,
        "balances_tree_size": str(r.balances_tree_size),
    }


def op_verify_balance_statement(inp: Case) -> Output:
    st = _load(inp, "statement", "statement_text")
    exp = inp["expect"]
    r = v.verify_balance_statement(
        st, _timeline(inp), operator_id=exp["operator_id"], chain_id=exp["chain_id"], account=exp["account"]
    )
    return {"total": r.total, "item_hash": r.item_hash}


def op_verify_addresses(inp: Case) -> Output:
    exp = inp["expect"]
    r = v.verify_addresses(
        inp["envelope"],
        _timeline(inp),
        operator_id=exp["operator_id"],
        chain_id=exp["chain_id"],
        genesis_hash=exp["genesis_hash"],
        previous=inp["previous"],
    )
    return {
        "anchor_address": r.anchor_address,
        "hot": list(r.hot),
        "cold": list(r.cold),
        "record_hash": r.record_hash,
    }


def op_verify_account_receipt(inp: Case) -> Output:
    env = _load(inp, "envelope", "envelope_text")
    exp = inp["expect"]
    r = v.verify_account_receipt(
        inp["schema"],
        env,
        _timeline(inp),
        operator_id=exp["operator_id"],
        chain_id=exp["chain_id"],
        account=exp["account"],
        chain_tx=inp["chain_tx"],
    )
    return {"record_hash": r.record_hash}


def _settlement_commitment_sources(kind: str, inp: Case) -> None:
    """Optional provenance of the two inputs (§5.6a C3/C4; §5.8a terms and the CHALLENGE_OUTCOME_PROPOSED item)."""
    src = inp["sources"]
    a, b = inp["first_hash"], inp["second_hash"]
    if kind == "MARKET":
        c3 = check_record(src["checkpoint"], "yapbet.prediction-set/1", "$.sources.checkpoint")
        c4 = check_record(src["resolution"], "yapbet.resolution/1", "$.sources.resolution")
        if yc.record_hash(c3).hex() != a or yc.record_hash(c4).hex() != b or c4["checkpoint_hash"] != a:
            raise yc.VerificationError(yc.ErrorCode.E_HASH_MISMATCH, "sources")
        if c4["market_id"] != c3["market_id"]:
            raise yc.VerificationError(yc.ErrorCode.E_CONTEXT_MISMATCH, "C3/C4 market")
        return
    terms = check_record(src["terms"], "yapbet.challenge-terms/1", "$.sources.terms")
    item = check_log_item(src["outcome_entry"], "$.sources.outcome_entry")
    entry, payload = item["entry"], item["payload"]
    if entry["type"] != "CHALLENGE_OUTCOME_PROPOSED" or payload is None:
        raise yc.VerificationError(yc.ErrorCode.E_CONTEXT_MISMATCH, "deciding entry type")
    if yc.payload_hash(payload).hex() != entry["payload_hash"]:
        raise yc.VerificationError(yc.ErrorCode.E_HASH_MISMATCH, "outcome payload")
    if payload["challenge_id"] != terms["challenge_id"] or entry["community_id"] != terms["community_id"]:
        raise yc.VerificationError(yc.ErrorCode.E_CONTEXT_MISMATCH, "challenge")
    if yc.record_hash(terms).hex() != a or yc.entry_hash(entry) != b:
        raise yc.VerificationError(yc.ErrorCode.E_HASH_MISMATCH, "sources")


def op_verify_settlement_commitment(inp: Case) -> Output:
    kind = inp["kind"]
    if kind in ("MARKET", "CHALLENGE") and inp.get("sources") is not None:
        # order of the reference verifiers: input format, then sources, then the commitment itself
        for k in ("first_hash", "second_hash", "commitment"):
            check_value(inp[k], "h", f"$.{k}")
        _settlement_commitment_sources(kind, inp)
    got = yc.verify_settlement_commitment(kind, inp["first_hash"], inp["second_hash"], inp["commitment"])
    return {"commitment": got.hex()}


OPS: dict[str, Callable[[Case], Output]] = {
    "canonicalize": op_canonicalize,
    "tagged_hash": op_tagged_hash,
    "record_hash": op_record_hash,
    "derive_ids": op_derive_ids,
    "key_id": op_key_id,
    "signed_bytes": op_signed_bytes,
    "parse_address": op_parse_address,
    "verify_receipt": op_verify_receipt,
    "verify_log": op_verify_log,
    "compare_heads": op_compare_heads,
    "merkle_root": op_merkle_root,
    "verify_inclusion": op_verify_inclusion,
    "verify_padded_tree": op_verify_padded_tree,
    "verify_settlement": op_verify_settlement,
    "verify_key_chain": op_verify_key_chain,
    "verify_key_set": op_verify_key_set,
    "verify_export": op_verify_export,
    "encode_anchor_memo": op_encode_anchor_memo,
    "decode_anchor_memo": op_decode_anchor_memo,
    "verify_anchor": op_verify_anchor,
    "compare_anchors": op_compare_anchors,
    "scan_anchors": op_scan_anchors,
    "verify_reserve_report": op_verify_reserve_report,
    "verify_balance_statement": op_verify_balance_statement,
    "verify_addresses": op_verify_addresses,
    "verify_account_receipt": op_verify_account_receipt,
    "verify_settlement_commitment": op_verify_settlement_commitment,
}
NEEDS_TRUST = frozenset(
    {
        "verify_receipt",
        "verify_log",
        "compare_heads",
        "verify_key_chain",
        "verify_key_set",
        "verify_export",
        "verify_anchor",
        "compare_anchors",
        "verify_reserve_report",
        "verify_balance_statement",
        "verify_addresses",
        "verify_account_receipt",
    }
)


def run_case(case: Case, context: dict[str, Any]) -> tuple[yc.Outcome[Output], str | None]:
    """Run one case. Returns the outcome and a mismatch description (``None`` if the case passes exactly)."""
    inp = copy.deepcopy(case["input"])
    if "trust" not in inp and case["op"] in NEEDS_TRUST and context.get("trust") is not None:
        inp["trust"] = context["trust"]
    outcome = yc.run_check(OPS[case["op"]], inp)
    expected = case["expected"]
    if outcome.result != expected["result"]:
        return outcome, f"{case['id']}: expected {expected['result']}, got {outcome.result} ({outcome.detail})"
    out = outcome.value or {}
    for k, want in expected.items():
        if k != "result" and out.get(k) != want:
            return outcome, f"{case['id']}: {k} expected {want!r}, got {out.get(k)!r}"
    return outcome, None
