"""Records built by the library's own encoders: JSON Schema validity, round trips, ids, signatures, procedures.

Every key, HMAC key and salt here is TEST-ONLY (derived from public labels).
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from typing import Any

import pytest
from conftest import SCHEMAS_DIR
from hypothesis import given
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

import yapbet_canonical as yc
from yapbet_canonical import ErrorCode, Record, TestSigner, VerificationError, build_record
from yapbet_canonical import verify as v

SCHEMA_BASE = "https://spec.yapbet.invalid/schemas/"
SCHEMA_FILE = {
    "yapbet.policy/1": ("policy", ""),
    "yapbet.rules/1": ("rules", ""),
    "yapbet.prediction-leaf/1": ("prediction-leaf", ""),
    "yapbet.prediction-set/1": ("prediction-set", ""),
    "yapbet.payout-line/1": ("payout-line", ""),
    "yapbet.vote/1": ("vote", ""),
    "yapbet.inclusion-proof/1": ("inclusion-proof", ""),
    "yapbet.anchor-leaf/1": ("anchor-leaf", ""),
    "yapbet.balance-line/1": ("balance-line", ""),
    "yapbet.balance-statement/1": ("balance-statement", ""),
    "yapbet.anchor-proof/1": ("anchor-proof", ""),
}
ENVELOPE_FILE = {
    "yapbet.receipt/1": "receipt",
    "yapbet.head/1": "signed-head",
    "yapbet.anchor/1": "anchor",
    "yapbet.reserve-report/1": "reserve-report",
    "yapbet.addresses/1": "addresses",
    "yapbet.deposit-receipt/1": "deposit-receipt",
    "yapbet.withdrawal-receipt/1": "withdrawal-receipt",
    "yapbet.grant-receipt/1": "grant-receipt",
    "yapbet.key-set/1": "key-set",
}

K_MEMBER = bytes(range(0x80, 0xA0))  # TEST-ONLY
SIGNER = TestSigner(hashlib.sha256(b"TEST-ONLY yapbet-canonical unit-test key").digest())
OTHER = TestSigner(hashlib.sha256(b"TEST-ONLY yapbet-canonical other key").digest())
OPERATOR = "yapbet-unit"
CHAIN = "yapchain-testnet-2"
COMMUNITY = "01942f6e-8a00-7000-8000-0000000000c1"
MARKET = "01942f6e-8a00-7000-8000-0000000000f1"
USER = "01942f6e-8a00-7000-8000-0000000000a1"
T0 = "2027-02-01T09:00:00.000000Z"


def salt(label: str) -> str:
    return hashlib.sha256(b"TEST-ONLY salt " + label.encode()).hexdigest()


def addr(label: str) -> str:
    return yc.encode_address(hashlib.sha256(b"TEST-ONLY account " + label.encode()).digest())


def trust() -> dict[str, Any]:
    return {"root_key": {"key_id": SIGNER.key_id, "public_key": SIGNER.public_key.hex(), "activated_at": T0}}


@cache
def _registry() -> Registry[Any]:
    docs = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS_DIR.glob("*.schema.json")}
    return Registry().with_resources((SCHEMA_BASE + n, Resource.from_contents(d)) for n, d in docs.items())


def schema_errors(obj: object, file: str, pointer: str = "") -> list[str]:
    validator = Draft202012Validator({"$ref": f"{SCHEMA_BASE}{file}.schema.json{pointer}"}, registry=_registry())
    return [e.message for e in validator.iter_errors(obj)]


# --------------------------------------------------------------------------------------------------------------
# Builders for a small names-hidden + Open market world
# --------------------------------------------------------------------------------------------------------------
def cmid(user: str = USER) -> str:
    return yc.derive_cmid(K_MEMBER, COMMUNITY, user)


def rules(visibility: str = "OPEN") -> Record:
    return build_record(
        "yapbet.rules/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        rules_version="1",
        creator=cmid(),
        question="Will the test pass?",
        yes_means="All tests are green.",
        source="CI log",
        language="en",
        close_at="2027-02-02T09:00:00.000000Z",
        resolve_by="2027-02-03T09:00:00.000000Z",
        resolver=cmid(),
        reviewer=None,
        ambiguity_rule="INVALID",
        visibility=visibility,
        subject=None,
        subject_consented_at=None,
        resolver_may_predict=False,
        subject_may_predict=False,
        min_stake="1000000",
        stake_cap="250000000",
        dispute_window_seconds="172800",
        policy_version="1",
        opened_at=T0,
        salt=salt("rules"),
    )


def leaf(i: int, *, hidden: bool, side: str = "YES", stake: str = "1000000") -> Record:
    user = f"01942f6e-8a00-7000-8000-0000000001{i:02d}"
    return build_record(
        "yapbet.prediction-leaf/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        seq=None if hidden else str(i),
        kind="PREDICTION",
        visibility="NAMES_HIDDEN" if hidden else "OPEN",
        participant=yc.derive_pmid(K_MEMBER, MARKET, user) if hidden else cmid(user),
        side=side,
        stake=stake,
        probability="60",
        accepted_at=f"2027-02-01T10:00:{i:02d}.000000Z",
        rules_hash=yc.record_hash(rules("NAMES_HIDDEN" if hidden else "OPEN")).hex(),
        salt=salt(f"leaf{i}"),
    )


def hidden_checkpoint(leaves: list[Record]) -> tuple[Record, yc.PaddedTree]:
    tree = yc.build_padded_tree([yc.record_hash(x) for x in leaves], bytes.fromhex(salt("pad")))
    totals = build_record(
        "yapbet.set-totals/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        leaf_count=str(len(leaves)),
        total_yes=str(sum(int(x["stake"]) for x in leaves if x["side"] == "YES")),
        total_no=str(sum(int(x["stake"]) for x in leaves if x["side"] == "NO")),
        salt=salt("totals"),
    )
    cp = build_record(
        "yapbet.prediction-set/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        visibility="NAMES_HIDDEN",
        rules_hash=leaves[0]["rules_hash"],
        closed_at="2027-02-02T09:00:00.000000Z",
        root=tree.root.hex(),
        tree_size=str(tree.tree_size),
        leaf_count=None,
        total_yes=None,
        total_no=None,
        totals_commitment=yc.record_hash(totals).hex(),
    )
    return cp, tree


def reserve_report_and_lines() -> tuple[Record, list[Record], yc.PaddedTree]:
    lines = [
        build_record(
            "yapbet.balance-line/1",
            operator_id=OPERATOR,
            period="20850",
            account=yc.derive_account(K_MEMBER, f"01942f6e-8a00-7000-8000-0000000002{i:02d}"),
            available=str(1000 * (i + 1)),
            in_play="500",
            pending_withdrawal="0",
            total=str(1000 * (i + 1) + 500),
            salt=salt(f"line{i}"),
        )
        for i in range(3)
    ]
    tree = yc.build_padded_tree([yc.record_hash(x) for x in lines], bytes.fromhex(salt("pad-balances")))
    members = sum(int(x["total"]) for x in lines)
    hot, cold = sorted([addr("HOT"), addr("COLD")])
    reserves = sorted(
        [
            {"address": addr("HOT"), "role": "HOT", "balance": "10000"},
            {"address": addr("COLD"), "role": "COLD", "balance": "5000"},
        ],
        key=lambda r: r["address"],
    )
    report = build_record(
        "yapbet.reserve-report/1",
        operator_id=OPERATOR,
        chain_id=CHAIN,
        period="20850",
        height="123456",
        block_time="2027-02-01T23:59:59.500000Z",
        as_of="2027-02-02T00:00:00.000000Z",
        reserves=reserves,
        reserve_total="15000",
        liabilities={"members": str(members), "suspense": "0"},
        liabilities_total=str(members),
        operator_fees="0",
        grant_budget="1000",
        operator_equity=str(15000 - members - 1000),
        balances_root=tree.root.hex(),
        balances_tree_size=str(tree.tree_size),
        prev_report_hash=None,
        signed_at="2027-02-02T00:10:00.000000Z",
    )
    assert hot != cold
    return report, lines, tree


# --------------------------------------------------------------------------------------------------------------
# JSON Schema validity of library-built records
# --------------------------------------------------------------------------------------------------------------
def test_built_records_validate_against_json_schemas() -> None:
    lvs = [leaf(i, hidden=True, side="YES" if i % 2 else "NO") for i in range(1, 6)]
    cp, tree = hidden_checkpoint(lvs)
    idx, path = tree.proof(yc.record_hash(lvs[0]))
    proof = build_record(
        "yapbet.inclusion-proof/1",
        tree="PREDICTION_SET",
        community_id=COMMUNITY,
        market_id=MARKET,
        leaf_index=str(idx),
        tree_size=str(tree.tree_size),
        path=[p.hex() for p in path],
        item=lvs[0],
    )
    report, lines, btree = reserve_report_and_lines()
    bidx, bpath = btree.proof(yc.record_hash(lines[1]))
    statement = build_record(
        "yapbet.balance-statement/1",
        report=SIGNER.envelope(report),
        line=lines[1],
        leaf_index=str(bidx),
        tree_size=str(btree.tree_size),
        path=[p.hex() for p in bpath],
    )
    plain: list[Record] = [rules(), rules("NAMES_HIDDEN"), *lvs, cp, proof, *lines, statement]
    for rec in plain:
        file, pointer = SCHEMA_FILE[rec["schema"]]
        assert schema_errors(rec, file, pointer) == [], rec["schema"]

    signed: list[Record] = [report, anchor_record(), addresses_record(), deposit_receipt(), receipt_for(lvs[0])]
    for rec in signed:
        env = SIGNER.envelope(rec)
        assert schema_errors(env, ENVELOPE_FILE[rec["schema"]]) == [], rec["schema"]


def test_log_items_validate_against_json_schema() -> None:
    items = small_log()[0]
    for it in items:
        assert schema_errors(it, "log-entry") == []


# --------------------------------------------------------------------------------------------------------------
# Encode / decode
# --------------------------------------------------------------------------------------------------------------
def test_encode_decode_round_trip() -> None:
    r = rules()
    data = yc.encode_record(r, "yapbet.rules/1")
    assert yc.decode_record(data, "yapbet.rules/1") == r
    assert yc.hash_record(r, "yapbet.rules/1") == yc.tagged_hash("YAPBET/v1/rules", data)
    with pytest.raises(VerificationError) as ei:
        yc.decode_record(data, "yapbet.clarification/1")
    assert ei.value.code == ErrorCode.E_SCHEMA_MISMATCH


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda r: r.update(extra="x"), ErrorCode.E_UNKNOWN_FIELD),
        (lambda r: r.pop("salt"), ErrorCode.E_MISSING_FIELD),
        (lambda r: r.update(min_stake="01"), ErrorCode.E_BAD_VALUE),
        (lambda r: r.update(min_stake="9223372036854775808"), ErrorCode.E_BAD_VALUE),
        (lambda r: r.update(close_at="2027-02-30T09:00:00.000000Z"), ErrorCode.E_BAD_VALUE),
        (lambda r: r.update(close_at="2027-02-03T09:00:00Z"), ErrorCode.E_BAD_VALUE),
        (lambda r: r.update(question="Café?"), ErrorCode.E_NOT_NFC),
        (lambda r: r.update(question=""), ErrorCode.E_BAD_VALUE),
        (lambda r: r.update(min_stake=1), ErrorCode.E_JSON_NUMBER),
        (lambda r: r.update(schema="yapbet.rules/2"), ErrorCode.E_SCHEMA_MISMATCH),
    ],
)
def test_invalid_records_are_rejected(mutate: Any, code: ErrorCode) -> None:
    r = rules()
    mutate(r)
    with pytest.raises(VerificationError) as ei:
        yc.encode_record(r, "yapbet.rules/1")
    assert ei.value.code == code


def test_tag_derivation() -> None:
    assert yc.tag_for_schema("yapbet.prediction-leaf/1") == "YAPBET/v1/prediction-leaf"
    assert yc.tag_for_schema("yapbet.settlement-totals/12") == "YAPBET/v12/settlement-totals"
    for bad in ("yapbet.rules/0", "YAPBET.rules/1", "yapbet.rules", "other.rules/1"):
        with pytest.raises(VerificationError):
            yc.tag_for_schema(bad)


# --------------------------------------------------------------------------------------------------------------
# Ids, addresses, signatures, memos
# --------------------------------------------------------------------------------------------------------------
@given(st.uuids(), st.uuids())
def test_member_ids_are_26_base32_chars(a: Any, b: Any) -> None:
    c = yc.derive_cmid(K_MEMBER, str(a), str(b))
    assert len(c) == 26
    assert set(c) <= set("abcdefghijklmnopqrstuvwxyz234567")
    assert c != yc.derive_pmid(K_MEMBER, str(a), str(b))


@given(st.binary(min_size=32, max_size=32))
def test_address_round_trip(account_id: bytes) -> None:
    a = yc.encode_address(account_id)
    assert len(a) == 64
    assert a.startswith("tyap1q")
    assert yc.parse_address(a) == account_id
    assert yc.parse_address(a.upper()) is None
    assert yc.parse_address(yc.encode_address(account_id, "yap")) is None
    flipped = a[:-1] + ("q" if a[-1] != "q" else "p")
    assert yc.parse_address(flipped) is None


@given(st.integers(min_value=0, max_value=2**63 - 1), st.binary(min_size=32, max_size=32))
def test_anchor_memo_round_trip(period: int, root: bytes) -> None:
    memo = yc.encode_anchor_memo(period, root)
    assert len(memo) == 43
    assert memo[:3] == b"YB\x01"
    d = yc.decode_anchor_memo(memo)
    assert (d.version, d.period, d.root) == (1, period, root)


@pytest.mark.parametrize(
    "memo",
    [
        b"",
        b"YB",
        b"XB\x01" + bytes(40),
        b"YB\x02" + bytes(40),
        b"YB\x01" + bytes(41),
        b"YB\x01" + bytes(126),
        b"YB\x01\x80" + bytes(39),
    ],
)
def test_anchor_memo_rejects(memo: bytes) -> None:
    with pytest.raises(VerificationError) as ei:
        yc.decode_anchor_memo(memo)
    assert ei.value.code == ErrorCode.E_ANCHOR_MEMO


def test_signed_bytes_layout() -> None:
    rh = bytes(range(32))
    sb = yc.signed_bytes(SIGNER.key_id, rh)
    assert len(sb) == 84
    assert sb[:20] == b"\x13YAPBET/v1/signature"
    assert sb[20:52] == bytes.fromhex(SIGNER.key_id)
    assert sb[52:] == rh


def test_envelope_signature_and_key_validity() -> None:
    tl = yc.KeyTimeline.from_trust(trust())
    env = SIGNER.envelope(head(0, "00" * 32))
    assert tl.verify_signed(env, env["record"]["signed_at"]).key_id == SIGNER.key_id
    tampered = {**env, "record": {**env["record"], "index": "1"}}
    cases = [
        (tampered, ErrorCode.E_SIGNATURE_INVALID, T0),
        (OTHER.envelope(env["record"]), ErrorCode.E_UNKNOWN_KEY, T0),
        (env, ErrorCode.E_KEY_NOT_ACTIVE, "2027-01-01T00:00:00.000000Z"),
    ]
    for e, code, at in cases:
        out = yc.run_check(tl.verify_signed, e, at)
        assert not out.ok
        assert out.code == code
        assert out.result == code.value


# --------------------------------------------------------------------------------------------------------------
# Procedures on library-built data
# --------------------------------------------------------------------------------------------------------------
def head(index: int, entry_hash: str, signed_at: str = "2027-02-01T09:00:01.000000Z") -> Record:
    return build_record(
        "yapbet.head/1", community_id=COMMUNITY, index=str(index), entry_hash=entry_hash, signed_at=signed_at
    )


def small_log() -> tuple[list[Record], list[Record]]:
    policy = build_record(
        "yapbet.policy/1",
        community_id=COMMUNITY,
        policy_version="1",
        min_stake="1000000",
        stake_cap="250000000",
        dispute_window_seconds="172800",
        resolver_may_predict=False,
        subject_may_predict=False,
        default_visibility="OPEN",
        members_may_invite=False,
        challenges_enabled=True,
        member_markets_allowed=True,
        effective_at=T0,
    )
    payloads = [
        (
            "COMMUNITY_CREATED",
            yc.build_payload(
                "COMMUNITY_CREATED", owner=cmid(), operator_id=OPERATOR, key_id=SIGNER.key_id, policy=policy
            ),
        ),
        ("MEMBER_JOINED", yc.build_payload("MEMBER_JOINED", member=cmid(), role="OWNER", invitation_id=None)),
        (
            "MARKET_OPENED",
            yc.build_payload(
                "MARKET_OPENED",
                market_id=MARKET,
                rules_hash=yc.record_hash(rules()).hex(),
                visibility="OPEN",
                creator=cmid(),
                resolver=cmid(),
                close_at="2027-02-02T09:00:00.000000Z",
            ),
        ),
    ]
    items: list[Record] = []
    heads: list[Record] = []
    prev = yc.ZERO_HASH
    for i, (typ, payload) in enumerate(payloads):
        item, h = yc.build_log_item(
            community_id=COMMUNITY,
            index=i,
            prev_hash=prev,
            entry_type=typ,
            logged_at=f"2027-02-01T09:00:0{i}.000000Z",
            payload=payload,
        )
        assert yc.entry_hash(item["entry"]) == h
        items.append(item)
        heads.append(SIGNER.envelope(head(i, h, f"2027-02-01T09:00:0{i}.500000Z")))
        prev = h
    return items, heads


def test_verify_log_on_built_log() -> None:
    items, heads = small_log()
    r = v.verify_log(items, heads, yc.KeyTimeline.from_trust(trust()), community_id=COMMUNITY, operator_id=OPERATOR)
    assert r.verified_to == 2
    assert r.last_entry_hash == heads[-1]["record"]["entry_hash"]
    swapped = [items[0], items[2], items[1]]
    out = yc.run_check(
        v.verify_log, swapped, heads, yc.KeyTimeline.from_trust(trust()), community_id=COMMUNITY, operator_id=OPERATOR
    )
    assert out.code == ErrorCode.E_CHAIN_INDEX
    withheld = [items[0], {"entry": items[1]["entry"], "payload": None}, items[2]]
    r2 = v.verify_log(withheld, heads, yc.KeyTimeline.from_trust(trust()), community_id=COMMUNITY, operator_id=OPERATOR)
    assert r2.withheld == (1,)


def receipt_for(lf: Record) -> Record:
    return build_record(
        "yapbet.receipt/1",
        community_id=COMMUNITY,
        receipt_id="01942f6e-8a00-7000-8000-0000000003a1",
        kind="PREDICTION",
        item_type="MARKET",
        item_id=MARKET,
        recipient=cmid(),
        issued_at=lf["accepted_at"],
        leaf=lf,
        leaf_hash=yc.record_hash(lf).hex(),
        log_entry=None,
        head={"index": "2", "entry_hash": "11" * 32},
        party_probability=None,
    )


def test_receipt_and_inclusion_of_hidden_leaf() -> None:
    lvs = [leaf(i, hidden=True) for i in range(1, 4)]
    tl = yc.KeyTimeline.from_trust(trust())
    env = SIGNER.envelope(receipt_for(lvs[1]))
    r = v.verify_receipt(env, tl, community_id=COMMUNITY, item_id=MARKET, recipient=cmid())
    assert r.record_hash == yc.record_hash(env["record"]).hex()
    other = yc.run_check(v.verify_receipt, env, tl, community_id=COMMUNITY, item_id=COMMUNITY)
    assert other.code == ErrorCode.E_CONTEXT_MISMATCH

    cp, tree = hidden_checkpoint(lvs)
    idx, path = tree.proof(yc.record_hash(lvs[1]))
    proof = build_record(
        "yapbet.inclusion-proof/1",
        tree="PREDICTION_SET",
        community_id=COMMUNITY,
        market_id=MARKET,
        leaf_index=str(idx),
        tree_size="8",
        path=[p.hex() for p in path],
        item=lvs[1],
    )
    ctx = v.InclusionContext("PREDICTION_SET", COMMUNITY, MARKET, tree_size=8, visibility="NAMES_HIDDEN")
    assert v.verify_inclusion(proof, cp["root"], ctx).item_hash == yc.record_hash(lvs[1]).hex()
    wrong = v.InclusionContext("PREDICTION_SET", COMMUNITY, MARKET, tree_size=16, visibility="NAMES_HIDDEN")
    assert yc.run_check(v.verify_inclusion, proof, cp["root"], wrong).code == ErrorCode.E_PADDING_INVALID

    audit = v.verify_padded_tree("PREDICTION_SET", lvs, salt("pad"), "8", cp["root"])
    assert audit.tree_size == 8
    assert audit.root == cp["root"]
    over = yc.run_check(v.verify_padded_tree, "PREDICTION_SET", lvs, salt("pad"), "16", cp["root"])
    assert over.code == ErrorCode.E_PADDING_INVALID


def test_open_settlement_recomputation() -> None:
    lvs = [
        leaf(1, hidden=False, side="YES", stake="3000000"),
        leaf(2, hidden=False, side="NO", stake="2000000"),
        leaf(3, hidden=False, side="YES", stake="1000000"),
    ]
    r = rules()
    cp = build_record(
        "yapbet.prediction-set/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        visibility="OPEN",
        rules_hash=yc.record_hash(r).hex(),
        closed_at=r["close_at"],
        root=yc.merkle_root([yc.record_hash(x) for x in lvs]).hex(),
        tree_size="3",
        leaf_count="3",
        total_yes="4000000",
        total_no="2000000",
        totals_commitment=None,
    )
    res = build_record(
        "yapbet.resolution/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        checkpoint_hash=yc.record_hash(cp).hex(),
        outcome="YES",
        event_time=None,
        basis="PROPOSAL_UNDISPUTED",
        void_cause=None,
        proposal_entry=None,
        decision_entry=None,
        evidence_hashes=[],
        finalized_at="2027-02-04T09:00:00.000000Z",
    )
    summary, line_fields = yc.compute_settlement(lvs, "YES", None)
    lines = [
        build_record(
            "yapbet.payout-line/1",
            community_id=COMMUNITY,
            market_id=MARKET,
            visibility="OPEN",
            salt=salt(f"pl{i}"),
            **f,
        )
        for i, f in enumerate(line_fields)
    ]
    assert sum(int(x["amount"]) for x in lines) == 6000000
    st_rec = build_record(
        "yapbet.settlement/1",
        community_id=COMMUNITY,
        market_id=MARKET,
        visibility="OPEN",
        checkpoint_hash=yc.record_hash(cp).hex(),
        resolution_hash=yc.record_hash(res).hex(),
        outcome="YES",
        event_time=None,
        kind=summary.kind,
        reason=summary.reason,
        void_cause=None,
        scored=summary.scored,
        rake_bps="0",
        residual_policy="LARGEST_REMAINDER",
        total=summary.total,
        eligible_total=summary.eligible_total,
        late_refund_total=summary.late_refund_total,
        winning_pool=summary.winning_pool,
        losing_pool=summary.losing_pool,
        residual=summary.residual,
        line_count=str(len(lines)),
        totals_commitment=None,
        output_root=yc.merkle_root([yc.record_hash(x) for x in lines]).hex(),
        output_tree_size=str(len(lines)),
        settled_at="2027-02-04T09:00:00.000000Z",
    )
    assert (
        v.verify_settlement(rules=r, leaves=lvs, checkpoint=cp, resolution=res, settlement=st_rec, lines=lines).kind
        == "WINNER"
    )
    bad = [dict(lines[0], payout=str(int(lines[0]["payout"]) + 1)), *lines[1:]]
    out = yc.run_check(
        v.verify_settlement, rules=r, leaves=lvs, checkpoint=cp, resolution=res, settlement=st_rec, lines=bad
    )
    assert out.code == ErrorCode.E_SETTLEMENT_MISMATCH


def test_balance_statement_on_built_report() -> None:
    report, lines, tree = reserve_report_and_lines()
    env = SIGNER.envelope(report)
    tl = yc.KeyTimeline.from_trust(trust())
    rr = v.verify_reserve_report(env, tl, operator_id=OPERATOR, chain_id=CHAIN)
    assert rr.balances_tree_size == 8
    idx, path = tree.proof(yc.record_hash(lines[2]))
    statement = {
        "schema": "yapbet.balance-statement/1",
        "report": env,
        "line": lines[2],
        "leaf_index": str(idx),
        "tree_size": "8",
        "path": [p.hex() for p in path],
    }
    ok = v.verify_balance_statement(statement, tl, operator_id=OPERATOR, chain_id=CHAIN, account=lines[2]["account"])
    assert ok.total == lines[2]["total"]
    other = yc.run_check(
        v.verify_balance_statement, statement, tl, operator_id=OPERATOR, chain_id=CHAIN, account=lines[0]["account"]
    )
    assert other.code == ErrorCode.E_CONTEXT_MISMATCH


def anchor_record() -> Record:
    root = bytes.fromhex("ab" * 32)
    return build_record(
        "yapbet.anchor/1",
        operator_id=OPERATOR,
        chain_id=CHAIN,
        anchor_address=addr("ANCHOR"),
        period="20850",
        as_of=yc.period_end(20850),
        leaf_count="1",
        root=root.hex(),
        memo=yc.encode_anchor_memo(20850, root).hex(),
        prev_anchor_hash=None,
        signed_at="2027-02-02T00:01:00.000000Z",
    )


def addresses_record() -> Record:
    entries = [
        {"role": "HOT", "address": addr("HOT")},
        {"role": "COLD", "address": addr("COLD")},
        {"role": "ANCHOR", "address": addr("ANCHOR")},
    ]
    return build_record(
        "yapbet.addresses/1",
        operator_id=OPERATOR,
        chain_id=CHAIN,
        genesis_hash="cd" * 32,
        addresses=sorted(entries, key=lambda a: a["address"]),
        valid_from=T0,
        prev_publication_hash=None,
    )


def deposit_receipt() -> Record:
    return build_record(
        "yapbet.deposit-receipt/1",
        operator_id=OPERATOR,
        chain_id=CHAIN,
        account=yc.derive_account(K_MEMBER, USER),
        receipt_id="01942f6e-8a00-7000-8000-0000000004a1",
        deposit_id="01942f6e-8a00-7000-8000-0000000004b1",
        tx_id="ef" * 32,
        height="100",
        block_time="2027-02-01T12:00:00.000000Z",
        sender=addr("A"),
        reserve_address=addr("HOT"),
        amount="5000000",
        attribution="DEPOSIT_CODE",
        issued_at="2027-02-01T12:00:05.000000Z",
    )


def test_anchor_addresses_and_account_receipt_on_built_records() -> None:
    tl = yc.KeyTimeline.from_trust(trust())
    a_env = SIGNER.envelope(anchor_record())
    proof: Record = {
        "schema": "yapbet.anchor-proof/1",
        "anchor": a_env,
        "tx_id": None,
        "leaf": None,
        "leaf_index": None,
        "path": [],
    }
    ctx = v.AnchorContext(OPERATOR, CHAIN, addr("ANCHOR"))
    assert v.verify_anchor(proof, tl, ctx).on_chain is False
    pub = v.verify_addresses(
        SIGNER.envelope(addresses_record()), tl, operator_id=OPERATOR, chain_id=CHAIN, genesis_hash="cd" * 32
    )
    assert pub.anchor_address == addr("ANCHOR")
    dep = SIGNER.envelope(deposit_receipt())
    r = v.verify_account_receipt(
        "yapbet.deposit-receipt/1",
        dep,
        tl,
        operator_id=OPERATOR,
        chain_id=CHAIN,
        account=yc.derive_account(K_MEMBER, USER),
    )
    assert r.on_chain is False
    wrong = yc.run_check(
        v.verify_account_receipt,
        "yapbet.grant-receipt/1",
        dep,
        tl,
        operator_id=OPERATOR,
        chain_id=CHAIN,
        account=yc.derive_account(K_MEMBER, USER),
    )
    assert wrong.code == ErrorCode.E_SCHEMA_MISMATCH


def test_account_ids_match_the_accounts_used_by_the_vectors(vector_files: dict[str, Any]) -> None:
    """``derive_ids`` vectors expect only cmid/pmid; cross-check ``account`` against account.json (users A, B)."""
    accounts = {c["input"]["expect"]["account"] for c in vector_files["account.json"]["cases"]}
    derived = {yc.derive_account(K_MEMBER, f"01942f6e-8a00-7000-8000-0000000000{u}") for u in ("a1", "b1")}
    assert derived == accounts
