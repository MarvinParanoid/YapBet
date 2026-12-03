"""Independent verification of what the API served, with ``libs/canonical`` only (canonical formats §10).

Used by the M1.3 integrated real-chain scenario (``gateway/tests/integration/test_m13_api_e2e.py``), which runs in
the gateway's environment (no ``yapbet_canonical``) and therefore runs this file as a script with the backend's
interpreter: ``python canonical_verify.py IN.json OUT.json``. It imports nothing from ``yapbet`` (the application):
a member's verifier needs only the published key set, the log, the heads and the records the member holds.

Input (JSON): ``operator_id``, ``community_id``, ``key_set`` (``getVerificationKeys`` data), ``items`` (every log
item of ``listLogEntries``), ``heads`` (signed heads: ``getLatestSignedHead`` and every receipt's head),
``receipts`` (``[{envelope, item_id, recipient}]``), ``rules`` (``{market_id: fields of yapbet.rules/1}`` re-presented
from the stored record and its salt) and ``settlement_rows`` (``{item id: {input_commitment, output_commitment}}``,
the database row, to compare with the recomputed commitments).

Checks: (1) the key set against its root (trust on first use); (2) every receipt — signature, key validity, its leaf
equal to the logged leaf at its index, its head; (3) the whole log against every head (chain, payload hashes,
signatures); (4) per settled market: the rules record hashes to the logged ``rules_hash`` (C1), every leaf names
it, every leaf's inclusion in the checkpoint C3 (RFC 9162 path), the C5 recomputation (``verify_settlement``), and
the settlement row's commitments (§5.6a); (5) per settled challenge: the settlement row's commitments (§5.8a);
(6) M1.6: names-hidden receipts (no log entry, the head that existed) and the member's own inclusion proofs
(``proofs``: ``[{market_id, record, leaf}]``) against the padded C3 of the log; Open C3s over every leaf, forecast
revisions included (CR-B3).
Every check that fails raises; the output lists what was verified.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from yapbet_canonical import (
    KeyTimeline,
    build_record,
    challenge_settlement_input_commitment,
    inclusion_path,
    payload_hash,
    record_hash,
    settlement_input_commitment,
)
from yapbet_canonical.verify import (
    InclusionContext,
    verify_inclusion,
    verify_key_set,
    verify_log,
    verify_receipt,
    verify_settlement,
)


def _by_type(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        out.setdefault(it["entry"]["type"], []).append(it)
    return out


def _markets(inp: dict[str, Any], types: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    cid = inp["community_id"]
    out = []
    for settled in types.get("MARKET_SETTLED", []):
        p = settled["payload"]
        mid = p["settlement"]["market_id"]
        if p["settlement"]["visibility"] != "OPEN":
            continue  # names-hidden markets: members verify their own leaves and lines only (canonical formats §10.3)
        # every C2 leaf of the market — predictions and forecast revisions (M1.6 integration CR-B3) — in seq order
        leaves = sorted(
            (
                it["payload"]["leaf"]
                for kind in ("PREDICTION_ACCEPTED", "FORECAST_REVISED")
                for it in types.get(kind, [])
                if it["payload"]["leaf"]["market_id"] == mid
            ),
            key=lambda lf: int(lf["seq"]),
        )
        closed = [
            it["payload"]["checkpoint"]
            for it in types.get("MARKET_CLOSED", [])
            if it["payload"]["checkpoint"]["market_id"] == mid
        ]
        if p.get("checkpoint") is not None:  # settled without a close (a cancellation in OPEN): C3 travels here
            closed.append(p["checkpoint"])
        assert len(closed) == 1, mid
        checkpoint = closed[0]
        opened = [it["payload"] for it in types["MARKET_OPENED"] if it["payload"]["market_id"] == mid]
        rules = build_record("yapbet.rules/1", **inp["rules"][mid])
        rules_hash = record_hash(rules).hex()
        assert opened[0]["rules_hash"] == rules_hash == checkpoint["rules_hash"], f"C1 of {mid}"
        assert all(lf["rules_hash"] == rules_hash for lf in leaves), f"leaves of {mid} name another rules hash"
        hashes = [record_hash(lf) for lf in leaves]
        ctx = InclusionContext("PREDICTION_SET", cid, mid, tree_size=len(leaves), visibility="OPEN")
        for i, leaf in enumerate(leaves):
            proof = {
                "schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": cid,
                "market_id": mid, "leaf_index": str(i), "tree_size": str(len(leaves)),
                "path": [x.hex() for x in inclusion_path(i, hashes)], "item": leaf,
            }  # fmt: skip
            verify_inclusion(proof, checkpoint["root"], ctx)
        result = verify_settlement(rules=rules, leaves=leaves, checkpoint=checkpoint, resolution=p["resolution"],
                                   settlement=p["settlement"], lines=p["lines"])  # fmt: skip
        row = inp["settlement_rows"][mid]
        expected_in = settlement_input_commitment(
            bytes.fromhex(p["settlement"]["checkpoint_hash"]), bytes.fromhex(p["settlement"]["resolution_hash"])
        ).hex()
        assert row["input_commitment"] == expected_in, f"input commitment of {mid}"
        assert row["output_commitment"] == p["settlement"]["output_root"], f"output commitment of {mid}"
        out.append({
            "market_id": mid, "rules_hash": rules_hash, "leaves": len(leaves), "inclusion_proofs_verified": len(leaves),
            "checkpoint_root": checkpoint["root"], "kind": result.kind, "outcome": p["resolution"]["outcome"],
            "lines": [{k: ln[k] for k in ("participant", "side", "stake_total", "payout", "residual_share", "amount")}
                      for ln in p["lines"]],
            "output_root": p["settlement"]["output_root"], "input_commitment": expected_in,
        })  # fmt: skip
    return out


def _names_hidden_proofs(inp: dict[str, Any], types: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """M1.6: a member's own inclusion proofs of a names-hidden market (``listMyInclusionProofs``) against the padded
    C3 root and size the log carries (``MARKET_CLOSED`` or ``MARKET_SETTLED.checkpoint``), procedure (c): the proven
    item must be the leaf of one of the member's verified receipts."""
    cid = inp["community_id"]
    out = []
    for p in inp.get("proofs", []):
        mid = p["market_id"]
        found = [it["payload"]["checkpoint"] for it in types.get("MARKET_CLOSED", [])
                 if it["payload"]["checkpoint"]["market_id"] == mid]  # fmt: skip
        found += [it["payload"]["checkpoint"] for it in types.get("MARKET_SETTLED", [])
                  if it["payload"]["settlement"]["market_id"] == mid and it["payload"].get("checkpoint")]  # fmt: skip
        assert len(found) == 1, f"one C3 for {mid}"
        cp = found[0]
        assert cp["visibility"] == "NAMES_HIDDEN" and cp["leaf_count"] is None and cp["totals_commitment"], mid
        ctx = InclusionContext("PREDICTION_SET", cid, mid, tree_size=int(cp["tree_size"]), visibility="NAMES_HIDDEN")
        checked = verify_inclusion(p["record"], cp["root"], ctx)
        assert checked.item == p["leaf"], f"the proven item of {mid} is not the receipt's leaf"
        out.append({"market_id": mid, "tree_size": cp["tree_size"], "root": cp["root"],
                    "item_hash": checked.item_hash})  # fmt: skip
    return out


def deciding_entry_type(payload: dict[str, Any]) -> str:
    """The deciding entry of a settled challenge by contracts §7.4 (D90), from the logged ``CHALLENGE_SETTLED`` payload:
    H9 -> ``CHALLENGE_CLOSED``; H14 and H15 -> ``CHALLENGE_DISPUTED``; H10/H11 -> ``CHALLENGE_OUTCOME_PROPOSED``."""
    if payload["void_cause"] == "RESOLVER_UNAVAILABLE":
        return "CHALLENGE_CLOSED"
    if payload["decided_by"] == "ARBITER" or payload["void_cause"] == "CHALLENGE_NO_AGREEMENT":
        return "CHALLENGE_DISPUTED"
    assert payload["decided_by"] == "PARTIES", payload
    return "CHALLENGE_OUTCOME_PROPOSED"


def _challenges(inp: dict[str, Any], items: list[dict[str, Any]], hashes: dict[int, str]) -> list[dict[str, Any]]:
    out = []
    types = _by_type(items)
    expected_paths: dict[str, str] = inp.get("challenge_paths", {})
    for settled in types.get("CHALLENGE_SETTLED", []):
        chid = settled["payload"]["challenge_id"]
        created = next(it for it in types["CHALLENGE_CREATED"] if it["payload"]["challenge_id"] == chid)
        deciding_type = deciding_entry_type(settled["payload"])
        if expected_paths:
            assert expected_paths.get(chid) == deciding_type, (chid, deciding_type, expected_paths.get(chid))
        deciding = [it for it in types[deciding_type] if it["payload"]["challenge_id"] == chid]
        assert len(deciding) == 1, (chid, deciding_type, len(deciding))
        entry_hash = hashes[int(deciding[0]["entry"]["index"])]
        expected_in = challenge_settlement_input_commitment(
            bytes.fromhex(created["payload"]["terms_hash"]), bytes.fromhex(entry_hash)
        ).hex()
        expected_out = payload_hash(settled["payload"]).hex()
        row = inp["settlement_rows"][chid]
        assert row["input_commitment"] == expected_in, f"input commitment of {chid}"
        assert row["output_commitment"] == expected_out, f"output commitment of {chid}"
        out.append({"challenge_id": chid, "terms_hash": created["payload"]["terms_hash"],
                    "deciding_entry_type": deciding_type, "deciding_entry_hash": entry_hash,
                    "input_commitment": expected_in, "output_commitment": expected_out,
                    "payload": settled["payload"]})  # fmt: skip
    return out


def _validate_schemas(items: list[dict[str, Any]], receipts: list[dict[str, Any]]) -> dict[str, int]:
    """Every log item against ``log-entry.schema.json`` and every receipt envelope against ``receipt.schema.json``
    (the specification's JSON Schemas, canonical formats §6/§5.3)."""
    base = "https://spec.yapbet.invalid/schemas/"
    docs = {p.name: json.loads(p.read_text(encoding="utf-8"))
            for p in (Path(__file__).resolve().parents[3] / "docs" / "spec" / "schemas").glob("*.schema.json")}  # fmt: skip
    reg = Registry().with_resources((base + n, Resource.from_contents(d)) for n, d in docs.items())

    def check(name: str, value: Any) -> None:
        errors = list(Draft202012Validator({"$ref": base + name}, registry=reg).iter_errors(value))
        assert not errors, f"{name}: {errors[0].message[:300]}"

    for it in items:
        check("log-entry.schema.json", it)
    for r in receipts:
        check("receipt.schema.json", r["envelope"])
    return {"log_entries": len(items), "receipts": len(receipts)}


def verify(inp: dict[str, Any]) -> dict[str, Any]:
    cid, op = inp["community_id"], inp["operator_id"]
    root = inp["key_set"]["record"]["keys"][0]
    tl = KeyTimeline(root["key_id"], root["public_key"], root["activated_at"])
    verify_key_set(inp["key_set"], tl, operator_id=op)
    items: list[dict[str, Any]] = inp["items"]
    receipts = []
    for r in inp["receipts"]:
        checked = verify_receipt(r["envelope"], tl, community_id=cid, item_id=r["item_id"], recipient=r["recipient"])
        if checked.record["log_entry"] is None:  # a names-hidden receipt: no log entry, the head that existed (§5.3)
            receipts.append({"kind": checked.record["kind"], "item_id": r["item_id"], "index": None,
                             "entry_hash": None, "names_hidden": True})  # fmt: skip
            continue
        idx = int(checked.record["log_entry"]["index"])
        if checked.record["leaf"] is None:  # M1.7: a challenge receipt points at the CHALLENGE_* entry of its action
            assert items[idx]["entry"]["type"].startswith("CHALLENGE_"), items[idx]["entry"]["type"]
            assert items[idx]["payload"]["challenge_id"] == r["item_id"], f"receipt at {idx}"
        else:
            assert items[idx]["payload"]["leaf"] == checked.record["leaf"], f"receipt leaf at {idx}"
        receipts.append({"kind": checked.record["kind"], "item_id": r["item_id"], "index": idx,
                         "entry_hash": checked.record["log_entry"]["entry_hash"]})  # fmt: skip
    schemas = _validate_schemas(items, inp["receipts"])
    log = verify_log(items, inp["heads"], tl, community_id=cid, operator_id=op)
    assert log.verified_to == len(items) - 1, (log.verified_to, len(items))
    for r in receipts:
        if r["index"] is not None:
            assert log.entry_hashes[r["index"]] == r["entry_hash"], f"receipt position {r['index']}"
    return {
        "key_id": root["key_id"],
        "log": {
            "entries": len(items),
            "verified_to": log.verified_to,
            "heads_checked": len(inp["heads"]),
            "last_entry_hash": log.last_entry_hash,
        },
        "schema_validated": schemas,
        "receipts": receipts,
        "markets": _markets(inp, _by_type(items)),
        "challenges": _challenges(inp, items, log.entry_hashes),
        "names_hidden_proofs": _names_hidden_proofs(inp, _by_type(items)),
    }


def main(argv: list[str]) -> int:
    inp = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    out = verify(inp)
    Path(argv[2]).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "receipts": len(out["receipts"]), "markets": len(out["markets"]),
                      "challenges": len(out["challenges"]), "log_entries": out["log"]["entries"]}))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
