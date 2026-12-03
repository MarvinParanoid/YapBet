#!/usr/bin/env bash
# Validate docs/spec/openapi/yapbet-api.yaml (YapBet API contract, M0.5.1 YapChain-first revision).
#
#   1. openapi-spec-validator (Python)   — OpenAPI 3.1 schema validation
#   2. Redocly CLI `lint` (Node.js)      — independent parser/validator + "recommended" ruleset
#   3. Contract checks (Python, below)   — conventions of docs/spec/api.md that generic validators cannot see:
#      operationIds, idempotency headers, 404 on community-scoped operations, no floating-point types, every
#      money field a yip decimal string (YipAmount family), an x-priority on every operation, staff-only
#      security on /staff, step-up on wallet operations of SEC-UP3, and structural privacy of names-hidden
#      views and wallet/reserve outputs (instances that must validate / must be rejected).
#   4. api.md §3.3 error-code counts recomputed from the YAML (docs/spec/tools/check_error_counts.py, M1.6 O7)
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

echo "== 1/4 openapi-spec-validator $OPENAPI_SPEC_VALIDATOR_VERSION"
uv run --quiet --no-project --isolated \
  --with "openapi-spec-validator==$OPENAPI_SPEC_VALIDATOR_VERSION" \
  openapi-spec-validator "$SPEC"

echo "== 2/4 @redocly/cli $REDOCLY_CLI_VERSION lint (recommended ruleset)"
# Redocly exits non-zero on errors; warnings are printed and must be justified in api.md §11.
npx --yes "@redocly/cli@$REDOCLY_CLI_VERSION" lint --format stylish "$SPEC"

echo "== 3/4 contract checks (jsonschema $JSONSCHEMA_VERSION, PyYAML $PYYAML_VERSION)"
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

# ---- money fields: yip decimal strings only (api.md §1.3) ----------------------------------------------------
import re

YIP_TYPES = {"YipAmount", "PositiveYipAmount", "SignedYipAmount", "StakeAmount"}
REMOVED_TYPES = {"Points", "PositivePoints", "SignedPoints", "Balance", "PointsEntry"}
MONEY_NAME = re.compile(
    r"^(amount|stake|staked|payout|net|delta|fee|available|locked|total|remaining|residual|difference|corrections|"
    r"late_refund|balance|suspense)$|^amount_|_(amount|stake|fee|fees_total|total|payout|gain|loss|limit|available|"
    r"after|deposits|withdrawals|rounded|cap|balance|proposer|refund|locked|charged|equity|fees)$|^(min|max)_")
NOT_MONEY = {"max_uses", "zero_stake"}           # names that look like money but are counts or flags
OBJECT_MONEY = {"balance": {"YapBalance"}, "fees": {"WithdrawalFees"}}   # money containers, checked recursively


def ref_name(s):
    r = s.get("$ref", "") if isinstance(s, dict) else ""
    return r.rsplit("/", 1)[-1] if r.startswith("#/components/schemas/") else None


def is_yip(s):
    if not isinstance(s, dict):
        return False
    if ref_name(s) in YIP_TYPES:
        return True
    for k in ("allOf", "oneOf", "anyOf"):
        if k in s:
            subs = [x for x in s[k] if x != {"type": "null"}]
            return bool(subs) and all(is_yip(x) for x in subs)
    return False


def is_container(name, s):
    allowed = OBJECT_MONEY.get(name)
    if not allowed or not isinstance(s, dict):
        return False
    if ref_name(s) in allowed:
        return True
    for k in ("allOf", "oneOf"):
        if k in s:
            subs = [x for x in s[k] if x != {"type": "null"}]
            return bool(subs) and all(ref_name(x) in allowed for x in subs)
    return False


def check_money(node, path):
    if isinstance(node, dict):
        r = ref_name(node)
        if r in REMOVED_TYPES:
            errors.append(f"reference to removed points type {r} at {path}")
        props = node.get("properties")
        if isinstance(props, dict):
            for k, v in props.items():
                if k in NOT_MONEY or not MONEY_NAME.search(k):
                    continue
                if not (is_yip(v) or is_container(k, v)):
                    errors.append(f"money field {path}/properties/{k} is not a yip string (YipAmount family)")
        for k, v in node.items():
            check_money(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            check_money(v, f"{path}/{i}")


for name in REMOVED_TYPES:
    if name in doc["components"]["schemas"]:
        errors.append(f"removed points-era schema still defined: {name}")
check_money(doc, "#")
for name in ("YipAmount", "PositiveYipAmount", "SignedYipAmount"):
    sch = doc["components"]["schemas"][name]
    if sch.get("type") != "string" or "pattern" not in sch:
        errors.append(f"{name} must be a string with a pattern")
STEP_UP_OPS = {"addWithdrawalAddress", "createWithdrawal", "requestAccountDeletion",
               "updateAccountDeletion"}  # subset of SEC-UP3 checked here
PUBLIC_OPS = {"getPublicReserveStatus", "listPublicReserveReports", "getLatestPublicReserveReport"}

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
        if op.get("x-priority") not in ("P0", "P1", "P2"):
            errors.append(f"{oid}: x-priority must be P0, P1 or P2 (api.md §1.1)")
        if p.startswith("/staff/") and not all("staffSession" in s for s in security):
            errors.append(f"{oid}: /staff operation without the staffSession scheme")
        if not p.startswith("/staff/") and any("staffSession" in s for s in security):
            errors.append(f"{oid}: staffSession outside /staff")
        for prm in params:
            if prm.get("name") in ("amount", "stake") and not is_yip(prm.get("schema", {})):
                errors.append(f"{oid}: money parameter {prm.get('name')} is not a yip string")
        if p.startswith("/public/") and (security != [] or oid not in PUBLIC_OPS):
            errors.append(f"{oid}: /public operations take no session and are listed in PUBLIC_OPS (API-D13)")
        if oid in PUBLIC_OPS and (not p.startswith("/public/") or m != "get"):
            errors.append(f"{oid}: public reserve operations are GETs under /public (API-D13)")
        if oid in STEP_UP_OPS:
            r403 = op["responses"].get("403", {})
            text = yaml.safe_dump(r403) if "$ref" not in r403 else r403["$ref"]
            if "STEP_UP_REQUIRED" not in text and not r403.get("$ref", "").endswith("/StepUpRequired"):
                errors.append(f"{oid}: must document 403 STEP_UP_REQUIRED (SEC-UP3)")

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
         "close_at": T, "resolve_by": T, "policy_version": 1, "min_stake": "10000", "stake_cap": "25000000",
         "dispute_window": "PT48H", "resolver_may_predict": False, "subject_may_predict": False}
base = {"market_id": U, "community_id": U, "status": "OPEN", "question": "Will it rain on Friday?", "rules": rules,
        "creator": member, "resolver": member, "created_at": T, "clarifications": [], "actions": ["PREDICT"]}
withheld = {"shown": False, "as_of": T}
shown = {"shown": True, "predictors": "RANGE_3_4", "yes_share_pct": 55, "no_share_pct": 45,
         "pool_total_rounded": "35000000", "community_probability_pct": None, "as_of": T, "final": False}
hidden = dict(base, visibility="NAMES_HIDDEN", aggregates=withheld)
pool = {"yes_total": "10000000", "no_total": "5000000", "total": "15000000", "yes_predictors": 1, "no_predictors": 1,
        "as_of": T}
open_m = dict(base, visibility="OPEN", pool=pool)
comment = {"comment_id": U, "market_id": U, "state": "VISIBLE", "text": "hi", "created_at": T, "is_mine": False}
line = {"side": "YES", "staked": "10000000", "payout": "15000000", "net": "5000000", "outcome": "WON", "scored": True}
summary = {"kind": "WINNER", "reason": "WINNER", "outcome": "YES", "scored": True, "settled_at": T}
decider = {"step": "VOTE"}
dispute = {"market_id": U, "status": "DECIDED", "opened_at": T, "window_ends_at": T, "decider": decider, "claims": []}
reserve_summary = {"reserve": [{"role": "HOT", "address": "tyap1q" + "q" * 58, "balance": "5000000000"}],
                   "reserve_total": "5000000000",
                   "liabilities": {"members": "4500000000", "suspense": "0"},
                   "liabilities_total": "4500000000", "operator_fees": "0", "grant_budget": "400000000",
                   "operator_equity": "100000000"}
H64 = "ab" * 32
recon = {"status": "PASS", "height": 1234, "block_time": T, "checked_at": T}
pub_status = {"network": {"chain_id": "yapchain-testnet-2", "address_hrp": "tyap", "genesis_hash": H64, "testnet": True},
              "addresses_record_hash": H64, "reconciliation": dict(recon, status="INCONCLUSIVE", height=None,
                                                                    block_time=None),
              "last_pass": recon,
              "latest_public_report": {"report_id": U, "period": 20830, "as_of_height": 1234, "signed_at": T,
                                       "record_hash": H64},
              "latest_anchor": {"period": 20830, "record_hash": H64, "yap_tx_id": None, "height": None, "block_time": None},
              "notice": "OPERATOR_STATEMENT_NOT_SOLVENCY_PROOF"}
closing = {"available": "500", "locked": "0", "pending_withdrawals": "0", "open_positions": 0, "open_challenges": 0,
           "final_withdrawal_fee_free": True}
deletion = {"status": "CLOSING", "requested_at": T, "remainder_handling": "WITHDRAW", "closing": closing,
            "grace_started_at": None, "erase_at": None, "owned_communities": []}
quote = {"preview": True, "address_id": U, "amount": "10000000",
         "fees": {"network_fee": "1000", "account_creation_fee": "1000000", "operator_paid_fee": "0",
                  "fee": "1001000"},
         "net_amount": "8999000", "address_exists_on_chain": False, "checked_at_height": 1234,
         "cooling_off_until": None, "review_expected": False,
         "limits": {"available": "20000000", "daily_limit": "1000000000", "remaining": "1000000000"}, "as_of": T}
policy = {"version": 1, "min_stake": "10000", "stake_cap": "25000000", "dispute_window": "PT48H",
          "resolver_may_predict": False, "subject_may_predict": False, "default_visibility": "OPEN",
          "members_may_invite": False, "challenges_enabled": True, "member_markets_allowed": True}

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
    ("HiddenAggregates", dict(shown, pool_total="35100000"), False, "no exact pool total"),
    ("PseudonymousComment", dict(comment, author_kind="PSEUDONYM", author_pseudonym=482913), True, "pseudonymous comment"),
    ("PseudonymousComment", dict(comment, author_kind="PSEUDONYM", author_pseudonym=7), False,
     "pseudonym labels are six digits (D70)"),
    ("PseudonymousComment", dict(comment, author_kind="PSEUDONYM", author_pseudonym=482913, author=member), False,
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
                               "data": [{"prediction_id": U, "member": member, "side": "YES", "stake": "5000000",
                                         "accepted_at": T}]}, False, "names-hidden predictions page must be empty"),
    ("YipAmount", "0", True, "yip zero"),
    ("YipAmount", "25000000", True, "25 YAP in yip"),
    ("YipAmount", "9007199254740993", True, "yip above 2^53 is exact as a string"),
    ("YipAmount", "18446744073709551615", True, "yip at 2^64 - 1"),
    ("YipAmount", "18446744073709551616", False, "yip above 2^64 - 1"),
    ("YipAmount", "99999999999999999999", False, "20 nines exceed 2^64 - 1"),
    ("YipAmount", "100000000000000000000", False, "21 digits"),
    ("YipAmount", "007", False, "leading zeros"),
    ("YipAmount", "-1", False, "unsigned"),
    ("YipAmount", "1.5", False, "no decimal point"),
    ("YipAmount", "1e6", False, "no exponent"),
    ("YipAmount", " 1", False, "no whitespace"),
    ("YipAmount", "", False, "empty string"),
    ("YipAmount", 25000000, False, "JSON numbers are rejected"),
    ("PositiveYipAmount", "0", False, "positive excludes zero"),
    ("PositiveYipAmount", "1", True, "one yip"),
    ("SignedYipAmount", "-25000000", True, "negative delta"),
    ("SignedYipAmount", "-0", False, "no negative zero"),
    ("SignedYipAmount", "+5", False, "no plus sign"),
    ("SignedYipAmount", "-18446744073709551616", False, "signed magnitude above 2^64 - 1"),
    ("ChainAddress", "tyap1q" + "q" * 58, True, "address shape"),
    ("ChainAddress", "TYAP1Q" + "Q" * 58, False, "canonical output is lower case"),
    ("ChainAddress", "tyap1q" + "b" * 58, False, "b is not in the Bech32 alphabet"),
    ("ChainAddress", "tyap1p" + "q" * 58, False, "address version must be 0"),
    ("DepositCode", "ABCDEFGHIJKLMNOP", True, "deposit code"),
    ("DepositCode", "abcdefghijklmnop", False, "deposit code is upper-case base32"),
    ("DepositCode", "ABCDEFGH01234567", False, "0 and 1 are not base32"),
    ("YapBalance", {"available": "1", "locked": "0", "pending_deposits": "0", "pending_withdrawals": "0",
                    "total": "1"}, True, "own balance"),
    ("YapBalance", {"available": "1", "locked": "0", "pending_deposits": "0", "pending_withdrawals": "0",
                    "total": "1", "community_id": U}, False, "balance is global, not per community"),
    ("ReserveReportSummary", reserve_summary, True, "reserve report totals"),
    ("ReserveReportSummary", dict(reserve_summary, members=[{"user_id": U, "balance": "1"}]), False,
     "reserve report must not list per-member balances"),
    ("ReserveReportSummary", dict(reserve_summary, liabilities={"members": "1", "suspense": "0",
                                                                "market_escrow": "1"}), False,
     "reserve report must not split member liabilities (escrow) (PRV-Y13a)"),
    ("PublicReserveStatus", pub_status, True, "public reserve status"),
    ("PublicReserveStatus", dict(pub_status, funded_members=12), False, "public status carries no member count"),
    ("PublicReserveStatus", dict(pub_status, notice="PROOF_OF_RESERVES"), False,
     "public status is labelled an operator statement, never a proof"),
    ("PublicReserveStatus", dict(pub_status, reconciliation=dict(recon, status="FAILED")), False,
     "reconciliation outcomes are PASS, INCONCLUSIVE, SHORTFALL, SURPLUS"),
    ("WithdrawalStatus", "CANCEL_PENDING_PROOF", True, "cancel waiting for a non-execution proof"),
    ("YapTxId", H64, True, "yap_tx_id: 64 lower-case hex"),
    ("YapTxId", H64.upper(), False, "yap_tx_id is lower-case"),
    ("CometbftTxHash", "ab" * 31, False, "cometbft_tx_hash is 32 bytes"),
    ("AccountDeletion", deletion, True, "closing deletion with a small balance left"),
    ("AccountDeletion", dict(deletion, status="PENDING", closing=None, grace_started_at=T, erase_at=T), True,
     "deletion in the grace period"),
    ("AccountDeletionRequest", {"confirm_email": "a@example.org", "forfeit_remaining_yap": True}, False,
     "no implicit forfeiture flag (API-D20)"),
    ("AccountDeletionRequest", {"confirm_email": "a@example.org", "remainder_handling": "SWEEP"}, False,
     "remaining balance is WITHDRAW, KEEP_CLAIMABLE or FORFEIT"),
    ("WithdrawalQuote", dict(quote, fees={"network_fee": "1000", "account_creation_fee": "0",
                                          "operator_paid_fee": "1000", "fee": "0"}, net_amount="10000000"), True,
     "fee-free final withdrawal while closing (SEC-W14)"),
    ("WithdrawalQuote", dict(quote, preview=False), False, "a withdrawal quote is always a preview"),
    ("WithdrawalQuote", quote, True, "withdrawal quote"),
    ("CommunityPolicy", dict(policy, allowance=1000), False, "no allowance in the YAP MVP"),
    ("CommunityPolicy", policy, True, "policy in yip"),
    ("CommunityPolicy", dict(policy, min_stake=10000), False, "policy amounts are yip strings"),
    ("Probability", 0, False, "probability 0 rejected"),
    ("Probability", 100, False, "probability 100 rejected"),
    ("Rational", {"num": 3, "den": 2}, True, "rational"),
    ("Rational", {"num": 3, "den": 0}, False, "rational with zero denominator"),
    ("NamedSettlementLine", dict(line, member=member), True, "open settlement line names its member"),
    ("SettlementLine", dict(line, member=member), False, "the caller's own line carries no member"),
    ("ProblemParams", {"flag": "exposure_frozen", "cause": "RESERVE_SHORTFALL", "operation": "STAKE"}, True,
     "freeze refusal params (public system state)"),
]
for schema, inst, ok, label in cases:
    valid = validator(schema).is_valid(inst)
    if valid != ok:
        errors.append(f"privacy/shape case failed: {label} ({schema}: expected {'valid' if ok else 'invalid'})")

if errors:
    print("\n".join("ERROR " + e for e in errors))
    sys.exit(1)
prio = {}
for item in doc["paths"].values():
    for m, op in item.items():
        if m in METHODS:
            prio[op.get("x-priority")] = prio.get(op.get("x-priority"), 0) + 1
print(f"contract checks OK: {len(seen_ids)} operations "
      f"(P0 {prio.get('P0', 0)}, P1 {prio.get('P1', 0)}, P2 {prio.get('P2', 0)}), {len(cases)} schema cases")
PY

echo "== 4/4 api.md §3.3 error-code operation counts recomputed from the YAML (PyYAML $PYYAML_VERSION; M1.6, O7)"
uv run --quiet --no-project --isolated --with "pyyaml==$PYYAML_VERSION" \
  python3 -I "$ROOT/docs/spec/tools/check_error_counts.py"
echo "All OpenAPI checks passed."
