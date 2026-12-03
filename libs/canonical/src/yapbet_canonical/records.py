"""Record definitions and structure validation (canonical formats §2.1, §2.3, §5, §6.3).

Every record type has a fixed set of fields, all required (an absent value is ``null``). Validation of an object
runs: unknown fields (``E_UNKNOWN_FIELD``), then missing fields (``E_MISSING_FIELD``), then each field's format in
definition order (``E_BAD_VALUE``, or the nested record's own codes), then the record's cross-field rules.
Records are selected by the **expected** schema id, never by the record alone (``E_SCHEMA_MISMATCH``).

Field types are written in a small notation (the same as the reference verifiers):

=================  ==========================================================================================
``u`` ``i``         uint / signed int as a decimal string (``|v| <= 2^63 - 1``)
``p``               probability 1...99
``id`` ``t`` ``h``  uuid, timestamp (6 fractional digits, valid calendar time), 32-byte hex hash
``sig``             64-byte hex signature
``m``               member id / account (26 base32 characters)
``op`` ``chain``    operator id, chain id
``lang`` ``code``   ISO 639-1 language, upper-case code
``s``               text, 1...4 000 Unicode scalar values
``hexb``            hex byte string of at most 1 024 bytes
``addr``            canonical ``tyap`` Bech32m address
``b``               boolean
``e:<enum>``        one of the names of an enumeration
``L:<type>``        array of ``<type>``
``r:<schema>``      embedded record of that schema
``o:<object>``      embedded fixed-field object without ``schema``
``env:<schema>``    signed envelope ``{record, key_id, signature}`` of that schema
``item``            prediction leaf, vote or payout line (proof item); ``leafitem``: prediction leaf or vote
``doc``             export document (policy, rules, clarification, evidence, challenge terms)
``logitem``         log item ``{entry, payload}``
``?`` suffix        nullable
=================  ==========================================================================================
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from .address import ADDRESS_HRP, parse_address
from .anchor import TIMESTAMP_FORMAT, UINT_MAX, period_end
from .encoding import Record, canonicalize, check_profile, parse_json
from .errors import ErrorCode, fail
from .hashing import payload_hash, record_hash, sha256
from .merkle import is_padded_size

ATOMS: dict[str, re.Pattern[str]] = {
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

_VOID = (
    "CREATOR_CANCELLED,ADMIN_CANCELLED,MODERATION_REMOVED,RESOLVER_UNAVAILABLE,NO_ELIGIBLE_REVIEWER,"
    "CHALLENGE_NO_AGREEMENT,COMMUNITY_CLOSED"
)
_ENUMS = {
    "side": "YES,NO",
    "outcome": "YES,NO,INVALID,CANCELLED",
    "proposal": "YES,NO,INVALID",
    "visibility": "OPEN,NAMES_HIDDEN",
    "role": "OWNER,ADMIN,MEMBER",
    "void": _VOID,
    "skind": "WINNER,ONE_SIDED_REFUND,NO_STAKES,EVENT_VOID",
    "sreason": "WINNER,NO_WINNING_STAKE,NO_LOSING_STAKE,NO_STAKES,INVALID,CANCELLED",
    "decision": "CONFIRM,CHANGE,INVALID",
    "vote": "YES,NO,INVALID",
    "ambiguity": "RESOLVER_DECIDES,INVALID",
    "leafkind": "PREDICTION,FORECAST_REVISION",
    "rkind": "PREDICTION,FORECAST_REVISION,VOTE,CHALLENGE",
    "itemtype": "MARKET,CHALLENGE",
    "basis": "PROPOSAL_UNDISPUTED,DISPUTE_DECISION,EVENT_VOID",
    "residual": "LARGEST_REMAINDER",
    "evkind": "LINK,NOTE,IMAGE,CLAIM",
    "reason": "ROUTINE,COMPROMISE",
    "alg": "ED25519",
    "purpose": "LOG_SIGNING",
    "kstatus": "ACTIVE,RETIRED,COMPROMISED",
    "tree": "PREDICTION_SET,PAYOUT_LINES,VOTES",
    "proposer_role": "RESOLVER,ADMIN",
    "dstep": "REVIEWER,ADMIN,VOTE",
    "decided_by": "REVIEWER,ADMIN,VOTE",
    "hdecided_by": "PARTIES,ARBITER,DECIDER,NONE",
    "modtarget": "MARKET,CHALLENGE,COMMENT,EVIDENCE,MEMBER,INVITATION,COMMUNITY",
    "modaction": "HIDE,REMOVE,RESTORE,APPROVE,REJECT",
    "notice": "RESTORE_FROM_BACKUP,KEY_COMPROMISE,SETTLEMENT_FROZEN,SETTLEMENT_UNFROZEN,RESERVE_MISMATCH",
    "attribution": "DEPOSIT_CODE,VERIFIED_ADDRESS,STAFF",
    "grantkind": "WELCOME",
    "wstage": "REQUESTED,FINAL,REJECTED",
    "rrole": "HOT,COLD",
    "txtype": "TRANSFER,BURN",
    "arole": "HOT,COLD,ANCHOR",
    "ptree": "PREDICTION_SET,PAYOUT_LINES,BALANCES",
}
ENUMS: dict[str, tuple[str, ...]] = {k: tuple(v.split(",")) for k, v in _ENUMS.items()}

OBJECTS: dict[str, dict[str, str]] = {
    "pos": {"index": "u", "entry_hash": "h"},
    "vote": {"voter": "m", "vote": "e:vote"},
    "tally": {"yes": "u", "no": "u", "invalid": "u"},
    "keyrec": {
        "key_id": "h",
        "algorithm": "e:alg",
        "public_key": "h",
        "purpose": "e:purpose",
        "status": "e:kstatus",
        "activated_at": "t",
        "retired_at": "t?",
        "compromised_since": "t?",
        "introduced_by": "h?",
    },
    "reserve": {"address": "addr", "role": "e:rrole", "balance": "u"},
    "pubaddr": {"role": "e:arole", "address": "addr"},
    "liabilities": {"members": "u", "suspense": "u"},
    # an observed YapChain transaction as reported by the verifier's own node (not a YapBet record)
    "chaintx": {
        "chain_id": "chain",
        "tx_id": "h",
        "height": "u",
        "block_time": "t",
        "code": "u",
        "type": "e:txtype",
        "sender": "addr",
        "to": "addr?",
        "amount": "u",
        "fee": "u",
        "memo": "hexb",
    },
    "trust_root": {"key_id": "h", "public_key": "h", "activated_at": "t"},
    "start": {"index": "u", "prev_hash": "h"},
}

_RECORD_FIELDS: dict[str, dict[str, str]] = {
    "yapbet.policy/1": {
        "community_id": "id",
        "policy_version": "u",
        "min_stake": "u",
        "stake_cap": "u",
        "dispute_window_seconds": "u",
        "resolver_may_predict": "b",
        "subject_may_predict": "b",
        "default_visibility": "e:visibility",
        "members_may_invite": "b",
        "challenges_enabled": "b",
        "member_markets_allowed": "b",
        "effective_at": "t",
    },
    "yapbet.rules/1": {
        "community_id": "id",
        "market_id": "id",
        "rules_version": "u",
        "creator": "m",
        "question": "s",
        "yes_means": "s",
        "source": "s",
        "language": "lang",
        "close_at": "t",
        "resolve_by": "t",
        "resolver": "m",
        "reviewer": "m?",
        "ambiguity_rule": "e:ambiguity",
        "visibility": "e:visibility",
        "subject": "m?",
        "subject_consented_at": "t?",
        "resolver_may_predict": "b",
        "subject_may_predict": "b",
        "min_stake": "u",
        "stake_cap": "u",
        "dispute_window_seconds": "u",
        "policy_version": "u",
        "opened_at": "t",
        "salt": "h",
    },
    "yapbet.clarification/1": {
        "community_id": "id",
        "market_id": "id",
        "rules_version": "u",
        "prev_hash": "h",
        "author": "m",
        "text": "s",
        "created_at": "t",
        "salt": "h",
    },
    "yapbet.prediction-leaf/1": {
        "community_id": "id",
        "market_id": "id",
        "seq": "u?",
        "kind": "e:leafkind",
        "visibility": "e:visibility",
        "participant": "m",
        "side": "e:side?",
        "stake": "u?",
        "probability": "p?",
        "accepted_at": "t",
        "rules_hash": "h",
        "salt": "h",
    },
    "yapbet.receipt/1": {
        "community_id": "id",
        "receipt_id": "id",
        "kind": "e:rkind",
        "item_type": "e:itemtype",
        "item_id": "id",
        "recipient": "m",
        "issued_at": "t",
        "leaf": "leafitem?",
        "leaf_hash": "h?",
        "log_entry": "o:pos?",
        "head": "o:pos",
        "party_probability": "p?",
    },
    "yapbet.prediction-set/1": {
        "community_id": "id",
        "market_id": "id",
        "visibility": "e:visibility",
        "rules_hash": "h",
        "closed_at": "t",
        "root": "h",
        "tree_size": "u",
        "leaf_count": "u?",
        "total_yes": "u?",
        "total_no": "u?",
        "totals_commitment": "h?",
    },
    "yapbet.set-totals/1": {
        "community_id": "id",
        "market_id": "id",
        "leaf_count": "u",
        "total_yes": "u",
        "total_no": "u",
        "salt": "h",
    },
    "yapbet.resolution/1": {
        "community_id": "id",
        "market_id": "id",
        "checkpoint_hash": "h",
        "outcome": "e:outcome",
        "event_time": "t?",
        "basis": "e:basis",
        "void_cause": "e:void?",
        "proposal_entry": "o:pos?",
        "decision_entry": "o:pos?",
        "evidence_hashes": "L:h",
        "finalized_at": "t",
    },
    "yapbet.settlement/1": {
        "community_id": "id",
        "market_id": "id",
        "visibility": "e:visibility",
        "checkpoint_hash": "h",
        "resolution_hash": "h",
        "outcome": "e:outcome",
        "event_time": "t?",
        "kind": "e:skind",
        "reason": "e:sreason",
        "void_cause": "e:void?",
        "scored": "b",
        "rake_bps": "u",
        "residual_policy": "e:residual",
        "total": "u?",
        "eligible_total": "u?",
        "late_refund_total": "u?",
        "winning_pool": "u?",
        "losing_pool": "u?",
        "residual": "u?",
        "line_count": "u?",
        "totals_commitment": "h?",
        "output_root": "h",
        "output_tree_size": "u",
        "settled_at": "t",
    },
    "yapbet.settlement-totals/1": {
        "community_id": "id",
        "market_id": "id",
        "total": "u",
        "eligible_total": "u",
        "late_refund_total": "u",
        "winning_pool": "u?",
        "losing_pool": "u?",
        "residual": "u",
        "line_count": "u",
        "salt": "h",
    },
    "yapbet.payout-line/1": {
        "community_id": "id",
        "market_id": "id",
        "visibility": "e:visibility",
        "participant": "m",
        "side": "e:side",
        "stake_total": "u",
        "eligible_stake": "u",
        "late_refund": "u",
        "payout": "u",
        "residual_share": "u",
        "amount": "u",
        "first_seq": "u?",
        "salt": "h",
    },
    "yapbet.vote/1": {
        "community_id": "id",
        "market_id": "id",
        "dispute_id": "id",
        "voter": "m",
        "vote": "e:vote",
        "cast_at": "t",
        "salt": "h",
    },
    "yapbet.audit-head/1": {"operator_id": "op", "seq": "u", "entry_hash": "h", "signed_at": "t"},
    "yapbet.evidence/1": {
        "community_id": "id",
        "item_type": "e:itemtype",
        "item_id": "id",
        "kind": "e:evkind",
        "content_sha256": "h",
        "media_type": "s?",
        "added_by": "m",
        "added_at": "t",
        "salt": "h",
    },
    "yapbet.challenge-terms/1": {
        "community_id": "id",
        "challenge_id": "id",
        "terms_version": "u",
        "proposer": "m",
        "opponent": "m",
        "arbiter": "m?",
        "claim": "s",
        "yes_means": "s",
        "source": "s",
        "language": "lang",
        "proposer_side": "e:side",
        "a": "u",
        "c": "u",
        "accept_deadline": "t",
        "close_at": "t",
        "dispute_window_seconds": "u",
        "policy_version": "u",
        "created_at": "t",
        "salt": "h",
    },
    "yapbet.log-entry/1": {
        "community_id": "id",
        "index": "u",
        "prev_hash": "h",
        "type": "e:logtype",
        "logged_at": "t",
        "payload_hash": "h",
    },
    "yapbet.head/1": {"community_id": "id", "index": "u", "entry_hash": "h", "signed_at": "t"},
    "yapbet.key-rotation/1": {
        "operator_id": "op",
        "old_key_id": "h",
        "new_key_id": "h",
        "new_public_key": "h",
        "reason": "e:reason",
        "effective_at": "t",
        "compromised_since": "t?",
    },
    "yapbet.key-set/1": {"operator_id": "op", "issued_at": "t", "keys": "L:o:keyrec"},
    "yapbet.inclusion-proof/1": {
        "tree": "e:tree",
        "community_id": "id",
        "market_id": "id",
        "leaf_index": "u",
        "tree_size": "u",
        "path": "L:h",
        "item": "item",
    },
    "yapbet.export/1": {
        "community_id": "id",
        "member": "m",
        "exported_at": "t",
        "key_set": "env:yapbet.key-set/1",
        "log": "L:logitem",
        "heads": "L:env:yapbet.head/1",
        "documents": "L:doc",
        "receipts": "L:env:yapbet.receipt/1",
        "proofs": "L:r:yapbet.inclusion-proof/1",
    },
    "yapbet.deposit-receipt/1": {
        "operator_id": "op",
        "chain_id": "chain",
        "account": "m",
        "receipt_id": "id",
        "deposit_id": "id",
        "tx_id": "h",
        "height": "u",
        "block_time": "t",
        "sender": "addr",
        "reserve_address": "addr",
        "amount": "u",
        "attribution": "e:attribution",
        "issued_at": "t",
    },
    "yapbet.grant-receipt/1": {
        "operator_id": "op",
        "chain_id": "chain",
        "account": "m",
        "receipt_id": "id",
        "grant_id": "id",
        "kind": "e:grantkind",
        "amount": "u",
        "issued_at": "t",
    },
    "yapbet.withdrawal-receipt/1": {
        "operator_id": "op",
        "chain_id": "chain",
        "account": "m",
        "receipt_id": "id",
        "withdrawal_id": "id",
        "stage": "e:wstage",
        "to_address": "addr",
        "from_address": "addr?",
        "gross": "u",
        "net": "u",
        "fee": "u",
        "returned": "u",
        "tx_id": "h?",
        "height": "u?",
        "block_time": "t?",
        "requested_at": "t",
        "issued_at": "t",
    },
    "yapbet.anchor-leaf/1": {"anchor_key": "h", "index": "u", "entry_hash": "h"},
    "yapbet.anchor/1": {
        "operator_id": "op",
        "chain_id": "chain",
        "anchor_address": "addr",
        "period": "u",
        "as_of": "t",
        "leaf_count": "u",
        "root": "h",
        "memo": "hexb",
        "prev_anchor_hash": "h?",
        "signed_at": "t",
    },
    "yapbet.anchor-proof/1": {
        "anchor": "env:yapbet.anchor/1",
        "tx_id": "h?",
        "leaf": "r:yapbet.anchor-leaf/1?",
        "leaf_index": "u?",
        "path": "L:h",
    },
    "yapbet.addresses/1": {
        "operator_id": "op",
        "chain_id": "chain",
        "genesis_hash": "h",
        "addresses": "L:o:pubaddr",
        "valid_from": "t",
        "prev_publication_hash": "h?",
    },
    "yapbet.reserve-report/1": {
        "operator_id": "op",
        "chain_id": "chain",
        "period": "u",
        "height": "u",
        "block_time": "t",
        "as_of": "t",
        "reserves": "L:o:reserve",
        "reserve_total": "u",
        "liabilities": "o:liabilities",
        "liabilities_total": "u",
        "operator_fees": "u",
        "grant_budget": "u",
        "operator_equity": "i",
        "balances_root": "h",
        "balances_tree_size": "u",
        "prev_report_hash": "h?",
        "signed_at": "t",
    },
    "yapbet.balance-line/1": {
        "operator_id": "op",
        "period": "u",
        "account": "m",
        "available": "u",
        "in_play": "u",
        "pending_withdrawal": "u",
        "total": "u",
        "salt": "h",
    },
    "yapbet.balance-statement/1": {
        "report": "env:yapbet.reserve-report/1",
        "line": "r:yapbet.balance-line/1",
        "leaf_index": "u",
        "tree_size": "u",
        "path": "L:h",
    },
}
RECORD_FIELDS: dict[str, dict[str, str]] = {s: {"schema": "const", **f} for s, f in _RECORD_FIELDS.items()}
"""Field table of every record schema id (``schema`` first, then the fields of §5 in definition order)."""

SCHEMA_IDS: tuple[str, ...] = tuple(RECORD_FIELDS)

CONTAINER_SCHEMAS = frozenset(
    {"yapbet.inclusion-proof/1", "yapbet.export/1", "yapbet.anchor-proof/1", "yapbet.balance-statement/1"}
)
"""Containers (§4.2): never hashed or signed."""

SIGNED_SCHEMAS = frozenset(
    {
        "yapbet.receipt/1",
        "yapbet.head/1",
        "yapbet.key-set/1",
        "yapbet.audit-head/1",
        "yapbet.deposit-receipt/1",
        "yapbet.grant-receipt/1",
        "yapbet.withdrawal-receipt/1",
        "yapbet.anchor/1",
        "yapbet.reserve-report/1",
        "yapbet.addresses/1",
        "yapbet.key-rotation/1",
    }
)
"""Record types that are signed (§4.4); ``key-rotation`` by two keys inside a ``KEY_ROTATED`` payload."""

_LEAF = "r:yapbet.prediction-leaf/1"
PAYLOAD_FIELDS: dict[str, dict[str, str]] = {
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
    "MARKET_OPENED": {
        "market_id": "id",
        "rules_hash": "h",
        "visibility": "e:visibility",
        "creator": "m",
        "resolver": "m",
        "close_at": "t",
    },
    "RULES_CLARIFIED": {"market_id": "id", "rules_version": "u", "prev_hash": "h", "clarification_hash": "h"},
    "PREDICTION_ACCEPTED": {"leaf": _LEAF},
    "FORECAST_REVISED": {"leaf": _LEAF},
    "MARKET_CLOSED": {"checkpoint": "r:yapbet.prediction-set/1"},
    "RESOLUTION_PROPOSED": {
        "market_id": "id",
        "proposer": "m",
        "proposer_role": "e:proposer_role",
        "outcome": "e:proposal",
        "event_time": "t?",
        "evidence_hashes": "L:h",
        "window_ends_at": "t",
    },
    "DISPUTE_OPENED": {"market_id": "id", "dispute_id": "id", "claimant": "m", "claim_hash": "h"},
    "DISPUTE_JOINED": {"market_id": "id", "dispute_id": "id", "claimant": "m", "claim_hash": "h"},
    "DISPUTE_DECIDER_ASSIGNED": {
        "market_id": "id",
        "dispute_id": "id",
        "step": "e:dstep",
        "decider": "m?",
        "deadline": "t",
    },
    "DISPUTE_DECIDED": {
        "market_id": "id",
        "dispute_id": "id",
        "decided_by": "e:decided_by",
        "decider": "m?",
        "decision": "e:decision",
        "outcome": "e:proposal",
        "event_time": "t?",
        "votes": "L:o:vote",
        "tally": "o:tally?",
        "votes_root": "h?",
        "reason_hash": "h?",
    },
    "MARKET_SETTLED": {
        "resolution": "r:yapbet.resolution/1",
        "settlement": "r:yapbet.settlement/1",
        "checkpoint": "r:yapbet.prediction-set/1?",
        "lines": "L:r:yapbet.payout-line/1",
    },
    "MODERATION_ACTION": {
        "case_id": "id",
        "target_type": "e:modtarget",
        "target_id": "s",
        "action": "e:modaction",
        "reason_code": "code",
    },
    "OPERATOR_NOTICE": {
        "notice_id": "id",
        "kind": "e:notice",
        "valid_through": "o:pos?",
        "reference_hash": "h?",
        "detail_hash": "h?",
    },
    "BALANCE_CORRECTED": {"correction_id": "id", "member": "m", "amount": "u", "reason_hash": "h", "ref": "o:pos?"},
    "CHALLENGE_CREATED": {
        "challenge_id": "id",
        "terms_hash": "h",
        "proposer": "m",
        "opponent": "m",
        "arbiter": "m?",
        "proposer_side": "e:side",
        "a": "u",
        "c": "u",
        "accept_deadline": "t",
        "close_at": "t",
    },
    "CHALLENGE_ACCEPTED": {"challenge_id": "id", "accepted": "u", "matched": "u", "released": "u"},
    "CHALLENGE_DECLINED": {"challenge_id": "id", "released": "u"},
    "CHALLENGE_WITHDRAWN": {"challenge_id": "id", "released": "u"},
    "CHALLENGE_EXPIRED": {"challenge_id": "id", "released": "u"},
    "CHALLENGE_CANCELLED": {"challenge_id": "id", "refund_proposer": "u", "refund_opponent": "u"},
    "CHALLENGE_CLOSED": {"challenge_id": "id"},
    "CHALLENGE_OUTCOME_PROPOSED": {
        "challenge_id": "id",
        "proposer": "m",
        "outcome": "e:proposal",
        "event_time": "t?",
        "evidence_hashes": "L:h",
        "window_ends_at": "t",
    },
    "CHALLENGE_DISPUTED": {
        "challenge_id": "id",
        "disputed_by": "m",
        "claim_hash": "h",
        "decider": "m?",
        "agreement_deadline": "t?",
    },
    "CHALLENGE_DECIDER_ASSIGNED": {"challenge_id": "id", "decider": "m", "decider_deadline": "t"},
    "CHALLENGE_SETTLED": {
        "challenge_id": "id",
        "outcome": "e:outcome",
        "decided_by": "e:hdecided_by",
        "decision": "e:decision?",
        "void_cause": "e:void?",
        "payout_proposer": "u",
        "payout_opponent": "u",
    },
}
"""Payload fields of every log entry type (§6.3); payloads carry no ``schema`` field."""

ENUMS["logtype"] = tuple(PAYLOAD_FIELDS)
LOG_ENTRY_TYPES: tuple[str, ...] = ENUMS["logtype"]
DOC_SCHEMAS = (
    "yapbet.policy/1",
    "yapbet.rules/1",
    "yapbet.clarification/1",
    "yapbet.evidence/1",
    "yapbet.challenge-terms/1",
)
ACCOUNT_RECEIPT_SCHEMAS = ("yapbet.deposit-receipt/1", "yapbet.grant-receipt/1", "yapbet.withdrawal-receipt/1")
ENVELOPE_FIELDS = ("record", "key_id", "signature")


# --------------------------------------------------------------------------------------------------------------
# Generic validation
# --------------------------------------------------------------------------------------------------------------
def check_value(value: object, spec: str, path: str) -> None:
    """Validate one value against a type spec of the notation above."""
    nullable = spec.endswith("?")
    t = spec[:-1] if nullable else spec
    if value is None:
        if nullable:
            return
        raise fail(ErrorCode.E_BAD_VALUE, f"{path} is null")
    if t in ATOMS:
        if not isinstance(value, str) or not ATOMS[t].fullmatch(value):
            raise fail(ErrorCode.E_BAD_VALUE, path)
        if t in ("u", "i") and abs(int(value)) > UINT_MAX:
            raise fail(ErrorCode.E_BAD_VALUE, path)
        if t == "addr" and parse_address(value) is None:
            raise fail(ErrorCode.E_BAD_VALUE, f"{path}: not a canonical {ADDRESS_HRP} Bech32m address")
        if t == "t":
            try:
                datetime.strptime(value, TIMESTAMP_FORMAT)
            except ValueError:
                raise fail(ErrorCode.E_BAD_VALUE, path) from None
    elif t == "b":
        if not isinstance(value, bool):
            raise fail(ErrorCode.E_BAD_VALUE, path)
    elif t.startswith("e:"):
        if not isinstance(value, str) or value not in ENUMS[t[2:]]:
            raise fail(ErrorCode.E_BAD_VALUE, path)
    elif t.startswith("L:"):
        if not isinstance(value, list):
            raise fail(ErrorCode.E_BAD_VALUE, path)
        for i, x in enumerate(value):
            check_value(x, t[2:], f"{path}[{i}]")
    elif t.startswith("r:"):
        check_record(value, t[2:], path)
    elif t.startswith("o:"):
        check_fields(value, OBJECTS[t[2:]], path)
    elif t.startswith("env:"):
        check_envelope(value, t[4:], path)
    elif t in ("item", "leafitem"):
        schema = value.get("schema") if isinstance(value, dict) else None
        allowed = ["yapbet.prediction-leaf/1", "yapbet.vote/1"]
        if t == "item":
            allowed.append("yapbet.payout-line/1")
        if not isinstance(schema, str) or schema not in allowed:
            raise fail(ErrorCode.E_SCHEMA_MISMATCH, path)
        check_record(value, schema, path)
    elif t == "doc":
        schema = value.get("schema") if isinstance(value, dict) else None
        if not isinstance(schema, str) or schema not in DOC_SCHEMAS:
            raise fail(ErrorCode.E_SCHEMA_MISMATCH, path)
        check_record(value, schema, path)
    elif t == "logitem":
        check_log_item(value, path)
    else:
        raise AssertionError(f"unknown type spec {spec}")


def check_fields(obj: object, fields: Mapping[str, str], path: str) -> None:
    """Fixed-field object: unknown fields, then missing fields, then each value in definition order."""
    if not isinstance(obj, dict):
        raise fail(ErrorCode.E_BAD_VALUE, path)
    extra = sorted(set(obj) - set(fields))
    if extra:
        raise fail(ErrorCode.E_UNKNOWN_FIELD, f"{path}.{extra[0]}")
    missing = [k for k in fields if k not in obj]
    if missing:
        raise fail(ErrorCode.E_MISSING_FIELD, f"{path}.{missing[0]}")
    for k, t in fields.items():
        if t != "const":
            check_value(obj[k], t, f"{path}.{k}")


def check_record(obj: object, schema: str, path: str = "$") -> Record:
    """Validate ``obj`` as a record of the expected ``schema`` (structure and cross-field rules).

    Returns the object typed as :data:`Record`. Does not run the profile checks; call
    :func:`yapbet_canonical.encoding.check_profile` first on untrusted input (as every procedure does).
    """
    if not isinstance(obj, dict) or obj.get("schema") != schema or schema not in RECORD_FIELDS:
        raise fail(ErrorCode.E_SCHEMA_MISMATCH, f"{path} expected {schema}")
    check_fields(obj, RECORD_FIELDS[schema], path)
    rule = SEMANTIC_RULES.get(schema)
    if rule:
        rule(obj, path)
    return obj


def check_envelope(env: object, schema: str, path: str = "$") -> Record:
    """Validate a signed envelope ``{record, key_id, signature}`` (§4.5) whose record has ``schema``."""
    if not isinstance(env, dict):
        raise fail(ErrorCode.E_BAD_VALUE, path)
    extra = sorted(set(env) - set(ENVELOPE_FIELDS))
    if extra:
        raise fail(ErrorCode.E_UNKNOWN_FIELD, f"{path}.{extra[0]}")
    for k in ENVELOPE_FIELDS:
        if k not in env:
            raise fail(ErrorCode.E_MISSING_FIELD, f"{path}.{k}")
    check_record(env["record"], schema, f"{path}.record")
    check_value(env["key_id"], "h", f"{path}.key_id")
    check_value(env["signature"], "sig", f"{path}.signature")
    return env


def check_payload(payload: object, entry_type: str, path: str = "$") -> Record:
    """Validate a log payload of the given entry type (§6.3)."""
    if entry_type not in PAYLOAD_FIELDS:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: unknown entry type")
    check_fields(payload, PAYLOAD_FIELDS[entry_type], path)
    assert isinstance(payload, dict)
    return payload


def check_log_item(item: object, path: str = "$") -> Record:
    """Validate a log item ``{entry, payload}``: header record, then the payload of its type (if present)."""
    if not isinstance(item, dict):
        raise fail(ErrorCode.E_BAD_VALUE, path)
    extra = sorted(set(item) - {"entry", "payload"})
    if extra:
        raise fail(ErrorCode.E_UNKNOWN_FIELD, f"{path}.{extra[0]}")
    for k in ("entry", "payload"):
        if k not in item:
            raise fail(ErrorCode.E_MISSING_FIELD, f"{path}.{k}")
    entry = check_record(item["entry"], "yapbet.log-entry/1", f"{path}.entry")
    if item["payload"] is not None:
        check_payload(item["payload"], entry["type"], f"{path}.payload")
    return item


def require_address(address: object, path: str = "$.address") -> bytes:
    """Validate a canonical ``tyap`` address value (``E_BAD_VALUE`` otherwise) and return its account id."""
    check_value(address, "addr", path)
    assert isinstance(address, str)
    aid = parse_address(address)
    assert aid is not None
    return aid


def check_chain_tx(tx: object, path: str = "$.chain_tx") -> Record:
    """Validate an observed YapChain transaction (vectors README): fields, and ``to`` null iff ``BURN``."""
    check_fields(tx, OBJECTS["chaintx"], path)
    assert isinstance(tx, dict)
    if (tx["type"] == "BURN") != (tx["to"] is None):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: to is null iff BURN")
    return tx


# --------------------------------------------------------------------------------------------------------------
# Cross-field rules (all E_BAD_VALUE unless noted)
# --------------------------------------------------------------------------------------------------------------
def _sem_leaf(o: Record, path: str) -> None:
    if (o["seq"] is None) != (o["visibility"] == "NAMES_HIDDEN"):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: seq iff OPEN")
    if o["kind"] == "PREDICTION":
        if o["side"] is None or o["stake"] is None or o["stake"] == "0":
            raise fail(ErrorCode.E_BAD_VALUE, f"{path}: prediction needs side and stake >= 1")
    elif o["side"] is not None or o["stake"] is not None:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: revision has no side/stake")


def _sem_receipt(o: Record, path: str) -> None:
    market = o["kind"] in ("PREDICTION", "FORECAST_REVISION", "VOTE")
    if market != (o["item_type"] == "MARKET"):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: kind/item_type")
    if market:
        if o["leaf"] is None or o["leaf_hash"] is None or o["party_probability"] is not None:
            raise fail(ErrorCode.E_BAD_VALUE, f"{path}: market receipt fields")
        if (o["kind"] == "VOTE") != (o["leaf"]["schema"] == "yapbet.vote/1"):
            raise fail(ErrorCode.E_BAD_VALUE, f"{path}: kind/leaf schema")
    elif o["leaf"] is not None or o["leaf_hash"] is not None or o["log_entry"] is None:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: challenge receipt fields")


def _sem_rotation(o: Record, path: str) -> None:
    if (o["reason"] == "COMPROMISE") != (o["compromised_since"] is not None):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: compromised_since iff COMPROMISE")


_OPEN_SET = ("leaf_count", "total_yes", "total_no")
_OPEN_ST = ("total", "eligible_total", "late_refund_total", "residual", "line_count")


def _sem_tree_size(o: Record, path: str, size_key: str, count_key: str) -> None:
    if o["visibility"] == "OPEN":
        if o[size_key] != o[count_key]:
            raise fail(ErrorCode.E_BAD_VALUE, f"{path}: {size_key} = {count_key} in an OPEN market")
    elif not is_padded_size(int(o[size_key])):
        raise fail(ErrorCode.E_PADDING_INVALID, f"{path}: {size_key} must be a power of two >= 8")


def _sem_set(o: Record, path: str) -> None:
    hidden = o["visibility"] == "NAMES_HIDDEN"
    if any((o[k] is None) != hidden for k in _OPEN_SET) or (o["totals_commitment"] is None) == hidden:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: totals inline iff OPEN, commitment iff NAMES_HIDDEN")
    _sem_tree_size(o, path, "tree_size", "leaf_count")


def _sem_settlement(o: Record, path: str) -> None:
    hidden = o["visibility"] == "NAMES_HIDDEN"
    pools = ("winning_pool", "losing_pool")
    if any((o[k] is None) != hidden for k in _OPEN_ST) or (o["totals_commitment"] is None) == hidden:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: totals inline iff OPEN, commitment iff NAMES_HIDDEN")
    if not hidden and any((o[k] is None) != (o["kind"] == "EVENT_VOID") for k in pools):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: pools null iff EVENT_VOID")
    if hidden and any(o[k] is not None for k in pools):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: pools hidden")
    _sem_tree_size(o, path, "output_tree_size", "line_count")


def _sem_line(o: Record, path: str) -> None:
    if (o["first_seq"] is None) != (o["visibility"] == "NAMES_HIDDEN"):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: first_seq iff OPEN")


def _sem_amount(o: Record, path: str) -> None:
    if o["amount"] == "0":
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: amount >= 1")


def _sem_withdrawal(o: Record, path: str) -> None:
    final = o["stage"] == "FINAL"
    if any((o[k] is None) == final for k in ("from_address", "tx_id", "height", "block_time")):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: chain fields iff FINAL")
    g, n, f, r = (int(o[k]) for k in ("gross", "net", "fee", "returned"))
    ok = {
        "REQUESTED": r == 0 and g == n + f,
        "FINAL": g == n + f + r,
        "REJECTED": r == g and g == n + f,
    }[o["stage"]]
    if n < 1 or not ok or o["issued_at"] < o["requested_at"]:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: withdrawal amounts")


def _sem_anchor(o: Record, path: str) -> None:
    if o["as_of"] != period_end(int(o["period"])) or o["signed_at"] < o["as_of"]:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: as_of = end of period, signed_at >= as_of")


def _sem_anchor_proof(o: Record, path: str) -> None:
    if (o["leaf"] is None) != (o["leaf_index"] is None) or (o["leaf"] is None and o["path"]):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: leaf, leaf_index and path together")


def _sem_report(o: Record, path: str) -> None:
    addrs = [r["address"] for r in o["reserves"]]
    liab = o["liabilities"]
    lt = sum(int(liab[k]) for k in OBJECTS["liabilities"])
    rt = sum(int(r["balance"]) for r in o["reserves"])
    if (
        not addrs
        or len(set(addrs)) != len(addrs)
        or addrs != sorted(addrs)
        or o["reserve_total"] != str(rt)
        or o["liabilities_total"] != str(lt)
        or o["signed_at"] < o["as_of"]
        or rt != lt + int(o["operator_fees"]) + int(o["grant_budget"]) + int(o["operator_equity"])
    ):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: reserve report arithmetic")
    if not is_padded_size(int(o["balances_tree_size"])):
        raise fail(ErrorCode.E_PADDING_INVALID, f"{path}: balances_tree_size")


def _sem_addresses(o: Record, path: str) -> None:
    addrs = [a["address"] for a in o["addresses"]]
    roles = [a["role"] for a in o["addresses"]]
    if addrs != sorted(set(addrs)) or roles.count("ANCHOR") != 1 or roles.count("HOT") < 1:
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: unique sorted addresses, one ANCHOR, at least one HOT")


def _sem_balance_line(o: Record, path: str) -> None:
    if int(o["total"]) != int(o["available"]) + int(o["in_play"]) + int(o["pending_withdrawal"]):
        raise fail(ErrorCode.E_BAD_VALUE, f"{path}: total = available + in_play + pending_withdrawal")


SEMANTIC_RULES: dict[str, Callable[[Record, str], None]] = {
    "yapbet.prediction-set/1": _sem_set,
    "yapbet.settlement/1": _sem_settlement,
    "yapbet.prediction-leaf/1": _sem_leaf,
    "yapbet.receipt/1": _sem_receipt,
    "yapbet.key-rotation/1": _sem_rotation,
    "yapbet.payout-line/1": _sem_line,
    "yapbet.deposit-receipt/1": _sem_amount,
    "yapbet.grant-receipt/1": _sem_amount,
    "yapbet.withdrawal-receipt/1": _sem_withdrawal,
    "yapbet.anchor/1": _sem_anchor,
    "yapbet.anchor-proof/1": _sem_anchor_proof,
    "yapbet.reserve-report/1": _sem_report,
    "yapbet.balance-line/1": _sem_balance_line,
    "yapbet.addresses/1": _sem_addresses,
}


# --------------------------------------------------------------------------------------------------------------
# Encode / decode / build
# --------------------------------------------------------------------------------------------------------------
def validate_record(record: object, schema: str) -> Record:
    """Profile checks, then structure checks of ``schema`` (§2.6 order); returns the validated record."""
    check_profile(record)
    return check_record(record, schema)


def encode_record(record: object, schema: str) -> bytes:
    """Validate ``record`` as ``schema`` and return its canonical bytes ``JCS(record)``."""
    return canonicalize(validate_record(record, schema))


def decode_record(data: str | bytes, schema: str) -> Record:
    """Strictly parse JSON text and validate it as a record of the expected ``schema``."""
    return validate_record(parse_json(data), schema)


def hash_record(record: object, schema: str) -> bytes:
    """``record_hash`` of a record after validating it as the expected ``schema`` (§4.3)."""
    rec = validate_record(record, schema)
    if schema in CONTAINER_SCHEMAS:
        raise ValueError(f"{schema} is a container and is never hashed")
    return record_hash(rec)


def build_record(schema: str, **fields: Any) -> Record:
    """Construct a record: prepend ``schema``, validate everything and return it.

    Raises :class:`yapbet_canonical.errors.VerificationError` if the fields do not form a valid record.
    """
    rec: Record = {"schema": schema, **fields}
    return validate_record(rec, schema)


def build_payload(entry_type: str, **fields: Any) -> Record:
    """Construct and validate a log payload of ``entry_type``."""
    check_profile(fields)
    return check_payload(dict(fields), entry_type)


def build_log_item(
    *,
    community_id: str,
    index: int,
    prev_hash: str,
    entry_type: str,
    logged_at: str,
    payload: Record,
) -> tuple[Record, str]:
    """Build a log item ``{entry, payload}`` and return it with its ``entry_hash`` (hex, §6.1)."""
    check_payload(payload, entry_type)
    header = build_record(
        "yapbet.log-entry/1",
        community_id=community_id,
        index=str(index),
        prev_hash=prev_hash,
        type=entry_type,
        logged_at=logged_at,
        payload_hash=payload_hash(payload).hex(),
    )
    return {"entry": header, "payload": payload}, record_hash(header).hex()


def entry_hash(header: object) -> str:
    """``entry_hash = H("YAPBET/v1/log-entry", JCS(header))`` of a validated log-entry header (hex)."""
    return hash_record(header, "yapbet.log-entry/1").hex()


def content_sha256(content: bytes) -> str:
    """Plain SHA-256 of evidence content bytes (``content_sha256``, §5.7), lower-case hex."""
    return sha256(content).hex()


__all__ = [
    "ACCOUNT_RECEIPT_SCHEMAS",
    "CONTAINER_SCHEMAS",
    "DOC_SCHEMAS",
    "ENUMS",
    "LOG_ENTRY_TYPES",
    "OBJECTS",
    "PAYLOAD_FIELDS",
    "RECORD_FIELDS",
    "SCHEMA_IDS",
    "SIGNED_SCHEMAS",
    "build_log_item",
    "build_payload",
    "build_record",
    "check_chain_tx",
    "check_envelope",
    "check_fields",
    "check_log_item",
    "check_payload",
    "check_record",
    "check_value",
    "content_sha256",
    "decode_record",
    "encode_record",
    "entry_hash",
    "hash_record",
    "require_address",
    "validate_record",
]
