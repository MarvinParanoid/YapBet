"""M1.6 shared foundation (docs/spec/m1.6-integration-contracts.md): the operation list and router owners after the
split, the pseudonym primitive (random, race-safe, never reused), names-hidden leaves/receipts/padded commitments on
``yapbet_canonical``, the scoring-input record, the visibility guard, the grant e-mail lock order (D75), the draft
hash, the market rate-limit catalogue, Hypothesis kept out of the production closure, and the leak crawler."""

from __future__ import annotations

import ast
import threading
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg_pool import ConnectionPool
from yapbet_canonical import derive_pmid, record_hash
from yapbet_canonical.verify import InclusionContext, verify_inclusion

from tests.markets.world import World, make_world, market_body
from tests.support import leak_crawler
from tests.support.testdb import TestDatabase
from tests.test_m13_foundation import _openapi_operations
from tests.test_m15_foundation import M15_OPERATIONS
from yapbet.api.routes import ROUTERS
from yapbet.db.tx import LockLevel, LockOrderViolation, LockTracker
from yapbet.errors import InternalError, NotFound
from yapbet.evidence import grant_email, private_leaves
from yapbet.ledger import escrow
from yapbet.markets import core, drafts, pseudonyms, scoring_inputs, visibility
from yapbet.platform import limits

SRC = Path(__file__).resolve().parents[1] / "src" / "yapbet"
BACKEND = Path(__file__).resolve().parents[1]

# --- the M1.6 operation list (contracts §3): operationId -> owner ---------------------------------------------------

_M13_MARKETS_REOWNED = {
    "createMarket": "A6",
    "placePrediction": "B6",
    "listMarketPredictions": "B6",
    "proposeResolution": "B6",
    "openDispute": "B6",
    "decideDispute": "B6",
    "listMarkets": "C6",
    "getMarket": "C6",
    "getDispute": "C6",
    "getMarketSettlement": "C6",
}
M16_NEW: dict[str, str] = {
    **dict.fromkeys(
        [
            "consentToMarket",
            "declineMarketConsent",
            "withdrawMarket",
            "addClarification",
            "cancelMarket",
            "staffListReviewRequests",
            "staffDecideReviewRequest",
            "listMyReviewRequests",
            # D76 (owner follow-up, 2026-12-02): the member's own outcome-influence declaration
            "getMyInfluenceDeclaration",
            "setMyInfluenceDeclaration",
        ],
        "A6",
    ),
    **dict.fromkeys(
        ["quotePrediction", "reviseForecast", "listMyPredictions", "listMyReceipts", "listMyInclusionProofs"], "B6"
    ),
    **dict.fromkeys(["listComments", "postComment", "deleteComment", "hideComment", "listCommunityActivity"], "C6"),
}
M16_OPERATIONS: dict[str, str] = {op: _M13_MARKETS_REOWNED.get(op, o) for op, o in M15_OPERATIONS.items()} | M16_NEW
# M1.7 (contracts §8.1): the 16 challenge operations, each owned by the stream that mounted it. Nine are new in M1.7; the
# seven M1.3 operations are re-owned by the streams (A creation/reads/acceptance, B settlement read, C outcome).
_M17_A = ("createChallenge", "getChallenge", "quoteChallengeAcceptance", "acceptChallenge", "listChallenges",
          "listMyChallenges", "getChallengePreferences", "updateChallengePreferences")  # fmt: skip
_M17_B = ("declineChallenge", "withdrawChallenge", "consentToCancelChallenge", "getChallengeSettlement")
_M17_C = ("proposeChallengeOutcome", "confirmChallengeOutcome", "disputeChallengeOutcome", "decideChallenge")
M17_OWNERS: dict[str, str] = {
    **dict.fromkeys(_M17_A, "A7"),
    **dict.fromkeys(_M17_B, "B7"),
    **dict.fromkeys(_M17_C, "C7"),
}
M17_OPERATIONS: dict[str, str] = M16_OPERATIONS | M17_OWNERS
# M1.8 (integration, contracts §2.3): every M1.8 operation is mounted by the router of the stream that built it, except
# the deprecated ``claimDispute``: no stub may move YAP
M18_OWNERS: dict[str, str] = {
    "castDisputeVote": "A8",
    "getEvidence": "A8",
    "nominateChallengeDecider": "B8",
    "staffRemoveMarket": "B8",
    "staffRemoveChallenge": "B8",
    "staffCloseCommunity": "B8",  # D117
    "getCommunityClosure": "B8",  # D117 (progress read)
    "declineChallengeArbitration": "B8",  # D118
    **dict.fromkeys(
        ["reportContent", "staffListReports", "staffGetReport", "staffDecideReport", "staffRemoveComment",
         "staffRemoveEvidence", "staffRevealIdentity", "listNotifications", "markNotificationsRead", "listMyTasks"],
        "C8",
    ),
}  # fmt: skip
M18_NOT_MOUNTED = frozenset({"claimDispute"})  # deprecated (D107); D117 and D118 are implemented
# Standalone alpha (Stream B, docs/spec/standalone-contract.md): the capabilities document and the two staff operations
STANDALONE_OWNERS: dict[str, str] = {
    "getCapabilities": "SB",
    "staffGetEconomy": "SB",
    "staffIssueInternalCurrency": "SB",
}
M18_OPERATIONS: dict[str, str] = M17_OPERATIONS | M18_OWNERS | STANDALONE_OWNERS
# M1.9 (stream A): D86 draft revisions are mounted by the markets router, the basic boards by their own router
M19_OWNERS: dict[str, str] = {
    "reviseMarketDraft": "A9",
    "listMarketDraftRevisions": "A9",
    "listSeasons": "A9",
    "getResultsBoard": "A9",
    "getForecastingBoard": "A9",
}
M19_OPERATIONS: dict[str, str] = M18_OPERATIONS | M19_OWNERS
ROUTER_OWNERS: dict[str, frozenset[str]] = {
    "auth": frozenset({"A"}),
    "users": frozenset({"A"}),
    "communities": frozenset({"B"}),
    "wallet": frozenset({"C"}),
    "staff": frozenset({"C", "SB"}),
    "markets": frozenset({"A6", "A9"}),
    "challenges": frozenset({"A7", "B7"}),
    "challenge_preferences": frozenset({"A7"}),
    "challenge_exits": frozenset({"B7"}),
    "challenge_outcome": frozenset({"C7"}),
    "verification": frozenset({"F", "B", "B6"}),
    "staff_accounts": frozenset({"A"}),
    "staff_communities": frozenset({"B", "B8"}),
    "predictions": frozenset({"B6"}),
    "market_resolution": frozenset({"B6"}),
    "market_reads": frozenset({"C6"}),
    "comments": frozenset({"C6"}),
    "activity": frozenset({"C6"}),
    "staff_moderation": frozenset({"A6"}),
    "market_votes": frozenset({"A8"}),
    "market_evidence": frozenset({"A8"}),
    "reports": frozenset({"C8"}),
    "tasks": frozenset({"C8"}),
    "notifications": frozenset({"C8"}),
    "staff_reveal": frozenset({"C8"}),
    "challenge_decider": frozenset({"B8"}),
    "staff_removals": frozenset({"B8"}),
    "capabilities": frozenset({"SB"}),
    "boards": frozenset({"A9"}),
}


def test_the_m16_operation_list_is_the_m15_list_plus_20_operations_of_the_openapi_document() -> None:
    ops = _openapi_operations()
    # gap analysis §2: 91 + 15 + 3 (DEC-5 / D67) + 2 (D76: get/setMyInfluenceDeclaration, M1.6 integration CR-A2)
    assert len(M16_NEW) == 20 and len(M16_OPERATIONS) == 111
    assert not set(M16_NEW) & set(M15_OPERATIONS)
    assert sorted(set(M16_OPERATIONS) - set(ops)) == []
    assert "F" not in {M16_OPERATIONS[op] for op in _M13_MARKETS_REOWNED}


def test_router_registry_has_one_router_per_area_with_known_owners() -> None:
    assert [area for area, _ in ROUTERS] == list(ROUTER_OWNERS)
    assert len({id(r) for _, r in ROUTERS}) == len(ROUTERS)
    assert all(r.prefix == "/api/v1" for _, r in ROUTERS)


def test_every_mounted_route_is_an_operation_of_its_router_owner() -> None:
    """Each router mounts only operations of the M1.6 list owned by its stream, at the OpenAPI path and method
    (generalised from the M1.5 test: streams A6/B6/C6 own the split M1.3 market routers)."""
    by_route = {route: op for op, route in _openapi_operations().items()}
    problems = []
    for area, router in ROUTERS:
        for route in router.routes:
            for method in getattr(route, "methods", set()) - {"HEAD"}:
                op = by_route.get((method, route.path))  # type: ignore[attr-defined]
                if op is None or M19_OPERATIONS.get(op) not in ROUTER_OWNERS[area]:
                    problems.append(f"{area}: {method} {route.path} -> {op}")  # type: ignore[attr-defined]
    assert problems == []


def _mounted_operations() -> dict[str, str]:
    by_route = {route: op for op, route in _openapi_operations().items()}
    out: dict[str, str] = {}
    for area, router in ROUTERS:
        for route in router.routes:
            for method in getattr(route, "methods", set()) - {"HEAD"}:
                op = by_route.get((method, route.path))  # type: ignore[attr-defined]
                assert op is not None, (area, method, route.path)  # type: ignore[attr-defined]
                assert op not in out, f"{op} is mounted twice ({out[op]} and {area})"
                out[op] = area
    return out


def test_the_m17_operation_set_is_mounted_exactly_and_the_m18_set_is_mounted_but_the_held_items() -> None:
    """contracts §8.1: the 16 challenge operations are mounted once each, by their owner's router; nothing shadows them.
    M1.8: every M1.8 operation (staff closure D117, arbiter refusal D118 included) is mounted by its stream's router;
    the deprecated ``claimDispute`` is declared in the OpenAPI document and not mounted."""
    declared, mounted = _openapi_operations(), _mounted_operations()
    assert len(M17_OWNERS) == 16 and len(M18_OWNERS) == 18
    assert set(M18_OWNERS) | set(M18_NOT_MOUNTED) <= set(declared)
    assert not M18_NOT_MOUNTED & set(mounted)
    assert set(M17_OWNERS) | set(M18_OWNERS) <= set(mounted)
    assert all(M17_OWNERS[op] in ROUTER_OWNERS[mounted[op]] for op in M17_OWNERS)
    assert all(M18_OWNERS[op] in ROUTER_OWNERS[mounted[op]] for op in M18_OWNERS)
    assert set(M19_OWNERS) <= set(mounted)
    assert set(mounted) <= set(M19_OPERATIONS)  # nothing mounted outside the cumulative list
    # every challenge operation of the document is mounted
    assert {op for op in declared if "hallenge" in op and op not in M18_NOT_MOUNTED} <= set(mounted)


def test_the_market_package_split_keeps_one_module_per_owner() -> None:
    """contracts §2.1: the M1.3 service is gone; stream modules import the core, the core imports stream modules only
    at its hook points (lazily, inside the dispatching functions)."""
    markets = SRC / "markets"
    assert not (markets / "service.py").exists()
    tree = ast.parse((markets / "core.py").read_text(encoding="utf-8"))
    top = [n for n in tree.body if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("yapbet.markets")]
    assert top == []
    lazy = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "yapbet.markets"
        for alias in node.names
    }
    assert lazy == {"lifecycle", "commitments", "aggregates", "forecasts", "decider", "notify"}  # M1.8: D107, D111


# --- pseudonyms (D70, 0009 a) ----------------------------------------------------------------------------------------


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


def _market(w: World, members: int = 3) -> tuple[UUID, UUID, list[Any]]:
    people = [w.member(f"m{i}", fund=50 * 1_000_000) for i in range(members)]
    cid = w.community(people[0], people[1:])
    resp = people[0].post(f"/api/v1/communities/{cid}/markets", market_body(w, cid))
    assert resp.status_code == 201, resp.text
    return cid, UUID(resp.json()["data"]["market_id"]), people


@pytest.mark.db
def test_pseudonyms_are_random_six_digit_labels_assigned_once(world: World) -> None:
    cid, mid, people = _market(world, 12)
    with world.tx() as tx:
        t = tx.now()
        first = [
            pseudonyms.assign(tx, k_member=world.ctx.k_member, market_id=mid, community_id=cid, user_id=p.user_id, t=t)
            for p in people
        ]
        again = pseudonyms.assign(
            tx, k_member=world.ctx.k_member, market_id=mid, community_id=cid, user_id=people[0].user_id, t=t
        )
    labels = [p.label for p in first]
    assert all(p.created for p in first) and not again.created and again.label == labels[0]
    assert all(pseudonyms.LABEL_MIN <= n <= pseudonyms.LABEL_MAX for n in labels) and len(set(labels)) == len(labels)
    assert labels != sorted(labels)  # not handed out in order (probability of a sorted draw of 12: 1 / 12!)
    assert len({n // 1000 for n in labels}) > 1  # not consecutive either
    assert first[0].pmid == world.scalar("SELECT pmid FROM market_pseudonym WHERE user_id = %s", people[0].user_id)
    with pytest.raises(Exception, match="permission denied"), world.tx() as tx:  # app role: no DELETE grant
        tx.execute("DELETE FROM market_pseudonym WHERE market_id = %s", (mid,))  # never reused: never deleted


@pytest.mark.db
def test_concurrent_first_actions_of_one_member_converge_on_one_pseudonym(world: World) -> None:
    cid, mid, people = _market(world, 3)
    target = people[1].user_id
    barrier = threading.Barrier(6)
    results: list[int] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            with world.tx() as tx:
                t = tx.now()
                barrier.wait(5)
                p = pseudonyms.assign(
                    tx, k_member=world.ctx.k_member, market_id=mid, community_id=cid, user_id=target, t=t
                )
                results.append(p.label)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(20)
    assert errors == [] and len(results) == 6 and len(set(results)) == 1
    assert world.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s", mid) == 1


@pytest.mark.db
def test_labels_are_independent_across_markets_and_a_prediction_gets_one(world: World) -> None:
    people = [world.member(f"p{i}", fund=50 * 1_000_000) for i in range(3)]
    cid = world.community(people[0], people[1:])
    labels = set()
    for _ in range(6):
        resp = people[0].post(f"/api/v1/communities/{cid}/markets", market_body(world, cid))
        mid = resp.json()["data"]["market_id"]
        assert (
            people[1]
            .post(
                f"/api/v1/markets/{mid}/predictions", {"side": "YES", "stake": "1000000", "influence_declaration": "NO"}
            )
            .status_code
            == 201
        )
        labels.add(
            world.scalar(
                "SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", mid, people[1].user_id
            )
        )
    assert len(labels) > 1  # six independent draws from 900 000 values
    assert (
        world.scalar(
            "SELECT count(*) FROM market_position p LEFT JOIN market_pseudonym s USING (market_id, user_id) WHERE s.label IS NULL"
        )
        == 0
    )


# --- names-hidden leaves, receipts and padded commitments (0009 b) ----------------------------------------------------


@pytest.mark.db
def test_names_hidden_receipt_references_an_existing_head_and_writes_no_log_entry(world: World) -> None:
    cid, mid, people = _market(world, 4)
    entries_before = world.scalar("SELECT next_idx FROM log_head WHERE community_id = %s", cid)
    with world.tx() as tx:
        t = tx.now()
        p = pseudonyms.assign(
            tx, k_member=world.ctx.k_member, market_id=mid, community_id=cid, user_id=people[2].user_id, t=t
        )
        leaf = private_leaves.names_hidden_leaf(
            community_id=cid, market_id=mid, kind="PREDICTION", pmid=p.pmid, side="NO", stake=1_000_000,
            probability=None, accepted_at=t, rules_hash=core.rules_hash(tx, mid),
        )  # fmt: skip
        source = uuid7()
        leaf_hash = private_leaves.record_leaf(
            tx, market_id=mid, community_id=cid, seq=1, kind="PREDICTION", source_id=source, leaf=leaf, t=t
        )
        summary = private_leaves.issue_receipt(
            tx, world.signer, community_id=cid, user_id=people[2].user_id, recipient_cmid=world.cmid(cid, people[2]),
            market_id=mid, source_id=source, leaf=leaf, t=t,
        )  # fmt: skip
    assert leaf["seq"] is None and leaf["visibility"] == "NAMES_HIDDEN" and leaf["participant"] == p.pmid
    assert leaf_hash == record_hash(leaf)
    assert world.scalar("SELECT next_idx FROM log_head WHERE community_id = %s", cid) == entries_before
    resp = people[2].get(f"/api/v1/receipts/{summary['receipt_id']}")
    assert resp.status_code == 200, resp.text
    record = resp.json()["data"]["record"]
    assert record["log_entry"] is None and int(record["head"]["index"]) == entries_before - 1
    assert people[1].get(f"/api/v1/receipts/{summary['receipt_id']}").status_code == 404


@pytest.mark.db
def test_commitment_secrets_are_created_once_and_proofs_verify_with_the_canonical_library(world: World) -> None:
    cid, mid, _ = _market(world, 2)
    with world.tx() as tx:
        t = tx.now()
        s1 = private_leaves.commitment_secret(tx, market_id=mid, community_id=cid, tree="PREDICTION_SET", t=t)
        s2 = private_leaves.commitment_secret(tx, market_id=mid, community_id=cid, tree="PREDICTION_SET", t=t)
    assert s1 == s2 and "redacted" in repr(s1) and s1.pad_salt.hex() not in repr(s1)
    leaves = [_leaf(cid, mid, i) for i in range(5)]
    tree = private_leaves.padded_tree([record_hash(x) for x in leaves], s1)
    assert tree.tree_size == 8
    for leaf in leaves:
        proof = private_leaves.inclusion_proof(
            tree="PREDICTION_SET", community_id=cid, market_id=mid, padded=tree, item=leaf
        )
        ctx = InclusionContext("PREDICTION_SET", str(cid), str(mid), tree_size=8, visibility="NAMES_HIDDEN")
        assert verify_inclusion(proof, tree.root.hex(), ctx).item_hash == record_hash(leaf).hex()
    totals = private_leaves.set_totals(
        community_id=cid, market_id=mid, leaf_count=5, total_yes=3, total_no=2, secret=s1
    )
    assert totals["salt"] == s1.totals_salt.hex()
    for role in ("yapbet_readonly", "yapbet_maintenance"):  # the application role only (0009 b)
        with world.db.admin() as conn:
            conn.execute(f"SET ROLE {role}")
            with pytest.raises(Exception, match="permission denied"):
                conn.execute("SELECT pad_salt FROM yapbet.market_commitment_secret").fetchall()


def _leaf(cid: UUID, mid: UUID, i: int) -> dict[str, Any]:
    return private_leaves.names_hidden_leaf(
        community_id=cid, market_id=mid, kind="PREDICTION" if i % 2 == 0 else "FORECAST_REVISION",
        pmid=derive_pmid(b"\x01" * 32, str(mid), str(UUID(int=100 + i))), side="YES" if i % 2 == 0 else None, stake=1_000_000 + i if i % 2 == 0 else None,
        probability=None if i % 2 == 0 else 50, accepted_at=datetime(2026, 12, 2, 12, 0, i, tzinfo=UTC),
        rules_hash="ab" * 32,
    )  # fmt: skip


@settings(max_examples=40, deadline=None)
@given(n=st.integers(min_value=0, max_value=40), salt=st.binary(min_size=32, max_size=32))
def test_padded_trees_hide_the_count_and_prove_every_real_item(n: int, salt: bytes) -> None:
    """Property (D46, PRV-H2): P = max(8, 2^k) ≥ n, items sorted by hash, every real item proves against the root."""
    cid, mid = UUID(int=1), UUID(int=2)
    leaves = [_leaf(cid, mid, i) for i in range(n)]
    secret = private_leaves.CommitmentSecret(salt, salt[::-1])
    tree = private_leaves.padded_tree([record_hash(x) for x in leaves], secret)
    assert tree.tree_size >= max(8, n) and tree.tree_size & (tree.tree_size - 1) == 0
    assert list(tree.items) == sorted(tree.items)
    for leaf in leaves[:5]:
        proof = private_leaves.inclusion_proof(
            tree="PREDICTION_SET", community_id=cid, market_id=mid, padded=tree, item=leaf
        )
        ctx = InclusionContext("PREDICTION_SET", str(cid), str(mid), tree_size=tree.tree_size)
        verify_inclusion(proof, tree.root.hex(), ctx)


# --- scoring inputs (reputation §2, D64, D73) -------------------------------------------------------------------------

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _rev(user: UUID, seq: int, minutes: int, p: int | None) -> scoring_inputs.Revision:
    return scoring_inputs.Revision(uuid4(), user, seq, T0 + timedelta(minutes=minutes), p)


def test_scoring_inputs_follow_the_qualifying_revision_rules() -> None:
    a, b, c, subject = UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4)
    close = T0 + timedelta(hours=1)
    revs = [
        _rev(a, 1, 1, 70), _rev(a, 4, 30, 80), _rev(a, 9, 60, 10),  # t = close: does not qualify (exclusive)
        _rev(b, 2, 5, 40), _rev(b, 5, 50, None),  # withdrawn: not scored
        _rev(c, 3, 10, 30),  # zero-stake forecaster: scored, stake_free
        _rev(subject, 6, 20, 90),  # D36: never scored
    ]  # fmt: skip
    preds = [scoring_inputs.PredictionFact(a, T0 + timedelta(minutes=1))]
    out = scoring_inputs.score_inputs(
        settlement_kind="WINNER", outcome="YES", close_at=close, event_time=None, settled_at=close + timedelta(days=1),
        names_hidden=False, subject_id=subject, revisions=revs, predictions=preds,
    )  # fmt: skip
    by = {s.user_id: s for s in out}
    assert set(by) == {a, c}
    assert by[a].probability == 80 and by[a].brier_e4 == 400 and not by[a].stake_free
    assert by[c].probability == 30 and by[c].brier_e4 == 4900 and by[c].stake_free
    assert by[a].season == "2026-Q4"
    for kind, outcome in (("EVENT_VOID", "INVALID"), ("EVENT_VOID", "CANCELLED")):
        assert scoring_inputs.score_inputs(
            settlement_kind=kind, outcome=outcome, close_at=close, event_time=None, settled_at=close,
            names_hidden=False, subject_id=None, revisions=revs, predictions=preds,
        ) == []  # fmt: skip
    # an event time before close moves the cutoff (and the stake-free test with it)
    early = scoring_inputs.score_inputs(
        settlement_kind="ONE_SIDED_REFUND", outcome="NO", close_at=close, event_time=T0 + timedelta(minutes=1),
        settled_at=close, names_hidden=True, subject_id=None, revisions=revs, predictions=preds,
    )  # fmt: skip
    assert [(s.user_id, s.probability, s.stake_free) for s in early] == []  # nothing strictly before t = +1 min


@given(
    ps=st.lists(st.tuples(st.integers(0, 120), st.one_of(st.none(), st.integers(1, 99))), min_size=1, max_size=12),
    outcome=st.sampled_from(["YES", "NO"]),
)
def test_qualifying_revision_is_the_latest_before_the_cutoff(ps: list[tuple[int, int | None]], outcome: str) -> None:
    user = UUID(int=7)
    revs = [_rev(user, i + 1, minute, p) for i, (minute, p) in enumerate(sorted(ps, key=lambda x: x[0]))]
    close = T0 + timedelta(minutes=60)
    q = scoring_inputs.qualifying_revision(revs, user, close)
    before = [r for r in revs if r.t < close]
    assert q == (max(before, key=lambda r: r.seq) if before else None)
    out = scoring_inputs.score_inputs(
        settlement_kind="NO_STAKES", outcome=outcome, close_at=close, event_time=None, settled_at=close,
        names_hidden=False, subject_id=None, revisions=revs, predictions=[],
    )  # fmt: skip
    if q is None or q.probability is None:
        assert out == []
    else:
        o = 100 if outcome == "YES" else 0
        assert out[0].brier_e4 == (q.probability - o) ** 2 and out[0].stake_free


# --- visibility guard -----------------------------------------------------------------------------------------------


@pytest.mark.db
def test_visibility_guard_hides_pending_consent_markets_from_everyone_but_creator_and_subject(world: World) -> None:
    cid, mid, people = _market(world, 4)
    creator, subject, other, outsider = people[0], people[1], people[2], world.member("outsider")
    pending = uuid7()
    world.owner.execute(
        """INSERT INTO yapbet.market (id, community_id, policy_version, created_by_user_id, resolver_user_id,
                  subject_user_id, visibility, ambiguity_rule, status, close_at, resolve_by, consent_deadline,
                  last_event_at, created_at, next_due_at)
           SELECT %s, %s, 1, %s, %s, %s, 'OPEN', 'INVALID', 'PENDING_CONSENT', n + interval '2 days',
                  n + interval '3 days', n + interval '2 days' - interval '15 minutes', n, n,
                  n + interval '2 days' - interval '15 minutes' FROM (SELECT yb_now() n) x""",
        (pending, cid, creator.user_id, creator.user_id, subject.user_id),
    )
    with world.tx() as tx:  # ACC-5 (Q5): every market has its escrow account, also while it awaits consent
        escrow.open_market_escrow(tx, pending, cid)
    with world.pool.connection() as conn:
        assert visibility.member_access(conn, pending, creator.user_id).subject_id == subject.user_id
        assert visibility.member_access(conn, pending, subject.user_id).status == "PENDING_CONSENT"
        for who in (other, outsider):
            with pytest.raises(NotFound):
                visibility.member_access(conn, pending, who.user_id)
        with pytest.raises(NotFound):
            visibility.member_access(conn, mid, outsider.user_id)
        m = visibility.member_access(conn, mid, other.user_id)
    hidden = core.Market(**{**{f: getattr(m, f) for f in m.__dataclass_fields__}, "visibility": "NAMES_HIDDEN"})
    assert visibility.shows_identities(m, visibility.Channel.COMMENTS)
    assert not any(visibility.shows_identities(hidden, ch) for ch in visibility.Channel)
    with pytest.raises(InternalError):
        visibility.require_open(hidden, "settlement view")
    assert visibility.participant_ref(hidden, member_ref={"member_id": "x"}, label=123456) == {
        "author_kind": "PSEUDONYM",
        "pseudonym": 123456,
    }
    with pytest.raises(InternalError):
        core.leaves(world.pool.connection().__enter__(), hidden)  # Open leaves never for a names-hidden market


# --- grant e-mail identifiers (D75, 0009 f) ---------------------------------------------------------------------------


def test_grant_email_locks_are_taken_in_ascending_order() -> None:
    t = LockTracker(strict=True)
    for h in sorted([b"\x02" * 32, b"\x01" * 32]):
        t.check(LockLevel.GRANT_EMAIL, h.hex())
    t.check(LockLevel.LEDGER_ACCOUNTS, "a")
    descending = LockTracker(strict=True)
    descending.check(LockLevel.GRANT_EMAIL, (b"\x02" * 32).hex())
    with pytest.raises(LockOrderViolation):
        descending.check(LockLevel.GRANT_EMAIL, (b"\x01" * 32).hex())
    after_ledger = LockTracker(strict=True)
    after_ledger.check(LockLevel.LEDGER_ACCOUNTS, "a")
    with pytest.raises(LockOrderViolation):
        after_ledger.check(LockLevel.GRANT_EMAIL, (b"\x01" * 32).hex())


@pytest.mark.db
def test_the_first_issuance_wins_a_granted_identifier(world: World) -> None:
    a, b = world.member("a"), world.member("b")
    shared, other = b"\x07" * 32, b"\x08" * 32
    with world.tx() as tx:
        grant_email.record_provisional(tx, a.user_id, shared)
        grant_email.record_provisional(tx, b.user_id, shared)  # many accounts may hold one provisional hash
        grant_email.record_provisional(tx, b.user_id, shared)  # idempotent
    with world.tx() as tx:
        assert grant_email.lock(tx, [other, shared, shared]) == [shared, other]
        assert grant_email.provisional_hashes(tx, a.user_id) == [shared]
        assert grant_email.granted_to_others(tx, a.user_id, [shared]) == []
        grant_email.record_granted(tx, a.user_id, shared)
        grant_email.record_granted(tx, a.user_id, shared)  # idempotent for the owner
    with world.tx() as tx:
        assert grant_email.granted_to_others(tx, b.user_id, [shared, other]) == [shared]
        with pytest.raises(grant_email.GrantedElsewhereError):
            grant_email.record_granted(tx, b.user_id, shared)


@pytest.mark.db
def test_concurrent_credits_on_one_identifier_serialise_and_one_wins(world: World) -> None:
    """Two crediting transactions that share a hash: the advisory lock serialises them; the second sees the first's
    GRANTED row and refuses (the D75 order: lock, read, decide, write)."""
    users = [world.member(f"c{i}").user_id for i in range(2)]
    shared = b"\x09" * 32
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def credit(user: UUID) -> None:
        with world.tx() as tx:
            barrier.wait(5)
            grant_email.lock(tx, [shared])
            if grant_email.granted_to_others(tx, user, [shared]):
                outcomes.append("REFUSED")
                return
            grant_email.record_granted(tx, user, shared)
            outcomes.append("GRANTED")

    threads = [threading.Thread(target=credit, args=(u,)) for u in users]
    for th in threads:
        th.start()
    for th in threads:
        th.join(20)
    assert sorted(outcomes) == ["GRANTED", "REFUSED"]
    assert world.scalar("SELECT count(*) FROM grant_email_exclusion WHERE email_hash = %s", shared) == 1


# --- consent drafts, rate limits, dependencies -------------------------------------------------------------------------


def test_draft_hash_binds_every_term() -> None:
    base = drafts.DraftTerms(
        community_id=UUID(int=1), market_id=UUID(int=2), version=1, question="Will Bob ship it?", yes_means="Shipped",
        source_text="Release notes", close_at=T0, resolve_by=T0 + timedelta(days=1), ambiguity_rule="INVALID",
        visibility="OPEN", creator_id=UUID(int=3), resolver_id=UUID(int=3), reviewer_id=None, subject_id=UUID(int=4),
        policy_version=1, creator_influence="NO",
    )  # fmt: skip
    h = drafts.draft_hash(base)
    assert len(h) == 32 and drafts.draft_hash(base) == h
    changes = {"version": 2, "question": "Will Bob ship it?!", "close_at": T0 + timedelta(seconds=1),
               "subject_id": UUID(int=5), "creator_influence": "YES", "reviewer_id": UUID(int=6)}  # fmt: skip
    for name, value in changes.items():
        assert drafts.draft_hash(_with(base, name, value)) != h, name


def _with(terms: drafts.DraftTerms, name: str, value: Any) -> drafts.DraftTerms:
    fields = {f: getattr(terms, f) for f in terms.__dataclass_fields__}
    return drafts.DraftTerms(**{**fields, name: value})


def test_market_rate_limits_are_in_the_catalogue() -> None:
    expected = {
        "market_create.user_community_day": (10, 86400),
        "market_create.user_day": (20, 86400),
        "prediction.user_minute": (60, 60),
        "prediction.user_day": (500, 86400),
        "forecast_revision.user_market_hour": (30, 3600),
        "comment.user_minute": (10, 60),
        "comment.user_day": (200, 86400),
        "comment.user_item_hour": (30, 3600),
    }
    assert {k: (r.count, int(r.window.total_seconds())) for k, r in limits.CATALOG.items() if k in expected} == expected


def test_hypothesis_is_a_test_only_dependency() -> None:
    """Hypothesis is pinned in the dev group only (never a runtime dependency) and the application never imports it;
    the production closure is checked with ``uv export --no-dev`` in the contracts (§5.9)."""
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    assert not any(d.startswith("hypothesis") for d in project["project"]["dependencies"])
    assert "hypothesis==6.170.27" in project["dependency-groups"]["dev"]
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert not any(x == "hypothesis" or x.startswith("hypothesis.") for x in names), path


# --- the leak crawler ----------------------------------------------------------------------------------------------


def test_scan_text_finds_global_markers_scoped_markers_and_pseudonym_mappings() -> None:
    m = leak_crawler.Markers.member(
        user_id=UUID(int=9), email="x@test.invalid", display_name="Xena", member_id="mid-x", pseudonym=482913
    )
    assert leak_crawler.scan_text('{"a": "x@test.invalid"}', m, protected=False, where="t") != []
    assert leak_crawler.scan_text('{"name": "Xena"}', m, protected=False, where="t") == []  # allowed off protected
    assert [f.kind for f in leak_crawler.scan_text('{"name": "Xena"}', m, protected=True, where="t")] == [
        "DISPLAY_NAME"
    ]
    assert leak_crawler.scan_text('{"author_pseudonym": 482913, "body": "hi"}', m, protected=True, where="t") == []
    mapped = leak_crawler.scan_text('{"pseudonym": 482913, "member_id": "mid-x"}', m, protected=False, where="t")
    assert "PSEUDONYM_MAPPING" in {f.kind for f in mapped}
    assert [f.kind for f in leak_crawler.scan_text("label=482913 user=Xena", m, protected=False, where="log")] == [
        "PSEUDONYM_MAPPING"
    ]


@pytest.mark.db
def test_the_crawler_drives_every_mounted_get_route_and_detects_identities(world: World) -> None:
    """Self-test on an Open market (identities are legitimately shown there, so the crawler must find them when the
    market's routes are declared protected) — and no global marker (user id, e-mail) of X reaches any route."""
    cid, mid, people = _market(world, 3)
    x, viewer = people[1], people[2]
    assert (
        x.post(
            f"/api/v1/markets/{mid}/predictions", {"side": "YES", "stake": "1000000", "influence_declaration": "NO"}
        ).status_code
        == 201
    )
    email, name = world.rows("SELECT email, display_name FROM app_user WHERE id = %s", x.user_id)[0]
    markers = leak_crawler.Markers.member(
        user_id=x.user_id, email=email, display_name=name, cmid=world.cmid(cid, x), member_id=world.member_id(cid, x)
    )
    report = leak_crawler.crawl(
        world.app,
        lambda url, query: viewer.client.get(url, params=query),
        params={"community_id": str(cid), "market_id": str(mid)},
        markers=markers,
        protected=lambda template, _url: "{market_id}" in template,
        queries={"/api/v1/communities/{community_id}/markets": [{"view": v} for v in ("OPEN", "MINE")]},
    )
    assert len(report.visited) >= 10 and report.skipped  # routes with other ids are reported, not silently skipped
    kinds = {(f.kind, f.route.split("?")[0]) for f in report.findings}
    assert ("MEMBER_ID", f"GET /api/v1/markets/{mid}/predictions") in kinds  # an Open market names X: detected
    assert not [f for f in report.findings if f.kind in ("USER_ID", "EMAIL")]  # never anywhere
