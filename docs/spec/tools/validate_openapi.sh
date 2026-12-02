#!/usr/bin/env bash
# Validate docs/spec/openapi/yapbet-api.yaml (YapBet M0.5 API contract).
#
#   1. openapi-spec-validator (Python)   — OpenAPI 3.1 schema validation
#   2. Redocly CLI `lint` (Node.js)      — independent parser/validator + "recommended" ruleset
#   3. Contract checks (Python, below)   — conventions of docs/spec/api.md that generic validators cannot see:
#      operationIds, idempotency headers, 404 on community-scoped operations, no floating-point types, and
#      structural privacy of names-hidden views (instances that must validate / must be rejected).
#
# All tool versions are pinned. Tools are installed into a cache directory, never into the repository:
#   YB_TOOL_CACHE (default: ${TMPDIR:-/tmp}/yapbet-spec-tools)
# Requirements: bash, uv (https://docs.astral.sh/uv/), Node.js >= 20 with npm/npx, network on first run.
# Exit status: non-zero if any step reports an error.
set -euo pipefail

OPENAPI_SPEC_VALIDATOR_VERSION=0.9.0
REDOCLY_CLI_VERSION=2.77.0
JSONSCHEMA_VERSION=4.26.0
PYYAML_VERSION=6.0.3

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
SPEC="$ROOT/docs/spec/openapi/yapbet-api.yaml"
CACHE="${YB_TOOL_CACHE:-${TMPDIR:-/tmp}/yapbet-spec-tools}"
mkdir -p "$CACHE"
export UV_CACHE_DIR="$CACHE/uv"
export npm_config_cache="$CACHE/npm"
export npm_config_update_notifier=false

echo "== 1/3 openapi-spec-validator $OPENAPI_SPEC_VALIDATOR_VERSION"
uv run --quiet --no-project --isolated \
  --with "openapi-spec-validator==$OPENAPI_SPEC_VALIDATOR_VERSION" \
  openapi-spec-validator "$SPEC"

echo "== 2/3 @redocly/cli $REDOCLY_CLI_VERSION lint (recommended ruleset)"
# Redocly exits non-zero on errors; warnings are printed and must be justified in api.md §11.
npx --yes "@redocly/cli@$REDOCLY_CLI_VERSION" lint --format stylish "$SPEC"

echo "== 3/3 contract checks (jsonschema $JSONSCHEMA_VERSION, PyYAML $PYYAML_VERSION)"
uv run --quiet --no-project --isolated \
  --with "jsonschema==$JSONSCHEMA_VERSION" --with "pyyaml==$PYYAML_VERSION" \
  python3 -I - "$SPEC" <<'PY'
import sys

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

spec_path = sys.argv[1]
with open(spec_path, encoding="utf-8") as fh:
    doc = yaml.safe_load(fh)
errors = []

# ---- static conventions -------------------------------------------------------------------------------------
METHODS = {"get", "post", "put", "patch", "delete"}
NO_KEY_OK = {"logout", "verifyStepUpCode"}          # naturally idempotent or single-use code (api.md §5.1)
COMMUNITY_SCOPED = ("{community_id}", "{market_id}", "{challenge_id}", "{evidence_id}", "{comment_id}",
                    "{receipt_id}", "{invitation_id}", "{report_id}", "{member_id}")
seen_ids = set()


def walk(node, path):
    if isinstance(node, dict):
        t = node.get("type")
        if t == "number" or (isinstance(t, list) and "number" in t):
            errors.append(f"floating-point type at {path}")
        for k, v in node.items():
            walk(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            walk(v, f"{path}/{i}")


walk(doc, "#")

for p, item in doc["paths"].items():
    for m, op in item.items():
        if m not in METHODS:
            continue
        oid = op.get("operationId")
        where = f"{m.upper()} {p}"
        if not oid:
            errors.append(f"{where}: no operationId")
            continue
        if oid in seen_ids:
            errors.append(f"{where}: duplicate operationId {oid}")
        seen_ids.add(oid)
        for key in ("tags", "summary", "security", "responses"):
            if key not in op:
                errors.append(f"{oid}: missing {key}")
        params = op.get("parameters", [])
        names = {x.get("name") or x.get("$ref", "").rsplit("/", 1)[-1] for x in params}
        security = op.get("security", [])
        session_write = m != "get" and any("csrfHeader" in s for s in security) and \
            not any(s == {} for s in security)
        if session_write and oid not in NO_KEY_OK and not ({"IdempotencyKey", "Idempotency-Key"} & names):
            errors.append(f"{oid}: state-changing session operation without Idempotency-Key")
        if session_write and "IdempotencyKey" in names:
            codes = []
            for st, r in op["responses"].items():
                codes.append(st)
            if "422" not in codes:
                errors.append(f"{oid}: has Idempotency-Key but no 422 (IDEMPOTENCY_KEY_REUSED)")
        if any(s in p for s in COMMUNITY_SCOPED) and "404" not in op["responses"]:
            errors.append(f"{oid}: community-scoped path without 404 (auth-and-security T-SEC-20)")
        if not any(s.startswith(("4", "5")) for s in op["responses"]):
            errors.append(f"{oid}: no error responses")

# ---- structural privacy of names-hidden views ---------------------------------------------------------------
BASE = "urn:yapbet:openapi"
registry = Registry().with_resource(BASE, Resource(contents=doc, specification=DRAFT202012))


def validator(name):
    return Draft202012Validator({"$ref": f"{BASE}#/components/schemas/{name}"}, registry=registry)


U = "0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01"
T = "2026-12-02T10:30:00Z"
member = {"member_id": U, "cmid": "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", "display_name": "Alex",
          "avatar_hue": 200, "status": "ACTIVE", "is_me": False}
rules = {"version": 1, "rules_hash": "0" * 64, "yes_criteria": "x", "source": "y", "ambiguity_rule": "INVALID",
         "close_at": T, "resolve_by": T, "policy_version": 1, "min_stake": 1, "stake_cap": 250,
         "dispute_window": "PT48H", "resolver_may_predict": False, "subject_may_predict": False}
base = {"market_id": U, "community_id": U, "status": "OPEN", "question": "Will it rain on Friday?", "rules": rules,
        "creator": member, "resolver": member, "created_at": T, "clarifications": [], "actions": ["PREDICT"]}
withheld = {"shown": False, "as_of": T}
shown = {"shown": True, "predictors": "RANGE_3_4", "yes_share_pct": 55, "no_share_pct": 45,
         "pool_total_rounded": 350, "community_probability_pct": None, "as_of": T, "final": False}
hidden = dict(base, visibility="NAMES_HIDDEN", aggregates=withheld)
pool = {"yes_total": 10, "no_total": 5, "total": 15, "yes_predictors": 1, "no_predictors": 1, "as_of": T}
open_m = dict(base, visibility="OPEN", pool=pool)
comment = {"comment_id": U, "market_id": U, "state": "VISIBLE", "text": "hi", "created_at": T, "is_mine": False}
line = {"side": "YES", "staked": 10, "payout": 15, "net": 5, "outcome": "WON", "scored": True}
summary = {"kind": "WINNER", "reason": "WINNER", "outcome": "YES", "scored": True, "settled_at": T}
decider = {"step": "VOTE"}
dispute = {"market_id": U, "status": "DECIDED", "opened_at": T, "window_ends_at": T, "decider": decider, "claims": []}

cases = [
    # (schema, instance, must_be_valid, label)
    ("NamesHiddenMarket", hidden, True, "names-hidden market, aggregates withheld"),
    ("NamesHiddenMarket", dict(hidden, aggregates=shown), True, "names-hidden market, aggregates shown"),
    ("Market", hidden, True, "Market oneOf accepts names-hidden view"),
    ("Market", open_m, True, "Market oneOf accepts open view"),
    ("NamesHiddenMarket", dict(hidden, pool=pool), False, "names-hidden market must not carry an exact pool"),
    ("Market", dict(hidden, pool=pool), False, "Market oneOf rejects names-hidden view with exact pool"),
    ("NamesHiddenMarket", dict(hidden, predictions=[]), False, "names-hidden market must not carry predictions"),
    ("NamesHiddenMarket", dict(hidden, participants=[member]), False, "names-hidden market must not list participants"),
    ("NamesHiddenMarket", dict(hidden, updated_at=T), False, "names-hidden market must not expose a per-write timestamp"),
    ("HiddenAggregates", dict(withheld, predictors="RANGE_3_4"), False, "withheld aggregates carry no count"),
    ("HiddenAggregates", dict(shown, predictors=3), False, "predictor count must be a coarse range"),
    ("HiddenAggregates", dict(shown, yes_share_pct=53), False, "share must be rounded to 5 %"),
    ("HiddenAggregates", dict(shown, pool_total=351), False, "no exact pool total"),
    ("PseudonymousComment", dict(comment, author_kind="PSEUDONYM", author_pseudonym=7), True, "pseudonymous comment"),
    ("PseudonymousComment", dict(comment, author_kind="PSEUDONYM", author_pseudonym=7, author=member), False,
     "pseudonymous comment must not carry the author"),
    ("NamesHiddenMarketSettlement", {"state": "SETTLED", "visibility": "NAMES_HIDDEN", "summary": summary,
                                     "my_line": line, "aggregates": shown, "log_index": 4}, True, "own line only"),
    ("NamesHiddenMarketSettlement", {"state": "SETTLED", "visibility": "NAMES_HIDDEN", "summary": summary,
                                     "my_line": line, "aggregates": shown, "log_index": 4,
                                     "lines": [dict(line, member=member)]}, False, "no other members' lines"),
    ("NamesHiddenMarketDispute", dict(dispute, visibility="NAMES_HIDDEN",
                                      vote_tally={"YES": 2, "NO": 1, "INVALID": 0}), True, "vote tally"),
    ("NamesHiddenMarketDispute", dict(dispute, visibility="NAMES_HIDDEN",
                                      votes=[{"voter": member, "vote": "YES"}]), False, "no voter list"),
    ("MarketPredictionsPage", {"visibility": "NAMES_HIDDEN", "data": [], "next_cursor": None, "server_time": T}, True,
     "empty names-hidden predictions page"),
    ("MarketPredictionsPage", {"visibility": "NAMES_HIDDEN", "next_cursor": None, "server_time": T,
                               "data": [{"prediction_id": U, "member": member, "side": "YES", "stake": 5,
                                         "accepted_at": T}]}, False, "names-hidden predictions page must be empty"),
    ("Points", 9007199254740991, True, "points at 2^53 - 1"),
    ("Points", 9007199254740992, False, "points above 2^53 - 1"),
    ("Points", 1.5, False, "points are integers"),
    ("Probability", 0, False, "probability 0 rejected"),
    ("Probability", 100, False, "probability 100 rejected"),
    ("Rational", {"num": 3, "den": 2}, True, "rational"),
    ("Rational", {"num": 3, "den": 0}, False, "rational with zero denominator"),
]
for schema, inst, ok, label in cases:
    valid = validator(schema).is_valid(inst)
    if valid != ok:
        errors.append(f"privacy/shape case failed: {label} ({schema}: expected {'valid' if ok else 'invalid'})")

if errors:
    print("\n".join("ERROR " + e for e in errors))
    sys.exit(1)
print(f"contract checks OK: {len(seen_ids)} operations, {len(cases)} schema cases")
PY
echo "All OpenAPI checks passed."
