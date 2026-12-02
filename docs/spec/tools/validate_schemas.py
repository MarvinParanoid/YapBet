#!/usr/bin/env python3
"""Validate the canonical-format test vectors against the JSON Schemas (draft 2020-12) in docs/spec/schemas/.

Run (from the repository root):
  uv run --no-project --with jsonschema==4.25.1 --with referencing==0.37.0 python docs/spec/tools/validate_schemas.py

* Every schema is checked against the draft 2020-12 metaschema.
* Positive cases: every embedded object that is a typed record ({"schema": ...}), an envelope
  ({record, key_id, signature}) or a log item ({entry, payload}) must validate.
* Negative cases with a structural error code must contain at least one object that fails validation, except
  the cases listed in SCHEMA_BLIND (rules that JSON Schema cannot express; verifiers enforce them).
"""
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

SPEC = Path(__file__).resolve().parents[1]
SCHEMAS, VECTORS = SPEC / "schemas", SPEC / "vectors" / "crypto"
BASE = "https://spec.yapbet.invalid/schemas/"
FILE = {"yapbet.policy/1": "policy", "yapbet.rules/1": "rules", "yapbet.clarification/1": "clarification",
        "yapbet.prediction-leaf/1": "prediction-leaf", "yapbet.receipt/1": "receipt",
        "yapbet.prediction-set/1": "prediction-set", "yapbet.resolution/1": "resolution",
        "yapbet.settlement/1": "settlement", "yapbet.payout-line/1": "payout-line", "yapbet.evidence/1": "evidence",
        "yapbet.challenge-terms/1": "challenge-terms", "yapbet.log-entry/1": "log-entry",
        "yapbet.head/1": "signed-head", "yapbet.key-rotation/1": "key-rotation", "yapbet.key-set/1": "key-set",
        "yapbet.inclusion-proof/1": "inclusion-proof", "yapbet.export/1": "export-bundle",
        "yapbet.set-totals/1": "set-totals", "yapbet.settlement-totals/1": "settlement-totals", "yapbet.vote/1": "vote",
        "yapbet.audit-head/1": "audit-head", "yapbet.deposit-receipt/1": "deposit-receipt",
        "yapbet.grant-receipt/1": "grant-receipt", "yapbet.withdrawal-receipt/1": "withdrawal-receipt",
        "yapbet.anchor-leaf/1": "anchor-leaf", "yapbet.anchor/1": "anchor", "yapbet.anchor-proof/1": "anchor-proof",
        "yapbet.reserve-report/1": "reserve-report", "yapbet.balance-line/1": "balance-line",
        "yapbet.balance-statement/1": "balance-statement", "yapbet.addresses/1": "addresses"}
# signed records: the record itself is validated against #/$defs/record of its envelope schema
INNER = {"yapbet.receipt/1", "yapbet.head/1", "yapbet.key-set/1", "yapbet.audit-head/1", "yapbet.log-entry/1",
         "yapbet.deposit-receipt/1", "yapbet.grant-receipt/1", "yapbet.withdrawal-receipt/1", "yapbet.anchor/1",
         "yapbet.reserve-report/1", "yapbet.addresses/1"}
STRUCTURAL = {"E_UNKNOWN_FIELD", "E_MISSING_FIELD", "E_BAD_VALUE", "E_SCHEMA_MISMATCH", "E_JSON_NUMBER"}
SCHEMA_BLIND = {
    "LOG-N14": "KEY_ROTATED payload may not be withheld (type-dependent nullability)",
    "MRK-N10": "tree kind vs item schema is a cross-field rule",
    "REC-N05": "the expected schema is a parameter of the verifier, not part of the record",
    "ACC-N05": "the expected schema is a parameter of the verifier, not part of the record",
    "ACC-N08": "withdrawal amount identity gross = net + fee + returned (arithmetic)",
    "ACC-N11": "Bech32m checksum of an address",
    "ANC-N15": "anchor time relation as_of = end of period <= signed_at",
    "ANC-N16": "Bech32m checksum of an address",
    "PAD-N09": "Open tree_size = leaf_count (equality of two fields)",
    "RPT-N01": "reserve report arithmetic (sums of categories)",
    "RPT-N05": "canonical order of the reserves array",
    "BST-N03": "balance line arithmetic (total = sum of parts)",
    "ADR-N04": "canonical order of the addresses array",
}


def main() -> int:
    docs = {p.name: json.loads(p.read_text()) for p in sorted(SCHEMAS.glob("*.schema.json"))}
    for name, d in docs.items():
        Draft202012Validator.check_schema(d)
        assert d["$id"] == BASE + name, name
    reg = Registry().with_resources((BASE + n, Resource.from_contents(d)) for n, d in docs.items())

    def validator(name, pointer=""):
        return Draft202012Validator({"$ref": BASE + name + pointer}, registry=reg)

    vals = {}

    def errors_in(v):
        """Yield (kind, error) for every typed object found in v."""
        if isinstance(v, list):
            for x in v:
                yield from errors_in(x)
            return
        if not isinstance(v, dict):
            return
        key = None
        if set(v) == {"record", "key_id", "signature"} and isinstance(v["record"], dict) \
                and v["record"].get("schema") in FILE:
            key = (FILE[v["record"]["schema"]] + ".schema.json", "")
        elif set(v) == {"entry", "payload"}:
            key = ("log-entry.schema.json", "")
        elif isinstance(v.get("schema"), str) and v["schema"].startswith("yapbet."):
            s = v["schema"]
            key = (FILE.get(s, "rules") + ".schema.json", "#/$defs/record" if s in INNER else "")
        if key:
            vals.setdefault(key, validator(*key))
            yield key, list(vals[key].iter_errors(v))
        for x in v.values():
            yield from errors_in(x)

    checked = pos_cases = neg_detected = untyped = 0
    failures, blind = [], []
    for f in sorted(VECTORS.glob("*.json")):
        data = json.loads(f.read_text())
        for c in data["cases"]:
            inp = dict(c["input"])
            for k in [k for k in inp if k.endswith("_text")]:
                try:
                    inp[k] = json.loads(inp[k])
                except ValueError:
                    inp[k] = None
            res = [r for v in inp.values() for r in errors_in(v)]  # the input dict itself is not a record
            if c["expected"]["result"] == "OK":
                pos_cases += 1
                for key, errs in res:
                    checked += 1
                    if errs:
                        failures.append(f"{f.name} {c['id']}: {key[0]}: {errs[0].message[:160]}")
            elif c["expected"]["result"] in STRUCTURAL:
                if not res:
                    untyped += 1          # e.g. canonicalize cases on untyped JSON values
                elif any(errs for _, errs in res):
                    neg_detected += 1
                elif c["id"] in SCHEMA_BLIND:
                    blind.append(c["id"])
                else:
                    failures.append(f"{f.name} {c['id']}: negative case not detected by the schemas")
    for x in failures:
        print("FAIL", x)
    print(f"schemas: {len(docs)} files valid against the 2020-12 metaschema")
    print(f"positive: {checked} embedded objects in {pos_cases} positive cases validated")
    print(f"negative: {neg_detected} structural negative cases rejected by the schemas; "
          f"{len(blind)} schema-blind (verifier-only): {', '.join(blind)}; {untyped} on untyped values (encoding, settlement-commitment inputs)")
    print(f"{len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
