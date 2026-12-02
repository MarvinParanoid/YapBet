#!/usr/bin/env python3
"""Generate and self-verify the YapBet canonical-format test vectors (docs/spec/vectors/crypto/).

Normative description: docs/spec/canonical-formats.md. This script contains
  * the record builders used to produce the vectors (deterministic: fixed TEST-ONLY seeds, derived salts), and
  * a reference verifier (section "Reference verifier") that re-checks every case it writes.
An independent verifier (Node.js built-ins only) is docs/spec/tools/verify_crypto_vectors.mjs.

ALL KEYS, HMAC KEYS AND SALTS IN THIS FILE ARE TEST-ONLY. They are public and MUST NEVER be used in any
deployment.

Run (from the repository root):
  uv run --no-project --with rfc8785==0.1.4 --with cryptography==50.0.2 \
      python docs/spec/tools/gen_crypto_vectors.py            # (re)write the vectors and self-verify
  ... gen_crypto_vectors.py --check                           # regenerate in memory, compare with files
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import hmac
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

OUT = Path(__file__).resolve().parents[1] / "vectors" / "crypto"

# ----------------------------------------------------------------------------------------------------------
# TEST-ONLY secrets
# ----------------------------------------------------------------------------------------------------------
TEST_SEED_KEY_A = bytes(range(0x00, 0x20))   # first log-signing key (TEST-ONLY)
TEST_SEED_KEY_B = bytes(range(0x40, 0x60))   # key introduced by routine rotation (TEST-ONLY)
TEST_SEED_KEY_C = bytes(range(0x60, 0x80))   # key introduced by compromise rotation (TEST-ONLY)
TEST_SEED_KEY_X = bytes(range(0xC0, 0xE0))   # key never announced (stands for an attacker) (TEST-ONLY)
TEST_K_MEMBER = bytes(range(0x80, 0xA0))     # HMAC key for cmid/pmid (TEST-ONLY)
TEST_SALT_SEED = bytes(range(0xA0, 0xC0))    # salts = HMAC-SHA-256(TEST_SALT_SEED, label) (TEST-ONLY)
OPERATOR_ID = "yapbet-test"


class VErr(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code


# ----------------------------------------------------------------------------------------------------------
# Encoding: restricted JCS profile
# ----------------------------------------------------------------------------------------------------------
def strict_loads(text: str):
    """Parse JSON text; reject duplicate member names and every number token."""

    def pairs(ps):
        d = {}
        for k, v in ps:
            if k in d:
                raise VErr("E_DUPLICATE_KEY", k)
            d[k] = v
        return d

    def num(s):
        raise VErr("E_JSON_NUMBER", s)

    try:
        return json.loads(text, object_pairs_hook=pairs, parse_int=num, parse_float=num, parse_constant=num)
    except VErr:
        raise
    except ValueError as e:
        raise VErr("E_JSON_SYNTAX", str(e)) from None


def _check_str(s: str, path: str):
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise VErr("E_INVALID_UNICODE", path) from None
    if not unicodedata.is_normalized("NFC", s):
        raise VErr("E_NOT_NFC", path)


def check_profile(v, path="$"):
    """Values allowed: object, array, string, true, false, null. Strings: valid Unicode, NFC."""
    if v is None or isinstance(v, bool):
        return
    if isinstance(v, (int, float)):
        raise VErr("E_JSON_NUMBER", path)
    if isinstance(v, str):
        _check_str(v, path)
        return
    if isinstance(v, list):
        for i, x in enumerate(v):
            check_profile(x, f"{path}[{i}]")
        return
    if isinstance(v, dict):
        for k, x in v.items():
            _check_str(k, f"{path}.<key>")
            check_profile(x, f"{path}.{k}")
        return
    raise VErr("E_BAD_VALUE", path)


def canon(v) -> bytes:
    check_profile(v)
    return rfc8785.dumps(v)


def th(tag: str, msg: bytes) -> bytes:
    """Tagged hash H(tag, msg) = SHA-256(u8(len(tag)) || tag || msg)."""
    t = tag.encode("ascii")
    assert 0 < len(t) < 256
    return hashlib.sha256(bytes([len(t)]) + t + msg).digest()


def tag_for(schema: str) -> str:
    m = re.fullmatch(r"yapbet\.([a-z][a-z-]*)/([1-9][0-9]*)", schema)
    if not m:
        raise VErr("E_SCHEMA_MISMATCH", schema)
    return f"YAPBET/v{m[2]}/{m[1]}"


def rhash(rec: dict) -> bytes:
    return th(tag_for(rec["schema"]), canon(rec))


PAYLOAD_TAG = "YAPBET/v1/log-payload"
SIG_TAG = b"YAPBET/v1/signature"
KEYID_TAG = "YAPBET/v1/key-id"
ZERO32 = "0" * 64


def payload_hash(p: dict) -> bytes:
    return th(PAYLOAD_TAG, canon(p))


def signed_bytes(key_id_hex: str, record_hash: bytes) -> bytes:
    return bytes([len(SIG_TAG)]) + SIG_TAG + bytes.fromhex(key_id_hex) + record_hash


def key_id_of(pub: bytes) -> str:
    return th(KEYID_TAG, b"\x00" + pub).hex()


def ed_verify(pub_hex: str, sig_hex: str, msg: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(bytes.fromhex(sig_hex), msg)
        return True
    except (InvalidSignature, ValueError):
        return False


class Key:
    def __init__(self, label, seed):
        self.label = label
        self.seed = seed
        self.priv = Ed25519PrivateKey.from_private_bytes(seed)
        self.pub = self.priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.pub_hex = self.pub.hex()
        self.kid = key_id_of(self.pub)

    def sign_hash(self, record_hash: bytes, as_kid=None) -> str:
        return self.priv.sign(signed_bytes(as_kid or self.kid, record_hash)).hex()

    def envelope(self, rec: dict, as_kid=None) -> dict:
        return {"record": rec, "key_id": as_kid or self.kid, "signature": self.sign_hash(rhash(rec), as_kid)}


KA, KB, KC, KX = (Key("A", TEST_SEED_KEY_A), Key("B", TEST_SEED_KEY_B), Key("C", TEST_SEED_KEY_C),
                  Key("X", TEST_SEED_KEY_X))


def salt(label: str) -> str:
    return hmac.new(TEST_SALT_SEED, label.encode(), hashlib.sha256).hexdigest()


def b32(b: bytes) -> str:
    return base64.b32encode(b).decode().lower().rstrip("=")


def uuid_bytes(u: str) -> bytes:
    return bytes.fromhex(u.replace("-", ""))


def cmid(community_id: str, user_id: str) -> str:
    return b32(hmac.new(TEST_K_MEMBER, b"yapbet/v1/cmid" + uuid_bytes(community_id) + uuid_bytes(user_id),
                        hashlib.sha256).digest()[:16])


def pmid(market_id: str, user_id: str) -> str:
    return b32(hmac.new(TEST_K_MEMBER, b"yapbet/v1/pmid" + uuid_bytes(market_id) + uuid_bytes(user_id),
                        hashlib.sha256).digest()[:16])


# ----------------------------------------------------------------------------------------------------------
# Record definitions (field name -> type). Every field is required; absent values are null ("?" types).
# ----------------------------------------------------------------------------------------------------------
UINT_MAX = 2**63 - 1
ATOM = {
    "u": re.compile(r"0|[1-9][0-9]{0,18}"),
    "p": re.compile(r"[1-9][0-9]?"),
    "id": re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"),
    "t": re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z"),
    "h": re.compile(r"[0-9a-f]{64}"),
    "sig": re.compile(r"[0-9a-f]{128}"),
    "m": re.compile(r"[a-z2-7]{26}"),
    "op": re.compile(r"[a-z0-9][a-z0-9-]{0,31}"),
    "lang": re.compile(r"[a-z]{2}"),
    "code": re.compile(r"[A-Z][A-Z0-9_]{0,39}"),
    "s": re.compile(r"(?s).{1,4000}"),
}
VOID = "CREATOR_CANCELLED,ADMIN_CANCELLED,MODERATION_REMOVED,RESOLVER_UNAVAILABLE,NO_ELIGIBLE_REVIEWER," \
       "CHALLENGE_NO_AGREEMENT,COMMUNITY_CLOSED"
ENUMS = {
    "side": "YES,NO", "outcome": "YES,NO,INVALID,CANCELLED", "proposal": "YES,NO,INVALID",
    "visibility": "OPEN,NAMES_HIDDEN", "role": "OWNER,ADMIN,MEMBER", "void": VOID,
    "skind": "WINNER,ONE_SIDED_REFUND,NO_STAKES,EVENT_VOID",
    "sreason": "WINNER,NO_WINNING_STAKE,NO_LOSING_STAKE,NO_STAKES,INVALID,CANCELLED",
    "decision": "CONFIRM,CHANGE,INVALID", "vote": "YES,NO,INVALID", "ambiguity": "RESOLVER_DECIDES,INVALID",
    "leafkind": "PREDICTION,FORECAST_REVISION", "rkind": "PREDICTION,FORECAST_REVISION,VOTE,CHALLENGE",
    "itemtype": "MARKET,CHALLENGE", "basis": "PROPOSAL_UNDISPUTED,DISPUTE_DECISION,EVENT_VOID",
    "residual": "LARGEST_REMAINDER", "evkind": "LINK,NOTE,IMAGE,CLAIM", "reason": "ROUTINE,COMPROMISE",
    "alg": "ED25519", "purpose": "LOG_SIGNING", "kstatus": "ACTIVE,RETIRED,COMPROMISED",
    "tree": "PREDICTION_SET,PAYOUT_LINES,VOTES", "proposer_role": "RESOLVER,ADMIN",
    "dstep": "REVIEWER,ADMIN,VOTE", "decided_by": "REVIEWER,ADMIN,VOTE",
    "hdecided_by": "PARTIES,ARBITER,DECIDER,NONE",
    "modtarget": "MARKET,CHALLENGE,COMMENT,EVIDENCE,MEMBER", "modaction": "HIDE,REMOVE,RESTORE,APPROVE,REJECT",
    "notice": "RESTORE_FROM_BACKUP,KEY_COMPROMISE,SETTLEMENT_FROZEN,SETTLEMENT_UNFROZEN",
}
ENUMS = {k: v.split(",") for k, v in ENUMS.items()}

OBJ = {
    "pos": {"index": "u", "entry_hash": "h"},
    "vote": {"voter": "m", "vote": "e:vote"},
    "tally": {"yes": "u", "no": "u", "invalid": "u"},
    "keyrec": {"key_id": "h", "algorithm": "e:alg", "public_key": "h", "purpose": "e:purpose",
               "status": "e:kstatus", "activated_at": "t", "retired_at": "t?", "compromised_since": "t?",
               "introduced_by": "h?"},
}

RECORDS = {
    "yapbet.policy/1": {"community_id": "id", "policy_version": "u", "allowance": "u", "min_stake": "u",
                        "stake_cap": "u", "dispute_window_seconds": "u", "resolver_may_predict": "b",
                        "subject_may_predict": "b", "default_visibility": "e:visibility",
                        "members_may_invite": "b", "challenges_enabled": "b", "member_markets_allowed": "b",
                        "effective_at": "t"},
    "yapbet.rules/1": {"community_id": "id", "market_id": "id", "rules_version": "u", "creator": "m",
                       "question": "s", "yes_means": "s", "source": "s", "language": "lang", "close_at": "t",
                       "resolve_by": "t", "resolver": "m", "reviewer": "m?", "ambiguity_rule": "e:ambiguity",
                       "visibility": "e:visibility", "subject": "m?", "subject_consented_at": "t?",
                       "resolver_may_predict": "b", "subject_may_predict": "b", "min_stake": "u",
                       "stake_cap": "u", "dispute_window_seconds": "u", "policy_version": "u", "opened_at": "t",
                       "salt": "h"},
    "yapbet.clarification/1": {"community_id": "id", "market_id": "id", "rules_version": "u", "prev_hash": "h",
                               "author": "m", "text": "s", "created_at": "t", "salt": "h"},
    "yapbet.prediction-leaf/1": {"community_id": "id", "market_id": "id", "seq": "u?", "kind": "e:leafkind",
                                 "visibility": "e:visibility", "participant": "m", "side": "e:side?",
                                 "stake": "u?", "probability": "p?", "accepted_at": "t", "rules_hash": "h",
                                 "salt": "h"},
    "yapbet.receipt/1": {"community_id": "id", "receipt_id": "id", "kind": "e:rkind", "item_type": "e:itemtype",
                         "item_id": "id", "recipient": "m", "issued_at": "t",
                         "leaf": "leafitem?", "leaf_hash": "h?", "log_entry": "o:pos?",
                         "head": "o:pos", "party_probability": "p?"},
    "yapbet.prediction-set/1": {"community_id": "id", "market_id": "id", "visibility": "e:visibility",
                                "rules_hash": "h", "closed_at": "t", "root": "h", "leaf_count": "u?",
                                "total_yes": "u?", "total_no": "u?", "totals_commitment": "h?"},
    "yapbet.set-totals/1": {"community_id": "id", "market_id": "id", "leaf_count": "u", "total_yes": "u",
                            "total_no": "u", "salt": "h"},
    "yapbet.resolution/1": {"community_id": "id", "market_id": "id", "checkpoint_hash": "h",
                            "outcome": "e:outcome", "event_time": "t?", "basis": "e:basis", "void_cause": "e:void?",
                            "proposal_entry": "o:pos?", "decision_entry": "o:pos?", "evidence_hashes": "L:h",
                            "finalized_at": "t"},
    "yapbet.settlement/1": {"community_id": "id", "market_id": "id", "visibility": "e:visibility",
                            "checkpoint_hash": "h", "resolution_hash": "h", "outcome": "e:outcome",
                            "event_time": "t?", "kind": "e:skind", "reason": "e:sreason", "void_cause": "e:void?",
                            "scored": "b", "rake_bps": "u", "residual_policy": "e:residual", "total": "u?",
                            "eligible_total": "u?", "late_refund_total": "u?", "winning_pool": "u?",
                            "losing_pool": "u?", "residual": "u?", "line_count": "u?", "totals_commitment": "h?",
                            "output_root": "h", "settled_at": "t"},
    "yapbet.settlement-totals/1": {"community_id": "id", "market_id": "id", "total": "u", "eligible_total": "u",
                                   "late_refund_total": "u", "winning_pool": "u?", "losing_pool": "u?",
                                   "residual": "u", "line_count": "u", "salt": "h"},
    "yapbet.payout-line/1": {"community_id": "id", "market_id": "id", "participant": "m", "side": "e:side",
                             "stake_total": "u", "eligible_stake": "u", "late_refund": "u", "payout": "u",
                             "residual_share": "u", "amount": "u", "first_seq": "u", "salt": "h"},
    "yapbet.vote/1": {"community_id": "id", "market_id": "id", "dispute_id": "id", "voter": "m", "vote": "e:vote",
                      "cast_at": "t", "salt": "h"},
    "yapbet.audit-head/1": {"operator_id": "op", "seq": "u", "entry_hash": "h", "signed_at": "t"},
    "yapbet.evidence/1": {"community_id": "id", "item_type": "e:itemtype", "item_id": "id", "kind": "e:evkind",
                          "content_sha256": "h", "media_type": "s?", "added_by": "m", "added_at": "t",
                          "salt": "h"},
    "yapbet.challenge-terms/1": {"community_id": "id", "challenge_id": "id", "terms_version": "u",
                                 "proposer": "m", "opponent": "m", "arbiter": "m?", "claim": "s", "yes_means": "s",
                                 "source": "s", "language": "lang", "proposer_side": "e:side", "a": "u", "c": "u",
                                 "accept_deadline": "t", "close_at": "t", "dispute_window_seconds": "u",
                                 "policy_version": "u", "created_at": "t", "salt": "h"},
    "yapbet.log-entry/1": {"community_id": "id", "index": "u", "prev_hash": "h", "type": "e:logtype",
                           "logged_at": "t", "payload_hash": "h"},
    "yapbet.head/1": {"community_id": "id", "index": "u", "entry_hash": "h", "signed_at": "t"},
    "yapbet.key-rotation/1": {"operator_id": "op", "old_key_id": "h", "new_key_id": "h", "new_public_key": "h",
                              "reason": "e:reason", "effective_at": "t", "compromised_since": "t?"},
    "yapbet.key-set/1": {"operator_id": "op", "issued_at": "t", "keys": "L:o:keyrec"},
    "yapbet.inclusion-proof/1": {"tree": "e:tree", "community_id": "id", "market_id": "id", "leaf_index": "u",
                                 "tree_size": "u", "path": "L:h", "item": "item"},
    "yapbet.export/1": {"community_id": "id", "member": "m", "exported_at": "t",
                        "key_set": "env:yapbet.key-set/1", "log": "L:logitem", "heads": "L:env:yapbet.head/1",
                        "documents": "L:doc", "receipts": "L:env:yapbet.receipt/1",
                        "proofs": "L:r:yapbet.inclusion-proof/1"},
}
for _s, _f in RECORDS.items():
    RECORDS[_s] = {"schema": "const", **_f}

_LEAF = "r:yapbet.prediction-leaf/1"
PAYLOADS = {
    "COMMUNITY_CREATED": {"owner": "m", "operator_id": "op", "key_id": "h", "policy": "r:yapbet.policy/1"},
    "POLICY_CHANGED": {"changed_by": "m", "policy": "r:yapbet.policy/1"},
    "INVITATION_CREATED": {"invitation_id": "id", "created_by": "m", "expires_at": "t", "max_uses": "u"},
    "INVITATION_REVOKED": {"invitation_id": "id", "revoked_by": "m"},
    "MEMBER_JOINED": {"member": "m", "role": "e:role", "allowance": "u", "invitation_id": "id?"},
    "MEMBER_LEFT": {"member": "m"},
    "MEMBER_REMOVED": {"member": "m", "removed_by": "m"},
    "ROLE_CHANGED": {"member": "m", "old_role": "e:role", "new_role": "e:role", "changed_by": "m"},
    "COMMUNITY_CLOSED": {"closed_by": "m"},
    "KEY_ROTATED": {"rotation": "r:yapbet.key-rotation/1", "old_key_signature": "sig", "new_key_signature": "sig"},
    "MARKET_OPENED": {"market_id": "id", "rules_hash": "h", "visibility": "e:visibility", "creator": "m",
                      "resolver": "m", "close_at": "t"},
    "RULES_CLARIFIED": {"market_id": "id", "rules_version": "u", "prev_hash": "h", "clarification_hash": "h"},
    "PREDICTION_ACCEPTED": {"leaf": _LEAF},
    "FORECAST_REVISED": {"leaf": _LEAF},
    "MARKET_CLOSED": {"checkpoint": "r:yapbet.prediction-set/1"},
    "RESOLUTION_PROPOSED": {"market_id": "id", "proposer": "m", "proposer_role": "e:proposer_role",
                            "outcome": "e:proposal", "event_time": "t?", "evidence_hashes": "L:h",
                            "window_ends_at": "t"},
    "DISPUTE_OPENED": {"market_id": "id", "dispute_id": "id", "claimant": "m", "claim_hash": "h"},
    "DISPUTE_JOINED": {"market_id": "id", "dispute_id": "id", "claimant": "m", "claim_hash": "h"},
    "DISPUTE_DECIDER_ASSIGNED": {"market_id": "id", "dispute_id": "id", "step": "e:dstep", "decider": "m?",
                                 "deadline": "t"},
    "DISPUTE_DECIDED": {"market_id": "id", "dispute_id": "id", "decided_by": "e:decided_by", "decider": "m?",
                        "decision": "e:decision", "outcome": "e:proposal", "event_time": "t?",
                        "votes": "L:o:vote", "tally": "o:tally?", "votes_root": "h?",
                        "reason_hash": "h?"},
    "MARKET_SETTLED": {"resolution": "r:yapbet.resolution/1", "settlement": "r:yapbet.settlement/1",
                       "checkpoint": "r:yapbet.prediction-set/1?", "lines": "L:r:yapbet.payout-line/1"},
    "MODERATION_ACTION": {"case_id": "id", "target_type": "e:modtarget", "target_id": "s",
                          "action": "e:modaction", "reason_code": "code"},
    "OPERATOR_NOTICE": {"notice_id": "id", "kind": "e:notice", "valid_through": "o:pos?", "reference_hash": "h?",
                        "detail_hash": "h?"},
    "POINTS_CORRECTED": {"correction_id": "id", "member": "m", "amount": "u", "reason_hash": "h", "ref": "o:pos?"},
    "CHALLENGE_CREATED": {"challenge_id": "id", "terms_hash": "h", "proposer": "m", "opponent": "m",
                          "arbiter": "m?", "proposer_side": "e:side", "a": "u", "c": "u", "accept_deadline": "t",
                          "close_at": "t"},
    "CHALLENGE_ACCEPTED": {"challenge_id": "id", "accepted": "u", "matched": "u", "released": "u"},
    "CHALLENGE_DECLINED": {"challenge_id": "id", "released": "u"},
    "CHALLENGE_WITHDRAWN": {"challenge_id": "id", "released": "u"},
    "CHALLENGE_EXPIRED": {"challenge_id": "id", "released": "u"},
    "CHALLENGE_CANCELLED": {"challenge_id": "id", "refund_proposer": "u", "refund_opponent": "u"},
    "CHALLENGE_CLOSED": {"challenge_id": "id"},
    "CHALLENGE_OUTCOME_PROPOSED": {"challenge_id": "id", "proposer": "m", "outcome": "e:proposal",
                                   "event_time": "t?", "evidence_hashes": "L:h", "window_ends_at": "t"},
    "CHALLENGE_DISPUTED": {"challenge_id": "id", "disputed_by": "m", "claim_hash": "h", "decider": "m?",
                           "agreement_deadline": "t?"},
    "CHALLENGE_DECIDER_ASSIGNED": {"challenge_id": "id", "decider": "m", "decider_deadline": "t"},
    "CHALLENGE_SETTLED": {"challenge_id": "id", "outcome": "e:outcome", "decided_by": "e:hdecided_by",
                          "decision": "e:decision?", "void_cause": "e:void?", "payout_proposer": "u",
                          "payout_opponent": "u"},
}
ENUMS["logtype"] = list(PAYLOADS)
DOC_SCHEMAS = ["yapbet.policy/1", "yapbet.rules/1", "yapbet.clarification/1", "yapbet.evidence/1",
               "yapbet.challenge-terms/1"]


def check_value(v, t: str, path: str):
    nullable = t.endswith("?")
    if nullable:
        t = t[:-1]
    if v is None:
        if nullable:
            return
        raise VErr("E_BAD_VALUE", f"{path} is null")
    if t in ATOM:
        if not isinstance(v, str) or not ATOM[t].fullmatch(v):
            raise VErr("E_BAD_VALUE", path)
        if t == "u" and int(v) > UINT_MAX:
            raise VErr("E_BAD_VALUE", path)
        if t == "t":
            try:
                datetime.strptime(v, "%Y-%m-%dT%H:%M:%S.%fZ")
            except ValueError:
                raise VErr("E_BAD_VALUE", path) from None
    elif t == "b":
        if not isinstance(v, bool):
            raise VErr("E_BAD_VALUE", path)
    elif t.startswith("e:"):
        if v not in ENUMS[t[2:]]:
            raise VErr("E_BAD_VALUE", path)
    elif t.startswith("L:"):
        if not isinstance(v, list):
            raise VErr("E_BAD_VALUE", path)
        for i, x in enumerate(v):
            check_value(x, t[2:], f"{path}[{i}]")
    elif t.startswith("r:"):
        check_record(v, t[2:], path)
    elif t.startswith("o:"):
        check_fields(v, OBJ[t[2:]], path)
    elif t.startswith("env:"):
        check_envelope(v, t[4:], path)
    elif t in ("item", "leafitem"):
        sch = v.get("schema") if isinstance(v, dict) else None
        allowed = ["yapbet.prediction-leaf/1", "yapbet.vote/1"] + (["yapbet.payout-line/1"] if t == "item" else [])
        if sch not in allowed:
            raise VErr("E_SCHEMA_MISMATCH", path)
        check_record(v, sch, path)
    elif t == "doc":
        sch = v.get("schema") if isinstance(v, dict) else None
        if sch not in DOC_SCHEMAS:
            raise VErr("E_SCHEMA_MISMATCH", path)
        check_record(v, sch, path)
    elif t == "logitem":
        check_logitem(v, path)
    else:
        raise AssertionError(t)


def check_fields(obj, spec: dict, path: str):
    if not isinstance(obj, dict):
        raise VErr("E_BAD_VALUE", path)
    extra = sorted(set(obj) - set(spec))
    if extra:
        raise VErr("E_UNKNOWN_FIELD", f"{path}.{extra[0]}")
    missing = [k for k in spec if k not in obj]
    if missing:
        raise VErr("E_MISSING_FIELD", f"{path}.{missing[0]}")
    for k, t in spec.items():
        if t != "const":
            check_value(obj[k], t, f"{path}.{k}")


def check_record(obj, schema: str, path="$"):
    if not isinstance(obj, dict) or obj.get("schema") != schema:
        raise VErr("E_SCHEMA_MISMATCH", f"{path} expected {schema}")
    check_fields(obj, RECORDS[schema], path)
    sem = SEMANTIC.get(schema)
    if sem:
        sem(obj, path)


def check_envelope(env, schema: str, path="$"):
    if not isinstance(env, dict):
        raise VErr("E_BAD_VALUE", path)
    extra = sorted(set(env) - {"record", "key_id", "signature"})
    if extra:
        raise VErr("E_UNKNOWN_FIELD", f"{path}.{extra[0]}")
    for k in ("record", "key_id", "signature"):
        if k not in env:
            raise VErr("E_MISSING_FIELD", f"{path}.{k}")
    check_record(env["record"], schema, f"{path}.record")
    check_value(env["key_id"], "h", f"{path}.key_id")
    check_value(env["signature"], "sig", f"{path}.signature")


def check_logitem(it, path):
    if not isinstance(it, dict):
        raise VErr("E_BAD_VALUE", path)
    extra = sorted(set(it) - {"entry", "payload"})
    if extra:
        raise VErr("E_UNKNOWN_FIELD", f"{path}.{extra[0]}")
    for k in ("entry", "payload"):
        if k not in it:
            raise VErr("E_MISSING_FIELD", f"{path}.{k}")
    check_record(it["entry"], "yapbet.log-entry/1", f"{path}.entry")
    if it["payload"] is not None:
        check_fields(it["payload"], PAYLOADS[it["entry"]["type"]], f"{path}.payload")


def _sem_leaf(o, path):
    if (o["seq"] is None) != (o["visibility"] == "NAMES_HIDDEN"):
        raise VErr("E_BAD_VALUE", f"{path}: seq iff OPEN")
    if o["kind"] == "PREDICTION":
        if o["side"] is None or o["stake"] is None or o["stake"] == "0":
            raise VErr("E_BAD_VALUE", f"{path}: prediction needs side and stake >= 1")
    elif o["side"] is not None or o["stake"] is not None:
        raise VErr("E_BAD_VALUE", f"{path}: revision has no side/stake")


def _sem_receipt(o, path):
    market = o["kind"] in ("PREDICTION", "FORECAST_REVISION", "VOTE")
    if market != (o["item_type"] == "MARKET"):
        raise VErr("E_BAD_VALUE", f"{path}: kind/item_type")
    if market:
        if o["leaf"] is None or o["leaf_hash"] is None or o["party_probability"] is not None:
            raise VErr("E_BAD_VALUE", f"{path}: market receipt fields")
        if (o["kind"] == "VOTE") != (o["leaf"]["schema"] == "yapbet.vote/1"):
            raise VErr("E_BAD_VALUE", f"{path}: kind/leaf schema")
    elif o["leaf"] is not None or o["leaf_hash"] is not None or o["log_entry"] is None:
        raise VErr("E_BAD_VALUE", f"{path}: challenge receipt fields")


def _sem_rotation(o, path):
    if (o["reason"] == "COMPROMISE") != (o["compromised_since"] is not None):
        raise VErr("E_BAD_VALUE", f"{path}: compromised_since iff COMPROMISE")


OPEN_SET = ("leaf_count", "total_yes", "total_no")
OPEN_ST = ("total", "eligible_total", "late_refund_total", "residual", "line_count")


def _sem_set(o, path):
    hidden = o["visibility"] == "NAMES_HIDDEN"
    if any((o[k] is None) != hidden for k in OPEN_SET) or (o["totals_commitment"] is None) == hidden:
        raise VErr("E_BAD_VALUE", f"{path}: totals inline iff OPEN, commitment iff NAMES_HIDDEN")


def _sem_settlement(o, path):
    hidden = o["visibility"] == "NAMES_HIDDEN"
    pools = ("winning_pool", "losing_pool")
    if any((o[k] is None) != hidden for k in OPEN_ST) or (o["totals_commitment"] is None) == hidden:
        raise VErr("E_BAD_VALUE", f"{path}: totals inline iff OPEN, commitment iff NAMES_HIDDEN")
    if not hidden and any((o[k] is None) != (o["kind"] == "EVENT_VOID") for k in pools):
        raise VErr("E_BAD_VALUE", f"{path}: pools null iff EVENT_VOID")
    if hidden and any(o[k] is not None for k in pools):
        raise VErr("E_BAD_VALUE", f"{path}: pools hidden")


SEMANTIC = {"yapbet.prediction-set/1": _sem_set, "yapbet.settlement/1": _sem_settlement,
            "yapbet.prediction-leaf/1": _sem_leaf, "yapbet.receipt/1": _sem_receipt,
            "yapbet.key-rotation/1": _sem_rotation}


# ----------------------------------------------------------------------------------------------------------
# Merkle tree (RFC 9162 section 2.1) over 32-byte item hashes
# ----------------------------------------------------------------------------------------------------------
def sha(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


def _k(n):
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def mth(ds):
    n = len(ds)
    if n == 0:
        return sha(b"")
    if n == 1:
        return sha(b"\x00" + ds[0])
    k = _k(n)
    return sha(b"\x01" + mth(ds[:k]) + mth(ds[k:]))


def mpath(m, ds):
    n = len(ds)
    if n <= 1:
        return []
    k = _k(n)
    if m < k:
        return mpath(m, ds[:k]) + [mth(ds[k:])]
    return mpath(m - k, ds[k:]) + [mth(ds[:k])]


def merkle_verify(index: int, size: int, item_hash: bytes, path: list, root: bytes) -> bool:
    if index >= size:
        return False
    fn, sn, r = index, size - 1, sha(b"\x00" + item_hash)
    for p in path:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = sha(b"\x01" + p + r)
            if not fn & 1:
                while not (fn & 1) and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            r = sha(b"\x01" + r + p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == root


# ----------------------------------------------------------------------------------------------------------
# Settlement (binary pari-mutuel, zero rake, largest remainder) -- port of the M0.2 reference rules
# ----------------------------------------------------------------------------------------------------------
def settle(leaves, outcome, event_time):
    """accounting-invariants.md section 5.2 for the prediction leaves of one market.

    Returns (summary, lines): summary values are decimal strings (None for the pools of an event void); lines are
    payout-line fields without community_id, market_id and salt, ordered by the member's first seq."""
    void = outcome in ("INVALID", "CANCELLED")
    cutoff = None if void else event_time
    parts = {}
    if all(x["seq"] is not None for x in leaves):
        ordered = [(int(x["seq"]), x) for x in sorted(leaves, key=lambda x: int(x["seq"]))]
    else:  # names hidden: leaves carry no seq; the operator's internal order is the given list order
        ordered = list(enumerate(leaves, 1))
    for seq, lf in ordered:
        if lf["kind"] != "PREDICTION":
            continue
        p = parts.get(lf["participant"])
        if p is None:
            p = parts[lf["participant"]] = {"side": lf["side"], "stake": 0, "late": 0,
                                            "first_seq": seq, "first_elig": None}
        st = int(lf["stake"])
        p["stake"] += st
        if cutoff is not None and lf["accepted_at"] >= cutoff:
            p["late"] += st
        elif p["first_elig"] is None:
            p["first_elig"] = seq
    pool = {"YES": 0, "NO": 0}
    for p in parts.values():
        pool[p["side"]] += p["stake"] - p["late"]
    T = pool["YES"] + pool["NO"]
    payout = {pid: p["stake"] - p["late"] for pid, p in parts.items()}   # refund of the eligible stake
    share = {pid: 0 for pid in parts}
    W = L = residual = 0
    if void:
        kind, reason = "EVENT_VOID", outcome
    elif T == 0:
        kind, reason = "NO_STAKES", "NO_STAKES"
    else:
        W = pool[outcome]
        L = T - W
        if W == 0:
            kind, reason = "ONE_SIDED_REFUND", "NO_WINNING_STAKE"
        elif L == 0:
            kind, reason = "ONE_SIDED_REFUND", "NO_LOSING_STAKE"
        else:
            kind = reason = "WINNER"
            rems = []
            for pid, p in parts.items():
                elig = p["stake"] - p["late"]
                payout[pid] = 0
                if p["side"] == outcome and elig > 0:
                    q, r = divmod(T * elig, W)
                    payout[pid] = q
                    rems.append((-r, p["first_elig"], pid))
            residual = T - sum(payout.values())
            assert 0 <= residual < max(1, len(rems))
            rems.sort()
            for _, _, pid in rems[:residual]:
                payout[pid] += 1
                share[pid] = 1
    total = sum(p["stake"] for p in parts.values())
    late = sum(p["late"] for p in parts.values())
    assert sum(payout.values()) + late == total
    summary = {"kind": kind, "reason": reason, "scored": kind != "EVENT_VOID", "total": str(total),
               "eligible_total": str(T), "late_refund_total": str(late),
               "winning_pool": None if void else str(W), "losing_pool": None if void else str(L),
               "residual": str(residual)}
    lines = []
    for pid, p in sorted(parts.items(), key=lambda kv: kv[1]["first_seq"]):
        lines.append({"participant": pid, "side": p["side"], "stake_total": str(p["stake"]),
                      "eligible_stake": str(p["stake"] - p["late"]), "late_refund": str(p["late"]),
                      "payout": str(payout[pid]), "residual_share": str(share[pid]),
                      "amount": str(payout[pid] + p["late"]), "first_seq": str(p["first_seq"])})
    return summary, lines


# ----------------------------------------------------------------------------------------------------------
# Reference verifier
# ----------------------------------------------------------------------------------------------------------
def load(inp, obj_key, text_key):
    if text_key in inp:
        return strict_loads(inp[text_key])
    return inp[obj_key]


class Timeline:
    def __init__(self, root):
        check_fields(root, {"key_id": "h", "public_key": "h", "activated_at": "t"}, "$.trust.root_key")
        if key_id_of(bytes.fromhex(root["public_key"])) != root["key_id"]:
            raise VErr("E_ROTATION_INVALID", "root key id")
        self.keys = [{"key_id": root["key_id"], "public_key": root["public_key"],
                      "activated_at": root["activated_at"], "retired_at": None, "distrust_from": None,
                      "introduced_by": None}]
        self.applied = {}

    def get(self, kid):
        for k in self.keys:
            if k["key_id"] == kid:
                return k
        return None

    def apply(self, payload, path="$"):
        """payload = {rotation, old_key_signature, new_key_signature} (structure already checked)."""
        rot = payload["rotation"]
        rh = rhash(rot)
        if rh.hex() in self.applied:
            return rh.hex()
        cur = self.keys[-1]
        new_pub = rot["new_public_key"]
        ok = (rot["old_key_id"] == cur["key_id"]
              and key_id_of(bytes.fromhex(new_pub)) == rot["new_key_id"]
              and self.get(rot["new_key_id"]) is None
              and rot["effective_at"] > cur["activated_at"]
              and (rot["compromised_since"] is None
                   or cur["activated_at"] <= rot["compromised_since"] <= rot["effective_at"])
              and ed_verify(cur["public_key"], payload["old_key_signature"], signed_bytes(cur["key_id"], rh))
              and ed_verify(new_pub, payload["new_key_signature"], signed_bytes(rot["new_key_id"], rh)))
        if not ok:
            raise VErr("E_ROTATION_INVALID", path)
        cur["retired_at"] = rot["effective_at"]
        cur["distrust_from"] = rot["compromised_since"]
        self.keys.append({"key_id": rot["new_key_id"], "public_key": new_pub, "activated_at": rot["effective_at"],
                          "retired_at": None, "distrust_from": None, "introduced_by": rh.hex()})
        self.applied[rh.hex()] = rot
        return rh.hex()

    def verify(self, env, t):
        """Signature on an envelope plus key validity at time t."""
        k = self.get(env["key_id"])
        if k is None:
            raise VErr("E_UNKNOWN_KEY", env["key_id"])
        if not ed_verify(k["public_key"], env["signature"], signed_bytes(k["key_id"], rhash(env["record"]))):
            raise VErr("E_SIGNATURE_INVALID")
        if t < k["activated_at"]:
            raise VErr("E_KEY_NOT_ACTIVE")
        if k["distrust_from"] is not None and t >= k["distrust_from"]:
            raise VErr("E_KEY_COMPROMISED")
        if k["retired_at"] is not None and t >= k["retired_at"]:
            raise VErr("E_KEY_ROTATED_OUT")
        return k


def build_timeline(trust):
    tl = Timeline(trust["root_key"])
    for i, rp in enumerate(trust.get("rotations", [])):
        check_fields(rp, PAYLOADS["KEY_ROTATED"], f"$.trust.rotations[{i}]")
        tl.apply(rp, f"$.trust.rotations[{i}]")
    return tl


def op_verify_key_chain(inp):
    check_profile(inp)
    tl = build_timeline(inp["trust"])
    return {"keys": [{"key_id": k["key_id"], "activated_at": k["activated_at"], "retired_at": k["retired_at"],
                      "distrust_from": k["distrust_from"]} for k in tl.keys]}


def receipt_core(env, tl, expect):
    check_envelope(env, "yapbet.receipt/1")
    rec = env["record"]
    tl.verify(env, rec["issued_at"])
    if rec["leaf"] is not None:
        lf = rec["leaf"]
        if rhash(lf).hex() != rec["leaf_hash"]:
            raise VErr("E_HASH_MISMATCH", "leaf_hash")
        if lf["community_id"] != rec["community_id"] or lf["market_id"] != rec["item_id"]:
            raise VErr("E_CONTEXT_MISMATCH", "leaf binding")
        if lf["schema"] == "yapbet.vote/1":
            if lf["cast_at"] != rec["issued_at"] or lf["voter"] != rec["recipient"] or rec["log_entry"] is not None:
                raise VErr("E_BAD_VALUE", "vote receipt")
        elif lf["kind"] != rec["kind"] or lf["accepted_at"] != rec["issued_at"]:
            raise VErr("E_BAD_VALUE", "leaf kind/time")
        elif lf["visibility"] == "OPEN":
            if rec["log_entry"] is None or rec["head"] != rec["log_entry"] or lf["participant"] != rec["recipient"]:
                raise VErr("E_BAD_VALUE", "open receipt")
        elif rec["log_entry"] is not None:
            raise VErr("E_BAD_VALUE", "names-hidden receipt has no log entry")
    if rec["community_id"] != expect["community_id"] or rec["item_id"] != expect["item_id"]:
        raise VErr("E_CONTEXT_MISMATCH", "expected context")
    if expect.get("recipient") is not None and rec["recipient"] != expect["recipient"]:
        raise VErr("E_CONTEXT_MISMATCH", "recipient")
    return rhash(rec).hex()


def op_verify_receipt(inp):
    env = load(inp, "envelope", "envelope_text")
    check_profile(env)
    check_profile(inp["trust"])
    tl = build_timeline(inp["trust"])
    return {"record_hash": receipt_core(env, tl, inp["expect"])}


def _walk_community(v, community, path):
    if isinstance(v, dict):
        if "community_id" in v and v["community_id"] != community:
            raise VErr("E_CONTEXT_MISMATCH", path)
        for k, x in v.items():
            _walk_community(x, community, f"{path}.{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _walk_community(x, community, f"{path}[{i}]")


def log_core(items, heads, start, community, tl):
    if not isinstance(items, list) or not isinstance(heads, list):
        raise VErr("E_BAD_VALUE", "entries/heads")
    prev, expect, last_t = start["prev_hash"], int(start["index"]), None
    hashes, rot_index = {}, {}
    for i, it in enumerate(items):
        path = f"$.entries[{i}]"
        check_logitem(it, path)
        e, p = it["entry"], it["payload"]
        if e["community_id"] != community:
            raise VErr("E_CONTEXT_MISMATCH", path)
        if int(e["index"]) != expect:
            raise VErr("E_CHAIN_INDEX", f"{path}: expected {expect}")
        if e["prev_hash"] != prev:
            raise VErr("E_CHAIN_LINK", path)
        if last_t is not None and e["logged_at"] < last_t:
            raise VErr("E_TIME_ORDER", path)
        if p is None:
            if e["type"] == "KEY_ROTATED":
                raise VErr("E_BAD_VALUE", f"{path}: KEY_ROTATED payload cannot be withheld")
        else:
            if payload_hash(p).hex() != e["payload_hash"]:
                raise VErr("E_HASH_MISMATCH", f"{path}.payload")
            _walk_community(p, community, f"{path}.payload")
            if e["type"] == "KEY_ROTATED":
                if p["rotation"]["effective_at"] > e["logged_at"] or p["rotation"]["operator_id"] != OPERATOR_ID:
                    raise VErr("E_ROTATION_INVALID", path)
                old = p["rotation"]["old_key_id"]
                tl.apply(p, path)
                rot_index.setdefault(old, expect)
        h = rhash(e).hex()
        hashes[expect] = h
        prev, last_t, expect = h, e["logged_at"], expect + 1
    verified_to = None
    for i, env in enumerate(heads):
        path = f"$.heads[{i}]"
        check_envelope(env, "yapbet.head/1", path)
        r = env["record"]
        if r["community_id"] != community:
            raise VErr("E_CONTEXT_MISMATCH", path)
        tl.verify(env, r["signed_at"])
        idx = int(r["index"])
        if env["key_id"] in rot_index and idx >= rot_index[env["key_id"]]:
            raise VErr("E_KEY_ROTATED_OUT", f"{path}: index after rotation")
        if hashes.get(idx) != r["entry_hash"]:
            raise VErr("E_HEAD_MISMATCH", path)
        verified_to = idx if verified_to is None else max(verified_to, idx)
    return {"verified_to": None if verified_to is None else str(verified_to),
            "last_entry_hash": prev}, hashes


def op_verify_log(inp):
    items = load(inp, "entries", "entries_text")
    check_profile(items)
    check_profile(inp["heads"])
    tl = build_timeline(inp["trust"])
    check_fields(inp["start"], {"index": "u", "prev_hash": "h"}, "$.start")
    res, _ = log_core(items, inp["heads"], inp["start"], inp["community_id"], tl)
    return res


def op_compare_heads(inp):
    check_profile(inp)
    a, b = inp["a"], inp["b"]
    tl = build_timeline(inp["trust"])
    for env in (a, b):
        check_envelope(env, "yapbet.head/1")
        tl.verify(env, env["record"]["signed_at"])
    ra, rb = a["record"], b["record"]
    if ra["community_id"] != rb["community_id"]:
        raise VErr("E_CONTEXT_MISMATCH")
    if ra["index"] == rb["index"] and ra["entry_hash"] != rb["entry_hash"]:
        raise VErr("E_EQUIVOCATION", f"index {ra['index']}")
    return {"comparable": ra["index"] == rb["index"]}


def op_merkle_root(inp):
    check_profile(inp)
    ds = []
    for i, it in enumerate(inp["items"]):
        check_value(it, "item", f"$.items[{i}]")
        ds.append(rhash(it))
    return {"item_hashes": [d.hex() for d in ds], "root": mth(ds).hex()}


def inclusion_core(proof, root_hex, expect):
    check_record(proof, "yapbet.inclusion-proof/1")
    item = proof["item"]
    want = {"PREDICTION_SET": "yapbet.prediction-leaf/1", "PAYOUT_LINES": "yapbet.payout-line/1",
            "VOTES": "yapbet.vote/1"}[proof["tree"]]
    if item["schema"] != want:
        raise VErr("E_SCHEMA_MISMATCH", "proof item")
    if (proof["tree"] != expect["tree"] or proof["community_id"] != expect["community_id"]
            or proof["market_id"] != expect["market_id"] or item["community_id"] != proof["community_id"]
            or item["market_id"] != proof["market_id"]):
        raise VErr("E_CONTEXT_MISMATCH", "proof context")
    idx, size = int(proof["leaf_index"]), int(proof["tree_size"])
    if proof["tree"] == "PREDICTION_SET" and item["seq"] is not None and idx != int(item["seq"]) - 1:
        raise VErr("E_MERKLE_PROOF_INVALID", "leaf_index != seq - 1")
    if expect.get("tree_size") is not None and size != int(expect["tree_size"]):
        raise VErr("E_MERKLE_PROOF_INVALID", "tree_size")
    if not merkle_verify(idx, size, rhash(item), [bytes.fromhex(p) for p in proof["path"]],
                         bytes.fromhex(root_hex)):
        raise VErr("E_MERKLE_PROOF_INVALID")
    return {"item_hash": rhash(item).hex()}


def op_verify_inclusion(inp):
    check_profile(inp)
    check_value(inp["root"], "h", "$.root")
    return inclusion_core(inp["proof"], inp["root"], inp["expect"])


def settlement_core(rules, leaves, cp, res, st, lines):
    check_record(rules, "yapbet.rules/1", "$.rules")
    for i, lf in enumerate(leaves):
        check_record(lf, "yapbet.prediction-leaf/1", f"$.leaves[{i}]")
    check_record(cp, "yapbet.prediction-set/1", "$.checkpoint")
    check_record(res, "yapbet.resolution/1", "$.resolution")
    check_record(st, "yapbet.settlement/1", "$.settlement")
    for i, ln in enumerate(lines):
        check_record(ln, "yapbet.payout-line/1", f"$.lines[{i}]")
    cid, mid = rules["community_id"], rules["market_id"]
    for r in [*leaves, cp, res, st, *lines]:
        if r["community_id"] != cid or r["market_id"] != mid:
            raise VErr("E_CONTEXT_MISMATCH", r["schema"])
    if not (rules["visibility"] == cp["visibility"] == st["visibility"] == "OPEN"):
        raise VErr("E_BAD_VALUE", "recomputation needs an OPEN market")
    leaves = sorted(leaves, key=lambda x: int(x["seq"]))
    if [int(x["seq"]) for x in leaves] != list(range(1, len(leaves) + 1)):
        raise VErr("E_CHECKPOINT_MISMATCH", "seq not contiguous")
    if any(x["accepted_at"] >= rules["close_at"] for x in leaves):
        raise VErr("E_CHECKPOINT_MISMATCH", "accepted after close")
    ty = sum(int(x["stake"]) for x in leaves if x["kind"] == "PREDICTION" and x["side"] == "YES")
    if cp["totals_commitment"] is not None:
        raise VErr("E_BAD_VALUE", "OPEN checkpoint")
    tn = sum(int(x["stake"]) for x in leaves if x["kind"] == "PREDICTION" and x["side"] == "NO")
    if (cp["root"] != mth([rhash(x) for x in leaves]).hex() or cp["leaf_count"] != str(len(leaves))
            or cp["total_yes"] != str(ty) or cp["total_no"] != str(tn) or cp["rules_hash"] != rhash(rules).hex()):
        raise VErr("E_CHECKPOINT_MISMATCH")
    cph, rsh = rhash(cp).hex(), rhash(res).hex()
    if (res["checkpoint_hash"] != cph or st["checkpoint_hash"] != cph or st["resolution_hash"] != rsh
            or st["outcome"] != res["outcome"] or st["event_time"] != res["event_time"]
            or st["void_cause"] != res["void_cause"]):
        raise VErr("E_SETTLEMENT_MISMATCH", "references")
    summ, want = settle(leaves, res["outcome"], res["event_time"])
    for k in ("kind", "reason", "scored"):
        if st[k] != summ[k]:
            raise VErr("E_SETTLEMENT_MISMATCH", k)
    for k in ("total", "eligible_total", "late_refund_total", "winning_pool", "losing_pool", "residual"):
        if st[k] != summ[k]:
            raise VErr("E_SETTLEMENT_MISMATCH", k)
    if st["rake_bps"] != "0" or st["line_count"] != str(len(lines)) or len(lines) != len(want):
        raise VErr("E_SETTLEMENT_MISMATCH", "line_count/rake")
    for got, w in zip(lines, want):
        if any(got[k] != w[k] for k in w):
            raise VErr("E_SETTLEMENT_MISMATCH", f"line {w['participant']}")
    if st["output_root"] != mth([rhash(x) for x in lines]).hex():
        raise VErr("E_SETTLEMENT_MISMATCH", "output_root")
    return {"output_root": st["output_root"], "kind": st["kind"]}


def op_verify_settlement(inp):
    check_profile(inp)
    return settlement_core(inp["rules"], inp["leaves"], inp["checkpoint"], inp["resolution"],
                           inp["settlement"], inp["lines"])


def keyset_core(env, tl):
    check_envelope(env, "yapbet.key-set/1", "$.key_set")
    rec = env["record"]
    if rec["operator_id"] != OPERATOR_ID:
        raise VErr("E_CONTEXT_MISMATCH", "operator_id")
    tl.verify(env, rec["issued_at"])
    want = []
    for k in tl.keys:
        if k["activated_at"] > rec["issued_at"]:
            continue
        retired = k["retired_at"] if k["retired_at"] is not None and k["retired_at"] <= rec["issued_at"] else None
        status = "COMPROMISED" if k["distrust_from"] is not None and retired else ("RETIRED" if retired else "ACTIVE")
        want.append({"key_id": k["key_id"], "algorithm": "ED25519", "public_key": k["public_key"],
                     "purpose": "LOG_SIGNING", "status": status, "activated_at": k["activated_at"],
                     "retired_at": retired, "compromised_since": k["distrust_from"] if retired else None,
                     "introduced_by": k["introduced_by"]})
    if rec["keys"] != want:
        raise VErr("E_KEYSET_MISMATCH")
    return {"active_key_id": [k["key_id"] for k in want if k["status"] == "ACTIVE"][0]}


def op_verify_key_set(inp):
    env = inp["envelope"]
    check_profile(env)
    tl = build_timeline(inp["trust"])
    return keyset_core(env, tl)


def op_verify_export(inp):
    b = load(inp, "bundle", "bundle_text")
    check_profile(b)
    check_record(b, "yapbet.export/1")
    tl = build_timeline(inp["trust"])
    cid, me = b["community_id"], b["member"]
    res, hashes = log_core(b["log"], b["heads"], {"index": "0", "prev_hash": ZERO32}, cid, tl)
    if res["verified_to"] is None or int(res["verified_to"]) != len(b["log"]) - 1:
        raise VErr("E_HEAD_MISMATCH", "export log not covered by a signed head")
    keyset_core(b["key_set"], tl)
    opened, closed, settled, leaves_by_m, votes_roots = {}, {}, {}, {}, {}
    for it in b["log"]:
        e, p = it["entry"], it["payload"]
        if p is None:
            continue
        if e["type"] == "MARKET_OPENED":
            opened[p["market_id"]] = (int(e["index"]), p)
        elif e["type"] == "MARKET_CLOSED":
            closed[p["checkpoint"]["market_id"]] = (int(e["index"]), p["checkpoint"])
        elif e["type"] == "MARKET_SETTLED":
            settled[p["settlement"]["market_id"]] = (int(e["index"]), p)
        elif e["type"] == "DISPUTE_DECIDED" and p["votes_root"] is not None:
            votes_roots[p["dispute_id"]] = p["votes_root"]
        elif e["type"] in ("PREDICTION_ACCEPTED", "FORECAST_REVISED"):
            leaves_by_m.setdefault(p["leaf"]["market_id"], []).append((int(e["index"]), p["leaf"]))
    rules_docs = {}
    for i, d in enumerate(b["documents"]):
        if d["community_id"] != cid:
            raise VErr("E_CONTEXT_MISMATCH", f"$.documents[{i}]")
        if d["schema"] == "yapbet.rules/1":
            o = opened.get(d["market_id"])
            if o is None or o[1]["rules_hash"] != rhash(d).hex():
                raise VErr("E_HASH_MISMATCH", f"$.documents[{i}]")
            rules_docs[d["market_id"]] = d
    my_leaves = {}
    for i, env in enumerate(b["receipts"]):
        rec = env["record"]
        receipt_core(env, tl, {"community_id": cid, "item_id": rec["item_id"], "recipient": me})
        for ref in (rec["log_entry"], rec["head"]):
            if ref is not None and hashes.get(int(ref["index"])) != ref["entry_hash"]:
                raise VErr("E_RECEIPT_NOT_IN_LOG", f"$.receipts[{i}]")
        if rec["leaf"] is not None and rec["kind"] != "VOTE":
            lf = rec["leaf"]
            o = opened.get(lf["market_id"])
            if o is None or lf["rules_hash"] != o[1]["rules_hash"] or int(rec["head"]["index"]) < o[0]:
                raise VErr("E_RECEIPT_NOT_IN_LOG", f"$.receipts[{i}] rules")
            c = closed.get(lf["market_id"])
            if c is not None and int(rec["head"]["index"]) >= c[0]:
                raise VErr("E_RECEIPT_NOT_IN_LOG", f"$.receipts[{i}] after close")
            if rec["log_entry"] is not None:
                logged = dict(leaves_by_m.get(lf["market_id"], []))
                if logged.get(int(rec["log_entry"]["index"])) != lf:
                    raise VErr("E_RECEIPT_NOT_IN_LOG", f"$.receipts[{i}] leaf")
            my_leaves.setdefault(lf["market_id"], []).append(lf)
    proofs = b["proofs"]
    for mid, lfs in my_leaves.items():
        if lfs[0]["visibility"] != "NAMES_HIDDEN" or mid not in closed:
            continue
        cp = closed[mid][1]
        for lf in lfs:
            pr = [p for p in proofs if p["tree"] == "PREDICTION_SET" and p["item"] == lf]
            if not pr:
                raise VErr("E_PROOF_MISSING", f"{mid} leaf {lf['accepted_at']}")
            inclusion_core(pr[0], cp["root"], {"tree": "PREDICTION_SET", "community_id": cid, "market_id": mid,
                                               "tree_size": None})
    for i, pr in enumerate(proofs):
        if pr["tree"] == "VOTES":
            root = votes_roots.get(pr["item"]["dispute_id"])
            if root is None or pr["item"]["voter"] != me:
                raise VErr("E_CONTEXT_MISMATCH", f"$.proofs[{i}] vote")
            inclusion_core(pr, root, {"tree": "VOTES", "community_id": cid, "market_id": pr["market_id"],
                                      "tree_size": None})
            continue
        if pr["tree"] != "PAYOUT_LINES":
            continue
        mid = pr["market_id"]
        if mid not in settled:
            raise VErr("E_CONTEXT_MISMATCH", f"$.proofs[{i}] unsettled market")
        st = settled[mid][1]["settlement"]
        inclusion_core(pr, st["output_root"], {"tree": "PAYOUT_LINES", "community_id": cid, "market_id": mid,
                                               "tree_size": None})
        if pr["item"]["participant"] not in {lf["participant"] for lf in my_leaves.get(mid, [])}:
            raise VErr("E_CONTEXT_MISMATCH", f"$.proofs[{i}] not the member's line")
    recomputed = 0
    for mid, (si, sp) in settled.items():
        st = sp["settlement"]
        cp = sp["checkpoint"] if sp["checkpoint"] is not None else closed[mid][1]
        if st["visibility"] == "OPEN":
            if mid not in rules_docs:
                raise VErr("E_DOCUMENT_MISSING", mid)
            settlement_core(rules_docs[mid], [lf for _, lf in leaves_by_m.get(mid, [])], cp, sp["resolution"], st,
                            sp["lines"])
            recomputed += 1
        else:
            if sp["lines"] or st["checkpoint_hash"] != rhash(cp).hex():
                raise VErr("E_SETTLEMENT_MISMATCH", mid)
    return {"verified_to": res["verified_to"], "receipts": str(len(b["receipts"])),
            "settlements_recomputed": str(recomputed)}


def op_canonicalize(inp):
    v = load(inp, "value", "text")
    c = canon(v)
    return {"canonical": c.decode("utf-8"), "sha256": sha(c).hex()}


def op_tagged_hash(inp):
    return {"hash": th(inp["tag"], bytes.fromhex(inp["msg_hex"])).hex()}


def op_record_hash(inp):
    rec = load(inp, "record", "record_text")
    check_profile(rec)
    check_record(rec, inp["schema"])
    return {"tag": tag_for(inp["schema"]), "canonical": canon(rec).decode("utf-8"), "hash": rhash(rec).hex()}


def op_derive_ids(inp):
    return {"cmid": cmid(inp["community_id"], inp["user_id"]), "pmid": pmid(inp["market_id"], inp["user_id"])}


def op_key_id(inp):
    return {"key_id": key_id_of(bytes.fromhex(inp["public_key"]))}


def op_signed_bytes(inp):
    sb = signed_bytes(inp["key_id"], bytes.fromhex(inp["record_hash"]))
    return {"signed_bytes_hex": sb.hex()}


OPS = {
    "canonicalize": op_canonicalize, "tagged_hash": op_tagged_hash, "record_hash": op_record_hash,
    "derive_ids": op_derive_ids, "key_id": op_key_id, "signed_bytes": op_signed_bytes,
    "verify_receipt": op_verify_receipt, "verify_log": op_verify_log, "compare_heads": op_compare_heads,
    "merkle_root": op_merkle_root, "verify_inclusion": op_verify_inclusion,
    "verify_settlement": op_verify_settlement, "verify_key_chain": op_verify_key_chain,
    "verify_key_set": op_verify_key_set, "verify_export": op_verify_export,
}


def run_case(case, ctx):
    inp = copy.deepcopy(case["input"])
    if "trust" not in inp and ctx.get("trust") is not None and case["op"] not in (
            "canonicalize", "tagged_hash", "record_hash", "derive_ids", "key_id", "signed_bytes",
            "merkle_root", "verify_inclusion", "verify_settlement"):
        inp["trust"] = ctx["trust"]
    try:
        out = OPS[case["op"]](inp)
        got = "OK"
    except VErr as e:
        out, got = {}, e.code
    exp = case["expected"]
    if got != exp["result"]:
        return f"{case['id']}: expected {exp['result']}, got {got}"
    for k, v in exp.items():
        if k != "result" and out.get(k) != v:
            return f"{case['id']}: {k} expected {v!r}, got {out.get(k)!r}"
    return None


# ----------------------------------------------------------------------------------------------------------
# Test data
# ----------------------------------------------------------------------------------------------------------
def U(suffix: str) -> str:
    return "01942f6e-8a00-7000-8000-" + suffix.rjust(12, "0")


COMMUNITY = U("c0000001")
COMMUNITY_X = U("c0000002")
USERS = {"A": U("a1"), "B": U("b1"), "C": U("c1"), "D": U("d1")}
M1, M2, M3 = U("f101"), U("f102"), U("f103")
CM = {k: cmid(COMMUNITY, u) for k, u in USERS.items()}
PM2 = {k: pmid(M2, u) for k, u in USERS.items()}


def T(s: str) -> str:
    """'2027-01-05 09:12:44.000001' -> RFC 3339 UTC with 6 fractional digits."""
    d, t = s.split(" ")
    if "." not in t:
        t += ".000000"
    return f"{d}T{t}Z"


def policy(community=COMMUNITY):
    return {"schema": "yapbet.policy/1", "community_id": community, "policy_version": "1", "allowance": "1000",
            "min_stake": "1", "stake_cap": "250", "dispute_window_seconds": "172800", "resolver_may_predict": False,
            "subject_may_predict": False, "default_visibility": "OPEN", "members_may_invite": False,
            "challenges_enabled": True, "member_markets_allowed": True, "effective_at": T("2027-01-04 09:00:00")}


def rules_m1(community=COMMUNITY):
    return {"schema": "yapbet.rules/1", "community_id": community, "market_id": M1, "rules_version": "1",
            "creator": CM["D"], "question": "Will the club's Saturday ride start before 08:00?",
            "yes_means": "The group ride leaves the café before 08:00 local time on Saturday 9 January 2027.",
            "source": "Photo with timestamp posted in the club chat by the ride leader.", "language": "en",
            "close_at": T("2027-01-08 20:00:00"), "resolve_by": T("2027-01-09 20:00:00"), "resolver": CM["D"],
            "reviewer": CM["B"], "ambiguity_rule": "INVALID", "visibility": "OPEN", "subject": None,
            "subject_consented_at": None, "resolver_may_predict": False, "subject_may_predict": False,
            "min_stake": "1", "stake_cap": "250", "dispute_window_seconds": "172800", "policy_version": "1",
            "opened_at": T("2027-01-05 08:00:00"), "salt": salt("rules/M1")}


def rules_m2():
    return {"schema": "yapbet.rules/1", "community_id": COMMUNITY, "market_id": M2, "rules_version": "1",
            "creator": CM["C"], "question": "Выпадет ли в субботу снег в городе?",
            "yes_means": "Городская метеостанция сообщает снег (любое количество) в субботу, 9 января 2027 г.",
            "source": "Архив погоды городской метеостанции.", "language": "ru",
            "close_at": T("2027-01-09 07:00:00"), "resolve_by": T("2027-01-10 12:00:00"), "resolver": CM["C"],
            "reviewer": None, "ambiguity_rule": "RESOLVER_DECIDES", "visibility": "NAMES_HIDDEN", "subject": None,
            "subject_consented_at": None, "resolver_may_predict": False, "subject_may_predict": False,
            "min_stake": "1", "stake_cap": "250", "dispute_window_seconds": "172800", "policy_version": "1",
            "opened_at": T("2027-01-06 07:00:00"), "salt": salt("rules/M2")}


def leaf(market, rules_hash, vis, seq, kind, participant, side, stake, prob, at, community=COMMUNITY):
    return {"schema": "yapbet.prediction-leaf/1", "community_id": community, "market_id": market,
            "seq": None if vis == "NAMES_HIDDEN" else str(seq), "kind": kind, "visibility": vis, "participant": participant, "side": side,
            "stake": None if stake is None else str(stake), "probability": None if prob is None else str(prob),
            "accepted_at": at, "rules_hash": rules_hash, "salt": salt(f"leaf/{market}/{seq}/{community}")}


class Log:
    def __init__(self, community):
        self.community = community
        self.items = []
        self.hashes = []

    def append(self, typ, payload, logged_at):
        idx = len(self.items)
        e = {"schema": "yapbet.log-entry/1", "community_id": self.community, "index": str(idx),
             "prev_hash": self.hashes[-1] if self.hashes else ZERO32, "type": typ, "logged_at": logged_at,
             "payload_hash": payload_hash(payload).hex()}
        self.items.append({"entry": e, "payload": payload})
        self.hashes.append(rhash(e).hex())
        return idx

    def pos(self, idx):
        return {"index": str(idx), "entry_hash": self.hashes[idx]}

    def head(self, key, idx, signed_at):
        return key.envelope({"schema": "yapbet.head/1", "community_id": self.community, "index": str(idx),
                             "entry_hash": self.hashes[idx], "signed_at": signed_at})


def tree_order(leaves):
    """PREDICTION_SET item order (canonical formats section 7): Open leaves by seq; names-hidden leaves, which carry
    no seq, by ascending leaf hash."""
    if all(x["visibility"] == "OPEN" for x in leaves):
        return sorted(leaves, key=lambda x: int(x["seq"]))
    return sorted(leaves, key=rhash)


def make_checkpoint(rules, leaves, closed_at):
    """C3. Totals inline for OPEN markets; for NAMES_HIDDEN only a salted commitment (PRV-A8)."""
    tot = {"leaf_count": str(len(leaves)),
           "total_yes": str(sum(int(x["stake"]) for x in leaves if x["side"] == "YES")),
           "total_no": str(sum(int(x["stake"]) for x in leaves if x["side"] == "NO"))}
    cp = {"schema": "yapbet.prediction-set/1", "community_id": rules["community_id"], "market_id": rules["market_id"],
          "visibility": rules["visibility"], "rules_hash": rhash(rules).hex(), "closed_at": closed_at,
          "root": mth([rhash(x) for x in tree_order(leaves)]).hex()}
    if rules["visibility"] == "OPEN":
        return {**cp, **tot, "totals_commitment": None}
    opening = {"schema": "yapbet.set-totals/1", "community_id": rules["community_id"],
               "market_id": rules["market_id"], **tot, "salt": salt(f"set-totals/{rules['market_id']}")}
    return {**cp, "leaf_count": None, "total_yes": None, "total_no": None, "totals_commitment": rhash(opening).hex()}


def make_settlement(rules, cp, res, leaves, at, salt_label):
    """C5 and the full payout lines (lines go into the log only for OPEN markets)."""
    summ, lines = settle(leaves, res["outcome"], res["event_time"])
    mid, cid = rules["market_id"], rules["community_id"]
    lines = [{"schema": "yapbet.payout-line/1", "community_id": cid, "market_id": mid, **ln,
              "salt": salt(f"line/{salt_label}/{ln['participant']}")} for ln in lines]
    tot = {k: summ[k] for k in ("total", "eligible_total", "late_refund_total", "winning_pool", "losing_pool",
                                "residual")}
    tot["line_count"] = str(len(lines))
    st = {"schema": "yapbet.settlement/1", "community_id": cid, "market_id": mid, "visibility": rules["visibility"],
          "checkpoint_hash": rhash(cp).hex(), "resolution_hash": rhash(res).hex(), "outcome": res["outcome"],
          "event_time": res["event_time"], "kind": summ["kind"], "reason": summ["reason"],
          "void_cause": res["void_cause"], "scored": summ["scored"], "rake_bps": "0",
          "residual_policy": "LARGEST_REMAINDER"}
    if rules["visibility"] == "OPEN":
        st.update(tot, totals_commitment=None)
    else:
        opening = {"schema": "yapbet.settlement-totals/1", "community_id": cid, "market_id": mid, **tot,
                   "salt": salt(f"settlement-totals/{mid}")}
        st.update({k: None for k in tot}, totals_commitment=rhash(opening).hex())
    st.update(output_root=mth([rhash(x) for x in lines]).hex(), settled_at=at)
    return st, lines


def rotation_payload(old, new, effective_at, reason="ROUTINE", compromised_since=None):
    rot = {"schema": "yapbet.key-rotation/1", "operator_id": OPERATOR_ID, "old_key_id": old.kid,
           "new_key_id": new.kid, "new_public_key": new.pub_hex, "reason": reason, "effective_at": effective_at,
           "compromised_since": compromised_since}
    rh = rhash(rot)
    return {"rotation": rot, "old_key_signature": old.sign_hash(rh), "new_key_signature": new.sign_hash(rh)}


def receipt(key, rid, kind, item_id, recipient, issued_at, lf, log_pos, head_pos, community=COMMUNITY):
    rec = {"schema": "yapbet.receipt/1", "community_id": community, "receipt_id": U(f"e{rid:03d}"),
           "kind": kind, "item_type": "MARKET", "item_id": item_id, "recipient": recipient,
           "issued_at": issued_at, "leaf": lf, "leaf_hash": rhash(lf).hex(), "log_entry": log_pos,
           "head": head_pos, "party_probability": None}
    return key.envelope(rec)


ROOT_KEY = {"key_id": KA.kid, "public_key": KA.pub_hex, "activated_at": T("2027-01-01 00:00:00")}
ROT_AB_AT = T("2027-01-12 00:00:00")


def build_world():
    """The community log story used by log, receipt, settlement and export vectors."""
    w = {}
    log = Log(COMMUNITY)
    r1, r2 = rules_m1(), rules_m2()
    h1, h2 = rhash(r1).hex(), rhash(r2).hex()
    heads = {}
    receipts = []
    log.append("COMMUNITY_CREATED", {"owner": CM["A"], "operator_id": OPERATOR_ID, "key_id": KA.kid,
                                     "policy": policy()}, T("2027-01-04 09:00:00"))
    for k, at in (("A", "2027-01-04 09:00:00.250000"), ("B", "2027-01-04 10:15:30.500000"),
                  ("C", "2027-01-04 11:02:11"), ("D", "2027-01-04 12:45:00.123456")):
        log.append("MEMBER_JOINED", {"member": CM[k], "role": "OWNER" if k == "A" else "MEMBER",
                                     "allowance": "1000", "invitation_id": None if k == "A" else U("1a01")},
                   T(at))
    heads[4] = log.head(KA, 4, T("2027-01-05 00:00:00"))
    log.append("MARKET_OPENED", {"market_id": M1, "rules_hash": h1, "visibility": "OPEN", "creator": CM["D"],
                                 "resolver": CM["D"], "close_at": r1["close_at"]}, r1["opened_at"])
    # M1 (Open) and M2 (names hidden) activity, in time order
    m1 = [leaf(M1, h1, "OPEN", 1, "PREDICTION", CM["A"], "YES", 100, 70, T("2027-01-05 09:12:44.000001")),
          leaf(M1, h1, "OPEN", 2, "PREDICTION", CM["B"], "NO", 50, None, T("2027-01-05 13:30:00")),
          leaf(M1, h1, "OPEN", 3, "FORECAST_REVISION", CM["A"], None, None, 75, T("2027-01-06 10:00:00")),
          leaf(M1, h1, "OPEN", 4, "PREDICTION", CM["C"], "YES", 30, 80, T("2027-01-07 15:20:00"))]
    m2 = [leaf(M2, h2, "NAMES_HIDDEN", 1, "PREDICTION", PM2["A"], "YES", 40, 60, T("2027-01-06 08:00:00")),
          leaf(M2, h2, "NAMES_HIDDEN", 2, "PREDICTION", PM2["B"], "NO", 60, None, T("2027-01-06 09:30:00")),
          leaf(M2, h2, "NAMES_HIDDEN", 3, "PREDICTION", PM2["D"], "YES", 20, 55, T("2027-01-06 12:00:00")),
          leaf(M2, h2, "NAMES_HIDDEN", 4, "FORECAST_REVISION", PM2["A"], None, None, 65, T("2027-01-07 18:00:00")),
          leaf(M2, h2, "NAMES_HIDDEN", 5, "FORECAST_REVISION", PM2["B"], None, None, None, T("2027-01-08 09:00:00"))]
    owner = {CM[k]: k for k in CM} | {PM2[k]: k for k in PM2}
    rid = [0]

    def open_pred(lf):
        typ = "PREDICTION_ACCEPTED" if lf["kind"] == "PREDICTION" else "FORECAST_REVISED"
        i = log.append(typ, {"leaf": lf}, lf["accepted_at"])
        heads[i] = log.head(KA, i, lf["accepted_at"][:-2] + "9Z")
        rid[0] += 1
        receipts.append((owner[lf["participant"]], receipt(KA, rid[0], lf["kind"], M1, lf["participant"],
                                                           lf["accepted_at"], lf, log.pos(i), log.pos(i))))

    def hidden_pred(lf, head_idx):
        rid[0] += 1
        receipts.append((owner[lf["participant"]], receipt(KA, rid[0], lf["kind"], M2, CM[owner[lf["participant"]]],
                                                           lf["accepted_at"], lf, None, log.pos(head_idx))))

    open_pred(m1[0])
    open_pred(m1[1])
    log.append("MARKET_OPENED", {"market_id": M2, "rules_hash": h2, "visibility": "NAMES_HIDDEN",
                                 "creator": CM["C"], "resolver": CM["C"], "close_at": r2["close_at"]}, r2["opened_at"])
    heads[8] = log.head(KA, 8, T("2027-01-06 07:00:00.500000"))
    hidden_pred(m2[0], 8)
    hidden_pred(m2[1], 8)
    open_pred(m1[2])
    hidden_pred(m2[2], 9)
    open_pred(m1[3])
    hidden_pred(m2[3], 10)
    hidden_pred(m2[4], 10)

    cp1 = make_checkpoint(r1, m1, r1["close_at"])
    cp2 = make_checkpoint(r2, m2, r2["close_at"])
    i_c1 = log.append("MARKET_CLOSED", {"checkpoint": cp1}, r1["close_at"])
    heads[i_c1] = log.head(KA, i_c1, T("2027-01-08 20:00:00.500000"))
    i_c2 = log.append("MARKET_CLOSED", {"checkpoint": cp2}, r2["close_at"])
    heads[i_c2] = log.head(KA, i_c2, T("2027-01-09 07:00:00.500000"))
    ev1 = {"schema": "yapbet.evidence/1", "community_id": COMMUNITY, "item_type": "MARKET", "item_id": M1,
           "kind": "IMAGE", "content_sha256": sha(b"TEST-ONLY image bytes M1").hex(), "media_type": "image/webp",
           "added_by": CM["D"], "added_at": T("2027-01-09 10:00:00"), "salt": salt("evidence/M1/1")}
    ev2 = {"schema": "yapbet.evidence/1", "community_id": COMMUNITY, "item_type": "MARKET", "item_id": M2,
           "kind": "LINK", "content_sha256": sha("https://weather.example/archive/2027-01-09".encode()).hex(),
           "media_type": None, "added_by": CM["C"], "added_at": T("2027-01-10 09:00:00"),
           "salt": salt("evidence/M2/1")}
    i_p1 = log.append("RESOLUTION_PROPOSED", {"market_id": M1, "proposer": CM["D"], "proposer_role": "RESOLVER",
                                              "outcome": "YES", "event_time": None,
                                              "evidence_hashes": [rhash(ev1).hex()],
                                              "window_ends_at": T("2027-01-11 10:00:00")}, T("2027-01-09 10:00:00"))
    heads[i_p1] = log.head(KA, i_p1, T("2027-01-09 10:00:00.500000"))
    i_p2 = log.append("RESOLUTION_PROPOSED", {"market_id": M2, "proposer": CM["C"], "proposer_role": "RESOLVER",
                                              "outcome": "YES", "event_time": None,
                                              "evidence_hashes": [rhash(ev2).hex()],
                                              "window_ends_at": T("2027-01-12 09:00:00")}, T("2027-01-10 09:00:00"))

    def settle_payload(rules, leaves, cp, prop_idx, ev, at, salt_label):
        res = {"schema": "yapbet.resolution/1", "community_id": COMMUNITY, "market_id": rules["market_id"],
               "checkpoint_hash": rhash(cp).hex(), "outcome": "YES", "event_time": None,
               "basis": "PROPOSAL_UNDISPUTED", "void_cause": None, "proposal_entry": log.pos(prop_idx),
               "decision_entry": None, "evidence_hashes": [rhash(ev).hex()], "finalized_at": at}
        st, lines = make_settlement(rules, cp, res, leaves, at, salt_label)
        return {"resolution": res, "settlement": st, "checkpoint": None,
                "lines": lines if rules["visibility"] == "OPEN" else []}, lines

    sp1, lines1 = settle_payload(r1, m1, cp1, i_p1, ev1, T("2027-01-11 10:00:00"), "M1")
    i_s1 = log.append("MARKET_SETTLED", sp1, T("2027-01-11 10:00:00"))
    heads[i_s1] = log.head(KA, i_s1, T("2027-01-11 10:00:00.500000"))
    rot = rotation_payload(KA, KB, ROT_AB_AT)
    i_r = log.append("KEY_ROTATED", rot, T("2027-01-12 00:00:05"))
    heads[i_r] = log.head(KB, i_r, T("2027-01-12 00:00:05.500000"))
    sp2, lines2 = settle_payload(r2, m2, cp2, i_p2, ev2, T("2027-01-12 09:00:00"), "M2")
    i_s2 = log.append("MARKET_SETTLED", sp2, T("2027-01-12 09:00:00"))
    heads[i_s2] = log.head(KB, i_s2, T("2027-01-12 09:00:00.500000"))
    mx, dx = U("f201"), U("d201")
    w["votes_x"] = sorted([
        {"schema": "yapbet.vote/1", "community_id": COMMUNITY_X, "market_id": mx, "dispute_id": dx,
         "voter": cmid(COMMUNITY_X, USERS[k]), "vote": v, "cast_at": T(at), "salt": salt(f"vote/{dx}/{k}")}
        for k, v, at in (("A", "YES", "2027-01-07 18:00:00"), ("B", "NO", "2027-01-07 09:15:00"))],
        key=lambda x: (x["cast_at"], x["voter"]))
    w.update(log=log, heads=heads, receipts=receipts, r1=r1, r2=r2, m1=m1, m2=m2, cp1=cp1, cp2=cp2, sp1=sp1,
             sp2=sp2, lines1=lines1, lines2=lines2, rot=rot, ev1=ev1, ev2=ev2, i_r=i_r, i_s1=i_s1, i_s2=i_s2)
    return w


def keyset(issued_at, signer, rotated):
    keys = [{"key_id": KA.kid, "algorithm": "ED25519", "public_key": KA.pub_hex, "purpose": "LOG_SIGNING",
             "status": "RETIRED" if rotated else "ACTIVE", "activated_at": ROOT_KEY["activated_at"],
             "retired_at": ROT_AB_AT if rotated else None, "compromised_since": None, "introduced_by": None}]
    if rotated:
        keys.append({"key_id": KB.kid, "algorithm": "ED25519", "public_key": KB.pub_hex, "purpose": "LOG_SIGNING",
                     "status": "ACTIVE", "activated_at": ROT_AB_AT, "retired_at": None, "compromised_since": None,
                     "introduced_by": rhash(rotated["rotation"]).hex()})
    return signer.envelope({"schema": "yapbet.key-set/1", "operator_id": OPERATOR_ID, "issued_at": issued_at,
                            "keys": keys})


def text(o) -> str:
    """Compact JSON text (the form a verifier receives over the API)."""
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def case(cid, name, op, inp, result="OK", **exp):
    return {"id": cid, "name": name, "op": op, "input": inp, "expected": {"result": result, **exp}}


WARNING = ("TEST-ONLY. Keys, HMAC keys and salts are derived from fixed public seeds and MUST NEVER be used outside "
           "tests. Generated by docs/spec/tools/gen_crypto_vectors.py; do not edit by hand.")


def vfile(name, description, cases, context=None):
    return {"file": name, "description": description, "warning": WARNING, "context": context or {},
            "cases": cases}


def gen_keys():
    test_keys = [{"label": k.label, "seed_hex_TEST_ONLY": k.seed.hex(), "public_key": k.pub_hex, "key_id": k.kid}
                 for k in (KA, KB, KC, KX)]
    cases = [case(f"KID-{k.label}", f"key_id of TEST key {k.label}", "key_id", {"public_key": k.pub_hex},
                  key_id=k.kid) for k in (KA, KB, KC, KX)]
    # routine rotation A -> B, then compromise rotation B -> C
    rot_ab = rotation_payload(KA, KB, ROT_AB_AT)
    rot_bc = rotation_payload(KB, KC, T("2027-02-01 00:00:00"), "COMPROMISE", T("2027-01-25 00:00:00"))
    trust1 = {"root_key": ROOT_KEY, "rotations": [rot_ab]}
    trust2 = {"root_key": ROOT_KEY, "rotations": [rot_ab, rot_bc]}
    cases.append(case("KEY-01", "routine rotation A->B signed by old and new key", "verify_key_chain",
                      {"trust": trust1},
                      keys=[{"key_id": KA.kid, "activated_at": ROOT_KEY["activated_at"], "retired_at": ROT_AB_AT,
                             "distrust_from": None},
                            {"key_id": KB.kid, "activated_at": ROT_AB_AT, "retired_at": None, "distrust_from": None}]))
    cases.append(case("KEY-02", "routine A->B then compromise rotation B->C", "verify_key_chain", {"trust": trust2},
                      keys=[{"key_id": KA.kid, "activated_at": ROOT_KEY["activated_at"], "retired_at": ROT_AB_AT,
                             "distrust_from": None},
                            {"key_id": KB.kid, "activated_at": ROT_AB_AT, "retired_at": T("2027-02-01 00:00:00"),
                             "distrust_from": T("2027-01-25 00:00:00")},
                            {"key_id": KC.kid, "activated_at": T("2027-02-01 00:00:00"), "retired_at": None,
                             "distrust_from": None}]))
    bad = copy.deepcopy(rot_ab)
    bad["new_key_signature"] = KX.sign_hash(rhash(bad["rotation"]), KB.kid)
    cases.append(case("KEY-N01", "new-key signature not made by the new key (no proof of possession)",
                      "verify_key_chain", {"trust": {"root_key": ROOT_KEY, "rotations": [bad]}}, "E_ROTATION_INVALID"))
    bad = rotation_payload(KX, KB, ROT_AB_AT)
    bad["rotation"]["old_key_id"] = KA.kid
    rh = rhash(bad["rotation"])
    bad["old_key_signature"] = KX.sign_hash(rh, KA.kid)
    bad["new_key_signature"] = KB.sign_hash(rh)
    cases.append(case("KEY-N02", "rotation claims to come from key A but is signed by an unknown key",
                      "verify_key_chain", {"trust": {"root_key": ROOT_KEY, "rotations": [bad]}}, "E_ROTATION_INVALID"))
    bad = rotation_payload(KB, KC, T("2027-02-01 00:00:00"))
    cases.append(case("KEY-N03", "rotation B->C presented before B was introduced (chain out of order)",
                      "verify_key_chain", {"trust": {"root_key": ROOT_KEY, "rotations": [bad]}}, "E_ROTATION_INVALID"))
    bad = copy.deepcopy(rot_ab)
    bad["rotation"]["new_key_id"] = KC.kid
    rh = rhash(bad["rotation"])
    bad["old_key_signature"], bad["new_key_signature"] = KA.sign_hash(rh), KB.sign_hash(rh, KC.kid)
    cases.append(case("KEY-N04", "new_key_id does not match new_public_key", "verify_key_chain",
                      {"trust": {"root_key": ROOT_KEY, "rotations": [bad]}}, "E_ROTATION_INVALID"))
    ks0 = keyset(T("2027-01-04 09:00:00"), KA, None)
    ks1 = keyset(T("2027-01-12 00:00:10"), KB, rot_ab)
    cases.append(case("KEY-03", "published key set before rotation", "verify_key_set",
                      {"envelope": ks0, "trust": {"root_key": ROOT_KEY, "rotations": []}}, active_key_id=KA.kid))
    cases.append(case("KEY-04", "published key set after rotation, signed by the new key", "verify_key_set",
                      {"envelope": ks1, "trust": trust1}, active_key_id=KB.kid))
    bad = KA.envelope(ks1["record"])
    cases.append(case("KEY-N05", "key set after rotation signed by the retired key", "verify_key_set",
                      {"envelope": bad, "trust": trust1}, "E_KEY_ROTATED_OUT"))
    rec = copy.deepcopy(ks1["record"])
    rec["keys"][0]["status"] = "ACTIVE"
    rec["keys"][0]["retired_at"] = None
    cases.append(case("KEY-N06", "key set hides the retirement of key A", "verify_key_set",
                      {"envelope": KB.envelope(rec), "trust": trust1}, "E_KEYSET_MISMATCH"))
    # receipts around the compromise window (generic market M3, not part of the log story)
    h3 = sha(b"TEST-ONLY rules M3 placeholder").hex()

    def r3(key, seq, at, rid):
        lf = leaf(M3, h3, "NAMES_HIDDEN", seq, "PREDICTION", pmid(M3, USERS["A"]), "YES", 10, None, at)
        return receipt(key, rid, "PREDICTION", M3, CM["A"], at, lf, None, {"index": "17", "entry_hash": "ab" * 32})

    exp3 = {"community_id": COMMUNITY, "item_id": M3, "recipient": None}
    cases.append(case("KEY-05", "receipt by key B before the declared compromise time", "verify_receipt",
                      {"envelope": r3(KB, 1, T("2027-01-20 12:00:00"), 901), "trust": trust2, "expect": exp3}))
    cases.append(case("KEY-N07", "receipt by key B after compromised_since", "verify_receipt",
                      {"envelope": r3(KB, 2, T("2027-01-26 12:00:00"), 902), "trust": trust2, "expect": exp3},
                      "E_KEY_COMPROMISED"))
    cases.append(case("KEY-06", "receipt by key C after the compromise rotation", "verify_receipt",
                      {"envelope": r3(KC, 3, T("2027-02-02 12:00:00"), 903), "trust": trust2, "expect": exp3}))
    cases.append(case("KEY-N08", "receipt by key C dated before C was activated", "verify_receipt",
                      {"envelope": r3(KC, 4, T("2027-01-30 12:00:00"), 904), "trust": trust2, "expect": exp3},
                      "E_KEY_NOT_ACTIVE"))
    return vfile("keys", "Key ids, key rotation chains, published key sets, compromise handling.", cases,
                 {"test_keys_TEST_ONLY": test_keys, "operator_id": OPERATOR_ID, "root_key": ROOT_KEY})


def gen_encoding():
    c = []
    v = {"z": "last", "a": {"y": [True, False, None], "b": ""}, "€": "euro", "😀": "emoji",
         "\uff61": "halfwidth stop U+FF61 sorts after U+1F600 in UTF-16",
         "esc": "quote\" backslash\\ tab\t nl\n ctl\u000f del\u007f", "ru": "Привет", "10": "ten", "9": "nine"}
    c.append(case("ENC-01", "JCS: key order by UTF-16 code units, minimal escaping, no whitespace", "canonicalize",
                  {"value": v}, **op_canonicalize({"value": v})))
    t = '{\n  "b" : "2",\n  "a" : [ "1", {"d": null, "c": true} ]\n}'
    c.append(case("ENC-02", "JCS from non-canonical text", "canonicalize", {"text": t},
                  **op_canonicalize({"text": t})))
    c.append(case("ENC-N01", "integer encoded as JSON number", "canonicalize", {"text": '{"stake":100}'},
                  "E_JSON_NUMBER"))
    c.append(case("ENC-N02", "float", "canonicalize", {"text": '{"p":"x","q":0.5}'}, "E_JSON_NUMBER"))
    c.append(case("ENC-N03", "duplicate member name", "canonicalize", {"text": '{"a":"1","a":"1"}'},
                  "E_DUPLICATE_KEY"))
    c.append(case("ENC-N04", "non-NFC text (e + U+0301)", "canonicalize", {"value": {"q": "Café"}},
                  "E_NOT_NFC"))
    c.append(case("ENC-N05", "non-NFC member name", "canonicalize", {"value": {"Café": "x"}}, "E_NOT_NFC"))
    c.append(case("ENC-N06", "lone surrogate escape", "canonicalize", {"text": '{"q":"\\ud800"}'},
                  "E_INVALID_UNICODE"))
    c.append(case("ENC-N07", "malformed JSON", "canonicalize", {"text": '{"a":"1",}'}, "E_JSON_SYNTAX"))
    c.append(case("ENC-N08", "exponent number", "canonicalize", {"text": '{"a":1e3}'}, "E_JSON_NUMBER"))
    for i, (tag, msg) in enumerate([("YAPBET/v1/rules", ""), ("YAPBET/v1/log-entry", "00ff"),
                                    ("YAPBET/v1/prediction-leaf", "7b7d")], 1):
        c.append(case(f"HSH-{i:02d}", f"tagged hash with tag {tag}", "tagged_hash", {"tag": tag, "msg_hex": msg},
                      hash=th(tag, bytes.fromhex(msg)).hex()))
    for k, uid in USERS.items():
        c.append(case(f"ID-{k}", f"cmid/pmid of TEST member {k}", "derive_ids",
                      {"k_member_hex_TEST_ONLY": TEST_K_MEMBER.hex(), "community_id": COMMUNITY, "market_id": M2,
                       "user_id": uid}, cmid=CM[k], pmid=PM2[k]))
    c.append(case("ID-X", "same user, other community: unlinkable cmid", "derive_ids",
                  {"k_member_hex_TEST_ONLY": TEST_K_MEMBER.hex(), "community_id": COMMUNITY_X, "market_id": M1,
                   "user_id": USERS["A"]}, cmid=cmid(COMMUNITY_X, USERS["A"]), pmid=pmid(M1, USERS["A"])))
    rh = sha(b"example").hex()
    c.append(case("SIG-01", "signed bytes layout", "signed_bytes", {"key_id": KA.kid, "record_hash": rh},
                  signed_bytes_hex=signed_bytes(KA.kid, bytes.fromhex(rh)).hex()))
    return vfile("encoding", "Restricted JCS profile, tagged hashing, member identifiers, signature input.", c)


def gen_records(w):
    c = []
    log = w["log"]
    docs = [("REC-01", "policy record", policy()), ("REC-02", "rules C1, Open market, English", w["r1"]),
            ("REC-03", "rules C1, names-hidden market, Russian", w["r2"]),
            ("REC-04", "evidence descriptor (image)", w["ev1"]), ("REC-05", "evidence descriptor (link)", w["ev2"])]
    clar = {"schema": "yapbet.clarification/1", "community_id": COMMUNITY, "market_id": M1, "rules_version": "2",
            "prev_hash": rhash(w["r1"]).hex(), "author": CM["D"],
            "text": "“Before 08:00” means the ride leader's photo timestamp is 07:59:59 or earlier.",
            "created_at": T("2027-01-06 11:00:00"), "salt": salt("clarification/M1/2")}
    terms = {"schema": "yapbet.challenge-terms/1", "community_id": COMMUNITY, "challenge_id": U("ca01"),
             "terms_version": "1", "proposer": CM["A"], "opponent": CM["B"], "arbiter": CM["C"],
             "claim": "I will finish the 10 km run under 50 minutes on Sunday.",
             "yes_means": "Official chip time below 50:00.", "source": "Race results page.", "language": "en",
             "proposer_side": "YES", "a": "60", "c": "40", "accept_deadline": T("2027-01-07 12:00:00"),
             "close_at": T("2027-01-10 08:00:00"), "dispute_window_seconds": "172800", "policy_version": "1",
             "created_at": T("2027-01-06 12:30:00"), "salt": salt("terms/ca01")}
    docs += [("REC-06", "rules clarification C1'", clar), ("REC-07", "challenge terms", terms),
             ("REC-08", "prediction-set checkpoint C3 (M1)", w["cp1"]),
             ("REC-09", "resolution C4 (M1)", w["sp1"]["resolution"]),
             ("REC-10", "settlement C5 (M1)", w["sp1"]["settlement"]),
             ("REC-11", "payout line (M2, member A)", w["lines2"][0]),
             ("REC-12", "log entry header (index 0)", log.items[0]["entry"]),
             ("REC-13", "vote record", w["votes_x"][0]),
             ("REC-14", "names-hidden prediction-set checkpoint C3 (M2): totals only as a commitment", w["cp2"]),
             ("REC-15", "names-hidden settlement C5 (M2): totals only as a commitment", w["sp2"]["settlement"]),
             ("REC-16", "opening of the M2 prediction-set totals commitment (operator-held)",
              {"schema": "yapbet.set-totals/1", "community_id": COMMUNITY, "market_id": M2, "leaf_count": "5",
               "total_yes": "60", "total_no": "60", "salt": salt(f"set-totals/{M2}")}),
             ("REC-17", "audit-log head record (signed like a community head, different tag)",
              {"schema": "yapbet.audit-head/1", "operator_id": OPERATOR_ID, "seq": "1042",
               "entry_hash": sha(b"TEST audit entry").hex(), "signed_at": T("2027-01-12 00:05:00")})]
    for cid, name, rec in docs:
        c.append(case(cid, name, "record_hash", {"schema": rec["schema"], "record": rec},
                      **op_record_hash({"schema": rec["schema"], "record": rec})))
    bad = copy.deepcopy(w["r1"])
    bad["question"] = "Will the club's Saturday ride start before 08:00 at the café?"
    c.append(case("REC-N01", "non-NFC text in rules", "record_hash", {"schema": "yapbet.rules/1", "record": bad},
                  "E_NOT_NFC"))
    bad = copy.deepcopy(w["r1"])
    bad["comment"] = "extra"
    c.append(case("REC-N02", "unknown field in rules", "record_hash", {"schema": "yapbet.rules/1", "record": bad},
                  "E_UNKNOWN_FIELD"))
    bad = copy.deepcopy(w["r1"])
    del bad["reviewer"]
    c.append(case("REC-N03", "optional value omitted instead of null", "record_hash",
                  {"schema": "yapbet.rules/1", "record": bad}, "E_MISSING_FIELD"))
    tx = text(w["r1"]).replace('"min_stake":"1"', '"min_stake":1')
    c.append(case("REC-N04", "integer as JSON number in rules", "record_hash",
                  {"schema": "yapbet.rules/1", "record_text": tx}, "E_JSON_NUMBER"))
    c.append(case("REC-N05", "rules presented under another schema (wrong domain)", "record_hash",
                  {"schema": "yapbet.clarification/1", "record": w["r1"]}, "E_SCHEMA_MISMATCH"))
    bad = copy.deepcopy(w["r1"])
    bad["close_at"] = "2027-01-08T20:00:00Z"
    c.append(case("REC-N06", "timestamp without 6 fractional digits", "record_hash",
                  {"schema": "yapbet.rules/1", "record": bad}, "E_BAD_VALUE"))
    bad = copy.deepcopy(w["r1"])
    bad["stake_cap"] = "0250"
    c.append(case("REC-N07", "integer string with leading zero", "record_hash",
                  {"schema": "yapbet.rules/1", "record": bad}, "E_BAD_VALUE"))
    bad = copy.deepcopy(w["cp2"])
    bad["total_yes"] = "60"
    c.append(case("REC-N09", "names-hidden checkpoint exposing an exact total (PRV-A8)", "record_hash",
                  {"schema": "yapbet.prediction-set/1", "record": bad}, "E_BAD_VALUE"))
    bad = copy.deepcopy(w["r1"])
    bad["schema"] = "yapbet.rules/2"
    c.append(case("REC-N08", "unsupported schema version", "record_hash",
                  {"schema": "yapbet.rules/1", "record": bad}, "E_SCHEMA_MISMATCH"))
    return vfile("records", "Record hashes (commitments C1, C1', C3, C4, C5, evidence, terms, policy, log header).", c)


def gen_receipts(w):
    c = []
    trust = {"root_key": ROOT_KEY, "rotations": [w["rot"]]}
    for n, (who, env) in enumerate(w["receipts"], 1):
        r = env["record"]
        c.append(case(f"RCP-{n:02d}", f"{r['leaf']['visibility']} {r['kind'].lower()} receipt, member {who}, "
                                      f"at {r['leaf']['accepted_at']}", "verify_receipt",
                      {"envelope": env, "expect": {"community_id": COMMUNITY, "item_id": r["item_id"],
                                                   "recipient": None}},
                      record_hash=rhash(r).hex()))
    base = w["receipts"][0][1]
    exp = {"community_id": COMMUNITY, "item_id": M1, "recipient": None}
    hid = w["receipts"][2][1]
    exp2 = {"community_id": COMMUNITY, "item_id": M2, "recipient": None}
    bad = copy.deepcopy(base)
    bad["record"]["leaf"]["stake"] = "250"
    c.append(case("RCP-N01", "tampered stake in a signed receipt", "verify_receipt",
                  {"envelope": bad, "expect": exp}, "E_SIGNATURE_INVALID"))
    bad = copy.deepcopy(base)
    bad["signature"] = KA.priv.sign(bytes([len(b"YAPBET/v1/signature")]) + b"YAPBET/v1/signature" +
                                    bytes.fromhex(KA.kid) + th("YAPBET/v1/head", canon(bad["record"]))).hex()
    c.append(case("RCP-N02", "signature made with the head tag instead of the receipt tag (wrong domain)",
                  "verify_receipt", {"envelope": bad, "expect": exp}, "E_SIGNATURE_INVALID"))
    bad = copy.deepcopy(base)
    bad["signature"] = KA.priv.sign(canon(bad["record"])).hex()
    c.append(case("RCP-N03", "signature over raw JCS bytes without domain separation", "verify_receipt",
                  {"envelope": bad, "expect": exp}, "E_SIGNATURE_INVALID"))
    # replay: a genuine receipt issued in community X presented in community Y
    lfx = leaf(M1, rhash(rules_m1(COMMUNITY_X)).hex(), "OPEN", 1, "PREDICTION", cmid(COMMUNITY_X, USERS["A"]), "YES",
               100, 70, T("2027-01-05 09:12:44.000001"), COMMUNITY_X)
    posx = {"index": "6", "entry_hash": "cd" * 32}
    envx = receipt(KA, 950, "PREDICTION", M1, cmid(COMMUNITY_X, USERS["A"]), lfx["accepted_at"], lfx, posx, posx,
                   COMMUNITY_X)
    c.append(case("RCP-N04", "receipt from another community replayed (valid signature, wrong community)",
                  "verify_receipt", {"envelope": envx, "expect": exp}, "E_CONTEXT_MISMATCH"))
    c.append(case("RCP-N05", "receipt for market M1 presented as a receipt for market M2", "verify_receipt",
                  {"envelope": base, "expect": exp2}, "E_CONTEXT_MISMATCH"))
    bad = copy.deepcopy(base)
    bad["key_id"] = KX.kid
    bad["signature"] = KX.sign_hash(rhash(bad["record"]))
    c.append(case("RCP-N06", "signed by a key that is not in the key chain", "verify_receipt",
                  {"envelope": bad, "expect": exp}, "E_UNKNOWN_KEY"))
    bad = copy.deepcopy(base)
    bad["key_id"] = KB.kid
    c.append(case("RCP-N07", "key_id names key B but the signature was made by key A", "verify_receipt",
                  {"envelope": bad, "expect": exp}, "E_SIGNATURE_INVALID"))
    h3 = sha(b"TEST-ONLY rules M3 placeholder").hex()
    lf3 = leaf(M3, h3, "NAMES_HIDDEN", 1, "PREDICTION", pmid(M3, USERS["A"]), "NO", 25, 40, T("2027-01-13 10:00:00"))
    head3 = {"index": "17", "entry_hash": w["log"].hashes[17]}
    exp3 = {"community_id": COMMUNITY, "item_id": M3, "recipient": None}
    c.append(case("RCP-30", "receipt after rotation signed by the new key B", "verify_receipt",
                  {"envelope": receipt(KB, 960, "PREDICTION", M3, CM["A"], lf3["accepted_at"], lf3, None, head3),
                   "expect": exp3}))
    c.append(case("RCP-N08", "receipt after rotation signed by the rotated-out key A", "verify_receipt",
                  {"envelope": receipt(KA, 960, "PREDICTION", M3, CM["A"], lf3["accepted_at"], lf3, None, head3),
                   "expect": exp3}, "E_KEY_ROTATED_OUT"))
    bad3 = {**lf3, "seq": "7"}
    c.append(case("RCP-N17", "names-hidden leaf in a receipt carries the market-wide seq (canonical formats 5.2)",
                  "verify_receipt",
                  {"envelope": receipt(KB, 961, "PREDICTION", M3, CM["A"], bad3["accepted_at"], bad3, None, head3),
                   "expect": exp3}, "E_BAD_VALUE"))
    for n, v in enumerate(w["votes_x"]):
        env = receipt(KA, 970 + n, "VOTE", v["market_id"], v["voter"], v["cast_at"], v, None,
                      {"index": "2", "entry_hash": "ef" * 32}, COMMUNITY_X)
        c.append(case(f"RCP-4{n}", f"vote receipt (names-hidden dispute, vote {v['vote']})", "verify_receipt",
                      {"envelope": env, "expect": {"community_id": COMMUNITY_X, "item_id": v["market_id"],
                                                   "recipient": v["voter"]}}, record_hash=rhash(env["record"]).hex()))
    bad = copy.deepcopy(env)
    bad["record"]["kind"] = "PREDICTION"
    bad["signature"] = KA.sign_hash(rhash(bad["record"]))
    c.append(case("RCP-N16", "vote record carried by a receipt of kind PREDICTION", "verify_receipt",
                  {"envelope": bad, "expect": {"community_id": COMMUNITY_X, "item_id": bad["record"]["item_id"],
                                               "recipient": None}}, "E_BAD_VALUE"))
    tx = text(base).replace('"stake":"100"', '"stake":100')
    c.append(case("RCP-N09", "integer encoded as JSON number", "verify_receipt",
                  {"envelope_text": tx, "expect": exp}, "E_JSON_NUMBER"))
    tx = text(base).replace('"stake":"100"', '"stake":"100","stake":"100"')
    c.append(case("RCP-N10", "duplicate member name", "verify_receipt", {"envelope_text": tx, "expect": exp},
                  "E_DUPLICATE_KEY"))
    bad = copy.deepcopy(base)
    bad["record"]["note"] = "hello"
    bad["signature"] = KA.sign_hash(rhash(bad["record"]))
    c.append(case("RCP-N11", "unknown field (validly signed)", "verify_receipt", {"envelope": bad, "expect": exp},
                  "E_UNKNOWN_FIELD"))
    bad = copy.deepcopy(base)
    bad["record"]["leaf"]["probability"] = "100"
    bad["record"]["leaf_hash"] = rhash(bad["record"]["leaf"]).hex()
    bad["signature"] = KA.sign_hash(rhash(bad["record"]))
    c.append(case("RCP-N12", "probability 100 is outside 1..99", "verify_receipt", {"envelope": bad, "expect": exp},
                  "E_BAD_VALUE"))
    bad = copy.deepcopy(hid)
    bad["record"]["leaf"]["stake"] = "45"
    bad["signature"] = KA.sign_hash(rhash(bad["record"]))
    c.append(case("RCP-N13", "operator-signed receipt whose leaf does not match leaf_hash", "verify_receipt",
                  {"envelope": bad, "expect": exp2}, "E_HASH_MISMATCH"))
    bad = copy.deepcopy(base)
    bad["record"]["leaf"]["participant"] = "а" + bad["record"]["leaf"]["participant"][1:]
    c.append(case("RCP-N14", "member id with a non-base32 (Cyrillic) letter", "verify_receipt",
                  {"envelope": bad, "expect": exp}, "E_BAD_VALUE"))
    bad = copy.deepcopy(base)
    bad["record"]["schema"] = "yapbet.head/1"
    c.append(case("RCP-N15", "receipt presented with another schema", "verify_receipt",
                  {"envelope": bad, "expect": exp}, "E_SCHEMA_MISMATCH"))
    return vfile("receipts", "Prediction and forecast-revision receipts (C2) for Open and names-hidden markets.", c,
                 {"trust": trust})


def gen_log(w):
    log, heads = w["log"], w["heads"]
    items = log.items
    hl = [heads[k] for k in sorted(heads)]
    trust = {"root_key": ROOT_KEY, "rotations": []}
    g = {"index": "0", "prev_hash": ZERO32}
    c = [case("LOG-01", f"full community log, {len(items)} entries, {len(hl)} signed heads (key rotation at index "
                        f"{w['i_r']})", "verify_log",
              {"community_id": COMMUNITY, "start": g, "entries": items, "heads": hl},
              verified_to=str(len(items) - 1), last_entry_hash=log.hashes[-1])]
    c.append(case("LOG-02", "segment 11..17 continuing from the signed head at index 10", "verify_log",
                  {"community_id": COMMUNITY, "start": {"index": "11", "prev_hash": log.hashes[10]},
                   "entries": items[11:], "heads": [heads[k] for k in sorted(heads) if k >= 11]},
                  verified_to="17", last_entry_hash=log.hashes[-1]))

    def neg(cid, name, ents, hds, code, start=g):
        c.append(case(cid, name, "verify_log", {"community_id": COMMUNITY, "start": start, "entries": ents,
                                                "heads": hds}, code))

    e = copy.deepcopy(items)
    e[6]["payload"]["leaf"]["stake"] = "250"
    neg("LOG-N01", "tampered payload (stake changed in entry 6)", e, hl, "E_HASH_MISMATCH")
    e = copy.deepcopy(items)
    del e[7]
    neg("LOG-N02", "entry 7 omitted (index gap)", e, hl, "E_CHAIN_INDEX")
    e = copy.deepcopy(items)
    e[6], e[7] = e[7], e[6]
    neg("LOG-N03", "entries 6 and 7 swapped", e, hl, "E_CHAIN_INDEX")
    e = copy.deepcopy(items)
    e[6], e[7] = e[7], e[6]
    e[6]["entry"]["index"], e[7]["entry"]["index"] = "6", "7"
    neg("LOG-N04", "entries 6 and 7 swapped and renumbered", e, hl, "E_CHAIN_LINK")
    # fully rewritten reordering: consistent chain, but signed heads held by members no longer match
    rl = Log(COMMUNITY)
    order = list(range(len(items)))
    order[6], order[7] = 7, 6
    for k in order:
        rl.append(items[k]["entry"]["type"], items[k]["payload"], items[k]["entry"]["logged_at"])
    neg("LOG-N05", "entries 6 and 7 reordered and the chain re-hashed keeping timestamps: logged_at goes backwards",
        rl.items, hl, "E_TIME_ORDER")
    rl2 = Log(COMMUNITY)
    for k in order:
        at = items[k]["entry"]["logged_at"] if k not in (6, 7) else items[order[k]]["entry"]["logged_at"]
        rl2.append(items[k]["entry"]["type"], items[k]["payload"], at)
    neg("LOG-N06", "reordered with timestamps swapped too; members' signed heads expose the rewrite", rl2.items, hl,
        "E_HEAD_MISMATCH")
    e = copy.deepcopy(items)
    e[7]["entry"]["community_id"] = COMMUNITY_X
    neg("LOG-N07", "entry from another community spliced in", e, hl, "E_CONTEXT_MISMATCH")
    bad = log.head(KA, 17, T("2027-01-12 09:00:00.500000"))
    neg("LOG-N08", "head at index 17 signed by the rotated-out key A", items, hl[:-1] + [bad], "E_KEY_ROTATED_OUT")
    bad = log.head(KA, w["i_r"], T("2027-01-11 23:59:59"))
    neg("LOG-N09", "head at the rotation index signed by key A with a backdated signed_at", items, hl + [bad],
        "E_KEY_ROTATED_OUT")
    bad = copy.deepcopy(hl[0])
    bad["record"]["community_id"] = COMMUNITY_X
    bad["signature"] = KA.sign_hash(rhash(bad["record"]))
    neg("LOG-N10", "head for another community", items, [bad] + hl[1:], "E_CONTEXT_MISMATCH")
    bad = copy.deepcopy(hl[3])
    bad["signature"] = bad["signature"][:-2] + ("00" if bad["signature"][-2:] != "00" else "01")
    neg("LOG-N11", "corrupted head signature", items, hl[:3] + [bad] + hl[4:], "E_SIGNATURE_INVALID")
    e = copy.deepcopy(items)
    e[w["i_r"]]["payload"]["new_key_signature"] = KX.sign_hash(rhash(e[w["i_r"]]["payload"]["rotation"]), KB.kid)
    e2 = Log(COMMUNITY)
    for it in e:
        e2.append(it["entry"]["type"], it["payload"], it["entry"]["logged_at"])
    neg("LOG-N12", "KEY_ROTATED entry without a valid new-key signature", e2.items, [], "E_ROTATION_INVALID")
    e = copy.deepcopy(items)
    e[3]["payload"]["nickname"] = "Charlie"
    neg("LOG-N13", "unknown payload field", e, hl, "E_UNKNOWN_FIELD")
    e = copy.deepcopy(items)
    e[5]["payload"] = None
    e[16]["payload"] = None
    neg("LOG-N14", "KEY_ROTATED payload withheld", e, hl, "E_BAD_VALUE")
    e = copy.deepcopy(items)
    e[5]["payload"] = None
    c.append(case("LOG-03", "payload of entry 5 withheld (redacted): chain and heads still verify", "verify_log",
                  {"community_id": COMMUNITY, "start": g, "entries": e, "heads": hl},
                  verified_to=str(len(items) - 1), last_entry_hash=log.hashes[-1]))
    fork = Log(COMMUNITY)
    for it in items[:15]:
        fork.append(it["entry"]["type"], it["payload"], it["entry"]["logged_at"])
    alt = copy.deepcopy(items[15]["payload"])
    alt["settlement"]["settled_at"] = T("2027-01-11 10:00:01")
    fork.append("MARKET_SETTLED", alt, T("2027-01-11 10:00:01"))
    hf = fork.head(KA, 15, T("2027-01-11 10:00:01.500000"))
    c.append(case("LOG-04", "two heads for the same index and the same entry are consistent", "compare_heads",
                  {"a": heads[15], "b": copy.deepcopy(heads[15])}, comparable=True))
    c.append(case("LOG-N15", "two validly signed heads for index 15 with different entries (equivocation)",
                  "compare_heads", {"a": heads[15], "b": hf}, "E_EQUIVOCATION"))
    # payload-shape coverage in community X (formats only; not a consistent market story)
    cx = Log(COMMUNITY_X)
    ax, bx, mx = cmid(COMMUNITY_X, USERS["A"]), cmid(COMMUNITY_X, USERS["B"]), U("f201")
    cx.append("COMMUNITY_CREATED", {"owner": ax, "operator_id": OPERATOR_ID, "key_id": KA.kid,
                                    "policy": policy(COMMUNITY_X)}, T("2027-01-04 09:00:00"))
    cx.append("MEMBER_JOINED", {"member": ax, "role": "OWNER", "allowance": "1000", "invitation_id": None},
              T("2027-01-04 09:00:01"))
    cx.append("INVITATION_CREATED", {"invitation_id": U("1a02"), "created_by": ax, "expires_at": T("2027-01-11 09:05:00"),
                                     "max_uses": "1"}, T("2027-01-04 09:05:00"))
    cx.append("MEMBER_JOINED", {"member": bx, "role": "MEMBER", "allowance": "1000", "invitation_id": U("1a02")},
              T("2027-01-04 09:30:00"))
    cx.append("CHALLENGE_CREATED", {"challenge_id": U("ca02"), "terms_hash": sha(b"TEST terms").hex(),
                                    "proposer": ax, "opponent": bx, "arbiter": None, "proposer_side": "YES",
                                    "a": "60", "c": "40", "accept_deadline": T("2027-01-05 12:00:00"),
                                    "close_at": T("2027-01-08 12:00:00")}, T("2027-01-04 10:00:00"))
    cx.append("CHALLENGE_ACCEPTED", {"challenge_id": U("ca02"), "accepted": "20", "matched": "30", "released": "30"},
              T("2027-01-04 11:00:00"))
    cx.append("DISPUTE_OPENED", {"market_id": mx, "dispute_id": U("d201"), "claimant": pmid(mx, USERS["C"]),
                                 "claim_hash": sha(b"TEST claim").hex()}, T("2027-01-06 10:00:00"))
    cx.append("DISPUTE_DECIDED", {"market_id": mx, "dispute_id": U("d201"), "decided_by": "VOTE", "decider": None,
                                  "decision": "INVALID", "outcome": "INVALID", "event_time": None, "votes": [],
                                  "tally": {"yes": "1", "no": "1", "invalid": "0"},
                                  "votes_root": mth([rhash(v) for v in w["votes_x"]]).hex(), "reason_hash": None},
              T("2027-01-08 10:00:00"))
    cx.append("MODERATION_ACTION", {"case_id": U("ab01"), "target_type": "COMMENT", "target_id": U("cc01"),
                                    "action": "HIDE", "reason_code": "HARASSMENT"}, T("2027-01-08 11:00:00"))
    cx.append("OPERATOR_NOTICE", {"notice_id": U("ee01"), "kind": "SETTLEMENT_FROZEN", "valid_through": None,
                                  "reference_hash": None, "detail_hash": sha(b"TEST notice text").hex()},
              T("2027-01-09 08:00:00"))
    cx.append("OPERATOR_NOTICE", {"notice_id": U("ee02"), "kind": "RESTORE_FROM_BACKUP", "valid_through": cx.pos(8),
                                  "reference_hash": None, "detail_hash": sha(b"TEST restore notice").hex()},
              T("2027-01-09 09:00:00"))
    c.append(case("LOG-05", "payload-shape coverage (community X): challenge, names-hidden dispute with pseudonymous "
                            "claimant and vote tally, moderation, operator notices", "verify_log",
                  {"community_id": COMMUNITY_X, "start": g, "entries": cx.items,
                   "heads": [cx.head(KA, len(cx.items) - 1, T("2027-01-09 09:00:00.500000"))]},
                  verified_to=str(len(cx.items) - 1), last_entry_hash=cx.hashes[-1]))
    tx = text(items).replace('"allowance":"1000"', '"allowance":1000', 1)
    c.append(case("LOG-N16", "integer encoded as JSON number in a payload", "verify_log",
                  {"community_id": COMMUNITY, "start": g, "entries_text": tx, "heads": hl}, "E_JSON_NUMBER"))
    return vfile("log", "Community log with signed heads (C6), a key rotation and negative cases.", c,
                 {"trust": trust, "community_id": COMMUNITY})


def gen_merkle(w):
    c = []
    m2 = tree_order(w["m2"])
    for n in (0, 1, 2, 3, 5):
        items = m2[:n]
        r = op_merkle_root({"items": items})
        c.append(case(f"MRK-{n}", f"prediction set of {n} leaves", "merkle_root", {"items": items}, **r))
        ds = [rhash(x) for x in items]
        for i in range(n):
            pr = {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY,
                  "market_id": M2, "leaf_index": str(i), "tree_size": str(n),
                  "path": [p.hex() for p in mpath(i, ds)], "item": items[i]}
            c.append(case(f"MRK-{n}-{i}", f"inclusion of leaf {i} in a tree of {n}", "verify_inclusion",
                          {"proof": pr, "root": r["root"], "expect": {"tree": "PREDICTION_SET",
                                                                      "community_id": COMMUNITY, "market_id": M2,
                                                                      "tree_size": str(n)}},
                          item_hash=ds[i].hex()))
    ds = [rhash(x) for x in m2]
    root = mth(ds).hex()
    good = {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY,
            "market_id": M2, "leaf_index": "3", "tree_size": "5", "path": [p.hex() for p in mpath(3, ds)],
            "item": m2[3]}
    exp = {"tree": "PREDICTION_SET", "community_id": COMMUNITY, "market_id": M2, "tree_size": "5"}

    def neg(cid, name, pr, code, root=root, e=exp):
        c.append(case(cid, name, "verify_inclusion", {"proof": pr, "root": root, "expect": e}, code))

    b = copy.deepcopy(good)
    b["path"][0] = b["path"][1]
    neg("MRK-N01", "wrong sibling hash in the path", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(good)
    b["path"] = b["path"][:-1]
    neg("MRK-N02", "path too short", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(good)
    b["path"].append(b["path"][0])
    neg("MRK-N03", "path too long", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(good)
    b["item"]["probability"] = "90"
    neg("MRK-N04", "leaf content changed", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(good)
    b["leaf_index"] = "2"
    neg("MRK-N05", "leaf index differs from the leaf's position in the tree", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(good)
    b["tree_size"] = "4"
    neg("MRK-N06", "tree size differs from the committed leaf_count", b, "E_MERKLE_PROOF_INVALID")
    neg("MRK-N07", "proof checked against another market's root (C3 of M1)", good, "E_MERKLE_PROOF_INVALID",
        root=w["cp1"]["root"])
    neg("MRK-N08", "proof for market M2 used as a proof for market M1", good, "E_CONTEXT_MISMATCH",
        e={**exp, "market_id": M1})
    b = copy.deepcopy(good)
    b["leaf_index"], b["tree_size"] = "5", "5"
    neg("MRK-N09", "leaf index outside the tree", b, "E_MERKLE_PROOF_INVALID")
    vs = w["votes_x"]
    vds = [rhash(v) for v in vs]
    for i, v in enumerate(vs):
        pr = {"schema": "yapbet.inclusion-proof/1", "tree": "VOTES", "community_id": COMMUNITY_X,
              "market_id": v["market_id"], "leaf_index": str(i), "tree_size": str(len(vs)),
              "path": [p.hex() for p in mpath(i, vds)], "item": v}
        c.append(case(f"MRK-V{i}", f"voter's inclusion proof against votes_root (vote {v['vote']})",
                      "verify_inclusion", {"proof": pr, "root": mth(vds).hex(),
                                           "expect": {"tree": "VOTES", "community_id": COMMUNITY_X,
                                                      "market_id": v["market_id"], "tree_size": str(len(vs))}},
                      item_hash=vds[i].hex()))
    b = copy.deepcopy(good)
    b["tree"] = "PAYOUT_LINES"
    neg("MRK-N10", "prediction leaf presented as a payout line", b, "E_SCHEMA_MISMATCH")
    return vfile("merkle", "RFC 9162 Merkle trees over prediction-set leaves (C3): roots for 0, 1, 2, 3 and 5 "
                           "leaves, inclusion proofs for every leaf, negative proofs.", c)


def gen_settlement(w):
    c = []
    sp = w["sp1"]
    base = {"rules": w["r1"], "leaves": w["m1"], "checkpoint": w["cp1"], "resolution": sp["resolution"],
            "settlement": sp["settlement"], "lines": sp["lines"]}
    c.append(case("STL-01", "recompute the Open market M1 settlement (WINNER, residual 1 to the largest remainder)",
                  "verify_settlement", base, output_root=sp["settlement"]["output_root"], kind="WINNER"))
    b = copy.deepcopy(base)
    b["lines"][0].update(payout="139", amount="139", residual_share="1")
    b["lines"][2].update(payout="41", amount="41", residual_share="0")
    b["settlement"]["output_root"] = mth([rhash(x) for x in b["lines"]]).hex()
    c.append(case("STL-N01", "residual point given to the wrong winner (root recomputed by the operator)",
                  "verify_settlement", b, "E_SETTLEMENT_MISMATCH"))
    b = copy.deepcopy(base)
    b["checkpoint"]["total_yes"] = "120"
    c.append(case("STL-N02", "checkpoint totals do not match the leaves", "verify_settlement", b,
                  "E_CHECKPOINT_MISMATCH"))
    b = copy.deepcopy(base)
    b["lines"][1]["salt"] = salt("other")
    c.append(case("STL-N03", "payout line salt changed: output root mismatch", "verify_settlement", b,
                  "E_SETTLEMENT_MISMATCH"))
    b = copy.deepcopy(base)
    b["resolution"]["outcome"] = "NO"
    c.append(case("STL-N04", "resolution outcome changed after settlement", "verify_settlement", b,
                  "E_SETTLEMENT_MISMATCH"))
    # omission done consistently: verification passes -- only C's own inclusion check detects it
    leaves = [x for x in w["m1"] if x["participant"] != CM["C"]]
    cp = make_checkpoint(w["r1"], leaves, w["cp1"]["closed_at"])
    res = copy.deepcopy(sp["resolution"])
    res["checkpoint_hash"] = rhash(cp).hex()
    st, lines = make_settlement(w["r1"], cp, res, leaves, sp["settlement"]["settled_at"], "omit")
    c.append(case("STL-02", "LIMITATION: the last prediction (member C, seq 4) omitted consistently from C3, C4 "
                            "and C5 still recomputes correctly; only C's own inclusion check (STL-N05) detects it",
                  "verify_settlement", {"rules": w["r1"], "leaves": leaves, "checkpoint": cp, "resolution": res,
                                        "settlement": st, "lines": lines},
                  output_root=st["output_root"], kind="WINNER"))
    mid = [x for x in w["m1"] if x["seq"] != "2"]
    cpm = copy.deepcopy(w["cp1"])
    cpm.update(leaf_count="3", total_no="0", root=mth([rhash(x) for x in mid]).hex())
    c.append(case("STL-N07", "omission of a middle prediction (seq 2) breaks seq contiguity", "verify_settlement",
                  {**base, "leaves": mid, "checkpoint": cpm}, "E_CHECKPOINT_MISMATCH"))
    ds = [rhash(x) for x in w["m1"]]
    pr = {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY, "market_id": M1,
          "leaf_index": "3", "tree_size": "4", "path": [p.hex() for p in mpath(3, ds)], "item": w["m1"][3]}
    c.append(case("STL-N05", "member C checks inclusion of their leaf against a set that omitted it",
                  "verify_inclusion", {"proof": pr, "root": cp["root"],
                                       "expect": {"tree": "PREDICTION_SET", "community_id": COMMUNITY,
                                                  "market_id": M1, "tree_size": None}}, "E_MERKLE_PROOF_INVALID"))
    # names-hidden: each member checks only their own payout line
    st2 = w["sp2"]["settlement"]
    lds = [rhash(x) for x in w["lines2"]]
    for i, ln in enumerate(w["lines2"]):
        who = [k for k, v in PM2.items() if v == ln["participant"]][0]
        pr = {"schema": "yapbet.inclusion-proof/1", "tree": "PAYOUT_LINES", "community_id": COMMUNITY,
              "market_id": M2, "leaf_index": str(i), "tree_size": str(len(lds)),
              "path": [p.hex() for p in mpath(i, lds)], "item": ln}
        c.append(case(f"STL-1{i}", f"names-hidden M2: member {who} verifies their own payout line "
                                   f"(payout {ln['payout']})", "verify_inclusion",
                      {"proof": pr, "root": st2["output_root"],
                       "expect": {"tree": "PAYOUT_LINES", "community_id": COMMUNITY, "market_id": M2,
                                  "tree_size": st2["line_count"]}}, item_hash=lds[i].hex()))
    b = copy.deepcopy(pr)
    b["item"]["payout"] = str(int(b["item"]["payout"]) + 5)
    c.append(case("STL-N06", "names-hidden payout line with a changed amount", "verify_inclusion",
                  {"proof": b, "root": st2["output_root"],
                   "expect": {"tree": "PAYOUT_LINES", "community_id": COMMUNITY, "market_id": M2,
                              "tree_size": st2["line_count"]}}, "E_MERKLE_PROOF_INVALID"))
    return vfile("settlement", "Settlement records (C4, C5) and payout lines: full recomputation for an Open "
                               "market; own-line inclusion for a names-hidden market.", c)


def gen_export(w):
    log, heads = w["log"], w["heads"]
    me = "A"
    rec_a = [env for who, env in w["receipts"] if who == me]
    tree2 = tree_order(w["m2"])
    ds = [rhash(x) for x in tree2]
    proofs = []
    for env in rec_a:
        lf = env["record"]["leaf"]
        if lf["visibility"] == "NAMES_HIDDEN":
            i = tree2.index(lf)
            proofs.append({"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY,
                           "market_id": M2, "leaf_index": str(i), "tree_size": str(len(ds)),
                           "path": [p.hex() for p in mpath(i, ds)], "item": lf})
    lds = [rhash(x) for x in w["lines2"]]
    li = [i for i, ln in enumerate(w["lines2"]) if ln["participant"] == PM2[me]][0]
    proofs.append({"schema": "yapbet.inclusion-proof/1", "tree": "PAYOUT_LINES", "community_id": COMMUNITY,
                   "market_id": M2, "leaf_index": str(li), "tree_size": str(len(lds)),
                   "path": [p.hex() for p in mpath(li, lds)], "item": w["lines2"][li]})
    bundle = {"schema": "yapbet.export/1", "community_id": COMMUNITY, "member": CM[me],
              "exported_at": T("2027-01-12 12:00:00"), "key_set": keyset(T("2027-01-12 00:00:10"), KB, w["rot"]),
              "log": log.items, "heads": [heads[k] for k in sorted(heads)],
              "documents": [policy(), w["r1"], w["r2"], w["ev1"], w["ev2"]], "receipts": rec_a, "proofs": proofs}
    trust = {"root_key": ROOT_KEY, "rotations": []}
    c = [case("EXP-01", "export bundle of member A (Open + names-hidden market)", "verify_export",
              {"bundle": bundle}, verified_to="17", receipts=str(len(rec_a)), settlements_recomputed="1")]
    b = copy.deepcopy(bundle)
    b["receipts"].append([env for who, env in w["receipts"] if who == "B"][0])
    c.append(case("EXP-N01", "export of member A contains a receipt of member B", "verify_export", {"bundle": b},
                  "E_CONTEXT_MISMATCH"))
    b = copy.deepcopy(bundle)
    drop = [p for p in b["proofs"] if p["tree"] == "PREDICTION_SET"][-1]
    b["proofs"] = [p for p in b["proofs"] if p is not drop]
    c.append(case("EXP-N02", "names-hidden receipt without the inclusion proof at close", "verify_export",
                  {"bundle": b}, "E_PROOF_MISSING"))
    b = copy.deepcopy(bundle)
    b["documents"][1]["question"] = "Will the club's Saturday ride start before 07:00?"
    c.append(case("EXP-N03", "rules document differs from the logged rules commitment", "verify_export",
                  {"bundle": b}, "E_HASH_MISMATCH"))
    b = copy.deepcopy(bundle)
    b["heads"] = b["heads"][:-1]
    c.append(case("EXP-N04", "last entries not covered by a signed head", "verify_export", {"bundle": b},
                  "E_HEAD_MISMATCH"))
    b = copy.deepcopy(bundle)
    b["proofs"][-1]["item"] = w["lines2"][1]
    b["proofs"][-1]["leaf_index"] = "1"
    b["proofs"][-1]["path"] = [p.hex() for p in mpath(1, lds)]
    c.append(case("EXP-N05", "export of member A contains another participant's payout line", "verify_export",
                  {"bundle": b}, "E_CONTEXT_MISMATCH"))
    return vfile("export", "Member export bundle (section 9) verified end to end.", c, {"trust": trust})


def generate():
    w = build_world()
    return {
        "encoding.json": gen_encoding(),
        "keys.json": gen_keys(),
        "records.json": gen_records(w),
        "receipts.json": gen_receipts(w),
        "log.json": gen_log(w),
        "merkle.json": gen_merkle(w),
        "settlement.json": gen_settlement(w),
        "export.json": gen_export(w),
    }


def dump(obj) -> bytes:
    return (json.dumps(obj, indent=1, ensure_ascii=True) + "\n").encode("ascii")


def self_verify(files) -> tuple[int, int, list]:
    pos = neg = 0
    errs = []
    for name, f in files.items():
        for cs in f["cases"]:
            err = run_case(cs, f["context"])
            if err:
                errs.append(f"{name}: {err}")
            elif cs["expected"]["result"] == "OK":
                pos += 1
            else:
                neg += 1
    return pos, neg, errs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="compare regenerated vectors with the files on disk")
    args = ap.parse_args()
    files = generate()
    pos, neg, errs = self_verify(files)
    for e in errs:
        print("FAIL", e)
    print(f"python reference verifier: {pos} positive OK, {neg} negative rejected with the expected code, "
          f"{len(errs)} failures")
    if errs:
        return 1
    if args.check:
        diff = [n for n, f in files.items() if not (OUT / n).exists() or (OUT / n).read_bytes() != dump(f)]
        print("determinism check:", "identical" if not diff else f"DIFFERENT: {diff}")
        return 1 if diff else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for n, f in files.items():
        (OUT / n).write_bytes(dump(f))
    print(f"wrote {len(files)} files to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
