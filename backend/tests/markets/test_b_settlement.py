"""Stream B of M1.6 — commitments and settlement (D46, D63, canonical §5.4–§5.6a, §7.1, §10.3/§10.4/§10.7): the
padded names-hidden C3 and C5, members' own leaf and payout-line proofs verified with ``libs/canonical`` only, the
auditor's padded-tree check, the void settlement of a creator cancel in both visibilities, the economic vectors
(T-ECO-01…03 pure replays; T-ECO-01 ``CANCELLED`` and names-hidden database paths), and leak checks on B's surfaces
(T-PRV-27). C owns the global leak suite."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from yapbet_canonical import build_record, compute_settlement, record_hash, settlement_input_commitment
from yapbet_canonical.verify import InclusionContext, verify_inclusion, verify_padded_tree, verify_settlement

from tests.markets.test_b_forecasts import settle_via_proposal
from tests.markets.test_b_predictions import (
    VECTORS,
    close_now,
    five,
    forecast,
    make_market,
    predict,
    verified_receipt,
)
from tests.markets.test_f_vectors import _community, _drain, _entries, _expected, _users
from tests.markets.world import DAY, YAP, Member, World, code
from yapbet.evidence import private_leaves
from yapbet.ledger.settlement import ChallengeTerms, challenge_payouts
from yapbet.markets import commitments, core, resolution_slice
from yapbet.markets.predictions import place_prediction
from yapbet.resolution.proposals import EvidenceIn

pytestmark = pytest.mark.db

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _ts(us: int) -> str:
    return (BASE + timedelta(microseconds=us)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def entry_payload(w: World, entry_type: str, source: UUID) -> tuple[int, dict[str, Any]]:
    row = w.rows("SELECT idx, payload FROM log_entry WHERE entry_type = %s AND source_id = %s", entry_type, source)
    assert len(row) == 1, (entry_type, source)
    return int(row[0][0]), json.loads(bytes(row[0][1]))


def void(w: World, m: core.Market) -> None:
    with w.tx() as tx:
        commitments.void_settlement(tx, w.ctx, core.lock_market(tx, m.id), void_cause="CREATOR_CANCELLED", t=tx.now())


def secrets_of(w: World, mid: UUID) -> list[str]:
    """Every operator-only secret of the market (pad and totals salts, line salts) as hex."""
    out = [bytes(x).hex() for row in w.rows("SELECT pad_salt, totals_salt FROM market_commitment_secret "
                                            "WHERE market_id = %s", mid) for x in row]  # fmt: skip
    out += [bytes(s).hex() for (s,) in w.rows(
        "SELECT l.salt FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id WHERE s.market_id = %s "
        "AND l.salt IS NOT NULL", mid)]  # fmt: skip
    return out


# --- names-hidden C3, leaf proofs and the auditor check ----------------------------------------------------------------


def test_t_prv_27_names_hidden_c3_and_own_leaf_proofs_verify(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    receipts: dict[str, list[str]] = {"bob": [], "carol": []}
    for who, name, side in ((bob, "bob", "YES"), (carol, "carol", "NO"), (bob, "bob", "YES"), (carol, "carol", "NO"),
                            (bob, "bob", "YES")):  # fmt: skip
        r = predict(who, m.id, side, YAP, probability=60, declaration="NO")
        receipts[name].append(r.json()["data"]["receipt"]["receipt_id"])
    for p in (30, None, 35, 40):
        receipts["carol"].append(forecast(carol, m.id, p).json()["data"]["receipt"]["receipt_id"])
    assert forecast(dave, m.id, 70).status_code == 201  # zero-stake
    early = bob.get(f"/api/v1/markets/{m.id}/inclusion-proofs")
    assert early.status_code == 409 and code(early) == "INVALID_STATE"
    close_now(w, m)
    idx, closed = entry_payload(w, "MARKET_CLOSED", m.id)
    cp = closed["checkpoint"]
    assert (cp["visibility"], cp["leaf_count"], cp["total_yes"], cp["total_no"]) == ("NAMES_HIDDEN", None, None, None)
    assert cp["tree_size"] == "16" and cp["totals_commitment"]  # 10 real leaves padded to 16
    # members verify their own leaves (procedure (c)) against the logged root, with the published formats only
    ctx = InclusionContext("PREDICTION_SET", str(cid), str(m.id), tree_size=16, visibility="NAMES_HIDDEN")
    for who, name in ((bob, "bob"), (carol, "carol")):
        page = who.get(f"/api/v1/markets/{m.id}/inclusion-proofs", limit=2).json()
        proofs = page["data"]
        while page["next_cursor"]:
            page = who.get(f"/api/v1/markets/{m.id}/inclusion-proofs", limit=2, cursor=page["next_cursor"]).json()
            proofs += page["data"]
        assert sorted(p["receipt_id"] for p in proofs) == sorted(receipts[name])
        for p in proofs:
            assert p["closed_entry_index"] == idx
            verified = verify_inclusion(p["record"], cp["root"], ctx)
            leaf = verified_receipt(w, who, p["receipt_id"], cid, m.id)["leaf"]
            assert verified.item == leaf  # the proven item is the receipt's leaf, salt included
    assert erin.get(f"/api/v1/markets/{m.id}/inclusion-proofs").json()["data"] == []  # nothing of others
    # the auditor (procedure (f)) recomputes P and the root from every real item and pad_salt; totals open
    secret = w.rows("SELECT pad_salt, totals_salt FROM market_commitment_secret WHERE market_id = %s "
                    "AND tree = 'PREDICTION_SET'", m.id)[0]  # fmt: skip
    leaves = [
        json.loads(bytes(b))["leaf"]
        for (b,) in w.rows(
            "SELECT r.body FROM receipt r JOIN private_leaf p ON p.source_id = r.source_id WHERE p.market_id = %s", m.id
        )
    ]
    audit = verify_padded_tree("PREDICTION_SET", leaves, bytes(secret[0]).hex(), cp["tree_size"], cp["root"])
    assert audit.tree_size == 16
    totals = build_record("yapbet.set-totals/1", community_id=str(cid), market_id=str(m.id), leaf_count="10",
                          total_yes=str(3 * YAP), total_no=str(2 * YAP), salt=bytes(secret[1]).hex())  # fmt: skip
    assert record_hash(totals).hex() == cp["totals_commitment"]
    # Open markets: no proofs (their leaves are log entries), in every state
    om = make_market(w, alice, cid)
    assert bob.get(f"/api/v1/markets/{om.id}/inclusion-proofs").json()["data"] == []


def test_d63_names_hidden_settlement_lines_only_to_their_owner(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    for who, side, stake in ((bob, "YES", 3), (carol, "NO", 2), (dave, "NO", 1), (bob, "YES", 1)):
        assert predict(who, m.id, side, stake * YAP, declaration="NO" if who is not bob or stake == 3 else None
                       ).status_code == 201  # fmt: skip
    assert forecast(erin, m.id, 20).status_code == 201
    settle_via_proposal(w, alice, m, "YES")
    _, settled = entry_payload(w, "MARKET_SETTLED", m.id)
    st = settled["settlement"]
    assert settled["lines"] == [] and settled["checkpoint"] is None
    assert all(st[k] is None for k in ("total", "eligible_total", "late_refund_total", "winning_pool", "losing_pool",
                                       "residual", "line_count"))  # fmt: skip
    assert st["output_tree_size"] == "8" and st["kind"] == "WINNER" and st["totals_commitment"]
    row = w.rows("SELECT input_commitment, output_commitment FROM settlement WHERE market_id = %s", m.id)[0]
    assert bytes(row[1]).hex() == st["output_root"]
    assert bytes(row[0]) == settlement_input_commitment(bytes.fromhex(st["checkpoint_hash"]),
                                                        bytes.fromhex(st["resolution_hash"]))  # fmt: skip
    # exact integer payout: T = 7, W = 4: bob 4/4 · 7 = 7 YAP; carol and dave lose
    assert w.balance(bob) == 103 * YAP and w.balance(carol) == 98 * YAP and w.balance(dave) == 99 * YAP
    ctx = InclusionContext("PAYOUT_LINES", str(cid), str(m.id), tree_size=8, visibility="NAMES_HIDDEN")
    with w.pool.connection() as conn:
        mm = core.get(conn, m.id)
        assert mm is not None
        own = {who.name: commitments.own_settlement_line(conn, mm, who.user_id) for who in (bob, carol, dave, erin)}
    assert own["Erin"] is None  # a zero-stake forecaster has no line
    pmids = dict(w.rows("SELECT user_id, pmid FROM market_pseudonym WHERE market_id = %s", m.id))
    for who in (bob, carol, dave):
        got = own[who.name]
        assert got is not None
        line = verify_inclusion(got["proof"], st["output_root"], ctx).item
        assert line == got["line"] and line["first_seq"] is None and line["participant"] == pmids[who.user_id]
    assert (own["Bob"] or {})["line"]["stake_total"] == str(4 * YAP)
    assert (own["Bob"] or {})["line"]["amount"] == str(7 * YAP)
    # the auditor recomputes C5 and opens the totals
    sec = w.rows("SELECT pad_salt, totals_salt FROM market_commitment_secret WHERE market_id = %s "
                 "AND tree = 'PAYOUT_LINES'", m.id)[0]  # fmt: skip
    lines = [x["line"] for x in own.values() if x is not None]
    assert verify_padded_tree("PAYOUT_LINES", lines, bytes(sec[0]).hex(), "8", st["output_root"]).tree_size == 8
    totals = build_record("yapbet.settlement-totals/1", community_id=str(cid), market_id=str(m.id),
                          total=str(7 * YAP), eligible_total=str(7 * YAP), late_refund_total="0",
                          winning_pool=str(4 * YAP), losing_pool=str(3 * YAP), residual="0", line_count="3",
                          salt=bytes(sec[1]).hex())  # fmt: skip
    assert record_hash(totals).hex() == st["totals_commitment"]
    # the operator keeps the identities (D63: not anonymity from the operator)
    assert w.scalar("SELECT count(*) FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id "
                    "WHERE s.market_id = %s AND l.salt IS NOT NULL", m.id) == 3  # fmt: skip


def test_names_hidden_void_settlement_refunds_and_commits_padded_trees(world: World) -> None:
    w = world
    (alice, bob, carol, _d, erin), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert predict(bob, m.id, "YES", 3 * YAP).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP, probability=10).status_code == 201
    assert forecast(erin, m.id, 50).status_code == 201
    logs_before = w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid)
    void(w, m)
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid) == logs_before + 1  # one entry
    idx, settled = entry_payload(w, "MARKET_SETTLED", m.id)
    assert settled["lines"] == [] and settled["checkpoint"]["visibility"] == "NAMES_HIDDEN"
    assert settled["checkpoint"]["tree_size"] == "8" and settled["resolution"]["void_cause"] == "CREATOR_CANCELLED"
    assert settled["settlement"]["kind"] == "EVENT_VOID" and settled["settlement"]["scored"] is False
    assert w.balance(bob) == w.balance(carol) == 100 * YAP
    assert w.rows("SELECT kind FROM posting WHERE market_id = %s ORDER BY t", m.id)[-1] == ("REFUND",)
    proofs = bob.get(f"/api/v1/markets/{m.id}/inclusion-proofs").json()["data"]
    assert len(proofs) == 1 and proofs[0]["closed_entry_index"] == idx
    ctx = InclusionContext("PREDICTION_SET", str(cid), str(m.id), tree_size=8, visibility="NAMES_HIDDEN")
    verify_inclusion(proofs[0]["record"], settled["checkpoint"]["root"], ctx)
    with pytest.raises(Exception) as again, w.tx() as tx:
        commitments.void_settlement(tx, w.ctx, core.lock_market(tx, m.id), void_cause="CREATOR_CANCELLED", t=tx.now())
    assert getattr(again.value, "code", None) == "INVALID_STATE"


def test_open_void_settlement_with_revisions_verifies_with_the_canonical_recomputation(world: World) -> None:
    """The Open void path commits every leaf — predictions and revisions — so a member recomputes C3 and C5 from the
    log with ``verify_settlement`` (procedure (d))."""
    w = world
    (alice, bob, carol, dave, _e), cid = five(w)
    m = make_market(w, alice, cid)
    assert predict(bob, m.id, "YES", 3 * YAP, probability=70).status_code == 201
    assert forecast(dave, m.id, 40).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP).status_code == 201
    assert forecast(bob, m.id, 75).status_code == 201
    void(w, m)
    _, settled = entry_payload(w, "MARKET_SETTLED", m.id)
    leaves = [json.loads(bytes(p))["leaf"] for (p,) in w.rows(
        "SELECT payload FROM log_entry WHERE community_id = %s AND entry_type IN ('PREDICTION_ACCEPTED', "
        "'FORECAST_REVISED') ORDER BY idx", cid)]  # fmt: skip
    assert [x["seq"] for x in leaves] == ["1", "2", "3", "4"]
    rules = _rules(w, m)
    result = verify_settlement(rules=rules, leaves=leaves, checkpoint=settled["checkpoint"],
                               resolution=settled["resolution"], settlement=settled["settlement"],
                               lines=settled["lines"])  # fmt: skip
    assert result.kind == "EVENT_VOID"
    assert w.balance(bob) == w.balance(carol) == 100 * YAP


def _rules(w: World, m: core.Market) -> dict[str, Any]:
    """Rebuild the stored rules record (salt kept in ``market_rules.salt``) from the test's own market writer."""
    row = w.rows("SELECT salt, commitment_hash FROM market_rules WHERE market_id = %s AND version = 1", m.id)[0]
    opened = entry_payload(w, "MARKET_OPENED", m.id)[1]
    assert bytes(row[1]).hex() == opened["rules_hash"]
    # the test writer's fields (tests.markets.test_b_predictions.make_market)
    pol = w.rows("SELECT min_stake, stake_cap, dispute_window_s, resolver_may_predict, subject_may_predict "
                 "FROM community_policy WHERE community_id = %s AND version = %s", m.community_id, m.policy_version)[0]  # fmt: skip
    creator_cmid = opened["creator"]
    rules = build_record(
        "yapbet.rules/1", community_id=str(m.community_id), market_id=str(m.id), rules_version="1",
        creator=creator_cmid, question="Will the stream B suite pass?", yes_means="Green CI.", source="CI output",
        language="en", close_at=opened["close_at"], resolve_by=_fmt(m.resolve_by), resolver=opened["resolver"],
        reviewer=None, ambiguity_rule="INVALID", visibility=m.visibility, subject=None, subject_consented_at=None,
        resolver_may_predict=bool(pol[3]), subject_may_predict=bool(pol[4]), min_stake=str(pol[0]),
        stake_cap=str(pol[1]), dispute_window_seconds=str(pol[2]), policy_version=str(m.policy_version),
        opened_at=_fmt(m.opened_at), salt=bytes(row[0]).hex(),
    )  # fmt: skip
    assert record_hash(rules).hex() == opened["rules_hash"]
    return dict(rules)


def _fmt(t: datetime | None) -> str:
    assert t is not None
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def test_cr_b1_open_close_with_revisions_verifies_with_the_canonical_recomputation(world: World) -> None:
    w = world
    (alice, bob, carol, _d, _e), cid = five(w)
    m = make_market(w, alice, cid)
    assert predict(bob, m.id, "YES", 3 * YAP).status_code == 201
    assert forecast(bob, m.id, 60).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP).status_code == 201
    settle_via_proposal(w, alice, m, "YES")
    _, closed = entry_payload(w, "MARKET_CLOSED", m.id)
    _, settled = entry_payload(w, "MARKET_SETTLED", m.id)
    leaves = [json.loads(bytes(p))["leaf"] for (p,) in w.rows(
        "SELECT payload FROM log_entry WHERE community_id = %s AND entry_type IN ('PREDICTION_ACCEPTED', "
        "'FORECAST_REVISED') ORDER BY idx", cid)]  # fmt: skip
    verify_settlement(rules=_rules(w, m), leaves=leaves, checkpoint=closed["checkpoint"],
                      resolution=settled["resolution"], settlement=settled["settlement"], lines=settled["lines"])  # fmt: skip


# --- leak checks on B's surfaces -----------------------------------------------------------------------------------------


def test_t_prv_27_no_identity_or_secret_on_bs_surfaces(world: World) -> None:
    """X predicts, revises and forecasts in a names-hidden market that then settles; as every other member and a
    non-member, B's reads (predictions list, quote, own lists, receipts, proofs) and the community log carry no
    identity of X (user id, cmid, pmid), no salt of the market and none of X's leaf hashes; the outbox and audit
    tables hold none of them either. X's own data stays complete."""
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    x = w.member("Xena", fund=50 * YAP)
    w.join(cid, x)
    outsider = w.member("Olga")
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert predict(x, m.id, "YES", 4 * YAP, probability=65).status_code == 201
    assert forecast(x, m.id, 70).status_code == 201
    for who, side in ((bob, "NO"), (carol, "NO"), (dave, "YES")):
        assert predict(who, m.id, side, YAP).status_code == 201
    assert forecast(erin, m.id, 30).status_code == 201
    settle_via_proposal(w, alice, m, "YES")
    pmid = w.scalar("SELECT pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s", m.id, x.user_id)
    label = w.scalar("SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", m.id, x.user_id)
    x_leaves = [json.loads(bytes(b))["leaf_hash"] for (b,) in w.rows(
        "SELECT body FROM receipt WHERE user_id = %s", x.user_id)]  # fmt: skip
    markers = [str(x.user_id), w.cmid(cid, x), w.member_id(cid, x), pmid, *x_leaves, *secrets_of(w, m.id)]
    paths = [
        f"/api/v1/markets/{m.id}/predictions", f"/api/v1/markets/{m.id}/quote?side=YES&stake=1000000",
        f"/api/v1/markets/{m.id}/inclusion-proofs", "/api/v1/users/me/predictions", "/api/v1/users/me/receipts",
        f"/api/v1/users/me/receipts?market_id={m.id}", f"/api/v1/communities/{cid}/log/entries?limit=100",
    ]  # fmt: skip
    for viewer in (alice, bob, carol, dave, erin, outsider):
        for path in paths:
            r = viewer.client.get(path)
            text = r.text + json.dumps(dict(r.headers))
            # X's membership is public (MEMBER_JOINED names X's cmid); nothing after it may name X
            check = [mk for mk in markers if "/log/" not in path or mk not in (w.cmid(cid, x), w.member_id(cid, x))]
            leaked = [mk for mk in check if mk and mk in text]
            assert not leaked, (viewer.name, path, leaked)
            assert f'"pseudonym":{label}' not in text.replace(" ", "")
    opened, _ = entry_payload(w, "MARKET_OPENED", m.id)
    after = b" ".join(bytes(p) for (p,) in w.rows("SELECT payload FROM log_entry WHERE community_id = %s AND idx > %s",
                                                  cid, opened))  # fmt: skip
    assert w.cmid(cid, x).encode() not in after and pmid.encode() not in after
    for table, column in (("outbox_message", "payload"), ("audit_event", "details")):
        dump = w.scalar(f"SELECT coalesce(string_agg({column}::text, ' '), '') FROM {table}")
        assert not [mk for mk in markers if mk in dump], table
    # X's own data: both receipts, the proofs, the own position
    mine = x.get("/api/v1/users/me/receipts", market_id=str(m.id)).json()["data"]
    assert [r["kind"] for r in mine] == ["FORECAST_REVISION", "PREDICTION"]  # newest first
    assert len(x.get(f"/api/v1/markets/{m.id}/inclusion-proofs").json()["data"]) == 2
    assert x.get("/api/v1/users/me/predictions").json()["data"][0]["outcome"] == "WON"


def test_list_my_receipts_own_only_filters_and_cursor(world: World) -> None:
    w = world
    (alice, bob, carol, _d, _e), cid = five(w)
    m1, m2 = make_market(w, alice, cid), make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    for mid in (m1.id, m2.id, m1.id):
        assert predict(bob, mid, "YES", YAP).status_code == 201
    assert forecast(bob, m2.id, 55).status_code == 201
    assert predict(carol, m1.id, "NO", YAP).status_code == 201
    page = bob.get("/api/v1/users/me/receipts", limit=3).json()
    assert len(page["data"]) == 3 and page["next_cursor"]
    rest = bob.get("/api/v1/users/me/receipts", limit=3, cursor=page["next_cursor"]).json()
    every = page["data"] + rest["data"]
    assert len(every) == 4 and len({r["receipt_id"] for r in every}) == 4
    assert [r["issued_at"] for r in every] == sorted((r["issued_at"] for r in every), reverse=True)
    only_m2 = bob.get("/api/v1/users/me/receipts", market_id=str(m2.id)).json()["data"]
    assert {r["subject"]["id"] for r in only_m2} == {str(m2.id)} and len(only_m2) == 2
    assert bob.get("/api/v1/users/me/receipts", community_id=str(UUID(int=7))).json()["data"] == []
    assert code(bob.get("/api/v1/users/me/receipts", market_id="nope")) == "VALIDATION_FAILED"
    assert len(carol.get("/api/v1/users/me/receipts").json()["data"]) == 1
    assert code(carol.get("/api/v1/users/me/receipts", cursor=page["next_cursor"])) == "INVALID_CURSOR"


# --- economic vectors -----------------------------------------------------------------------------------------------------


def _vector_leaves(case: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"seq": str(p["seq"]), "kind": "PREDICTION", "participant": p["member"], "side": p["side"],
             "stake": str(p["stake"]), "accepted_at": _ts(p.get("t_us", p["seq"]))} for p in case["predictions"]]  # fmt: skip


@pytest.mark.parametrize("name", ["pool-settlement.json", "cutoff-settlement.json"])
def test_t_eco_01_02_pure_replay_of_every_case(name: str) -> None:
    cases = json.loads((VECTORS / name).read_text(encoding="utf-8"))["cases"]
    for case in cases:
        res = case["resolution"]
        event = None if res["event_time_us"] is None else _ts(res["event_time_us"])
        summary, lines = compute_settlement(_vector_leaves(case), res["outcome"], event)
        exp = case["expected"]["settlement"]
        got = (summary.kind, summary.reason, summary.scored, int(summary.total), int(summary.eligible_total),
               int(summary.late_refund_total), int(summary.residual))  # fmt: skip
        assert got == (exp["settlement_kind"], exp["settlement_reason"], exp["scored"], exp["total"],
                       exp["eligible_total"], exp["late_refund_total"], exp["residual"]), case["id"]  # fmt: skip
        if exp["settlement_kind"] != "EVENT_VOID":
            assert (int(summary.winning_pool or 0), int(summary.losing_pool or 0)) == (
                exp["winning_pool"], exp["losing_pool"]), case["id"]  # fmt: skip
        want = {ln["member"]: (ln["stake_total"], ln["eligible_stake"], ln["payout"], ln["residual_share"],
                               ln["late_refund"], ln["amount"]) for ln in case["expected"]["lines"]}  # fmt: skip
        have = {ln["participant"]: tuple(int(ln[k]) for k in ("stake_total", "eligible_stake", "payout",
                                                               "residual_share", "late_refund", "amount"))
                for ln in lines}  # fmt: skip
        assert have == want, case["id"]
        assert sum(int(ln["amount"]) for ln in lines) == int(summary.total)  # conservation, exact integer yip


def test_t_eco_03_pure_replay_of_challenge_settlements() -> None:
    cases = json.loads((VECTORS / "challenge-settlement.json").read_text(encoding="utf-8"))["cases"]
    replayed = 0
    for case in cases:
        steps = case["steps"]
        if [s["op"] for s in steps] != ["ACCEPT", "RESOLVE"] or case["expected"]["status"] != "SETTLED":
            continue
        f = steps[0]["amount"]
        a_matched = case["a"] * f // case["c"]
        assert (a_matched, f) == (case["expected"]["a_matched"], case["expected"]["f"]), case["id"]
        terms = ChallengeTerms(UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4), case["proposer_side"], a_matched, f)
        pay_p, pay_o = challenge_payouts(terms, steps[1]["outcome"])
        lines = {ln["member"]: ln["amount"] for ln in case["expected"]["settlement"]["lines"]}
        assert (pay_p, pay_o) == (lines[case["proposer"]], lines[case["opponent"]]), case["id"]
        assert pay_p + pay_o == a_matched + f
        replayed += 1
    assert replayed >= 70


def _pool_case_markets(
    w: World, cases: list[dict[str, Any]], visibility: str
) -> dict[str, tuple[UUID, dict[UUID, str], UUID]]:
    out = {}
    for case in cases:
        names = ["resolver", "watcher", "w2", "w3", *dict.fromkeys(p["member"] for p in case["predictions"])]
        users = _users(w, case, names)
        cid = _community(w, users, case["policy"])
        people = {n: Member(n, u, None, None) for n, u in users.items()}  # type: ignore[arg-type]
        m = make_market(w, people["resolver"], cid, visibility=visibility)
        for p in sorted(case["predictions"], key=lambda p: p["seq"]):
            with w.tx() as tx:
                place_prediction(tx, w.ctx, market_id=m.id, user_id=users[p["member"]], side=p["side"],
                                 stake=int(p["stake"]), declaration="NO")  # fmt: skip
        out[case["id"]] = (m.id, {u: n for n, u in users.items()}, users["resolver"])
    return out


def _check_case(w: World, case: dict[str, Any], mid: UUID, labels: dict[UUID, str]) -> None:
    exp = case["expected"]["settlement"]
    assert _entries(w, labels, market_id=mid) == _expected(case), case["id"]
    row = w.rows("SELECT settlement_kind, settlement_reason, total, residual FROM settlement WHERE market_id = %s", mid)
    assert row == [(exp["settlement_kind"], exp["settlement_reason"], exp["total"], exp["residual"])], case["id"]
    got = {labels[UUID(str(u))]: (int(p), int(r), int(a)) for u, p, r, a in w.rows(
        """SELECT l.user_id, l.payout, l.residual_share, l.amount FROM settlement_line l
             JOIN settlement s ON s.id = l.settlement_id WHERE s.market_id = %s""", mid)}  # fmt: skip
    assert got == {ln["member"]: (ln["payout"], ln["residual_share"], ln["amount"])
                   for ln in case["expected"]["lines"]}, case["id"]  # fmt: skip


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_t_eco_01_cancelled_cases_through_the_void_settlement(world: World, visibility: str) -> None:
    """Every ``CANCELLED`` pool case (the amounts do not depend on the void cause) through the creator-cancel void
    settlement, compared posting by posting and line by line with the vector."""
    w = world
    cases = [c for c in json.loads((VECTORS / "pool-settlement.json").read_text(encoding="utf-8"))["cases"]
             if c["resolution"]["outcome"] == "CANCELLED" and c["policy"] is not None]  # fmt: skip
    assert len(cases) >= 20
    markets = _pool_case_markets(w, cases, visibility)
    for case in cases:
        mid, labels, _ = markets[case["id"]]
        with w.pool.connection() as conn:
            m = core.get(conn, mid)
        assert m is not None
        void(w, m)
        _check_case(w, case, mid, labels)


def test_t_eco_01_names_hidden_database_path_matches_the_vectors(world: World) -> None:
    """Every pool case with outcome YES/NO/INVALID and no event time, settled through the names-hidden path (close →
    proposal → undisputed window → ``settle_names_hidden``): the same postings, rows and lines as the vector."""
    w = world
    cases = [c for c in json.loads((VECTORS / "pool-settlement.json").read_text(encoding="utf-8"))["cases"]
             if c["resolution"]["outcome"] != "CANCELLED" and c["resolution"]["event_time_us"] is None
             and c["policy"] is not None]  # fmt: skip
    markets = _pool_case_markets(w, cases, "NAMES_HIDDEN")
    w.advance_clock(21 * 60)
    _drain(w)
    for case in cases:
        mid, _, resolver = markets[case["id"]]
        with w.tx() as tx:
            resolution_slice.propose(tx, w.ctx, market_id=mid, user_id=resolver, outcome=case["resolution"]["outcome"],
                                     evidence=[EvidenceIn("NOTE", "Vector replay.")])  # fmt: skip
    w.advance_clock(DAY)
    _drain(w)
    for case in cases:
        mid, labels, _ = markets[case["id"]]
        _check_case(w, case, mid, labels)
        _, settled = entry_payload(w, "MARKET_SETTLED", mid)
        assert settled["lines"] == [] and settled["settlement"]["visibility"] == "NAMES_HIDDEN", case["id"]
    assert len(cases) >= 100


def test_private_leaves_secrets_are_created_once_and_redacted(world: World) -> None:
    w = world
    (alice, bob, _c, _d, _e), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert predict(bob, m.id, "YES", YAP).status_code == 201
    close_now(w, m)
    with w.tx() as tx:
        s1 = private_leaves.commitment_secret(tx, market_id=m.id, community_id=cid, tree="PREDICTION_SET", t=tx.now())
    assert repr(s1) == "CommitmentSecret(<redacted>)"
    assert w.scalar("SELECT count(*) FROM market_commitment_secret WHERE market_id = %s", m.id) == 1


def test_d63_names_hidden_dispute_names_the_claimant_by_pmid_and_settles_by_decision(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _e), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN", reviewer=dave)
    assert predict(bob, m.id, "YES", 2 * YAP).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP).status_code == 201
    close_now(w, m)
    assert alice.post(f"/api/v1/markets/{m.id}/resolution",
                      {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "x"}]}).status_code == 201  # fmt: skip
    d = carol.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "WRONG_OUTCOME", "reason": "It was NO.",
                                                        "evidence": [{"kind": "NOTE", "text": "Minutes."}]})  # fmt: skip
    assert d.status_code == 201, d.text
    _, opened = entry_payload(w, "DISPUTE_OPENED", UUID(str(w.scalar("SELECT id FROM dispute"))))
    pmid = w.scalar("SELECT pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s", m.id, carol.user_id)
    assert opened["claimant"] == pmid and w.cmid(cid, carol) not in json.dumps(opened)
    first, _ = entry_payload(w, "MARKET_OPENED", m.id)
    after = b" ".join(bytes(p) for (p,) in w.rows("SELECT payload FROM log_entry WHERE community_id = %s AND idx > %s",
                                                  cid, first))  # fmt: skip
    assert w.cmid(cid, carol).encode() not in after and w.cmid(cid, bob).encode() not in after
    claim = w.rows("SELECT added_by_user_id FROM evidence_item WHERE dispute_claim_id IS NOT NULL")
    assert claim == [(carol.user_id,)]  # the operator keeps who added it (D63)
    dec = dave.post(f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "CHANGE", "outcome": "NO",
                                                                 "reason": "Minutes say NO."})  # fmt: skip
    assert dec.status_code == 200, dec.text
    _, settled = entry_payload(w, "MARKET_SETTLED", m.id)
    assert settled["resolution"]["basis"] == "DISPUTE_DECISION" and settled["lines"] == []
    assert w.balance(carol) == 102 * YAP and w.balance(bob) == 98 * YAP
