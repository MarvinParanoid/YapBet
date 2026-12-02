"""Receipts, the community log and settlements verify end to end with ``libs/canonical`` (M1.3 contracts §3.2, §5;
canonical formats §10): the published key set, receipt signatures, the hash-chained log against signed heads, the
rules commitment carried by every leaf and checkpoint, the inclusion of an own leaf in C3, and the recomputation of
the settlement (procedure (d), with the rules record the creating transaction returned). A tampered receipt fails.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from yapbet_canonical import (
    KeyTimeline,
    VerificationError,
    compute_settlement,
    inclusion_path,
    merkle_root,
    record_hash,
)
from yapbet_canonical.verify import (
    InclusionContext,
    verify_inclusion,
    verify_key_set,
    verify_log,
    verify_receipt,
    verify_settlement,
)

from tests.challenges.test_f_challenges import accept, create
from tests.markets.test_f_market_flows import close, predict, propose
from tests.markets.world import DAY, YAP, Member, World, code, market_body
from yapbet.markets import lifecycle as service

pytestmark = pytest.mark.db


def timeline(w: World) -> tuple[KeyTimeline, dict[str, Any]]:
    """Trust on first use (canonical formats §3.7): the root key from the public key set (fetched without a
    session: the operation is public), then the set verified against it."""
    resp = TestClient(w.app, raise_server_exceptions=False).get("/api/v1/verification/keys")
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "public, max-age=3600"
    key_set = resp.json()["data"]
    root = key_set["record"]["keys"][0]
    tl = KeyTimeline(root["key_id"], root["public_key"], root["activated_at"])
    verify_key_set(key_set, tl, operator_id=w.settings.operator_id)
    assert root["key_id"] == w.signer.key_id
    return tl, key_set


def log_items(w: World, m: Member, cid: UUID) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        page = m.get(f"/api/v1/communities/{cid}/log/entries", from_index=len(items), limit=100).json()["data"]
        items.extend(e["record"] for e in page)
        if len(page) < 100:
            return items


def envelope(obj: dict[str, Any]) -> dict[str, Any]:
    return {"record": obj["record"], "key_id": obj["key_id"], "signature": obj["signature"]}


def test_receipts_log_inclusion_and_settlement_verify_end_to_end(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    cid = w.community(alice, [bob, carol])
    body = market_body(w, cid)
    with w.tx() as tx:  # the service returns the rules record (its salt is not stored, contracts §13 G-10)
        m, rules = service.create(
            tx,
            w.ctx,
            community_id=cid,
            user_id=alice.user_id,
            question=body["question"],
            yes_criteria=body["yes_criteria"],
            source=body["source"],
            close_at=datetime.fromisoformat(body["close_at"]),
            resolve_by=datetime.fromisoformat(body["resolve_by"]),
            ambiguity_rule="INVALID",
            resolver_member_id=None,
            reviewer_member_id=None,
        )
    mid = str(m.id)
    receipts = []
    for who, side, stake in ((bob, "YES", 30), (carol, "NO", 20), (bob, "YES", 5)):
        resp = predict(who, mid, side, stake * YAP)
        assert resp.status_code == 201
        receipts.append((who, resp.json()["data"]["receipt"]["receipt_id"]))
    close(w, {"market_id": mid})
    assert propose(alice, mid, "YES").status_code == 201
    w.advance_clock(DAY)
    assert w.run_worker() == 1

    tl, _ = timeline(w)
    items = log_items(w, bob, cid)
    latest = bob.get(f"/api/v1/communities/{cid}/log/heads/latest").json()["data"]
    assert latest["index"] == len(items) - 1 == int(latest["record"]["index"])
    by_type: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_type.setdefault(it["entry"]["type"], []).append(it)

    # receipts: signature, key validity, leaf hash and binding, Open-receipt rules, the head they carry
    heads = [envelope(latest)]
    for who, rid in receipts:
        got = who.get(f"/api/v1/receipts/{rid}")
        assert got.status_code == 200
        r = got.json()["data"]
        assert r["kind"] == "PREDICTION" and r["subject"] == {"type": "MARKET", "id": mid}
        checked = verify_receipt(envelope(r), tl, community_id=str(cid), item_id=mid, recipient=w.cmid(cid, who))
        rec = checked.record
        assert r["head"]["record"]["index"] == rec["log_entry"]["index"]
        assert r["head"]["entry_hash"] == rec["log_entry"]["entry_hash"]
        heads.append(envelope(r["head"]))
        other = carol if who is bob else bob
        assert other.get(f"/api/v1/receipts/{rid}").status_code == 404  # only the caller's own receipts

    # the whole log against every head received (chain, payload hashes, signatures, key validity)
    result = verify_log(items, heads, tl, community_id=str(cid), operator_id=w.settings.operator_id)
    assert result.verified_to == len(items) - 1
    for who, rid in receipts:
        rec = who.get(f"/api/v1/receipts/{rid}").json()["data"]["record"]
        idx = int(rec["log_entry"]["index"])
        assert result.entry_hashes[idx] == rec["log_entry"]["entry_hash"]
        assert items[idx]["payload"]["leaf"] == rec["leaf"]

    # rules commitment: MARKET_OPENED, every leaf, the checkpoint and the API all name record_hash(rules)
    rules_hash = record_hash(rules).hex()
    assert by_type["MARKET_OPENED"][-1]["payload"]["rules_hash"] == rules_hash
    assert bob.get(f"/api/v1/markets/{mid}").json()["data"]["rules"]["rules_hash"] == rules_hash
    leaves = [
        it["payload"]["leaf"] for it in by_type["PREDICTION_ACCEPTED"] if it["payload"]["leaf"]["market_id"] == mid
    ]
    assert {lf["rules_hash"] for lf in leaves} == {rules_hash}
    checkpoint = by_type["MARKET_CLOSED"][-1]["payload"]["checkpoint"]
    assert checkpoint["rules_hash"] == rules_hash and checkpoint["leaf_count"] == "3"

    # inclusion of Bob's second leaf in C3 (leaf_index = seq − 1)
    hashes = [record_hash(lf) for lf in leaves]
    mine = leaves[2]
    proof = {
        "schema": "yapbet.inclusion-proof/1",
        "tree": "PREDICTION_SET",
        "community_id": str(cid),
        "market_id": mid,
        "leaf_index": "2",
        "tree_size": "3",
        "path": [p.hex() for p in inclusion_path(2, hashes)],
        "item": mine,
    }
    ctx = InclusionContext("PREDICTION_SET", str(cid), mid, tree_size=3, visibility="OPEN")
    assert verify_inclusion(proof, checkpoint["root"], ctx).item_hash == record_hash(mine).hex()
    with pytest.raises(VerificationError):
        verify_inclusion({**proof, "leaf_index": "1"}, checkpoint["root"], ctx)

    # settlement recomputation, procedure (d): C3, C4 and C5 references, figures, lines and output_root
    settled = by_type["MARKET_SETTLED"][-1]["payload"]
    out = verify_settlement(
        rules=rules,
        leaves=leaves,
        checkpoint=checkpoint,
        resolution=settled["resolution"],
        settlement=settled["settlement"],
        lines=settled["lines"],
    )
    assert out.kind == "WINNER"
    summary, lines = compute_settlement(leaves, "YES", None)
    assert [ln["amount"] for ln in settled["lines"]] == [ln["amount"] for ln in lines] == ["55000000", "0"]
    assert settled["settlement"]["output_root"] == merkle_root([record_hash(x) for x in settled["lines"]]).hex()
    stored = w.scalar("SELECT output_commitment FROM settlement WHERE market_id = %s", mid)
    assert bytes(stored).hex() == settled["settlement"]["output_root"]
    assert summary.total == settled["settlement"]["total"] == "55000000"
    with pytest.raises(VerificationError):  # one changed payout line no longer recomputes
        tampered = copy.deepcopy(settled["lines"])
        tampered[1]["amount"] = "1"
        verify_settlement(
            rules=rules,
            leaves=leaves,
            checkpoint=checkpoint,
            resolution=settled["resolution"],
            settlement=settled["settlement"],
            lines=tampered,
        )


def test_a_tampered_receipt_fails_verification(world: World) -> None:
    w = world
    alice, bob = w.member("Alice"), w.member("Bob", fund=10 * YAP)
    cid = w.community(alice, [bob])
    mid = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)).json()["data"]["market_id"]
    rid = predict(bob, mid, "YES", 2 * YAP).json()["data"]["receipt"]["receipt_id"]
    tl, _ = timeline(w)
    env = envelope(bob.get(f"/api/v1/receipts/{rid}").json()["data"])
    verify_receipt(env, tl, community_id=str(cid), item_id=mid, recipient=w.cmid(cid, bob))

    stake = copy.deepcopy(env)
    stake["record"]["leaf"]["stake"] = "20000000"  # any change to the signed record breaks the signature
    side = copy.deepcopy(env)
    side["record"]["leaf"]["side"] = "NO"
    side["record"]["leaf_hash"] = record_hash(side["record"]["leaf"]).hex()  # consistent, but not what was signed
    sig = copy.deepcopy(env)
    sig["signature"] = ("0" if sig["signature"][0] != "0" else "1") + sig["signature"][1:]
    for bad, expected in ((stake, "E_SIGNATURE_INVALID"), (side, "E_SIGNATURE_INVALID"), (sig, "E_SIGNATURE_INVALID")):
        with pytest.raises(VerificationError) as exc:
            verify_receipt(bad, tl, community_id=str(cid), item_id=mid)
        assert exc.value.code.value == expected
    with pytest.raises(VerificationError) as other:
        verify_receipt(env, tl, community_id=str(cid), item_id=str(uuid4()))
    assert other.value.code.value == "E_CONTEXT_MISMATCH"


def test_challenge_receipts_and_log_reads(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=10 * YAP), w.member("Carol", fund=10 * YAP)
    outsider = w.member("Olga")
    cid = w.community(alice, [bob, carol])
    ch = create(w, bob, cid, carol, a=2 * YAP, c=2 * YAP)
    assert accept(carol, ch["challenge_id"], 2 * YAP, 2 * YAP).status_code == 200
    tl, _ = timeline(w)
    for who in (bob, carol):
        rid = w.scalar("SELECT id FROM receipt WHERE user_id = %s AND source_id = %s", who.user_id, ch["challenge_id"])
        r = who.get(f"/api/v1/receipts/{rid}").json()["data"]
        assert r["kind"] == "CHALLENGE" and r["subject"]["type"] == "CHALLENGE"
        rec = verify_receipt(
            envelope(r), tl, community_id=str(cid), item_id=ch["challenge_id"], recipient=w.cmid(cid, who)
        ).record
        entry = bob.get(f"/api/v1/communities/{cid}/log/entries", from_index=rec["log_entry"]["index"], limit=1)
        assert entry.json()["data"][0]["entry_hash"] == rec["log_entry"]["entry_hash"]
        assert entry.json()["data"][0]["entry_type"] == ("CHALLENGE_CREATED" if who is bob else "CHALLENGE_ACCEPTED")
    unknown = outsider.get(f"/api/v1/communities/{uuid4()}/log/entries")
    hidden = outsider.get(f"/api/v1/communities/{cid}/log/entries")
    assert hidden.status_code == unknown.status_code == 404
    assert outsider.get(f"/api/v1/communities/{cid}/log/heads/latest").status_code == 404
    assert code(bob.get(f"/api/v1/communities/{cid}/log/entries", item_id=ch["challenge_id"])) == "VALIDATION_FAILED"
    assert code(bob.get(f"/api/v1/communities/{cid}/log/entries", from_index="-1")) == "VALIDATION_FAILED"
    assert bob.get(f"/api/v1/receipts/{uuid4()}").status_code == 404
