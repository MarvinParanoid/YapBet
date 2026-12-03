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
from datetime import datetime, timedelta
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
CHAIN_ID = "yapchain-testnet-2"               # YapChain protocol v2 testnet (docs/protocol.md section 2)
ADDRESS_HRP = "tyap"                          # Bech32m HRP of every chain id except the (not yet defined) mainnet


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


# Bech32m (BIP-350) YapChain addresses: address = Bech32m(hrp, [0] || convertbits_8_to_5(account_id)) (protocol 5.3)
B32M = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(values):
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    c = 1
    for v in values:
        top = c >> 25
        c = ((c & 0x1FFFFFF) << 5) ^ v
        for i in range(5):
            if (top >> i) & 1:
                c ^= gen[i]
    return c


def _hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _convertbits(data, frm, to, pad):
    acc = bits = 0
    out = []
    for d in data:
        acc = (acc << frm) | d
        bits += frm
        while bits >= to:
            bits -= to
            out.append((acc >> bits) & ((1 << to) - 1))
    if pad and bits:
        out.append((acc << (to - bits)) & ((1 << to) - 1))
    elif not pad and (bits >= frm or (acc << (to - bits)) & ((1 << to) - 1)):
        return None
    return out


def address_of(account_id: bytes, hrp: str = ADDRESS_HRP) -> str:
    data = [0] + _convertbits(account_id, 8, 5, True)
    pm = _polymod(_hrp_expand(hrp) + data + [0] * 6) ^ 0x2BC830A3
    return hrp + "1" + "".join(B32M[x] for x in data + [(pm >> 5 * (5 - i)) & 31 for i in range(6)])


def address_account_id(addr: str, hrp: str = ADDRESS_HRP):
    """Canonical (lower-case) Bech32m address of the expected HRP -> 32-byte account id, else None."""
    pos = addr.rfind("1")
    if addr != addr.lower() or pos < 1 or addr[:pos] != hrp or len(addr) > 90:
        return None
    if any(ch not in B32M for ch in addr[pos + 1:]):
        return None
    data = [B32M.index(ch) for ch in addr[pos + 1:]]
    if len(data) != 59 or _polymod(_hrp_expand(hrp) + data) != 0x2BC830A3 or data[0] != 0:
        return None
    aid = _convertbits(data[1:-6], 5, 8, False)
    return bytes(aid) if aid is not None and len(aid) == 32 else None


def yap_account_id(pub: bytes) -> bytes:
    """YapChain account_id = H("YAP/addr/v1", 0x00 || pubkey) (protocol 5.3)."""
    return th("YAP/addr/v1", b"\x00" + pub)


def uuid_bytes(u: str) -> bytes:
    return bytes.fromhex(u.replace("-", ""))


def cmid(community_id: str, user_id: str) -> str:
    return b32(hmac.new(TEST_K_MEMBER, b"yapbet/v1/cmid" + uuid_bytes(community_id) + uuid_bytes(user_id),
                        hashlib.sha256).digest()[:16])


def pmid(market_id: str, user_id: str) -> str:
    return b32(hmac.new(TEST_K_MEMBER, b"yapbet/v1/pmid" + uuid_bytes(market_id) + uuid_bytes(user_id),
                        hashlib.sha256).digest()[:16])


def acct(user_id: str) -> str:
    """Account id: the per-user pseudonym of account records (canonical formats 3.2)."""
    return b32(hmac.new(TEST_K_MEMBER, b"yapbet/v1/acct" + uuid_bytes(user_id), hashlib.sha256).digest()[:16])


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
    "i": re.compile(r"0|-?[1-9][0-9]{0,18}"),
    "chain": re.compile(r"[a-z0-9][a-z0-9-]{0,31}"),
    "hexb": re.compile(r"(?:[0-9a-f]{2}){0,1024}"),
    "addr": re.compile(r"[a-z0-9]{1,83}1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{6,}"),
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
    "modtarget": "MARKET,CHALLENGE,COMMENT,EVIDENCE,MEMBER,INVITATION,COMMUNITY", "modaction": "HIDE,REMOVE,RESTORE,APPROVE,REJECT",
    "notice": "RESTORE_FROM_BACKUP,KEY_COMPROMISE,SETTLEMENT_FROZEN,SETTLEMENT_UNFROZEN,RESERVE_MISMATCH",
    "attribution": "DEPOSIT_CODE,VERIFIED_ADDRESS,STAFF", "grantkind": "WELCOME",
    "wstage": "REQUESTED,FINAL,REJECTED", "rrole": "HOT,COLD", "txtype": "TRANSFER,BURN", "arole": "HOT,COLD,ANCHOR",
    "ptree": "PREDICTION_SET,PAYOUT_LINES,BALANCES",
}
ENUMS = {k: v.split(",") for k, v in ENUMS.items()}

OBJ = {
    "pos": {"index": "u", "entry_hash": "h"},
    "vote": {"voter": "m", "vote": "e:vote"},
    "tally": {"yes": "u", "no": "u", "invalid": "u"},
    "keyrec": {"key_id": "h", "algorithm": "e:alg", "public_key": "h", "purpose": "e:purpose",
               "status": "e:kstatus", "activated_at": "t", "retired_at": "t?", "compromised_since": "t?",
               "introduced_by": "h?"},
    "reserve": {"address": "addr", "role": "e:rrole", "balance": "u"},
    "pubaddr": {"role": "e:arole", "address": "addr"},
    # two merged totals only: internal stakes and settlements never move YAP between them (PRV-Y13a)
    "liabilities": {"members": "u", "suspense": "u"},
    # an observed YapChain transaction as reported by the verifier's own node (not a YapBet record)
    "chaintx": {"chain_id": "chain", "tx_id": "h", "height": "u", "block_time": "t", "code": "u", "type": "e:txtype",
                "sender": "addr", "to": "addr?", "amount": "u", "fee": "u", "memo": "hexb"},
}

RECORDS = {
    "yapbet.policy/1": {"community_id": "id", "policy_version": "u", "min_stake": "u",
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
                                "rules_hash": "h", "closed_at": "t", "root": "h", "tree_size": "u",
                                "leaf_count": "u?", "total_yes": "u?", "total_no": "u?", "totals_commitment": "h?"},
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
                            "output_root": "h", "output_tree_size": "u", "settled_at": "t"},
    "yapbet.settlement-totals/1": {"community_id": "id", "market_id": "id", "total": "u", "eligible_total": "u",
                                   "late_refund_total": "u", "winning_pool": "u?", "losing_pool": "u?",
                                   "residual": "u", "line_count": "u", "salt": "h"},
    "yapbet.payout-line/1": {"community_id": "id", "market_id": "id", "visibility": "e:visibility",
                             "participant": "m", "side": "e:side", "stake_total": "u", "eligible_stake": "u",
                             "late_refund": "u", "payout": "u", "residual_share": "u", "amount": "u",
                             "first_seq": "u?", "salt": "h"},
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
    # per-user account receipts (section 5.11); never in a community log
    "yapbet.deposit-receipt/1": {"operator_id": "op", "chain_id": "chain", "account": "m", "receipt_id": "id",
                                 "deposit_id": "id", "tx_id": "h", "height": "u", "block_time": "t",
                                 "sender": "addr", "reserve_address": "addr", "amount": "u",
                                 "attribution": "e:attribution", "issued_at": "t"},
    "yapbet.grant-receipt/1": {"operator_id": "op", "chain_id": "chain", "account": "m", "receipt_id": "id",
                               "grant_id": "id", "kind": "e:grantkind", "amount": "u", "issued_at": "t"},
    "yapbet.withdrawal-receipt/1": {"operator_id": "op", "chain_id": "chain", "account": "m", "receipt_id": "id",
                                    "withdrawal_id": "id", "stage": "e:wstage", "to_address": "addr",
                                    "from_address": "addr?", "gross": "u", "net": "u", "fee": "u", "returned": "u",
                                    "tx_id": "h?", "height": "u?", "block_time": "t?", "requested_at": "t",
                                    "issued_at": "t"},
    # community-log anchors on YapChain (section 5.12)
    "yapbet.anchor-leaf/1": {"anchor_key": "h", "index": "u", "entry_hash": "h"},
    "yapbet.anchor/1": {"operator_id": "op", "chain_id": "chain", "anchor_address": "addr", "period": "u",
                        "as_of": "t", "leaf_count": "u", "root": "h", "memo": "hexb", "prev_anchor_hash": "h?",
                        "signed_at": "t"},
    "yapbet.anchor-proof/1": {"anchor": "env:yapbet.anchor/1", "tx_id": "h?", "leaf": "r:yapbet.anchor-leaf/1?",
                              "leaf_index": "u?", "path": "L:h"},
    # published YapBet addresses (section 5.14)
    "yapbet.addresses/1": {"operator_id": "op", "chain_id": "chain", "genesis_hash": "h", "addresses": "L:o:pubaddr",
                           "valid_from": "t", "prev_publication_hash": "h?"},
    # reserve reports and balance statements (section 5.13)
    "yapbet.reserve-report/1": {"operator_id": "op", "chain_id": "chain", "period": "u", "height": "u",
                                "block_time": "t", "as_of": "t", "reserves": "L:o:reserve", "reserve_total": "u",
                                "liabilities": "o:liabilities", "liabilities_total": "u", "operator_fees": "u",
                                "grant_budget": "u", "operator_equity": "i", "balances_root": "h",
                                "balances_tree_size": "u", "prev_report_hash": "h?", "signed_at": "t"},
    "yapbet.balance-line/1": {"operator_id": "op", "period": "u", "account": "m", "available": "u", "in_play": "u",
                              "pending_withdrawal": "u", "total": "u", "salt": "h"},
    "yapbet.balance-statement/1": {"report": "env:yapbet.reserve-report/1", "line": "r:yapbet.balance-line/1",
                                   "leaf_index": "u", "tree_size": "u", "path": "L:h"},
}
for _s, _f in RECORDS.items():
    RECORDS[_s] = {"schema": "const", **_f}

_LEAF = "r:yapbet.prediction-leaf/1"
PAYLOADS = {
    "COMMUNITY_CREATED": {"owner": "m", "operator_id": "op", "key_id": "h", "policy": "r:yapbet.policy/1"},
    "POLICY_CHANGED": {"changed_by": "m", "policy": "r:yapbet.policy/1"},
    "INVITATION_CREATED": {"invitation_id": "id", "created_by": "m", "expires_at": "t", "max_uses": "u"},
    "INVITATION_REVOKED": {"invitation_id": "id", "revoked_by": "m"},
    "MEMBER_JOINED": {"member": "m", "role": "e:role", "invitation_id": "id?"},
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
    "BALANCE_CORRECTED": {"correction_id": "id", "member": "m", "amount": "u", "reason_hash": "h", "ref": "o:pos?"},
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
        if t in ("u", "i") and abs(int(v)) > UINT_MAX:
            raise VErr("E_BAD_VALUE", path)
        if t == "addr" and address_account_id(v) is None:
            raise VErr("E_BAD_VALUE", f"{path}: not a canonical {ADDRESS_HRP} Bech32m address")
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


def padded_size(n: int) -> int:
    """Size of a padded tree (section 7.1): the next power of two >= n, at least 8."""
    p = 8
    while p < n:
        p *= 2
    return p


def is_padded_size(v: str) -> bool:
    n = int(v)
    return n >= 8 and n & (n - 1) == 0


def _sem_tree_size(o, path, size_key, count_key):
    if o["visibility"] == "OPEN":
        if o[size_key] != o[count_key]:
            raise VErr("E_BAD_VALUE", f"{path}: {size_key} = {count_key} in an OPEN market")
    elif not is_padded_size(o[size_key]):
        raise VErr("E_PADDING_INVALID", f"{path}: {size_key} must be a power of two >= 8")


def _sem_set(o, path):
    hidden = o["visibility"] == "NAMES_HIDDEN"
    if any((o[k] is None) != hidden for k in OPEN_SET) or (o["totals_commitment"] is None) == hidden:
        raise VErr("E_BAD_VALUE", f"{path}: totals inline iff OPEN, commitment iff NAMES_HIDDEN")
    _sem_tree_size(o, path, "tree_size", "leaf_count")


def _sem_settlement(o, path):
    hidden = o["visibility"] == "NAMES_HIDDEN"
    pools = ("winning_pool", "losing_pool")
    if any((o[k] is None) != hidden for k in OPEN_ST) or (o["totals_commitment"] is None) == hidden:
        raise VErr("E_BAD_VALUE", f"{path}: totals inline iff OPEN, commitment iff NAMES_HIDDEN")
    if not hidden and any((o[k] is None) != (o["kind"] == "EVENT_VOID") for k in pools):
        raise VErr("E_BAD_VALUE", f"{path}: pools null iff EVENT_VOID")
    if hidden and any(o[k] is not None for k in pools):
        raise VErr("E_BAD_VALUE", f"{path}: pools hidden")
    _sem_tree_size(o, path, "output_tree_size", "line_count")


def _sem_line(o, path):
    if (o["first_seq"] is None) != (o["visibility"] == "NAMES_HIDDEN"):
        raise VErr("E_BAD_VALUE", f"{path}: first_seq iff OPEN")


def _sem_amount(o, path):
    if o["amount"] == "0":
        raise VErr("E_BAD_VALUE", f"{path}: amount >= 1")


def _sem_withdrawal(o, path):
    final = o["stage"] == "FINAL"
    if any((o[k] is None) == final for k in ("from_address", "tx_id", "height", "block_time")):
        raise VErr("E_BAD_VALUE", f"{path}: chain fields iff FINAL")
    g, n, f, r = (int(o[k]) for k in ("gross", "net", "fee", "returned"))
    ok = {"REQUESTED": r == 0 and g == n + f, "FINAL": g == n + f + r,
          "REJECTED": r == g and g == n + f}[o["stage"]]
    if n < 1 or not ok or o["issued_at"] < o["requested_at"]:
        raise VErr("E_BAD_VALUE", f"{path}: withdrawal amounts")


def period_end(period: str) -> str:
    """End of a UTC-day period: (period + 1) * 86400 s after the Unix epoch, as a timestamp."""
    try:
        t = datetime(1970, 1, 1) + timedelta(days=int(period) + 1)
    except OverflowError:
        raise VErr("E_BAD_VALUE", "period out of range") from None
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sem_anchor(o, path):
    if o["as_of"] != period_end(o["period"]) or o["signed_at"] < o["as_of"]:
        raise VErr("E_BAD_VALUE", f"{path}: as_of = end of period, signed_at >= as_of")


def _sem_anchor_proof(o, path):
    if (o["leaf"] is None) != (o["leaf_index"] is None) or (o["leaf"] is None and o["path"]):
        raise VErr("E_BAD_VALUE", f"{path}: leaf, leaf_index and path together")


def _sem_report(o, path):
    addrs = [r["address"] for r in o["reserves"]]
    L = o["liabilities"]
    lt = sum(int(L[k]) for k in OBJ["liabilities"])
    rt = sum(int(r["balance"]) for r in o["reserves"])
    if (not addrs or len(set(addrs)) != len(addrs) or addrs != sorted(addrs) or o["reserve_total"] != str(rt)
            or o["liabilities_total"] != str(lt) or o["signed_at"] < o["as_of"]
            or rt != lt + int(o["operator_fees"]) + int(o["grant_budget"]) + int(o["operator_equity"])):
        raise VErr("E_BAD_VALUE", f"{path}: reserve report arithmetic")
    if not is_padded_size(o["balances_tree_size"]):
        raise VErr("E_PADDING_INVALID", f"{path}: balances_tree_size")


def _sem_addresses(o, path):
    addrs = [a["address"] for a in o["addresses"]]
    roles = [a["role"] for a in o["addresses"]]
    if (addrs != sorted(set(addrs)) or roles.count("ANCHOR") != 1 or roles.count("HOT") < 1):
        raise VErr("E_BAD_VALUE", f"{path}: unique sorted addresses, one ANCHOR, at least one HOT")


def _sem_balance_line(o, path):
    if int(o["total"]) != int(o["available"]) + int(o["in_play"]) + int(o["pending_withdrawal"]):
        raise VErr("E_BAD_VALUE", f"{path}: total = available + in_play + pending_withdrawal")


SEMANTIC = {"yapbet.prediction-set/1": _sem_set, "yapbet.settlement/1": _sem_settlement,
            "yapbet.prediction-leaf/1": _sem_leaf, "yapbet.receipt/1": _sem_receipt,
            "yapbet.key-rotation/1": _sem_rotation, "yapbet.payout-line/1": _sem_line,
            "yapbet.deposit-receipt/1": _sem_amount, "yapbet.grant-receipt/1": _sem_amount,
            "yapbet.withdrawal-receipt/1": _sem_withdrawal, "yapbet.anchor/1": _sem_anchor,
            "yapbet.anchor-proof/1": _sem_anchor_proof, "yapbet.reserve-report/1": _sem_report,
            "yapbet.balance-line/1": _sem_balance_line, "yapbet.addresses/1": _sem_addresses}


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


DUMMY_TAG = "YAPBET/v1/dummy-leaf"


def dummy_hashes(pad_salt: bytes, count: int) -> list:
    """Dummy item hashes of a padded tree: H("YAPBET/v1/dummy-leaf", pad_salt || u32be(i)), i = 0 .. count-1."""
    return [th(DUMMY_TAG, pad_salt + i.to_bytes(4, "big")) for i in range(count)]


def padded_items(real: list, pad_salt: bytes) -> list:
    """Item hashes of a padded tree (section 7.1): real hashes plus dummies, sorted bytewise ascending."""
    ds = sorted(real + dummy_hashes(pad_salt, padded_size(len(real)) - len(real)))
    assert len(set(ds)) == len(ds)
    return ds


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
            or item["market_id"] != proof["market_id"]
            or (expect.get("visibility") is not None and item.get("visibility") != expect["visibility"])):
        raise VErr("E_CONTEXT_MISMATCH", "proof context")
    idx, size = int(proof["leaf_index"]), int(proof["tree_size"])
    if item.get("visibility") == "NAMES_HIDDEN":
        if not is_padded_size(proof["tree_size"]) or (expect.get("tree_size") is not None
                                                      and size != int(expect["tree_size"])):
            raise VErr("E_PADDING_INVALID", "names-hidden tree must be padded to the committed size")
    else:
        if proof["tree"] == "PREDICTION_SET" and idx != int(item["seq"]) - 1:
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
        if any(got[k] != w[k] for k in w) or got["visibility"] != "OPEN":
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
    export_order(b)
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
                                               "tree_size": cp["tree_size"], "visibility": cp["visibility"]})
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
                                               "tree_size": st["output_tree_size"], "visibility": st["visibility"]})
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


def export_order(b):
    """Section 9: a bundle is a deterministic function of the state it covers."""
    heads = [int(h["record"]["index"]) for h in b["heads"]]
    rkeys = [(e["record"]["issued_at"], e["record"]["receipt_id"]) for e in b["receipts"]]
    pkeys = [(p["tree"], p["market_id"], int(p["leaf_index"])) for p in b["proofs"]]
    dkeys = [rhash(d).hex() for d in b["documents"]]
    times = ([it["entry"]["logged_at"] for it in b["log"]] + [h["record"]["signed_at"] for h in b["heads"]]
             + [k[0] for k in rkeys])
    if (heads != sorted(set(heads)) or rkeys != sorted(set(rkeys)) or pkeys != sorted(set(pkeys))
            or dkeys != sorted(set(dkeys)) or b["exported_at"] != max(times)):
        raise VErr("E_NOT_CANONICAL", "export order or exported_at")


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
    return {"cmid": cmid(inp["community_id"], inp["user_id"]), "pmid": pmid(inp["market_id"], inp["user_id"]),
            "account": acct(inp["user_id"])}


def op_key_id(inp):
    return {"key_id": key_id_of(bytes.fromhex(inp["public_key"]))}


def op_signed_bytes(inp):
    sb = signed_bytes(inp["key_id"], bytes.fromhex(inp["record_hash"]))
    return {"signed_bytes_hex": sb.hex()}


def op_parse_address(inp):
    check_profile(inp)
    check_value(inp["address"], "addr", "$.address")
    return {"account_id": address_account_id(inp["address"]).hex()}


PTREE_SCHEMA = {"PREDICTION_SET": "yapbet.prediction-leaf/1", "PAYOUT_LINES": "yapbet.payout-line/1",
                "BALANCES": "yapbet.balance-line/1"}


def op_verify_padded_tree(inp):
    """Auditor check of a padded tree (section 10.7): needs every real item and the padding salt."""
    check_profile(inp)
    check_value(inp["tree"], "e:ptree", "$.tree")
    check_value(inp["pad_salt_hex_TEST_ONLY"], "h", "$.pad_salt_hex_TEST_ONLY")
    check_fields(inp["claimed"], {"tree_size": "u", "root": "h"}, "$.claimed")
    items = inp["items"]
    if not isinstance(items, list):
        raise VErr("E_BAD_VALUE", "$.items")
    ctx = ("operator_id", "period") if inp["tree"] == "BALANCES" else ("community_id", "market_id")
    for i, it in enumerate(items):
        check_record(it, PTREE_SCHEMA[inp["tree"]], f"$.items[{i}]")
        if any(it[k] != items[0][k] for k in ctx) or (inp["tree"] != "BALANCES" and it["visibility"] != "NAMES_HIDDEN"):
            raise VErr("E_CONTEXT_MISMATCH", f"$.items[{i}]")
    real = [rhash(it) for it in items]
    if len(set(real)) != len(real):
        raise VErr("E_BAD_VALUE", "duplicate item")
    size = padded_size(len(real))
    if inp["claimed"]["tree_size"] != str(size):
        raise VErr("E_PADDING_INVALID", f"{len(real)} items pad to {size}")
    ds = padded_items(real, bytes.fromhex(inp["pad_salt_hex_TEST_ONLY"]))
    root = mth(ds).hex()
    if inp["claimed"]["root"] != root:
        raise VErr("E_ROOT_MISMATCH")
    return {"tree_size": str(size), "root": root, "item_hashes": [d.hex() for d in ds]}


MAX_MEMO_BYTES = 128            # YapChain max_memo_bytes (testnet-2)
ANCHOR_KEY_TAG = "YAPBET/v1/anchor-key"


def anchor_memo(period: int, root: bytes) -> bytes:
    """Anchor memo version 1: "YB" || 0x01 || u64be(period) || root = 43 bytes (section 5.12)."""
    return b"YB" + b"\x01" + period.to_bytes(8, "big") + root


def decode_anchor_memo(memo_hex: str):
    m = bytes.fromhex(memo_hex)
    if len(m) > MAX_MEMO_BYTES:
        raise VErr("E_ANCHOR_MEMO", f"{len(m)} bytes > max_memo_bytes")
    if len(m) < 3 or m[:2] != b"YB":
        raise VErr("E_ANCHOR_MEMO", "not an anchor memo")
    if m[2] != 1:
        raise VErr("E_ANCHOR_MEMO", f"unsupported version {m[2]}")
    if len(m) != 43:
        raise VErr("E_ANCHOR_MEMO", "version 1 memo must be 43 bytes")
    period = int.from_bytes(m[3:11], "big")
    if period > UINT_MAX:
        raise VErr("E_ANCHOR_MEMO", "period out of range")
    return period, m[11:43]


def anchor_key(community_id: str) -> bytes:
    return th(ANCHOR_KEY_TAG, uuid_bytes(community_id))


def op_encode_anchor_memo(inp):
    check_profile(inp)
    check_value(inp["period"], "u", "$.period")
    check_value(inp["root"], "h", "$.root")
    m = anchor_memo(int(inp["period"]), bytes.fromhex(inp["root"]))
    return {"memo": m.hex(), "length": str(len(m))}


def op_decode_anchor_memo(inp):
    check_profile(inp)
    check_value(inp["memo"], "hexb", "$.memo")
    period, root = decode_anchor_memo(inp["memo"])
    return {"version": "1", "period": str(period), "root": root.hex()}


def check_chain_tx(tx, path="$.chain_tx"):
    check_fields(tx, OBJ["chaintx"], path)
    if (tx["type"] == "BURN") != (tx["to"] is None):
        raise VErr("E_BAD_VALUE", f"{path}: to is null iff BURN")


def op_verify_anchor(inp):
    check_profile(inp)
    proof, exp, tx, held = inp["proof"], inp["expect"], inp["chain_tx"], inp["held_head"]
    tl = build_timeline(inp["trust"])
    check_record(proof, "yapbet.anchor-proof/1", "$.proof")
    a = proof["anchor"]["record"]
    tl.verify(proof["anchor"], a["signed_at"])
    if (a["operator_id"] != exp["operator_id"] or a["chain_id"] != exp["chain_id"]
            or a["anchor_address"] != exp["anchor_address"]):
        raise VErr("E_CONTEXT_MISMATCH", "operator, chain or anchor address")
    if a["memo"] != anchor_memo(int(a["period"]), bytes.fromhex(a["root"])).hex():
        raise VErr("E_ANCHOR_MEMO", "memo does not encode period and root")
    if tx is not None:
        check_chain_tx(tx)
        if tx["chain_id"] != a["chain_id"]:
            raise VErr("E_CONTEXT_MISMATCH", "transaction on another chain")
        if (tx["tx_id"] != proof["tx_id"] or tx["type"] != "BURN" or tx["sender"] != a["anchor_address"]
                or tx["amount"] == "0" or tx["code"] != "0" or tx["memo"] != a["memo"]
                or tx["block_time"] < a["as_of"]):
            raise VErr("E_CHAIN_MISMATCH", "anchor transaction")
    anchored = None
    if proof["leaf"] is not None:
        lf = proof["leaf"]
        if exp["community_id"] is None or lf["anchor_key"] != anchor_key(exp["community_id"]).hex():
            raise VErr("E_CONTEXT_MISMATCH", "anchor leaf of another community")
        if not merkle_verify(int(proof["leaf_index"]), int(a["leaf_count"]), rhash(lf),
                             [bytes.fromhex(x) for x in proof["path"]], bytes.fromhex(a["root"])):
            raise VErr("E_MERKLE_PROOF_INVALID", "anchor leaf")
        anchored = lf["index"]
        if held is not None:
            check_envelope(held, "yapbet.head/1", "$.held_head")
            tl.verify(held, held["record"]["signed_at"])
            if held["record"]["community_id"] != exp["community_id"]:
                raise VErr("E_CONTEXT_MISMATCH", "held head")
            if held["record"]["index"] == lf["index"] and held["record"]["entry_hash"] != lf["entry_hash"]:
                raise VErr("E_EQUIVOCATION", f"anchored head differs at index {lf['index']}")
    return {"period": a["period"], "root": a["root"], "on_chain": tx is not None, "anchored_index": anchored}


def op_compare_anchors(inp):
    check_profile(inp)
    tl = build_timeline(inp["trust"])
    for k in ("a", "b"):
        check_envelope(inp[k], "yapbet.anchor/1", f"$.{k}")
        tl.verify(inp[k], inp[k]["record"]["signed_at"])
    ra, rb = inp["a"]["record"], inp["b"]["record"]
    if (ra["operator_id"], ra["chain_id"], ra["anchor_address"]) != (rb["operator_id"], rb["chain_id"],
                                                                    rb["anchor_address"]):
        raise VErr("E_CONTEXT_MISMATCH")
    same = ra["period"] == rb["period"]
    if same and any(ra[k] != rb[k] for k in ("root", "leaf_count", "prev_anchor_hash")):
        raise VErr("E_EQUIVOCATION", f"period {ra['period']}")
    return {"comparable": same}


def op_scan_anchors(inp):
    """Chain-side view (section 10.8): every Burn from the anchor address in final blocks, by period."""
    check_profile(inp)
    check_value(inp["chain_id"], "chain", "$.chain_id")
    check_value(inp["anchor_address"], "addr", "$.anchor_address")
    lo, hi = int(inp["from_period"]), int(inp["to_period"])
    seen = {}
    for i, tx in enumerate(inp["txs"]):
        check_chain_tx(tx, f"$.txs[{i}]")
        if tx["chain_id"] != inp["chain_id"]:
            raise VErr("E_CONTEXT_MISMATCH", f"$.txs[{i}]")
        if tx["sender"] != inp["anchor_address"] or tx["type"] != "BURN" or tx["code"] != "0":
            continue
        period, root = decode_anchor_memo(tx["memo"])
        prev = seen.setdefault(period, {"period": str(period), "root": root.hex(), "tx_ids": []})
        if prev["root"] != root.hex():
            raise VErr("E_EQUIVOCATION", f"two roots for period {period}")
        prev["tx_ids"].append(tx["tx_id"])
    return {"anchored": [seen[k] for k in sorted(seen)],
            "gaps": [str(x) for x in range(lo, hi + 1) if x not in seen]}


def report_core(env, tl, exp, path="$.report"):
    check_envelope(env, "yapbet.reserve-report/1", path)
    r = env["record"]
    tl.verify(env, r["signed_at"])
    if r["operator_id"] != exp["operator_id"] or r["chain_id"] != exp["chain_id"]:
        raise VErr("E_CONTEXT_MISMATCH", "operator or chain")
    return r


def op_verify_reserve_report(inp):
    env = inp["envelope"]
    check_profile(env)
    r = report_core(env, build_timeline(inp["trust"]), inp["expect"], "$.envelope")
    return {"reserve_total": r["reserve_total"], "liabilities_total": r["liabilities_total"],
            "operator_equity": r["operator_equity"], "balances_tree_size": r["balances_tree_size"]}


def op_verify_balance_statement(inp):
    st = load(inp, "statement", "statement_text")
    check_profile(st)
    check_record(st, "yapbet.balance-statement/1", "$.statement")
    r = report_core(st["report"], build_timeline(inp["trust"]), inp["expect"])
    ln = st["line"]
    if ln["operator_id"] != r["operator_id"] or ln["period"] != r["period"]:
        raise VErr("E_CONTEXT_MISMATCH", "line of another report")
    if ln["account"] != inp["expect"]["account"]:
        raise VErr("E_CONTEXT_MISMATCH", "line of another member")
    if st["tree_size"] != r["balances_tree_size"]:
        raise VErr("E_PADDING_INVALID", "tree_size differs from the committed padded size")
    ih = rhash(ln)
    if not merkle_verify(int(st["leaf_index"]), int(st["tree_size"]), ih, [bytes.fromhex(x) for x in st["path"]],
                         bytes.fromhex(r["balances_root"])):
        raise VErr("E_MERKLE_PROOF_INVALID", "balance line")
    return {"total": ln["total"], "item_hash": ih.hex()}


ACCOUNT_SCHEMAS = ("yapbet.deposit-receipt/1", "yapbet.grant-receipt/1", "yapbet.withdrawal-receipt/1")


def op_verify_account_receipt(inp):
    env = load(inp, "envelope", "envelope_text")
    check_profile(env)
    check_profile(inp["chain_tx"])
    if inp["schema"] not in ACCOUNT_SCHEMAS:
        raise VErr("E_SCHEMA_MISMATCH", inp["schema"])
    check_envelope(env, inp["schema"])
    rec, exp, tx = env["record"], inp["expect"], inp["chain_tx"]
    build_timeline(inp["trust"]).verify(env, rec["issued_at"])
    if any(rec[k] != exp[k] for k in ("operator_id", "chain_id", "account")):
        raise VErr("E_CONTEXT_MISMATCH", "operator, chain or account")
    if tx is not None:
        check_chain_tx(tx)
        if tx["chain_id"] != rec["chain_id"]:
            raise VErr("E_CONTEXT_MISMATCH", "transaction on another chain")
        if rec["schema"] == "yapbet.deposit-receipt/1":
            want = (rec["tx_id"], rec["height"], rec["block_time"], "TRANSFER", rec["sender"], rec["reserve_address"],
                    rec["amount"], tx["fee"])
        elif rec["schema"] == "yapbet.withdrawal-receipt/1" and rec["stage"] == "FINAL":
            want = (rec["tx_id"], rec["height"], rec["block_time"], "TRANSFER", rec["from_address"],
                    rec["to_address"], rec["net"], rec["fee"])
        else:
            raise VErr("E_CHAIN_MISMATCH", "no chain transaction belongs to this receipt")
        got = tuple(tx[k] for k in ("tx_id", "height", "block_time", "type", "sender", "to", "amount", "fee"))
        if rec["schema"] == "yapbet.withdrawal-receipt/1" and tx["memo"] != "":
            raise VErr("E_CHAIN_MISMATCH", "YapBet-signed transfers carry an empty memo")
        if got != want or tx["code"] != "0":
            raise VErr("E_CHAIN_MISMATCH", "transaction differs from the receipt")
    return {"record_hash": rhash(rec).hex()}


def op_verify_addresses(inp):
    """Section 10.11: a published address set, optionally against the previous publication."""
    check_profile(inp)
    tl = build_timeline(inp["trust"])
    env, prev, exp = inp["envelope"], inp["previous"], inp["expect"]
    check_envelope(env, "yapbet.addresses/1", "$.envelope")
    r = env["record"]
    tl.verify(env, r["valid_from"])
    if any(r[k] != exp[k] for k in ("operator_id", "chain_id", "genesis_hash")):
        raise VErr("E_CONTEXT_MISMATCH", "operator, chain or genesis")
    if prev is None:
        if r["prev_publication_hash"] is not None:
            raise VErr("E_CHAIN_LINK", "previous publication missing")
    else:
        check_envelope(prev, "yapbet.addresses/1", "$.previous")
        tl.verify(prev, prev["record"]["valid_from"])
        q = prev["record"]
        if any(q[k] != r[k] for k in ("operator_id", "chain_id", "genesis_hash")):
            raise VErr("E_CONTEXT_MISMATCH", "previous publication of another deployment")
        if r["prev_publication_hash"] != rhash(q).hex() or r["valid_from"] <= q["valid_from"]:
            raise VErr("E_CHAIN_LINK", "publication chain")
    by = {}
    for a in r["addresses"]:
        by.setdefault(a["role"], []).append(a["address"])
    return {"anchor_address": by["ANCHOR"][0], "hot": by["HOT"], "cold": by.get("COLD", []),
            "record_hash": rhash(r).hex()}


SCM_TAG = {"MARKET": "YAPBET/v1/settlement-input", "CHALLENGE": "YAPBET/v1/challenge-settlement-input"}


def _scm_hex(v, path):
    if not isinstance(v, str) or not ATOM["h"].fullmatch(v):
        raise VErr("E_BAD_VALUE", f"{path}: 64 lower-case hex digits")
    return bytes.fromhex(v)


def _scm_sources(kind, a, b, src):
    """Optional provenance: the records the two input hashes come from (canonical formats sections 5.6a, 5.8a)."""
    if kind == "MARKET":
        check_record(src["checkpoint"], "yapbet.prediction-set/1", "$.sources.checkpoint")
        check_record(src["resolution"], "yapbet.resolution/1", "$.sources.resolution")
        if rhash(src["checkpoint"]) != a or rhash(src["resolution"]) != b:
            raise VErr("E_HASH_MISMATCH", "sources do not hash to the inputs")
        if src["resolution"]["checkpoint_hash"] != a.hex():
            raise VErr("E_HASH_MISMATCH", "C4 names another C3")
        if src["resolution"]["market_id"] != src["checkpoint"]["market_id"]:
            raise VErr("E_CONTEXT_MISMATCH", "C3/C4 of different markets")
        return
    check_record(src["terms"], "yapbet.challenge-terms/1", "$.sources.terms")
    it = src["outcome_entry"]
    check_logitem(it, "$.sources.outcome_entry")
    e, p = it["entry"], it["payload"]
    if e["type"] != "CHALLENGE_OUTCOME_PROPOSED" or p is None:
        raise VErr("E_CONTEXT_MISMATCH", "the deciding entry must be CHALLENGE_OUTCOME_PROPOSED (M1.3)")
    if payload_hash(p).hex() != e["payload_hash"]:
        raise VErr("E_HASH_MISMATCH", "outcome entry payload")
    if p["challenge_id"] != src["terms"]["challenge_id"] or e["community_id"] != src["terms"]["community_id"]:
        raise VErr("E_CONTEXT_MISMATCH", "outcome entry of another challenge")
    if rhash(src["terms"]) != a or rhash(e) != b:
        raise VErr("E_HASH_MISMATCH", "sources do not hash to the inputs")


def op_verify_settlement_commitment(inp):
    """input_commitment of a settlement row: MARKET H(settlement-input, C3 || C4), CHALLENGE
    H(challenge-settlement-input, terms_hash || entry_hash); each input exactly 32 raw bytes, in this order."""
    kind = inp["kind"]
    if kind not in SCM_TAG:
        raise VErr("E_BAD_VALUE", "$.kind")
    a = _scm_hex(inp["first_hash"], "$.first_hash")
    b = _scm_hex(inp["second_hash"], "$.second_hash")
    claimed = _scm_hex(inp["commitment"], "$.commitment")
    if inp.get("sources") is not None:
        _scm_sources(kind, a, b, inp["sources"])
    got = th(SCM_TAG[kind], a + b)
    if got != claimed:
        raise VErr("E_HASH_MISMATCH", f"{kind} input_commitment")
    return {"commitment": got.hex()}


OPS = {
    "canonicalize": op_canonicalize, "tagged_hash": op_tagged_hash, "record_hash": op_record_hash,
    "derive_ids": op_derive_ids, "key_id": op_key_id, "signed_bytes": op_signed_bytes,
    "verify_receipt": op_verify_receipt, "verify_log": op_verify_log, "compare_heads": op_compare_heads,
    "merkle_root": op_merkle_root, "verify_inclusion": op_verify_inclusion,
    "verify_settlement": op_verify_settlement, "verify_key_chain": op_verify_key_chain,
    "verify_key_set": op_verify_key_set, "verify_export": op_verify_export,
    "parse_address": op_parse_address, "verify_padded_tree": op_verify_padded_tree,
    "encode_anchor_memo": op_encode_anchor_memo, "decode_anchor_memo": op_decode_anchor_memo,
    "verify_anchor": op_verify_anchor, "compare_anchors": op_compare_anchors, "scan_anchors": op_scan_anchors,
    "verify_reserve_report": op_verify_reserve_report, "verify_balance_statement": op_verify_balance_statement,
    "verify_account_receipt": op_verify_account_receipt, "verify_addresses": op_verify_addresses,
    "verify_settlement_commitment": op_verify_settlement_commitment,
}
NO_TRUST = {"canonicalize", "tagged_hash", "record_hash", "derive_ids", "key_id", "signed_bytes", "merkle_root",
            "verify_inclusion", "verify_settlement", "parse_address", "verify_padded_tree", "encode_anchor_memo",
            "decode_anchor_memo", "scan_anchors", "verify_settlement_commitment"}


def run_case(case, ctx):
    inp = copy.deepcopy(case["input"])
    if "trust" not in inp and ctx.get("trust") is not None and case["op"] not in NO_TRUST:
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
    return {"schema": "yapbet.policy/1", "community_id": community, "policy_version": "1",
            "min_stake": "1000000", "stake_cap": "250000000", "dispute_window_seconds": "172800", "resolver_may_predict": False,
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
            "min_stake": "1000000", "stake_cap": "250000000", "dispute_window_seconds": "172800",
            "policy_version": "1", "opened_at": T("2027-01-05 08:00:00"), "salt": salt("rules/M1")}


def rules_m2():
    return {"schema": "yapbet.rules/1", "community_id": COMMUNITY, "market_id": M2, "rules_version": "1",
            "creator": CM["C"], "question": "Выпадет ли в субботу снег в городе?",
            "yes_means": "Городская метеостанция сообщает снег (любое количество) в субботу, 9 января 2027 г.",
            "source": "Архив погоды городской метеостанции.", "language": "ru",
            "close_at": T("2027-01-09 07:00:00"), "resolve_by": T("2027-01-10 12:00:00"), "resolver": CM["C"],
            "reviewer": None, "ambiguity_rule": "RESOLVER_DECIDES", "visibility": "NAMES_HIDDEN", "subject": None,
            "subject_consented_at": None, "resolver_may_predict": False, "subject_may_predict": False,
            "min_stake": "1000000", "stake_cap": "250000000", "dispute_window_seconds": "172800",
            "policy_version": "1", "opened_at": T("2027-01-06 07:00:00"), "salt": salt("rules/M2")}


YAP = 1_000_000   # yip per YAP; every amount in a record is in yip


def leaf(market, rules_hash, vis, seq, kind, participant, side, stake, prob, at, community=COMMUNITY):
    """Prediction leaf; `stake` is given in whole YAP for readability and stored in yip."""
    return {"schema": "yapbet.prediction-leaf/1", "community_id": community, "market_id": market,
            "seq": None if vis == "NAMES_HIDDEN" else str(seq), "kind": kind, "visibility": vis,
            "participant": participant, "side": side, "stake": None if stake is None else str(stake * YAP),
            "probability": None if prob is None else str(prob),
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


def pad_salt(tree: str, scope: str) -> bytes:
    """Padding salt of one padded tree (section 7.1). TEST-ONLY derivation; production: 32 random bytes."""
    return bytes.fromhex(salt(f"pad/{tree}/{scope}"))


def make_checkpoint(rules, leaves, closed_at):
    """C3. Totals inline for OPEN markets; for NAMES_HIDDEN only a salted commitment (PRV-A8) and a padded tree."""
    tot = {"leaf_count": str(len(leaves)),
           "total_yes": str(sum(int(x["stake"]) for x in leaves if x["side"] == "YES")),
           "total_no": str(sum(int(x["stake"]) for x in leaves if x["side"] == "NO"))}
    if rules["visibility"] == "OPEN":
        ds = [rhash(x) for x in sorted(leaves, key=lambda x: int(x["seq"]))]
    else:
        ds = padded_items([rhash(x) for x in leaves], pad_salt("PREDICTION_SET", rules["market_id"]))
    cp = {"schema": "yapbet.prediction-set/1", "community_id": rules["community_id"], "market_id": rules["market_id"],
          "visibility": rules["visibility"], "rules_hash": rhash(rules).hex(), "closed_at": closed_at,
          "root": mth(ds).hex(), "tree_size": str(len(ds))}
    if rules["visibility"] == "OPEN":
        return {**cp, **tot, "totals_commitment": None}
    opening = {"schema": "yapbet.set-totals/1", "community_id": rules["community_id"],
               "market_id": rules["market_id"], **tot, "salt": salt(f"set-totals/{rules['market_id']}")}
    return {**cp, "leaf_count": None, "total_yes": None, "total_no": None, "totals_commitment": rhash(opening).hex()}


def make_settlement(rules, cp, res, leaves, at, salt_label):
    """C5 and the full payout lines (lines go into the log only for OPEN markets)."""
    summ, lines = settle(leaves, res["outcome"], res["event_time"])
    mid, cid, vis = rules["market_id"], rules["community_id"], rules["visibility"]
    lines = [{"schema": "yapbet.payout-line/1", "community_id": cid, "market_id": mid, "visibility": vis,
              **ln, "salt": salt(f"line/{salt_label}/{ln['participant']}")} for ln in lines]
    if vis == "NAMES_HIDDEN":   # D46: no first_seq; lines in hash order; padded output tree
        lines = sorted(({**ln, "first_seq": None} for ln in lines), key=rhash)
        ds = padded_items([rhash(x) for x in lines], pad_salt("PAYOUT_LINES", mid))
    else:
        ds = [rhash(x) for x in lines]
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
    st.update(output_root=mth(ds).hex(), output_tree_size=str(len(ds)), settled_at=at)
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


def build_log_x(votes_x):
    """Payload-shape coverage log of community X (formats only; not a consistent market story)."""
    cx = Log(COMMUNITY_X)
    ax, bx, mx = cmid(COMMUNITY_X, USERS["A"]), cmid(COMMUNITY_X, USERS["B"]), U("f201")
    cx.append("COMMUNITY_CREATED", {"owner": ax, "operator_id": OPERATOR_ID, "key_id": KA.kid,
                                    "policy": policy(COMMUNITY_X)}, T("2027-01-04 09:00:00"))
    cx.append("MEMBER_JOINED", {"member": ax, "role": "OWNER", "invitation_id": None},
              T("2027-01-04 09:00:01"))
    cx.append("INVITATION_CREATED", {"invitation_id": U("1a02"), "created_by": ax, "expires_at": T("2027-01-11 09:05:00"),
                                     "max_uses": "1"}, T("2027-01-04 09:05:00"))
    cx.append("MEMBER_JOINED", {"member": bx, "role": "MEMBER", "invitation_id": U("1a02")},
              T("2027-01-04 09:30:00"))
    cx.append("CHALLENGE_CREATED", {"challenge_id": U("ca02"), "terms_hash": sha(b"TEST terms").hex(),
                                    "proposer": ax, "opponent": bx, "arbiter": None, "proposer_side": "YES",
                                    "a": "60000000", "c": "40000000", "accept_deadline": T("2027-01-05 12:00:00"),
                                    "close_at": T("2027-01-08 12:00:00")}, T("2027-01-04 10:00:00"))
    cx.append("CHALLENGE_ACCEPTED", {"challenge_id": U("ca02"), "accepted": "20000000", "matched": "30000000",
                                     "released": "30000000"},
              T("2027-01-04 11:00:00"))
    cx.append("DISPUTE_OPENED", {"market_id": mx, "dispute_id": U("d201"), "claimant": pmid(mx, USERS["C"]),
                                 "claim_hash": sha(b"TEST claim").hex()}, T("2027-01-06 10:00:00"))
    cx.append("DISPUTE_DECIDED", {"market_id": mx, "dispute_id": U("d201"), "decided_by": "VOTE", "decider": None,
                                  "decision": "INVALID", "outcome": "INVALID", "event_time": None, "votes": [],
                                  "tally": {"yes": "1", "no": "1", "invalid": "0"},
                                  "votes_root": mth([rhash(v) for v in votes_x]).hex(), "reason_hash": None},
              T("2027-01-08 10:00:00"))
    cx.append("MODERATION_ACTION", {"case_id": U("ab01"), "target_type": "COMMENT", "target_id": U("cc01"),
                                    "action": "HIDE", "reason_code": "HARASSMENT"}, T("2027-01-08 11:00:00"))
    cx.append("OPERATOR_NOTICE", {"notice_id": U("ee01"), "kind": "SETTLEMENT_FROZEN", "valid_through": None,
                                  "reference_hash": None, "detail_hash": sha(b"TEST notice text").hex()},
              T("2027-01-09 08:00:00"))
    cx.append("OPERATOR_NOTICE", {"notice_id": U("ee02"), "kind": "RESTORE_FROM_BACKUP", "valid_through": cx.pos(8),
                                  "reference_hash": None, "detail_hash": sha(b"TEST restore notice").hex()},
              T("2027-01-09 09:00:00"))
    cx.append("BALANCE_CORRECTED", {"correction_id": U("cc02"), "member": bx, "amount": "5000000",
                                    "reason_hash": sha(b"TEST correction reason").hex(), "ref": cx.pos(5)},
              T("2027-01-09 10:00:00"))
    cx.append("OPERATOR_NOTICE", {"notice_id": U("ee03"), "kind": "RESERVE_MISMATCH", "valid_through": None,
                                  "reference_hash": None, "detail_hash": sha(b"TEST reserve notice").hex()},
              T("2027-01-09 11:00:00"))
    return cx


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
                                     "invitation_id": None if k == "A" else U("1a01")},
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
    w["cx"] = build_log_x(w["votes_x"])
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
                                    ("YAPBET/v1/prediction-leaf", "7b7d"),
                                    ("YAPBET/v1/anchor-key", COMMUNITY.replace("-", "")),
                                    ("YAPBET/v1/dummy-leaf", salt("pad/example") + "00000000"),
                                    # M1.3 definitions (canonical formats §5.6a, §5.8a): settlement input commitments
                                    ("YAPBET/v1/settlement-input",
                                     th("YAPBET/v1/prediction-set", b"C3").hex() + th("YAPBET/v1/resolution", b"C4").hex()),
                                    ("YAPBET/v1/challenge-settlement-input",
                                     th("YAPBET/v1/challenge-terms", b"T").hex() + th("YAPBET/v1/log-entry", b"P").hex())],
                                   1):
        c.append(case(f"HSH-{i:02d}", f"tagged hash with tag {tag}", "tagged_hash", {"tag": tag, "msg_hex": msg},
                      hash=th(tag, bytes.fromhex(msg)).hex()))
    for k, uid in USERS.items():
        c.append(case(f"ID-{k}", f"cmid/pmid of TEST member {k}", "derive_ids",
                      {"k_member_hex_TEST_ONLY": TEST_K_MEMBER.hex(), "community_id": COMMUNITY, "market_id": M2,
                       "user_id": uid}, cmid=CM[k], pmid=PM2[k]))
    c.append(case("ID-X", "same user, other community: unlinkable cmid", "derive_ids",
                  {"k_member_hex_TEST_ONLY": TEST_K_MEMBER.hex(), "community_id": COMMUNITY_X, "market_id": M1,
                   "user_id": USERS["A"]}, cmid=cmid(COMMUNITY_X, USERS["A"]), pmid=pmid(M1, USERS["A"])))
    yc = "tyap1qha33jze8zn2zkvpl5s0wstgsmmrpph5q3z9hzefffn4kze0m5cwqqfyptu"
    c.append(case("ADDR-01", "YapChain address vector (YapChain test-vectors/address.json, decode/canonical)",
                  "parse_address", {"address": yc},
                  account_id="bf63190b2714d42b303fa41ee82d10dec610de80888b7165294ceb6165fba61c"))
    for k in ("ANCHOR", "HOT", "A"):
        c.append(case(f"ADDR-{k}", f"TEST-ONLY wallet address {k}", "parse_address", {"address": WALLET[k]},
                      account_id=address_account_id(WALLET[k]).hex()))
    aid = bytes.fromhex("bf63190b2714d42b303fa41ee82d10dec610de80888b7165294ceb6165fba61c")
    for cid, name, a in (("ADDR-N01", "upper-case address (valid Bech32m, not canonical)", yc.upper()),
                         ("ADDR-N02", "mainnet HRP on the testnet", address_of(aid, "yap")),
                         ("ADDR-N03", "Bech32 checksum constant 1 instead of Bech32m", bech32_variant("tyap", aid, 1)),
                         ("ADDR-N04", "one character changed (checksum fails)", yc[:20] + ("q" if yc[20] != "q" else "p")
                          + yc[21:])):
        c.append(case(cid, name, "parse_address", {"address": a}, "E_BAD_VALUE"))
    rh = sha(b"example").hex()
    c.append(case("SIG-01", "signed bytes layout", "signed_bytes", {"key_id": KA.kid, "record_hash": rh},
                  signed_bytes_hex=signed_bytes(KA.kid, bytes.fromhex(rh)).hex()))
    return vfile("encoding", "Restricted JCS profile, tagged hashing, member and account identifiers, YapChain "
                             "addresses, signature input.", c)


def challenge_terms_ca01():
    """Challenge terms of TEST challenge ca01 (REC-07; settlement-commitment source)."""
    return {"schema": "yapbet.challenge-terms/1", "community_id": COMMUNITY, "challenge_id": U("ca01"),
             "terms_version": "1", "proposer": CM["A"], "opponent": CM["B"], "arbiter": CM["C"],
             "claim": "I will finish the 10 km run under 50 minutes on Sunday.",
             "yes_means": "Official chip time below 50:00.", "source": "Race results page.", "language": "en",
             "proposer_side": "YES", "a": "60000000", "c": "40000000", "accept_deadline": T("2027-01-07 12:00:00"),
             "close_at": T("2027-01-10 08:00:00"), "dispute_window_seconds": "172800", "policy_version": "1",
             "created_at": T("2027-01-06 12:30:00"), "salt": salt("terms/ca01")}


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
    terms = challenge_terms_ca01()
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
               "total_yes": str(60 * YAP), "total_no": str(60 * YAP), "salt": salt(f"set-totals/{M2}")}),
             ("REC-17", "audit-log head record (signed like a community head, different tag)",
              {"schema": "yapbet.audit-head/1", "operator_id": OPERATOR_ID, "seq": "1042",
               "entry_hash": sha(b"TEST audit entry").hex(), "signed_at": T("2027-01-12 00:05:00")}),
             ("REC-18", "Open payout line (M1, member A) with visibility and first_seq", w["lines1"][0])]
    anc, leaves = make_anchor(w, PERIOD, None)
    rep_env, _ = make_report(PERIOD, balance_lines(PERIOD))
    docs += [("REC-19", "anchor leaf (community anchor key -> latest signed head)", leaves[0]),
             ("REC-20", "anchor record (signed by the log-signing key; the Burn is signed by the anchor address)",
              anc["record"]),
             ("REC-21", "reserve report record", rep_env["record"]),
             ("REC-22", "balance line (member A)", balance_lines(PERIOD)[0])]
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
    tx = text(w["r1"]).replace('"min_stake":"1000000"', '"min_stake":1000000')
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
    bad = {**policy(), "allowance": "1000"}
    c.append(case("REC-N10", "M0.5 policy with a points allowance (removed in M0.5.1)", "record_hash",
                  {"schema": "yapbet.policy/1", "record": bad}, "E_UNKNOWN_FIELD"))
    bad = {k: v for k, v in w["lines1"][0].items() if k != "visibility"}
    c.append(case("REC-N11", "payout line without visibility (M0.5 field set)", "record_hash",
                  {"schema": "yapbet.payout-line/1", "record": bad}, "E_MISSING_FIELD"))
    bad = copy.deepcopy(w["r1"])
    bad["schema"] = "yapbet.rules/2"
    c.append(case("REC-N08", "unsupported schema version", "record_hash",
                  {"schema": "yapbet.rules/1", "record": bad}, "E_SCHEMA_MISMATCH"))
    return vfile("records", "Record hashes (commitments C1, C1', C3, C4, C5, evidence, terms, policy, log header, "
                            "anchor, reserve report, balance line).", c)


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
    tx = text(base).replace('"stake":"100000000"', '"stake":100000000')
    c.append(case("RCP-N09", "integer encoded as JSON number", "verify_receipt",
                  {"envelope_text": tx, "expect": exp}, "E_JSON_NUMBER"))
    tx = text(base).replace('"stake":"100000000"', '"stake":"100000000","stake":"100000000"')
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
    cx = w["cx"]
    c.append(case("LOG-05", "payload-shape coverage (community X): challenge, names-hidden dispute with pseudonymous "
                            "claimant and vote tally, moderation, balance correction, operator notices", "verify_log",
                  {"community_id": COMMUNITY_X, "start": g, "entries": cx.items,
                   "heads": [cx.head(KA, len(cx.items) - 1, T("2027-01-09 11:00:00.500000"))]},
                  verified_to=str(len(cx.items) - 1), last_entry_hash=cx.hashes[-1]))
    tx = text(items).replace('"stake":"100000000"', '"stake":100000000', 1)
    c.append(case("LOG-N16", "integer encoded as JSON number in a payload", "verify_log",
                  {"community_id": COMMUNITY, "start": g, "entries_text": tx, "heads": hl}, "E_JSON_NUMBER"))
    # M1.5 publication corrections: a staff invitation revocation is a MODERATION_ACTION with target INVITATION
    # (target_id = the invitation id, action REMOVE); a segment continuing community X from its signed last head, so
    # every earlier vector (and the hash of every existing entry) is unchanged
    n = len(cx.items)
    ext = Log(COMMUNITY_X)
    ext.items, ext.hashes = copy.deepcopy(cx.items), list(cx.hashes)
    ext.append("MODERATION_ACTION", {"case_id": U("ab02"), "target_type": "INVITATION", "target_id": U("1a02"),
                                     "action": "REMOVE", "reason_code": "STAFF_REVOCATION"}, T("2027-01-09 12:00:00"))
    seg = {"index": str(n), "prev_hash": cx.hashes[-1]}
    c.append(case("LOG-06", "staff invitation revocation: MODERATION_ACTION with target_type INVITATION, appended to "
                            "community X after its signed head", "verify_log",
                  {"community_id": COMMUNITY_X, "start": seg, "entries": ext.items[n:],
                   "heads": [ext.head(KA, n, T("2027-01-09 12:00:00.500000"))]},
                  verified_to=str(n), last_entry_hash=ext.hashes[-1]))
    bad_ext = Log(COMMUNITY_X)
    bad_ext.items, bad_ext.hashes = copy.deepcopy(cx.items), list(cx.hashes)
    bad_ext.append("MODERATION_ACTION", {"case_id": U("ab02"), "target_type": "INVITE", "target_id": U("1a02"),
                                         "action": "REMOVE", "reason_code": "STAFF_REVOCATION"},
                   T("2027-01-09 12:00:00"))
    c.append(case("LOG-N17", "MODERATION_ACTION target_type outside the enum (re-hashed, so only the value is "
                             "wrong)", "verify_log",
                  {"community_id": COMMUNITY_X, "start": seg, "entries": bad_ext.items[n:], "heads": []},
                  "E_BAD_VALUE"))
    # M1.8 (D117): a staff community closure is a MODERATION_ACTION with target COMMUNITY (target_id = the community
    # id, action REMOVE, reason_code STAFF_CLOSURE); the same continuation of community X, nothing existing changes
    ext2 = Log(COMMUNITY_X)
    ext2.items, ext2.hashes = copy.deepcopy(cx.items), list(cx.hashes)
    ext2.append("MODERATION_ACTION", {"case_id": U("ab03"), "target_type": "COMMUNITY", "target_id": COMMUNITY_X,
                                      "action": "REMOVE", "reason_code": "STAFF_CLOSURE"}, T("2027-01-09 12:00:00"))
    c.append(case("LOG-07", "staff community closure: MODERATION_ACTION with target_type COMMUNITY, appended to "
                            "community X after its signed head", "verify_log",
                  {"community_id": COMMUNITY_X, "start": seg, "entries": ext2.items[n:],
                   "heads": [ext2.head(KA, n, T("2027-01-09 12:00:00.500000"))]},
                  verified_to=str(n), last_entry_hash=ext2.hashes[-1]))
    bad2 = Log(COMMUNITY_X)
    bad2.items, bad2.hashes = copy.deepcopy(cx.items), list(cx.hashes)
    bad2.append("MODERATION_ACTION", {"case_id": U("ab03"), "target_type": "community", "target_id": COMMUNITY_X,
                                      "action": "REMOVE", "reason_code": "STAFF_CLOSURE"}, T("2027-01-09 12:00:00"))
    c.append(case("LOG-N18", "MODERATION_ACTION target_type COMMUNITY in lower case (re-hashed, so only the value "
                             "is wrong)", "verify_log",
                  {"community_id": COMMUNITY_X, "start": seg, "entries": bad2.items[n:], "heads": []},
                  "E_BAD_VALUE"))
    return vfile("log", "Community log with signed heads (C6), a key rotation and negative cases.", c,
                 {"trust": trust, "community_id": COMMUNITY})


M5 = U("f105")


def open_m5():
    """Open market M5 (generic RFC 9162 trees): five leaves with seq 1..5, item index = seq - 1."""
    h5 = sha(b"TEST-ONLY rules M5 placeholder").hex()
    spec = [("A", "YES", 10, 60), ("B", "NO", 20, None), ("C", "YES", 5, 70), ("D", "NO", 15, 35), ("A", "YES", 3, None)]
    return [leaf(M5, h5, "OPEN", i, "PREDICTION", CM[k], side, st, pr, T(f"2027-01-0{3 + i} 12:00:00"))
            for i, (k, side, st, pr) in enumerate(spec, 1)]


def gen_merkle(w):
    c = []
    m5 = open_m5()
    for n in (0, 1, 2, 3, 5):
        items = m5[:n]
        r = op_merkle_root({"items": items})
        c.append(case(f"MRK-{n}", f"Open prediction set of {n} leaves", "merkle_root", {"items": items}, **r))
        ds = [rhash(x) for x in items]
        for i in range(n):
            pr = {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY,
                  "market_id": M5, "leaf_index": str(i), "tree_size": str(n),
                  "path": [p.hex() for p in mpath(i, ds)], "item": items[i]}
            c.append(case(f"MRK-{n}-{i}", f"inclusion of leaf {i} in a tree of {n}", "verify_inclusion",
                          {"proof": pr, "root": r["root"], "expect": {"tree": "PREDICTION_SET",
                                                                      "community_id": COMMUNITY, "market_id": M5,
                                                                      "tree_size": str(n), "visibility": "OPEN"}},
                          item_hash=ds[i].hex()))
    ds = [rhash(x) for x in m5]
    root = mth(ds).hex()
    good = {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY,
            "market_id": M5, "leaf_index": "3", "tree_size": "5", "path": [p.hex() for p in mpath(3, ds)],
            "item": m5[3]}
    exp = {"tree": "PREDICTION_SET", "community_id": COMMUNITY, "market_id": M5, "tree_size": "5",
           "visibility": "OPEN"}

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
    neg("MRK-N05", "leaf index differs from seq - 1", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(good)
    b["tree_size"] = "4"
    neg("MRK-N06", "tree size differs from the committed leaf_count", b, "E_MERKLE_PROOF_INVALID")
    neg("MRK-N07", "proof checked against another market's root (C3 of M1)", good, "E_MERKLE_PROOF_INVALID",
        root=w["cp1"]["root"])
    neg("MRK-N08", "proof for market M5 used as a proof for market M1", good, "E_CONTEXT_MISMATCH",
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
                                                      "market_id": v["market_id"], "tree_size": str(len(vs)),
                                                      "visibility": None}},
                      item_hash=vds[i].hex()))
    b = copy.deepcopy(good)
    b["tree"] = "PAYOUT_LINES"
    neg("MRK-N10", "prediction leaf presented as a payout line", b, "E_SCHEMA_MISMATCH")
    return vfile("merkle", "RFC 9162 Merkle trees over Open prediction-set leaves (C3): roots for 0, 1, 2, 3 and 5 "
                           "leaves, inclusion proofs for every leaf, vote proofs, negative proofs.", c)


def gen_settlement(w):
    c = []
    sp = w["sp1"]
    base = {"rules": w["r1"], "leaves": w["m1"], "checkpoint": w["cp1"], "resolution": sp["resolution"],
            "settlement": sp["settlement"], "lines": sp["lines"]}
    c.append(case("STL-01", "recompute the Open market M1 settlement (WINNER, residual 1 to the largest remainder)",
                  "verify_settlement", base, output_root=sp["settlement"]["output_root"], kind="WINNER"))
    b = copy.deepcopy(base)
    a0, c2 = int(b["lines"][0]["payout"]), int(b["lines"][2]["payout"])
    b["lines"][0].update(payout=str(a0 + 1), amount=str(a0 + 1), residual_share="1")
    b["lines"][2].update(payout=str(c2 - 1), amount=str(c2 - 1), residual_share="0")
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
    cpm.update(leaf_count="3", tree_size="3", total_no="0", root=mth([rhash(x) for x in mid]).hex())
    c.append(case("STL-N07", "omission of a middle prediction (seq 2) breaks seq contiguity", "verify_settlement",
                  {**base, "leaves": mid, "checkpoint": cpm}, "E_CHECKPOINT_MISMATCH"))
    ds = [rhash(x) for x in w["m1"]]
    pr = {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY, "market_id": M1,
          "leaf_index": "3", "tree_size": "4", "path": [p.hex() for p in mpath(3, ds)], "item": w["m1"][3]}
    c.append(case("STL-N05", "member C checks inclusion of their leaf against a set that omitted it",
                  "verify_inclusion", {"proof": pr, "root": cp["root"],
                                       "expect": {"tree": "PREDICTION_SET", "community_id": COMMUNITY,
                                                  "market_id": M1, "tree_size": cp["tree_size"],
                                                  "visibility": "OPEN"}}, "E_MERKLE_PROOF_INVALID"))
    # names-hidden (D46): each member checks only their own line, without first_seq, in a padded hash-sorted tree
    st2 = w["sp2"]["settlement"]
    exp2 = {"tree": "PAYOUT_LINES", "community_id": COMMUNITY, "market_id": M2,
            "tree_size": st2["output_tree_size"], "visibility": "NAMES_HIDDEN"}
    for n, ln in enumerate(w["lines2"]):
        who = [k for k, v in PM2.items() if v == ln["participant"]][0]
        pr = line_proof(w, ln)
        c.append(case(f"STL-1{n}", f"names-hidden M2: member {who} verifies their own payout line (payout "
                                   f"{ln['payout']}, no first_seq) at index {pr['leaf_index']} of the padded "
                                   f"tree of {pr['tree_size']}", "verify_inclusion",
                      {"proof": pr, "root": st2["output_root"], "expect": exp2}, item_hash=rhash(ln).hex()))
    b = copy.deepcopy(pr)
    b["item"]["payout"] = str(int(b["item"]["payout"]) + 5)
    c.append(case("STL-N06", "names-hidden payout line with a changed amount", "verify_inclusion",
                  {"proof": b, "root": st2["output_root"], "expect": exp2}, "E_MERKLE_PROOF_INVALID"))
    b = copy.deepcopy(pr)
    b["item"]["first_seq"] = "2"
    c.append(case("STL-N08", "names-hidden payout line carrying first_seq (D46)", "verify_inclusion",
                  {"proof": b, "root": st2["output_root"], "expect": exp2}, "E_BAD_VALUE"))
    b = copy.deepcopy(pr)
    b["item"].update(visibility="OPEN", first_seq="2")
    c.append(case("STL-N09", "names-hidden market's line relabelled as an Open line", "verify_inclusion",
                  {"proof": b, "root": st2["output_root"], "expect": exp2}, "E_CONTEXT_MISMATCH"))
    real = sorted(rhash(x) for x in w["lines2"])
    i = real.index(rhash(pr["item"]))
    b = {**copy.deepcopy(pr), "leaf_index": str(i), "tree_size": str(len(real)),
         "path": [p.hex() for p in mpath(i, real)]}
    c.append(case("STL-N10", "names-hidden output tree without padding (tree_size = number of lines)",
                  "verify_inclusion", {"proof": b, "root": mth(real).hex(), "expect": {**exp2, "tree_size": None}},
                  "E_PADDING_INVALID"))
    return vfile("settlement", "Settlement records (C4, C5) and payout lines: full recomputation for an Open "
                               "market; own-line inclusion in the padded, hash-sorted output tree of a "
                               "names-hidden market.", c)


def challenge_outcome_entry():
    """A CHALLENGE_OUTCOME_PROPOSED log item of challenge ca01 (section 5.8a). TEST-ONLY standalone entry: index and
    prev_hash are illustrative (the community log of the other vectors has no challenge ca01)."""
    t = challenge_terms_ca01()
    p = {"challenge_id": t["challenge_id"], "proposer": t["proposer"], "outcome": "YES",
         "event_time": T("2027-01-10 07:41:12"), "evidence_hashes": [sha(b"TEST chip-time screenshot").hex()],
         "window_ends_at": T("2027-01-12 09:00:00")}
    e = {"schema": "yapbet.log-entry/1", "community_id": t["community_id"], "index": "41",
         "prev_hash": th("YAPBET/v1/log-entry", b"TEST entry 40").hex(), "type": "CHALLENGE_OUTCOME_PROPOSED",
         "logged_at": T("2027-01-10 09:00:00"), "payload_hash": payload_hash(p).hex()}
    return {"entry": e, "payload": p}


def gen_settlement_commitments(w):
    """Settlement row input commitments (sections 5.6a, 5.8a): positives from the C3/C4 records of M1 (REC-08,
    REC-09) and M2 (REC-14), the challenge terms REC-07 and a CHALLENGE_OUTCOME_PROPOSED entry; negatives for
    order, tagging, domain separation, input length and hex form, and a different input."""
    c = []
    op = "verify_settlement_commitment"
    mk = "YAPBET/v1/settlement-input"
    ch = "YAPBET/v1/challenge-settlement-input"

    def inp(kind, a, b, commitment, sources=None):
        d = {"kind": kind, "first_hash": a.hex() if isinstance(a, bytes) else a,
             "second_hash": b.hex() if isinstance(b, bytes) else b,
             "commitment": commitment.hex() if isinstance(commitment, bytes) else commitment}
        if sources is not None:
            d["sources"] = sources
        return d

    def pos(cid, name, kind, a, b, sources):
        cm = th(mk if kind == "MARKET" else ch, a + b)
        c.append(case(cid, name, op, inp(kind, a, b, cm, sources), commitment=cm.hex()))

    def neg(cid, name, kind, a, b, commitment, code):
        c.append(case(cid, name, op, inp(kind, a, b, commitment), code))

    c3, c4 = w["cp1"], w["sp1"]["resolution"]
    h3, h4 = rhash(c3), rhash(c4)
    pos("SCM-01", "market M1 (Open): H(settlement-input, C3 || C4) with C3 = REC-08, C4 = REC-09", "MARKET", h3, h4,
        {"checkpoint": c3, "resolution": c4})
    pos("SCM-02", "market M2 (names hidden): H(settlement-input, C3 || C4) with C3 = REC-14 and its C4", "MARKET",
        rhash(w["cp2"]), rhash(w["sp2"]["resolution"]),
        {"checkpoint": w["cp2"], "resolution": w["sp2"]["resolution"]})
    terms, item = challenge_terms_ca01(), challenge_outcome_entry()
    ht, he = rhash(terms), rhash(item["entry"])
    pos("SCM-03", "challenge ca01: H(challenge-settlement-input, terms_hash || entry_hash) with terms = REC-07 and "
                  "the CHALLENGE_OUTCOME_PROPOSED entry", "CHALLENGE", ht, he, {"terms": terms, "outcome_entry": item})
    pos("SCM-04", "the same inputs without sources: the commitment alone is checkable from the two hashes",
        "CHALLENGE", ht, he, None)
    cm_m, cm_c = th(mk, h3 + h4), th(ch, ht + he)
    neg("SCM-N01", "market: inputs swapped (commitment over C4 || C3)", "MARKET", h3, h4, th(mk, h4 + h3),
        "E_HASH_MISMATCH")
    neg("SCM-N02", "market: inputs given in swapped order against the correct commitment", "MARKET", h4, h3, cm_m,
        "E_HASH_MISMATCH")
    neg("SCM-N03", "challenge: inputs swapped (commitment over entry_hash || terms_hash)", "CHALLENGE", ht, he,
        th(ch, he + ht), "E_HASH_MISMATCH")
    neg("SCM-N04", "market: untagged SHA-256(C3 || C4) (the pre-M1.3 draft form)", "MARKET", h3, h4, sha(h3 + h4),
        "E_HASH_MISMATCH")
    neg("SCM-N05", "challenge: untagged SHA-256(terms_hash || entry_hash) (Stream F's draft form)", "CHALLENGE", ht,
        he, sha(ht + he), "E_HASH_MISMATCH")
    neg("SCM-N06", "market: tag bytes without the length prefix, SHA-256(tag || C3 || C4)", "MARKET", h3, h4,
        sha(mk.encode("ascii") + h3 + h4), "E_HASH_MISMATCH")
    neg("SCM-N07", "domain separation: challenge commitment built with the market tag", "CHALLENGE", ht, he,
        th(mk, ht + he), "E_HASH_MISMATCH")
    neg("SCM-N08", "domain separation: market commitment built with the challenge tag", "MARKET", h3, h4,
        th(ch, h3 + h4), "E_HASH_MISMATCH")
    neg("SCM-N09", "domain separation: a valid market commitment presented as a challenge's", "CHALLENGE", h3, h4,
        cm_m, "E_HASH_MISMATCH")
    neg("SCM-N10", "market: checkpoint_hash of 31 bytes", "MARKET", h3[:31], h4, th(mk, h3[:31] + h4),
        "E_BAD_VALUE")
    neg("SCM-N11", "market: resolution_hash of 33 bytes", "MARKET", h3, h4 + b"\x00", th(mk, h3 + h4 + b"\x00"),
        "E_BAD_VALUE")
    neg("SCM-N12", "challenge: entry_hash of 31 bytes", "CHALLENGE", ht, he[:31], th(ch, ht + he[:31]),
        "E_BAD_VALUE")
    neg("SCM-N13", "challenge: terms_hash of 33 bytes", "CHALLENGE", ht + b"\x00", he, th(ch, ht + b"\x00" + he),
        "E_BAD_VALUE")
    neg("SCM-N14", "market: upper-case hex checkpoint_hash", "MARKET", h3.hex().upper(), h4, cm_m, "E_BAD_VALUE")
    neg("SCM-N15", "challenge: non-hex character in entry_hash", "CHALLENGE", ht, "g" + he.hex()[1:], cm_c,
        "E_BAD_VALUE")
    neg("SCM-N16", "market: upper-case hex commitment", "MARKET", h3, h4, cm_m.hex().upper(), "E_BAD_VALUE")
    neg("SCM-N17", "unknown kind POOL", "POOL", h3, h4, cm_m, "E_BAD_VALUE")
    other = {**c4, "outcome": "NO"}
    neg("SCM-N18", "market: commitment computed over a different resolution hash (C4 with outcome NO)", "MARKET",
        h3, h4, th(mk, h3 + rhash(other)), "E_HASH_MISMATCH")
    acc = {"challenge_id": terms["challenge_id"], "accepted": "40000000", "matched": "60000000", "released": "0"}
    wrong = {"entry": {**item["entry"], "index": "40", "type": "CHALLENGE_ACCEPTED",
                       "logged_at": T("2027-01-07 10:00:00"), "payload_hash": payload_hash(acc).hex()},
             "payload": acc}
    hw = rhash(wrong["entry"])
    neg("SCM-N19", "challenge: commitment computed over a different entry hash (the challenge's CHALLENGE_ACCEPTED "
                   "entry)", "CHALLENGE", ht, he, th(ch, ht + hw), "E_HASH_MISMATCH")
    b = inp("MARKET", h3, rhash(other), th(mk, h3 + rhash(other)), {"checkpoint": c3, "resolution": c4})
    c.append(case("SCM-N20", "market: consistent commitment over a different resolution hash, but the C4 source "
                             "does not hash to it", op, b, "E_HASH_MISMATCH"))
    c.append(case("SCM-N21", "challenge: the named deciding entry is CHALLENGE_ACCEPTED, not "
                             "CHALLENGE_OUTCOME_PROPOSED", op,
                  inp("CHALLENGE", ht, hw, th(ch, ht + hw), {"terms": terms, "outcome_entry": wrong}),
                  "E_CONTEXT_MISMATCH"))
    return vfile("settlement-commitments", "Settlement row input commitments (canonical formats sections 5.6a, "
                                           "5.8a): market H(settlement-input, checkpoint_hash || resolution_hash), "
                                           "challenge H(challenge-settlement-input, terms_hash || entry_hash).", c)


def line_proof(w, ln):
    """Inclusion proof of one names-hidden M2 payout line in the padded output tree."""
    ds = padded_items([rhash(x) for x in w["lines2"]], pad_salt("PAYOUT_LINES", M2))
    i = ds.index(rhash(ln))
    return {"schema": "yapbet.inclusion-proof/1", "tree": "PAYOUT_LINES", "community_id": COMMUNITY,
            "market_id": M2, "leaf_index": str(i), "tree_size": str(len(ds)),
            "path": [p.hex() for p in mpath(i, ds)], "item": ln}


def leaf_proof(w, lf):
    """Inclusion proof of one names-hidden M2 prediction leaf in the padded prediction set."""
    ds = padded_items([rhash(x) for x in w["m2"]], pad_salt("PREDICTION_SET", M2))
    i = ds.index(rhash(lf))
    return {"schema": "yapbet.inclusion-proof/1", "tree": "PREDICTION_SET", "community_id": COMMUNITY,
            "market_id": M2, "leaf_index": str(i), "tree_size": str(len(ds)),
            "path": [p.hex() for p in mpath(i, ds)], "item": lf}


def gen_export(w):
    log, heads = w["log"], w["heads"]
    me = "A"
    rec_a = sorted((env for who, env in w["receipts"] if who == me),
                   key=lambda e: (e["record"]["issued_at"], e["record"]["receipt_id"]))
    proofs = [leaf_proof(w, env["record"]["leaf"]) for env in rec_a
              if env["record"]["leaf"]["visibility"] == "NAMES_HIDDEN"]
    proofs.append(line_proof(w, [ln for ln in w["lines2"] if ln["participant"] == PM2[me]][0]))
    proofs.sort(key=lambda p: (p["tree"], p["market_id"], int(p["leaf_index"])))
    hl = [heads[k] for k in sorted(heads)]
    bundle = {"schema": "yapbet.export/1", "community_id": COMMUNITY, "member": CM[me],
              "exported_at": max([it["entry"]["logged_at"] for it in log.items]
                                 + [h["record"]["signed_at"] for h in hl]
                                 + [e["record"]["issued_at"] for e in rec_a]),
              "key_set": keyset(T("2027-01-12 00:00:10"), KB, w["rot"]), "log": log.items, "heads": hl,
              "documents": sorted([policy(), w["r1"], w["r2"], w["ev1"], w["ev2"]], key=lambda d: rhash(d).hex()),
              "receipts": rec_a, "proofs": proofs}
    trust = {"root_key": ROOT_KEY, "rotations": []}
    c = [case("EXP-01", "export bundle of member A (Open + names-hidden market)", "verify_export",
              {"bundle": bundle}, verified_to="17", receipts=str(len(rec_a)), settlements_recomputed="1")]
    b = copy.deepcopy(bundle)
    b["receipts"].append([env for who, env in w["receipts"] if who == "B"][-1])
    b["exported_at"] = max(b["exported_at"], b["receipts"][-1]["record"]["issued_at"])
    c.append(case("EXP-N01", "export of member A contains a receipt of member B", "verify_export", {"bundle": b},
                  "E_CONTEXT_MISMATCH"))
    b = copy.deepcopy(bundle)
    drop = [p for p in b["proofs"] if p["tree"] == "PREDICTION_SET"][-1]
    b["proofs"] = [p for p in b["proofs"] if p is not drop]
    c.append(case("EXP-N02", "names-hidden receipt without the inclusion proof at close", "verify_export",
                  {"bundle": b}, "E_PROOF_MISSING"))
    b = copy.deepcopy(bundle)
    d = [x for x in b["documents"] if x["schema"] == "yapbet.rules/1" and x["market_id"] == M1][0]
    d["question"] = "Will the club's Saturday ride start before 07:00?"
    b["documents"].sort(key=lambda x: rhash(x).hex())
    c.append(case("EXP-N03", "rules document differs from the logged rules commitment", "verify_export",
                  {"bundle": b}, "E_HASH_MISMATCH"))
    b = copy.deepcopy(bundle)
    b["heads"] = b["heads"][:-1]
    c.append(case("EXP-N04", "last entries not covered by a signed head", "verify_export", {"bundle": b},
                  "E_HEAD_MISMATCH"))
    b = copy.deepcopy(bundle)
    other = line_proof(w, [ln for ln in w["lines2"] if ln["participant"] == PM2["D"]][0])
    b["proofs"] = sorted([p for p in b["proofs"] if p["tree"] != "PAYOUT_LINES"] + [other],
                         key=lambda p: (p["tree"], p["market_id"], int(p["leaf_index"])))
    c.append(case("EXP-N05", "export of member A contains another participant's payout line", "verify_export",
                  {"bundle": b}, "E_CONTEXT_MISMATCH"))
    b = copy.deepcopy(bundle)
    b["receipts"].reverse()
    c.append(case("EXP-N06", "receipts not in canonical order: exports must be deterministic (D46)", "verify_export",
                  {"bundle": b}, "E_NOT_CANONICAL"))
    b = copy.deepcopy(bundle)
    b["exported_at"] = T("2027-01-12 12:00:00")
    c.append(case("EXP-N07", "exported_at is the export time instead of the time of the covered state", "verify_export",
                  {"bundle": b}, "E_NOT_CANONICAL"))
    return vfile("export", "Member export bundle (section 9) verified end to end.", c, {"trust": trust})


# ----------------------------------------------------------------------------------------------------------
# YapChain-facing test data (TEST-ONLY wallet keys; transactions are observations as a node would report them)
# ----------------------------------------------------------------------------------------------------------
def wallet_address(label: str) -> str:
    """TEST-ONLY YapChain address: Ed25519 key from SHA-256("TEST-ONLY yapchain wallet " + label)."""
    k = Ed25519PrivateKey.from_private_bytes(sha(b"TEST-ONLY yapchain wallet " + label.encode()))
    return address_of(yap_account_id(k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)))


def bech32_variant(hrp: str, account_id: bytes, const: int) -> str:
    data = [0] + _convertbits(account_id, 8, 5, True)
    pm = _polymod(_hrp_expand(hrp) + data + [0] * 6) ^ const
    return hrp + "1" + "".join(B32M[x] for x in data + [(pm >> 5 * (5 - i)) & 31 for i in range(6)])


WALLET = {k: wallet_address(k) for k in ("ANCHOR", "HOT", "COLD", "A", "B", "STRANGER")}
USERS_E = U("e1")
ACCT = {k: acct(u) for k, u in {**USERS, "E": USERS_E}.items()}
COMMUNITY_Z = U("c0000003")


def day(d: str) -> int:
    return (datetime.strptime(d, "%Y-%m-%d") - datetime(1970, 1, 1)).days


PERIOD = day("2027-01-12")


def chain_tx(label, height, block_time, typ, sender, to, amount, fee, memo=b"", code="0", chain=CHAIN_ID):
    return {"chain_id": chain, "tx_id": sha(b"TEST-ONLY tx " + label.encode()).hex(), "height": str(height),
            "block_time": block_time, "code": code, "type": typ, "sender": sender, "to": to, "amount": str(amount),
            "fee": str(fee), "memo": memo.hex()}


def anchor_leaves(w, as_of):
    """Latest signed head of each community with signed_at < as_of, as anchor leaves sorted by anchor_key."""
    cx = w["cx"]
    hx = {len(cx.items) - 1: cx.head(KA, len(cx.items) - 1, T("2027-01-09 11:00:00.500000"))}
    out = []
    for cid, heads in ((COMMUNITY, w["heads"]), (COMMUNITY_X, hx)):
        best = max((h for h in heads.values() if h["record"]["signed_at"] < as_of),
                   key=lambda h: int(h["record"]["index"]))
        out.append({"schema": "yapbet.anchor-leaf/1", "anchor_key": anchor_key(cid).hex(),
                    "index": best["record"]["index"], "entry_hash": best["record"]["entry_hash"]})
    z = "40" if as_of <= period_end(str(PERIOD - 1)) else "41"
    out.append({"schema": "yapbet.anchor-leaf/1", "anchor_key": anchor_key(COMMUNITY_Z).hex(), "index": z,
                "entry_hash": sha(b"TEST-ONLY community Z head " + z.encode()).hex()})
    return sorted(out, key=lambda x: x["anchor_key"])


def make_anchor(w, period, prev, key=None, leaves=None, signed_at=None):
    as_of = period_end(str(period))
    leaves = leaves if leaves is not None else anchor_leaves(w, as_of)
    root = mth([rhash(x) for x in leaves])
    rec = {"schema": "yapbet.anchor/1", "operator_id": OPERATOR_ID, "chain_id": CHAIN_ID,
           "anchor_address": WALLET["ANCHOR"], "period": str(period), "as_of": as_of, "leaf_count": str(len(leaves)),
           "root": root.hex(), "memo": anchor_memo(period, root).hex(),
           "prev_anchor_hash": None if prev is None else rhash(prev["record"]).hex(),
           "signed_at": signed_at or as_of[:11] + "00:05:00.000000Z"}
    return (key or KB).envelope(rec), leaves


def anchor_tx(env, label="P", **kw):
    r = env["record"]
    args = dict(height=100000 + int(r["period"]) % 1000, block_time=r["as_of"][:11] + "00:05:01.250000Z",
                typ="BURN", sender=r["anchor_address"], to=None, amount=1, fee=1000, memo=bytes.fromhex(r["memo"]))
    args.update(kw)
    return chain_tx(f"anchor {label}", **args)


def anchor_proof(env, tx, leaves=None, community=None):
    if community is None:
        return {"schema": "yapbet.anchor-proof/1", "anchor": env, "tx_id": None if tx is None else tx["tx_id"],
                "leaf": None, "leaf_index": None, "path": []}
    ds = [rhash(x) for x in leaves]
    i = [k for k, x in enumerate(leaves) if x["anchor_key"] == anchor_key(community).hex()][0]
    return {"schema": "yapbet.anchor-proof/1", "anchor": env, "tx_id": None if tx is None else tx["tx_id"],
            "leaf": leaves[i], "leaf_index": str(i), "path": [p.hex() for p in mpath(i, ds)]}


def balance_lines(period):
    spec = {"A": (182461538, 0, 0), "B": (40000000, 10000000, 25000000), "C": (141538462, 0, 0),
            "D": (140000000, 5000000, 0), "E": (100000000, 0, 0)}
    return sorted(({"schema": "yapbet.balance-line/1", "operator_id": OPERATOR_ID, "period": str(period),
                    "account": ACCT[k], "available": str(a), "in_play": str(p), "pending_withdrawal": str(q),
                    "total": str(a + p + q), "salt": salt(f"balance/{period}/{k}")} for k, (a, p, q) in spec.items()),
                  key=rhash)


def make_report(period, lines, key=None):
    ds = padded_items([rhash(x) for x in lines], pad_salt("BALANCES", str(period)))
    S = lambda k: sum(int(x[k]) for x in lines)
    # members = sum of the lines' totals (+ YAP held for deleted accounts that released it; none here)
    liab = {"members": str(S("total")), "suspense": "2500000"}
    reserves = sorted([{"address": WALLET["HOT"], "role": "HOT", "balance": "300000000"},
                       {"address": WALLET["COLD"], "role": "COLD", "balance": "1000000000"}],
                      key=lambda r: r["address"])
    rt = sum(int(r["balance"]) for r in reserves)
    lt = sum(int(v) for v in liab.values())
    rec = {"schema": "yapbet.reserve-report/1", "operator_id": OPERATOR_ID, "chain_id": CHAIN_ID,
           "period": str(period), "height": "123400", "block_time": period_end(str(period))[:11] + "00:00:00.750000Z",
           "as_of": period_end(str(period))[:11] + "00:00:01.000000Z", "reserves": reserves,
           "reserve_total": str(rt), "liabilities": liab, "liabilities_total": str(lt), "operator_fees": "12000",
           "grant_budget": "600000000", "operator_equity": str(rt - lt - 12000 - 600000000),
           "balances_root": mth(ds).hex(), "balances_tree_size": str(len(ds)), "prev_report_hash": None,
           "signed_at": period_end(str(period))[:11] + "00:10:00.000000Z"}
    return (key or KB).envelope(rec), ds


def statement(env, lines, ds, who):
    ln = [x for x in lines if x["account"] == ACCT[who]][0]
    i = ds.index(rhash(ln))
    return {"schema": "yapbet.balance-statement/1", "report": env, "line": ln, "leaf_index": str(i),
            "tree_size": str(len(ds)), "path": [p.hex() for p in mpath(i, ds)]}


def gen_padding(w):
    """D46 padding: auditor recomputation of padded trees and member-side checks of padded proofs."""
    c = []
    m4 = U("f104")
    h4 = sha(b"TEST-ONLY rules M4 placeholder").hex()
    who = "ABCDABCDA"
    leaves = [leaf(m4, h4, "NAMES_HIDDEN", i, "PREDICTION", pmid(m4, USERS[who[i - 1]]), "YES" if i % 2 else "NO",
                   i, None, T(f"2027-01-1{i % 10} 08:00:00")) for i in range(1, 10)]
    ps = pad_salt("PREDICTION_SET", m4).hex()

    def ptree(items, tree="PREDICTION_SET", salt_hex=ps):
        ds = padded_items([rhash(x) for x in items], bytes.fromhex(salt_hex))
        return {"tree_size": str(len(ds)), "root": mth(ds).hex(), "item_hashes": [d.hex() for d in ds]}

    for n in (0, 1, 3, 5, 8, 9):
        r = ptree(leaves[:n])
        c.append(case(f"PAD-{n}", f"names-hidden prediction set of {n} real leaves padded to {r['tree_size']} and "
                                  f"sorted by item hash", "verify_padded_tree",
                      {"tree": "PREDICTION_SET", "items": leaves[:n], "pad_salt_hex_TEST_ONLY": ps,
                       "claimed": {"tree_size": r["tree_size"], "root": r["root"]}}, **r))
    lines2 = w["lines2"]
    r = ptree(lines2, "PAYOUT_LINES", pad_salt("PAYOUT_LINES", M2).hex())
    c.append(case("PAD-L", "names-hidden M2 output tree: 3 payout lines without first_seq padded to 8",
                  "verify_padded_tree", {"tree": "PAYOUT_LINES", "items": lines2,
                                         "pad_salt_hex_TEST_ONLY": pad_salt("PAYOUT_LINES", M2).hex(),
                                         "claimed": {"tree_size": r["tree_size"], "root": r["root"]}}, **r))
    assert r["root"] == w["sp2"]["settlement"]["output_root"]
    bl = balance_lines(PERIOD)
    r = ptree(bl, "BALANCES", pad_salt("BALANCES", str(PERIOD)).hex())
    c.append(case("PAD-B", "reserve-report balance tree: 5 member lines padded to 8", "verify_padded_tree",
                  {"tree": "BALANCES", "items": bl, "pad_salt_hex_TEST_ONLY": pad_salt("BALANCES", str(PERIOD)).hex(),
                   "claimed": {"tree_size": r["tree_size"], "root": r["root"]}}, **r))
    five = leaves[:5]
    good = ptree(five)
    unpadded = sorted(rhash(x) for x in five)

    def neg(cid, name, items, claimed, code):
        c.append(case(cid, name, "verify_padded_tree", {"tree": "PREDICTION_SET", "items": items,
                                                         "pad_salt_hex_TEST_ONLY": ps, "claimed": claimed}, code))

    neg("PAD-N01", "names-hidden set of 5 committed without padding (tree_size 5)", five,
        {"tree_size": "5", "root": mth(unpadded).hex()}, "E_PADDING_INVALID")
    big = padded_items([rhash(x) for x in five], bytes.fromhex(ps))
    big16 = sorted(big + dummy_hashes(bytes.fromhex(salt("pad/extra")), 8))
    neg("PAD-N02", "5 leaves padded to 16 instead of 8 (wrong padding size)", five,
        {"tree_size": "16", "root": mth(big16).hex()}, "E_PADDING_INVALID")
    real_first = [rhash(x) for x in five] + dummy_hashes(bytes.fromhex(ps), 3)
    neg("PAD-N03", "padded to 8 but leaves kept in acceptance order instead of hash order", five,
        {"tree_size": "8", "root": mth(real_first).hex()}, "E_ROOT_MISMATCH")
    neg("PAD-N04", "root committed over the set without the member's leaf 3 (one more dummy instead)", five,
        {"tree_size": "8", "root": ptree(five[:2] + five[3:])["root"]}, "E_ROOT_MISMATCH")
    neg("PAD-N05", "an Open leaf in a padded (names-hidden) tree", five[:4] + [open_m5()[0]],
        {"tree_size": "8", "root": good["root"]}, "E_CONTEXT_MISMATCH")
    # member-side: own names-hidden leaf against the committed C3 of M2 (padded to 8)
    cp2 = w["cp2"]
    exp = {"tree": "PREDICTION_SET", "community_id": COMMUNITY, "market_id": M2, "tree_size": cp2["tree_size"],
           "visibility": "NAMES_HIDDEN"}
    for k, lf in enumerate(w["m2"]):
        pr = leaf_proof(w, lf)
        c.append(case(f"PAD-M{k}", f"member's own names-hidden leaf ({lf['kind'].lower()}) at pseudo-random index "
                                   f"{pr['leaf_index']} of the padded C3 tree of {pr['tree_size']}",
                      "verify_inclusion", {"proof": pr, "root": cp2["root"], "expect": exp},
                      item_hash=rhash(lf).hex()))
    pr = leaf_proof(w, w["m2"][0])
    real = sorted(rhash(x) for x in w["m2"])
    i = real.index(rhash(w["m2"][0]))
    b = {**pr, "leaf_index": str(i), "tree_size": "5", "path": [p.hex() for p in mpath(i, real)]}
    c.append(case("PAD-N06", "names-hidden proof in an unpadded tree of 5 (tree_size reveals the exact count)",
                  "verify_inclusion", {"proof": b, "root": mth(real).hex(), "expect": {**exp, "tree_size": None}},
                  "E_PADDING_INVALID"))
    b = {**copy.deepcopy(pr), "tree_size": "16"}
    c.append(case("PAD-N07", "proof claims tree_size 16 while C3 commits to 8", "verify_inclusion",
                  {"proof": b, "root": cp2["root"], "expect": exp}, "E_PADDING_INVALID"))
    bad = copy.deepcopy(cp2)
    bad["tree_size"] = "5"
    c.append(case("PAD-N08", "names-hidden C3 record with an unpadded tree_size", "record_hash",
                  {"schema": "yapbet.prediction-set/1", "record": bad}, "E_PADDING_INVALID"))
    bad = copy.deepcopy(w["cp1"])
    bad["tree_size"] = "8"
    c.append(case("PAD-N09", "Open C3 record whose tree_size differs from leaf_count (Open trees are not padded)",
                  "record_hash", {"schema": "yapbet.prediction-set/1", "record": bad}, "E_BAD_VALUE"))
    return vfile("padding", "D46: names-hidden trees padded to the next power of two (minimum 8) with dummy items "
                            "and sorted by item hash; auditor recomputation (padding salt known) and member-side "
                            "proof checks (padding salt unknown).", c)


def gen_anchor(w):
    c = []
    trust = {"root_key": ROOT_KEY, "rotations": [w["rot"]]}
    a0, l0 = make_anchor(w, PERIOD - 1, None)
    a1, l1 = make_anchor(w, PERIOD, a0)
    tx0, tx1 = anchor_tx(a0, "P-1"), anchor_tx(a1, "P")
    exp = {"operator_id": OPERATOR_ID, "chain_id": CHAIN_ID, "anchor_address": WALLET["ANCHOR"],
           "community_id": COMMUNITY}
    held = w["heads"][17]
    root1 = a1["record"]["root"]
    # memo encoding
    m = anchor_memo(PERIOD, bytes.fromhex(root1))
    c.append(case("MEMO-01", f"anchor memo for period {PERIOD} (UTC day 2027-01-12): 43 bytes", "encode_anchor_memo",
                  {"period": str(PERIOD), "root": root1}, memo=m.hex(), length="43"))
    c.append(case("MEMO-02", "anchor memo for period 0 and an all-zero root", "encode_anchor_memo",
                  {"period": "0", "root": ZERO32}, memo=anchor_memo(0, bytes(32)).hex(), length="43"))
    c.append(case("MEMO-03", "decode an anchor memo", "decode_anchor_memo", {"memo": m.hex()}, version="1",
                  period=str(PERIOD), root=root1))
    for cid, name, memo in (
            ("MEMO-N01", "memo of 129 bytes exceeds max_memo_bytes (128)", m + bytes(86)),
            ("MEMO-N02", "version-1 memo with a trailing byte (44 bytes)", m + b"\x00"),
            ("MEMO-N03", "wrong prefix \"YC\"", b"YC" + m[2:]),
            ("MEMO-N04", "unknown version 2 at the maximum size of 128 bytes", m[:2] + b"\x02" + m[3:] + bytes(85)),
            ("MEMO-N05", "period above 2^63 - 1", m[:3] + b"\xff" * 8 + m[11:]),
            ("MEMO-N06", "empty memo", b"")):
        c.append(case(cid, name, "decode_anchor_memo", {"memo": memo.hex()}, "E_ANCHOR_MEMO"))
    # anchor verification
    good = anchor_proof(a1, tx1, l1, COMMUNITY)
    c.append(case("ANC-01", "anchor of period P, its final Burn transaction, the member's community leaf and a held "
                            "head at the same index", "verify_anchor",
                  {"proof": good, "chain_tx": tx1, "expect": exp, "held_head": held},
                  period=str(PERIOD), root=root1, on_chain=True, anchored_index="17"))
    c.append(case("ANC-02", "anchor signed before broadcast: no transaction yet, no community leaf", "verify_anchor",
                  {"proof": anchor_proof(a1, None), "chain_tx": None, "expect": {**exp, "community_id": None},
                   "held_head": None}, period=str(PERIOD), root=root1, on_chain=False, anchored_index=None))
    hx = w["cx"].head(KA, 5, T("2027-01-04 11:00:00.500000"))
    c.append(case("ANC-03", "community X member: anchored head (index 12) is later than the held head (index 5)",
                  "verify_anchor", {"proof": anchor_proof(a1, tx1, l1, COMMUNITY_X), "chain_tx": tx1,
                                    "expect": {**exp, "community_id": COMMUNITY_X}, "held_head": hx},
                  period=str(PERIOD), root=root1, on_chain=True, anchored_index=str(len(w["cx"].items) - 1)))
    c.append(case("ANC-04", "anchor of period P-1 (first anchor, no predecessor)", "verify_anchor",
                  {"proof": anchor_proof(a0, tx0, l0, COMMUNITY), "chain_tx": tx0, "expect": exp, "held_head": None},
                  period=str(PERIOD - 1), root=a0["record"]["root"], on_chain=True, anchored_index="15"))

    def neg(cid, name, code, proof=good, tx=tx1, e=exp, hh=None):
        c.append(case(cid, name, "verify_anchor", {"proof": proof, "chain_tx": tx, "expect": e, "held_head": hh},
                      code))

    neg("ANC-N01", "verifier expects yapchain-testnet-2, the anchor names yapchain-testnet-1", "E_CONTEXT_MISMATCH",
        e={**exp, "chain_id": "yapchain-testnet-1"})
    a_bad, _ = make_anchor(w, PERIOD, a0)
    a_bad["record"]["chain_id"] = "yapchain-testnet-1"
    a_bad = KB.envelope(a_bad["record"])
    neg("ANC-N02", "validly signed anchor naming another chain id", "E_CONTEXT_MISMATCH",
        proof=anchor_proof(a_bad, tx1, l1, COMMUNITY))
    neg("ANC-N03", "transaction observed on another chain", "E_CONTEXT_MISMATCH",
        tx=anchor_tx(a1, "P", chain="yapchain-testnet-1"))
    neg("ANC-N04", "Burn memo carries another root than the signed anchor", "E_CHAIN_MISMATCH",
        tx=anchor_tx(a1, "P", memo=anchor_memo(PERIOD, bytes.fromhex(a0["record"]["root"]))))
    neg("ANC-N05", "Burn sent from another address", "E_CHAIN_MISMATCH", tx=anchor_tx(a1, "P", sender=WALLET["STRANGER"]))
    neg("ANC-N06", "anchor carried by a Transfer instead of a Burn", "E_CHAIN_MISMATCH",
        tx=anchor_tx(a1, "P", typ="TRANSFER", to=WALLET["HOT"]))
    neg("ANC-N07", "transaction failed (result code 5)", "E_CHAIN_MISMATCH", tx=anchor_tx(a1, "P", code="5"))
    neg("ANC-N08", "block time before the end of the anchored period", "E_CHAIN_MISMATCH",
        tx=anchor_tx(a1, "P", block_time=T("2027-01-12 23:59:59.999000")))
    neg("ANC-N09", "proof names another tx_id than the observed transaction", "E_CHAIN_MISMATCH",
        proof={**good, "tx_id": tx0["tx_id"]})
    rec = copy.deepcopy(a1["record"])
    rec["memo"] = anchor_memo(PERIOD - 1, bytes.fromhex(root1)).hex()
    neg("ANC-N10", "signed memo encodes another period", "E_ANCHOR_MEMO",
        proof=anchor_proof(KB.envelope(rec), tx1, l1, COMMUNITY))
    neg("ANC-N11", "community leaf of community X presented to a member of community c0000001", "E_CONTEXT_MISMATCH",
        proof=anchor_proof(a1, tx1, l1, COMMUNITY_X))
    b = copy.deepcopy(good)
    b["leaf"]["entry_hash"] = held["record"]["entry_hash"][::-1]
    neg("ANC-N12", "anchor leaf with a changed head hash", "E_MERKLE_PROOF_INVALID", proof=b)
    fork = copy.deepcopy(l1)
    ka = anchor_key(COMMUNITY).hex()
    for x in fork:
        if x["anchor_key"] == ka:
            x["entry_hash"] = sha(b"TEST-ONLY forked head 17").hex()
    af, _ = make_anchor(w, PERIOD, a0, leaves=fork)
    neg("ANC-N13", "anchored head differs from the signed head the member holds for index 17 (fork)",
        "E_EQUIVOCATION", proof=anchor_proof(af, None, fork, COMMUNITY), tx=None, hh=held)
    neg("ANC-N14", "anchor signed by a key outside the key chain", "E_UNKNOWN_KEY",
        proof=anchor_proof(KX.envelope(a1["record"]), tx1, l1, COMMUNITY))
    rec = copy.deepcopy(a1["record"])
    rec["signed_at"] = T("2027-01-12 23:00:00")
    neg("ANC-N15", "anchor signed before its period ended", "E_BAD_VALUE",
        proof=anchor_proof(KB.envelope(rec), tx1, l1, COMMUNITY))
    rec = copy.deepcopy(a1["record"])
    rec["anchor_address"] = rec["anchor_address"][:-1] + ("q" if rec["anchor_address"][-1] != "q" else "p")
    neg("ANC-N16", "anchor address with a broken Bech32m checksum", "E_BAD_VALUE",
        proof=anchor_proof(KB.envelope(rec), tx1, l1, COMMUNITY))
    # two anchors for one period; gaps
    c.append(case("CMP-01", "the same anchor obtained twice", "compare_anchors", {"a": a1, "b": copy.deepcopy(a1)},
                  comparable=True))
    c.append(case("CMP-02", "anchors of consecutive periods", "compare_anchors", {"a": a0, "b": a1}, comparable=False))
    c.append(case("CMP-N01", "two validly signed anchors for one period with different roots (equivocation)",
                  "compare_anchors", {"a": a1, "b": af}, "E_EQUIVOCATION"))
    a2, _ = make_anchor(w, PERIOD + 1, a1)
    tx2 = anchor_tx(a2, "P+1")
    other = [chain_tx("deposit A", 99001, T("2027-01-12 08:00:00.125000"), "TRANSFER", WALLET["A"], WALLET["HOT"],
                      50 * YAP, 1000, b"TEST-ONLY deposit code"),
             chain_tx("stranger burn", 99002, T("2027-01-12 09:00:00.500000"), "BURN", WALLET["STRANGER"], None, 1,
                      1000, anchor_memo(PERIOD, bytes(32))),
             chain_tx("failed anchor", 99003, T("2027-01-13 00:04:00.000000"), "BURN", WALLET["ANCHOR"], None, 1, 1000,
                      anchor_memo(PERIOD, bytes(32)), code="5")]
    dup = anchor_tx(a2, "P+1 again", height=100999)
    scan = {"chain_id": CHAIN_ID, "anchor_address": WALLET["ANCHOR"], "from_period": str(PERIOD - 1),
            "to_period": str(PERIOD + 1)}
    c.append(case("SCAN-01", "chain-side scan of periods P-1..P+1: period P skipped (visible gap), P+1 anchored by two "
                             "transactions with the same memo; other transactions ignored", "scan_anchors",
                  {**scan, "txs": [tx0] + other + [tx2, dup]},
                  anchored=[{"period": str(PERIOD - 1), "root": a0["record"]["root"], "tx_ids": [tx0["tx_id"]]},
                            {"period": str(PERIOD + 1), "root": a2["record"]["root"],
                             "tx_ids": [tx2["tx_id"], dup["tx_id"]]}],
                  gaps=[str(PERIOD)]))
    c.append(case("SCAN-N01", "two Burns from the anchor address for period P with different roots", "scan_anchors",
                  {**scan, "txs": [tx0, tx1, anchor_tx(af, "P fork")]}, "E_EQUIVOCATION"))
    c.append(case("SCAN-N02", "Burn from the anchor address whose memo is not an anchor memo", "scan_anchors",
                  {**scan, "txs": [tx0, chain_tx("junk", 99004, T("2027-01-13 01:00:00.000000"), "BURN",
                                                 WALLET["ANCHOR"], None, 1, 1000, b"hello")]}, "E_ANCHOR_MEMO"))
    c.append(case("SCAN-N03", "observation from another chain mixed into the scan", "scan_anchors",
                  {**scan, "txs": [tx0, anchor_tx(a1, "P", chain="yapchain-testnet-1")]}, "E_CONTEXT_MISMATCH"))
    return vfile("anchor", "Daily community-log anchors on YapChain (Burn of 1 yip with a 43-byte memo): memo "
                           "encoding, anchor records against observed transactions, community leaves, equivocation and "
                           "gaps.", c, {"trust": trust, "anchor_address_TEST_ONLY": WALLET["ANCHOR"]})


def gen_reserve(w):
    c = []
    trust = {"root_key": ROOT_KEY, "rotations": [w["rot"]]}
    lines = balance_lines(PERIOD)
    env, ds = make_report(PERIOD, lines)
    r = env["record"]
    exp = {"operator_id": OPERATOR_ID, "chain_id": CHAIN_ID}
    c.append(case("RPT-01", "signed reserve report: hot + cold reserve, merged liability totals, padded balance "
                            "commitment (5 members, tree of 8)", "verify_reserve_report",
                  {"envelope": env, "expect": exp}, reserve_total=r["reserve_total"],
                  liabilities_total=r["liabilities_total"], operator_equity=r["operator_equity"],
                  balances_tree_size="8"))
    rec = copy.deepcopy(r)
    rec["operator_equity"] = str(int(rec["operator_equity"]) - 2 * int(rec["reserve_total"]))
    rec["grant_budget"] = str(int(rec["grant_budget"]) + 2 * int(rec["reserve_total"]))
    c.append(case("RPT-02", "a report may show negative operator equity (a declared shortfall); it is still only the "
                            "operator's claim", "verify_reserve_report", {"envelope": KB.envelope(rec), "expect": exp},
                  reserve_total=rec["reserve_total"], liabilities_total=rec["liabilities_total"],
                  operator_equity=rec["operator_equity"], balances_tree_size="8"))
    rec = copy.deepcopy(r)
    rec["liabilities"]["suspense"] = "0"
    c.append(case("RPT-N01", "liability categories do not add up to liabilities_total (re-signed)",
                  "verify_reserve_report", {"envelope": KB.envelope(rec), "expect": exp}, "E_BAD_VALUE"))
    rec = copy.deepcopy(r)
    rec["balances_tree_size"] = "5"
    c.append(case("RPT-N02", "balance tree not padded (size 5 reveals the member count)", "verify_reserve_report",
                  {"envelope": KB.envelope(rec), "expect": exp}, "E_PADDING_INVALID"))
    c.append(case("RPT-N03", "report for another chain id", "verify_reserve_report",
                  {"envelope": env, "expect": {**exp, "chain_id": "yapchain-testnet-1"}}, "E_CONTEXT_MISMATCH"))
    c.append(case("RPT-N04", "report signed by the rotated-out key A", "verify_reserve_report",
                  {"envelope": KA.envelope(r), "expect": exp}, "E_KEY_ROTATED_OUT"))
    rec = copy.deepcopy(r)
    rec["reserves"].reverse()
    c.append(case("RPT-N05", "reserves not sorted by address (non-canonical record)", "verify_reserve_report",
                  {"envelope": KB.envelope(rec), "expect": exp}, "E_BAD_VALUE"))
    for k in ("A", "D"):
        st = statement(env, lines, ds, k)
        c.append(case(f"BST-{k}", f"member {k}'s balance statement: own line at index {st['leaf_index']} of 8",
                      "verify_balance_statement", {"statement": st, "expect": {**exp, "account": ACCT[k]}},
                      total=st["line"]["total"], item_hash=rhash(st["line"]).hex()))
    sa = statement(env, lines, ds, "A")
    ea = {**exp, "account": ACCT["A"]}

    def neg(cid, name, st, code, e=ea):
        c.append(case(cid, name, "verify_balance_statement", {"statement": st, "expect": e}, code))

    neg("BST-N01", "member B's statement presented to member A", statement(env, lines, ds, "B"), "E_CONTEXT_MISMATCH")
    b = copy.deepcopy(sa)
    b["line"]["available"] = str(int(b["line"]["available"]) + 1000000)
    b["line"]["total"] = str(int(b["line"]["total"]) + 1000000)
    neg("BST-N02", "own line with a changed balance", b, "E_MERKLE_PROOF_INVALID")
    b = copy.deepcopy(sa)
    b["line"]["total"] = "1"
    neg("BST-N03", "line total is not available + in_play + pending_withdrawal", b, "E_BAD_VALUE")
    b = copy.deepcopy(sa)
    b["line"]["period"] = str(PERIOD - 1)
    neg("BST-N04", "line of another period's report", b, "E_CONTEXT_MISMATCH")
    real = sorted(rhash(x) for x in lines)
    i = real.index(rhash(sa["line"]))
    b = {**copy.deepcopy(sa), "leaf_index": str(i), "tree_size": "5", "path": [p.hex() for p in mpath(i, real)]}
    neg("BST-N05", "proof against an unpadded tree of 5", b, "E_PADDING_INVALID")
    tx = text(sa).replace(f'"available":"{sa["line"]["available"]}"', f'"available":{sa["line"]["available"]}')
    c.append(case("BST-N06", "integer encoded as JSON number", "verify_balance_statement",
                  {"statement_text": tx, "expect": ea}, "E_JSON_NUMBER"))
    return vfile("reserve", "Signed reserve reports (consistency claims, not solvency proofs) and member balance "
                            "statements with inclusion proofs in the padded, hash-sorted balance tree.", c,
                 {"trust": trust, "reserve_addresses_TEST_ONLY": {"HOT": WALLET["HOT"], "COLD": WALLET["COLD"]}})


def gen_account(w):
    c = []
    trust = {"root_key": ROOT_KEY, "rotations": [w["rot"]]}
    exp = {"operator_id": OPERATOR_ID, "chain_id": CHAIN_ID, "account": ACCT["A"]}
    dtx = chain_tx("deposit A", 99001, T("2027-01-10 08:00:00.123000"), "TRANSFER", WALLET["A"], WALLET["HOT"],
                   50 * YAP, 1000, b"TEST-ONLY deposit code")
    dep = {"schema": "yapbet.deposit-receipt/1", "operator_id": OPERATOR_ID, "chain_id": CHAIN_ID,
           "account": ACCT["A"], "receipt_id": U("d0e1"), "deposit_id": U("de01"), "tx_id": dtx["tx_id"],
           "height": dtx["height"], "block_time": dtx["block_time"], "sender": WALLET["A"],
           "reserve_address": WALLET["HOT"], "amount": dtx["amount"], "attribution": "DEPOSIT_CODE",
           "issued_at": T("2027-01-10 08:00:02.500000")}
    grant = {"schema": "yapbet.grant-receipt/1", "operator_id": OPERATOR_ID, "chain_id": CHAIN_ID,
             "account": ACCT["A"], "receipt_id": U("d0e2"), "grant_id": U("9a01"), "kind": "WELCOME",
             "amount": str(100 * YAP), "issued_at": T("2027-01-04 09:00:00.300000")}
    wreq = {"schema": "yapbet.withdrawal-receipt/1", "operator_id": OPERATOR_ID, "chain_id": CHAIN_ID,
            "account": ACCT["A"], "receipt_id": U("d0e3"), "withdrawal_id": U("3d01"), "stage": "REQUESTED",
            "to_address": WALLET["A"], "from_address": None, "gross": str(20 * YAP + 1001000), "net": str(20 * YAP),
            "fee": "1001000", "returned": "0", "tx_id": None, "height": None, "block_time": None,
            "requested_at": T("2027-01-12 10:00:00"), "issued_at": T("2027-01-12 10:00:00")}
    wtx = chain_tx("withdrawal A", 99100, T("2027-01-12 10:00:31.000000"), "TRANSFER", WALLET["HOT"], WALLET["A"],
                   20 * YAP, 1000)
    wfin = {**wreq, "receipt_id": U("d0e4"), "stage": "FINAL", "from_address": WALLET["HOT"], "fee": "1000",
            "returned": "1000000", "tx_id": wtx["tx_id"], "height": wtx["height"], "block_time": wtx["block_time"],
            "issued_at": T("2027-01-12 10:00:32.000000")}
    btx = chain_tx("withdrawal B", 99101, T("2027-01-12 11:00:20.000000"), "TRANSFER", WALLET["HOT"], WALLET["B"],
                   10 * YAP, 1001000)
    bfin = {**wreq, "account": ACCT["B"], "receipt_id": U("d0e5"), "withdrawal_id": U("3d02"), "stage": "FINAL",
            "to_address": WALLET["B"], "from_address": WALLET["HOT"], "gross": str(10 * YAP + 1001000),
            "net": str(10 * YAP), "fee": "1001000", "returned": "0", "tx_id": btx["tx_id"], "height": btx["height"],
            "block_time": btx["block_time"], "requested_at": T("2027-01-12 11:00:00"),
            "issued_at": T("2027-01-12 11:00:21.000000")}
    brej = {**wreq, "account": ACCT["B"], "receipt_id": U("d0e6"), "withdrawal_id": U("3d03"), "stage": "REJECTED",
            "to_address": WALLET["B"], "returned": wreq["gross"], "requested_at": T("2027-01-12 12:00:00"),
            "issued_at": T("2027-01-12 14:00:00")}
    eb = {**exp, "account": ACCT["B"]}
    pos = [("ACC-01", "deposit credit receipt checked against the observed transfer", dep, KA, exp, dtx),
           ("ACC-02", "welcome grant receipt (reserve-backed YAP from the grant budget, no chain transaction)", grant,
            KA, exp, None),
           ("ACC-03", "withdrawal requested to a not-yet-existing address: fee preview includes the 1 YAP creation "
                      "surcharge", wreq, KB, exp, None),
           ("ACC-04", "same withdrawal final: the address was created meanwhile, only min_fee was signed, 1 YAP "
                      "returned to the balance", wfin, KB, exp, wtx),
           ("ACC-05", "withdrawal to a new address final (fee includes the creation surcharge)", bfin, KB, eb, btx),
           ("ACC-06", "withdrawal rejected: gross returned", brej, KB, eb, None)]
    envs = {}
    for cid, name, rec, key, e, tx in pos:
        env = key.envelope(rec)
        envs[cid] = env
        c.append(case(cid, name, "verify_account_receipt",
                      {"schema": rec["schema"], "envelope": env, "expect": e, "chain_tx": tx},
                      record_hash=rhash(rec).hex()))

    def neg(cid, name, schema, env, code, e=exp, tx=None):
        c.append(case(cid, name, "verify_account_receipt", {"schema": schema, "envelope": env, "expect": e,
                                                             "chain_tx": tx}, code))

    D, Wd = "yapbet.deposit-receipt/1", "yapbet.withdrawal-receipt/1"
    neg("ACC-N01", "member A's deposit receipt presented as member B's", D, envs["ACC-01"], "E_CONTEXT_MISMATCH", e=eb,
        tx=dtx)
    neg("ACC-N02", "observed transfer amount differs from the credited amount", D, envs["ACC-01"], "E_CHAIN_MISMATCH",
        tx={**dtx, "amount": str(49 * YAP)})
    neg("ACC-N03", "observed transfer failed (code 5)", D, envs["ACC-01"], "E_CHAIN_MISMATCH", tx={**dtx, "code": "5"})
    neg("ACC-N04", "observed transfer went to another address", D, envs["ACC-01"], "E_CHAIN_MISMATCH",
        tx={**dtx, "to": WALLET["COLD"]})
    neg("ACC-N05", "deposit receipt presented as a withdrawal receipt", Wd, envs["ACC-01"], "E_SCHEMA_MISMATCH")
    b = copy.deepcopy(envs["ACC-01"])
    b["record"]["amount"] = str(500 * YAP)
    neg("ACC-N06", "tampered deposit amount", D, b, "E_SIGNATURE_INVALID", tx=dtx)
    neg("ACC-N07", "receipt for another chain id", D, envs["ACC-01"], "E_CONTEXT_MISMATCH",
        e={**exp, "chain_id": "yapchain-testnet-1"})
    neg("ACC-N08", "final withdrawal whose amounts do not add up (gross != net + fee + returned)", Wd,
        KB.envelope({**wfin, "returned": "0"}), "E_BAD_VALUE")
    neg("ACC-N09", "final withdrawal without a transaction id", Wd, KB.envelope({**wfin, "tx_id": None}),
        "E_BAD_VALUE")
    neg("ACC-N10", "withdrawal address with the mainnet HRP (yap1...)", Wd,
        KB.envelope({**wreq, "to_address": address_of(address_account_id(WALLET["A"]), "yap")}), "E_BAD_VALUE")
    neg("ACC-N11", "withdrawal address with a Bech32 (not Bech32m) checksum", Wd,
        KB.envelope({**wreq, "to_address": bech32_variant("tyap", address_account_id(WALLET["A"]), 1)}),
        "E_BAD_VALUE")
    neg("ACC-N12", "withdrawal address in upper case (not canonical)", Wd,
        KB.envelope({**wreq, "to_address": WALLET["A"].upper()}), "E_BAD_VALUE")
    neg("ACC-N13", "final withdrawal: observed transfer paid another net amount", Wd, envs["ACC-04"],
        "E_CHAIN_MISMATCH", tx={**wtx, "amount": str(21 * YAP)})
    neg("ACC-N14", "a chain transaction offered for a grant receipt", "yapbet.grant-receipt/1", envs["ACC-02"],
        "E_CHAIN_MISMATCH", tx=dtx)
    neg("ACC-N15", "grant of 0 yip", "yapbet.grant-receipt/1", KA.envelope({**grant, "amount": "0"}), "E_BAD_VALUE")
    neg("ACC-N17", "final withdrawal transfer carrying a memo (YapBet-signed transfers carry an empty memo)", Wd,
        envs["ACC-04"], "E_CHAIN_MISMATCH", tx={**wtx, "memo": b"account A".hex()})
    tx = text(envs["ACC-01"]).replace(f'"amount":"{dep["amount"]}"', f'"amount":{dep["amount"]}')
    c.append(case("ACC-N16", "integer encoded as JSON number", "verify_account_receipt",
                  {"schema": D, "envelope_text": tx, "expect": exp, "chain_tx": None}, "E_JSON_NUMBER"))
    return vfile("account", "Per-user account receipts (deposit credit, welcome grant, withdrawal) in yip, checked "
                            "against observed YapChain transactions; never part of a community log.", c,
                 {"trust": trust, "wallets_TEST_ONLY": WALLET})



GENESIS_TEST = sha(b"TEST-ONLY yapchain-testnet-2 genesis").hex()


def publication(entries, valid_from, prev, key=None):
    rec = {"schema": "yapbet.addresses/1", "operator_id": OPERATOR_ID, "chain_id": CHAIN_ID,
           "genesis_hash": GENESIS_TEST,
           "addresses": sorted(({"role": r, "address": a} for r, a in entries), key=lambda x: x["address"]),
           "valid_from": valid_from, "prev_publication_hash": None if prev is None else rhash(prev["record"]).hex()}
    return (key or KB).envelope(rec)


def gen_addresses(w):
    c = []
    trust = {"root_key": ROOT_KEY, "rotations": [w["rot"]]}
    exp = {"operator_id": OPERATOR_ID, "chain_id": CHAIN_ID, "genesis_hash": GENESIS_TEST}
    p1 = publication([("HOT", WALLET["HOT"]), ("COLD", WALLET["COLD"]), ("ANCHOR", WALLET["ANCHOR"])],
                     T("2027-01-04 08:00:00"), None, KA)
    hot2 = wallet_address("HOT2")
    p2 = publication([("HOT", hot2), ("COLD", WALLET["COLD"]), ("ANCHOR", WALLET["ANCHOR"])],
                     T("2027-01-20 08:00:00"), p1)

    def out(env):
        r = env["record"]
        return dict(anchor_address=[a["address"] for a in r["addresses"] if a["role"] == "ANCHOR"][0],
                    hot=[a["address"] for a in r["addresses"] if a["role"] == "HOT"],
                    cold=[a["address"] for a in r["addresses"] if a["role"] == "COLD"], record_hash=rhash(r).hex())

    c.append(case("ADR-01", "first address publication (hot, cold, anchor), signed by key A", "verify_addresses",
                  {"envelope": p1, "previous": None, "expect": exp}, **out(p1)))
    c.append(case("ADR-02", "second publication after a hot-address change, linked to the first, signed by key B",
                  "verify_addresses", {"envelope": p2, "previous": p1, "expect": exp}, **out(p2)))

    def neg(cid, name, env, code, prev=None, e=exp):
        c.append(case(cid, name, "verify_addresses", {"envelope": env, "previous": prev, "expect": e}, code))

    neg("ADR-N01", "publication for another genesis (same chain id, different network instance)", p1,
        "E_CONTEXT_MISMATCH", e={**exp, "genesis_hash": sha(b"other genesis").hex()})
    neg("ADR-N02", "publication for another chain id", p1, "E_CONTEXT_MISMATCH",
        e={**exp, "chain_id": "yapchain-testnet-1"})
    neg("ADR-N03", "two anchor addresses", publication([("HOT", WALLET["HOT"]), ("ANCHOR", WALLET["ANCHOR"]),
                                                       ("ANCHOR", WALLET["STRANGER"])], T("2027-01-04 08:00:00"),
                                                      None, KA), "E_BAD_VALUE")
    rec = copy.deepcopy(p1["record"])
    rec["addresses"].reverse()
    neg("ADR-N04", "addresses not sorted (non-canonical record)", KA.envelope(rec), "E_BAD_VALUE")
    b = copy.deepcopy(p1)
    b["record"]["addresses"] = sorted([{"role": a["role"], "address": WALLET["STRANGER"] if a["role"] == "HOT"
                                        else a["address"]} for a in b["record"]["addresses"]],
                                      key=lambda x: x["address"])
    neg("ADR-N05", "hot address replaced after signing", b, "E_SIGNATURE_INVALID")
    neg("ADR-N06", "publication signed by a key outside the key chain", KX.envelope(p1["record"]), "E_UNKNOWN_KEY")
    rec = copy.deepcopy(p2["record"])
    rec["prev_publication_hash"] = sha(b"forged").hex()
    neg("ADR-N07", "previous-publication hash does not match the held previous publication", KB.envelope(rec),
        "E_CHAIN_LINK", prev=p1)
    neg("ADR-N08", "later publication presented as the first (prev hash set, previous not supplied)", p2,
        "E_CHAIN_LINK")
    rec = copy.deepcopy(p1["record"])
    rec["addresses"] = sorted([{"role": a["role"], "address": address_of(address_account_id(a["address"]), "yap")}
                               for a in rec["addresses"]], key=lambda x: x["address"])
    neg("ADR-N09", "addresses with the mainnet HRP in a testnet publication", KA.envelope(rec), "E_BAD_VALUE")
    rec = {**copy.deepcopy(p2["record"]), "valid_from": p1["record"]["valid_from"]}
    neg("ADR-N10", "publication not later than its predecessor", KA.envelope(rec), "E_CHAIN_LINK", prev=p1)
    return vfile("addresses", "Signed publication of YapBet's YapChain addresses (reserve hot/cold, anchor) for one "
                              "chain id and genesis, chained by previous-publication hash.", c,
                 {"trust": trust, "genesis_hash_TEST_ONLY": GENESIS_TEST})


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
        "settlement-commitments.json": gen_settlement_commitments(w),
        "export.json": gen_export(w),
        "padding.json": gen_padding(w),
        "anchor.json": gen_anchor(w),
        "reserve.json": gen_reserve(w),
        "account.json": gen_account(w),
        "addresses.json": gen_addresses(w),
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
