"""Stream B of M1.6 — predictions through the API on real PostgreSQL 18 (test clock only): P1 in both visibilities with
the optional probability (T-DB P1), the PE-2 precedence table (T-SEC-58), the placement vectors (T-ECO-04),
concurrency against one balance and against closure (T-CONC-01/02/03/46), idempotency, authorization, closed
communities, D76 influence declarations, rate limits, and B's per-person lists.

The helpers at the top are shared by the other ``test_b_*`` files. :func:`make_market` writes a market as stream A's
``createMarket``/consent flow leaves an opened market (both visibilities, optional subject) in one app-role
transaction — a test-only stand-in in B's own test file (contracts §2.4) so that B's tests never wait for A.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest
from yapbet_canonical import KeyTimeline, build_record, record_hash
from yapbet_canonical.verify import verify_receipt

from tests.markets.world import YAP, Member, World, code
from yapbet.errors import NotFound
from yapbet.evidence import log
from yapbet.freeze import flags
from yapbet.ledger import escrow
from yapbet.markets import core, predictions
from yapbet.platform import limits
from yapbet.resolution.common import fmt

pytestmark = pytest.mark.db

VECTORS = Path(__file__).resolve().parents[3] / "docs" / "spec" / "vectors" / "economics"

# --- shared helpers (imported by the other test_b_* files) -------------------------------------------------------------


def make_market(
    w: World,
    creator: Member,
    cid: UUID,
    *,
    visibility: str = "OPEN",
    resolver: Member | None = None,
    reviewer: Member | None = None,
    subject: Member | None = None,
    close_in: float = 20 * 60,
    subject_may_predict: bool = False,
) -> core.Market:
    """An opened market as A leaves it (rules v1 committed, escrow account, ``MARKET_OPENED``). With
    ``subject_may_predict`` the market uses a policy version 2 that allows the subject to predict (REQ-M3)."""
    mid = uuid7()
    res = (resolver or creator).user_id
    version = 2 if subject_may_predict else 1
    with w.tx() as tx:
        now = tx.now()
        if subject_may_predict:
            tx.execute(
                """INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s,
                          resolver_may_predict, subject_may_predict, challenges_enabled, created_by_user_id)
                   SELECT community_id, 2, min_stake, stake_cap, dispute_window_s, resolver_may_predict, true,
                          challenges_enabled, created_by_user_id FROM community_policy
                    WHERE community_id = %s AND version = 1 ON CONFLICT DO NOTHING""",
                (cid,),
            )
        close_at = now + timedelta(seconds=close_in)
        resolve_by = close_at + timedelta(days=2)
        deadline = None if subject is None else min(now + timedelta(hours=72), close_at - timedelta(minutes=15))
        tx.execute(
            """INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id,
                                   reviewer_user_id, subject_user_id, visibility, ambiguity_rule, status, close_at,
                                   resolve_by, consent_deadline, opened_at, last_event_at, last_seq, next_due_at,
                                   created_at, screening_version)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'INVALID', 'OPEN', %s, %s, %s, %s, %s, 0, %s, %s,
                       'screening-2026.12-1')""",
            (mid, cid, version, creator.user_id, res, None if reviewer is None else reviewer.user_id,
             None if subject is None else subject.user_id, visibility, close_at, resolve_by, deadline, now, now,
             close_at, now),
        )  # fmt: skip
        pol = tx.execute(
            "SELECT min_stake, stake_cap, dispute_window_s, resolver_may_predict, subject_may_predict "
            "FROM community_policy WHERE community_id = %s AND version = %s",
            (cid, version),
        ).fetchone()
        assert pol is not None
        salt = secrets.token_bytes(32)
        rules = build_record(
            "yapbet.rules/1", community_id=str(cid), market_id=str(mid), rules_version="1",
            creator=w.cmid(cid, creator), question="Will the stream B suite pass?", yes_means="Green CI.",
            source="CI output", language="en", close_at=fmt(close_at), resolve_by=fmt(resolve_by),
            resolver=w.cmid(cid, resolver or creator), reviewer=None if reviewer is None else w.cmid(cid, reviewer),
            ambiguity_rule="INVALID", visibility=visibility,
            subject=None if subject is None else w.cmid(cid, subject),
            subject_consented_at=None if subject is None else fmt(now),
            resolver_may_predict=bool(pol[3]), subject_may_predict=bool(pol[4]), min_stake=str(pol[0]),
            stake_cap=str(pol[1]), dispute_window_seconds=str(pol[2]), policy_version=str(version), opened_at=fmt(now),
            salt=salt.hex(),
        )  # fmt: skip
        tx.execute(
            """INSERT INTO market_rules (market_id, version, community_id, question, yes_means, source_text,
                                         author_user_id, created_at, commitment_hash, salt)
               VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (mid, cid, rules["question"], rules["yes_means"], rules["source"], creator.user_id, now,
             record_hash(rules), salt),
        )  # fmt: skip
        escrow.open_market_escrow(tx, mid, cid)
        log.append(tx, w.signer, community_id=cid, entry_type="MARKET_OPENED", source_id=mid, payload={
            "market_id": str(mid), "rules_hash": record_hash(rules).hex(), "visibility": visibility,
            "creator": w.cmid(cid, creator), "resolver": w.cmid(cid, resolver or creator), "close_at": fmt(close_at),
        })  # fmt: skip
    with w.pool.connection() as conn:
        m = core.get(conn, mid)
    assert m is not None
    return m


def position_of(w: World, mid: UUID, member: Member) -> int:
    with w.pool.connection() as conn:
        found = core.position(conn, mid, member.user_id)
    return 0 if found is None else found[1]


def predict(
    m: Member,
    mid: UUID | str,
    side: str,
    stake: int,
    *,
    probability: int | None = None,
    declaration: str | None = "NO",
    key: UUID | None = None,
) -> Any:
    body: dict[str, Any] = {"side": side, "stake": str(stake)}
    if probability is not None:
        body["probability"] = probability
    if declaration is not None:
        body["influence_declaration"] = declaration
    return m.post(f"/api/v1/markets/{mid}/predictions", body, key=key)


def forecast(m: Member, mid: UUID | str, probability: int | None, *, declaration: str | None = "NO") -> Any:
    body: dict[str, Any] = {"probability": probability}
    if declaration is not None:
        body["influence_declaration"] = declaration
    return m.post(f"/api/v1/markets/{mid}/forecast-revisions", body)


def five(w: World, *, fund: int = 100 * YAP, **policy: Any) -> tuple[list[Member], UUID]:
    """Five funded members (alice owns) — names-hidden markets need at least four active members."""
    people = [w.member(n, fund=fund) for n in ("Alice", "Bob", "Carol", "Dave", "Erin")]
    return people, w.community(people[0], people[1:], **policy)


def close_now(w: World, m: core.Market) -> None:
    """Move the test clock past ``close_at`` and let the worker close the market."""
    delta = (m.close_at - w.now()).total_seconds() + 1
    if delta > 0:
        w.advance_clock(delta)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) != "OPEN"


def timeline(member: Member) -> KeyTimeline:
    keys = member.get("/api/v1/verification/keys").json()["data"]["record"]["keys"][0]
    return KeyTimeline(keys["key_id"], keys["public_key"], keys["activated_at"])


def verified_receipt(w: World, member: Member, receipt_id: str, cid: UUID, mid: UUID) -> dict[str, Any]:
    """``getReceipt`` verified with ``libs/canonical`` only (procedure (a)): signature, key, leaf hash, binding,
    Open/names-hidden rules, expected community, item and recipient."""
    got = member.get(f"/api/v1/receipts/{receipt_id}")
    assert got.status_code == 200, got.text
    data = got.json()["data"]
    env = {"record": data["record"], "key_id": data["key_id"], "signature": data["signature"]}
    checked = verify_receipt(env, timeline(member), community_id=str(cid), item_id=str(mid),
                             recipient=w.cmid(cid, member))  # fmt: skip
    head = data["head"]
    assert head["index"] == int(checked.record["head"]["index"])
    assert head["entry_hash"] == checked.record["head"]["entry_hash"]
    return dict(checked.record)


def ledger_snapshot(w: World, mid: UUID) -> tuple[Any, ...]:
    """Everything a stake moves: postings, entries, balances, the escrow and settlement rows."""
    return (
        w.scalar("SELECT count(*) FROM posting"),
        w.scalar("SELECT count(*) FROM entry"),
        tuple(w.rows("SELECT id, balance FROM ledger_account ORDER BY id")),
        w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mid),
        w.scalar("SELECT count(*) FROM settlement_line"),
        w.scalar("SELECT count(*) FROM market_position WHERE market_id = %s", mid),
        w.scalar("SELECT coalesce(sum(stake), 0) FROM prediction WHERE market_id = %s", mid),
    )


def log_size(w: World, cid: UUID) -> tuple[int, int]:
    return int(w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid)), int(
        w.scalar("SELECT count(*) FROM signed_head WHERE community_id = %s", cid)
    )


@contextmanager
def frozen_clock(w: World, at: datetime) -> Iterator[None]:
    """Stop the test clock at ``at`` (``yb_now()`` returns exactly ``at``) for millisecond boundary cases; the
    flowing test clock is restored afterwards (test-only function of the test database, never production)."""
    stamp = at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f+00")
    with w.db.owner() as conn:
        conn.execute(  # the literal is generated here from a datetime, not user input
            f"CREATE OR REPLACE FUNCTION yapbet.yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS "
            f"$f$ SELECT timestamptz '{stamp}' $f$"
        )
    try:
        yield
    finally:
        with w.db.owner() as conn:
            conn.execute(
                "CREATE OR REPLACE FUNCTION yapbet.yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS $f$ "
                'SELECT clock_timestamp() + coalesce((SELECT "offset" FROM yapbet.test_clock WHERE id = 1), '
                "interval '0') $f$"
            )


def parallel(*fns: Callable[[], Any]) -> list[Any]:
    """Run the callables at the same moment (a barrier) and return their results in order."""
    barrier = threading.Barrier(len(fns))
    out: list[Any] = [None] * len(fns)

    def go(i: int) -> None:
        barrier.wait()
        out[i] = fns[i]()

    threads = [threading.Thread(target=go, args=(i,)) for i in range(len(fns))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


# --- T-DB P1 ------------------------------------------------------------------------------------------------------------


def test_t_db_p1_open_with_probability_one_leaf_and_a_revision_with_the_same_seq(world: World) -> None:
    w = world
    (alice, bob, carol, _dave, _erin), cid = five(w)
    m = make_market(w, alice, cid)
    first = predict(bob, m.id, "YES", 3 * YAP, probability=70)
    assert first.status_code == 201, first.text
    data = first.json()["data"]
    assert (data["probability"], data["position_total"], data["receipt"]["kind"]) == (70, str(3 * YAP), "PREDICTION")
    assert data["balance"]["available"] == str(97 * YAP) and data["balance"]["locked"] == str(3 * YAP)
    rev = w.rows("SELECT seq, probability, prediction_id IS NOT NULL, stake_free FROM forecast_revision")
    assert rev == [(1, 70, True, False)]
    leaf = verified_receipt(w, bob, data["receipt"]["receipt_id"], cid, m.id)["leaf"]
    assert (leaf["seq"], leaf["probability"], leaf["participant"], leaf["visibility"]) == (
        "1", "70", w.cmid(cid, bob), "OPEN")  # fmt: skip
    logged = w.scalar("SELECT payload FROM log_entry WHERE entry_type = 'PREDICTION_ACCEPTED'")
    assert record_hash(leaf).hex() in record_hash(json.loads(bytes(logged))["leaf"]).hex()
    # a second prediction without probability: no revision, the forecast continues
    assert predict(bob, m.id, "YES", YAP, declaration=None).json()["data"]["probability"] is None
    assert w.scalar("SELECT count(*) FROM forecast_revision") == 1
    assert predict(carol, m.id, "NO", YAP).status_code == 201
    assert w.scalar("SELECT last_seq FROM market WHERE id = %s", m.id) == 3
    assert w.scalar("SELECT count(*) FROM private_leaf") == 0


def test_t_db_p1_names_hidden_private_leaf_without_log_entry_or_head(world: World) -> None:
    w = world
    (alice, bob, _carol, _dave, _erin), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    before = log_size(w, cid)
    head_before = w.scalar("SELECT head_hash FROM log_head WHERE community_id = %s", cid)
    resp = predict(bob, m.id, "NO", 2 * YAP, probability=35)
    assert resp.status_code == 201, resp.text
    assert log_size(w, cid) == before and w.scalar("SELECT head_hash FROM log_head WHERE community_id = %s", cid) == (
        head_before)  # fmt: skip
    rec = verified_receipt(w, bob, resp.json()["data"]["receipt"]["receipt_id"], cid, m.id)
    pmid = w.scalar("SELECT pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s", m.id, bob.user_id)
    assert rec["log_entry"] is None and int(rec["head"]["index"]) == before[0] - 1
    leaf = rec["leaf"]
    assert (leaf["seq"], leaf["participant"], leaf["visibility"], leaf["probability"]) == (
        None, pmid, "NAMES_HIDDEN", "35")  # fmt: skip
    assert w.rows("SELECT seq, leaf_kind, leaf_hash FROM private_leaf") == [
        (1, "PREDICTION", bytes.fromhex(rec["leaf_hash"]))
    ]
    assert w.cmid(cid, bob) not in json.dumps(leaf)  # the cmid only names the recipient of the receipt
    assert (
        w.scalar("SELECT count(*) FROM log_entry WHERE entry_type IN ('PREDICTION_ACCEPTED', 'FORECAST_REVISED')") == 0
    )


# --- T-SEC-58: the PE-2 precedence table ---------------------------------------------------------------------------------


def test_t_sec_58_place_prediction_precedence_table(world: World) -> None:
    """One row per PE-2 step, each refused with nothing posted; the answer for one caller never depends on what other
    members did (the same request after others predicted gets the same status, code, detail and params)."""
    w = world
    (alice, bob, carol, dave, erin), cid = five(w, stake_cap=10 * YAP)
    poor = w.member("Pat", fund=2 * YAP)
    w.join(cid, poor)
    outsider = w.member("Olga", fund=10 * YAP)
    nh = make_market(w, alice, cid, visibility="NAMES_HIDDEN", resolver=carol, reviewer=dave, subject=erin)
    url = f"/api/v1/markets/{nh.id}/predictions"

    def answer(m: Member, body: dict[str, Any]) -> tuple[int, str, str, Any]:
        r = m.post(url, body)
        j = r.json()
        return r.status_code, str(j.get("code")), str(j.get("detail")), j.get("params")

    ok = {"side": "YES", "stake": str(YAP), "influence_declaration": "NO"}
    table = [
        (outsider, ok, 404, "NOT_FOUND"),
        (bob, {**ok, "stake": "1.5"}, 400, "VALIDATION_FAILED"),
        (bob, {**ok, "probability": 0}, 400, "VALIDATION_FAILED"),
        (bob, {**ok, "influence_declaration": "MAYBE"}, 400, "VALIDATION_FAILED"),
        (carol, ok, 403, "RESOLVER_CANNOT_PREDICT"),
        (erin, ok, 403, "SUBJECT_CANNOT_PREDICT"),
        (dave, ok, 403, "NOT_ELIGIBLE"),
        (bob, {k: v for k, v in ok.items() if k != "influence_declaration"}, 422, "INFLUENCE_DECLARATION_REQUIRED"),
        (bob, {**ok, "stake": "999999"}, 422, "BELOW_MIN_STAKE"),
        (bob, {**ok, "stake": str(11 * YAP)}, 422, "OVER_STAKE_CAP"),
        (poor, {**ok, "stake": str(3 * YAP)}, 422, "INSUFFICIENT_BALANCE"),
    ]
    postings = w.scalar("SELECT count(*) FROM posting")
    first = [answer(m, body) for m, body, _, _ in table]
    assert [(s, c) for s, c, _, _ in first] == [(s, c) for _, _, s, c in table]
    assert w.scalar("SELECT count(*) FROM posting") == postings
    # others act (hidden facts change); every refusal stays byte-for-byte the same in status, code, detail, params
    assert predict(alice, nh.id, "NO", 5 * YAP).status_code == 201
    assert forecast(w.second_client(alice), nh.id, 40).status_code == 201
    assert [answer(m, body) for m, body, _, _ in table] == first
    # step 6: the own position on the other side (after the declaration exists, before min/cap/balance)
    assert predict(bob, nh.id, "YES", YAP).status_code == 201
    assert answer(bob, {"side": "NO", "stake": "1"})[1] == "OTHER_SIDE"  # before BELOW_MIN_STAKE
    assert answer(bob, {"side": "YES", "stake": str(10 * YAP)})[3]["max_additional_stake"] == str(9 * YAP)
    # step 4: closed is public and precedes every role conflict
    close_now(w, nh)
    assert [answer(m, ok)[1] for m in (bob, carol, dave, erin)] == ["MARKET_CLOSED"] * 4


def test_reserve_frozen_refuses_stakes_but_nothing_is_committed(world: World) -> None:
    w = world
    (alice, bob, _c, _d, _e), cid = five(w)
    m = make_market(w, alice, cid)
    before = ledger_snapshot(w, m.id)
    with w.tx() as tx:
        flags.raise_freeze(tx, {flags.FreezeFlag.EXPOSURE_FROZEN}, cause=flags.FreezeCause.MANUAL, reason="t",
                           set_by="test")  # fmt: skip
    r = predict(bob, m.id, "YES", YAP)
    assert r.status_code == 503 and code(r) == "RESERVE_FROZEN"
    assert ledger_snapshot(w, m.id) == before
    assert w.scalar("SELECT count(*) FROM market_influence_declaration WHERE market_id = %s", m.id) == 0
    assert w.scalar("SELECT last_seq FROM market WHERE id = %s", m.id) == 0


# --- T-ECO-04 --------------------------------------------------------------------------------------------------------------


def test_t_eco_04_placement_checks_through_the_api(world: World) -> None:
    """``placement-checks.json``: each case on its own market and community; accepted attempts get the vector's
    ``seq``; refusals map to PE-2 codes and consume no ``seq``; balances and positions as expected. ``t_us`` is
    mapped onto the test clock relative to ``close_at_us`` (the close boundary is exclusive)."""
    w = world
    cases = json.loads((VECTORS / "placement-checks.json").read_text(encoding="utf-8"))["cases"]
    codes = {"STAKE_CAP": "OVER_STAKE_CAP", "BALANCE": "INSUFFICIENT_BALANCE", "SIDE": "OTHER_SIDE",
             "CLOSED": "MARKET_CLOSED", "MIN_STAKE": "BELOW_MIN_STAKE"}  # fmt: skip
    assert len(cases) == 8
    for case in cases:
        people = {
            name: w.member(f"{case['id']}-{name}", fund=amount) for name, amount in case["available_before"].items()
        }
        owner = w.member(f"{case['id']}-owner")
        cid = w.community(owner, list(people.values()), **case["policy"])
        m = make_market(w, owner, cid, close_in=20 * 60)
        # the vector's time axis: close_at_us coincides with close_at (microsecond-exact on a stopped clock)
        for a in case["attempts"]:
            at = m.close_at + timedelta(microseconds=a["t_us"] - case["close_at_us"])
            with frozen_clock(w, at):
                r = predict(people[a["member"]], m.id, a["side"], a["stake"])
            if a["result"] == "ACCEPTED":
                assert r.status_code == 201, (case["id"], r.text)
                seq = w.scalar("SELECT seq FROM prediction WHERE id = %s", r.json()["data"]["prediction_id"])
                assert seq == a["seq"], case["id"]
            else:
                assert code(r) == codes[a["result"]], (case["id"], a, r.text)
        for name, amount in case["available_after"].items():
            assert w.balance(people[name]) == amount, case["id"]
        for name, amount in case["position_after"].items():
            assert position_of(w, m.id, people[name]) == amount, case["id"]


# --- concurrency: stakes against one balance, closure, duplicates -------------------------------------------------------


def test_t_conc_02_parallel_stakes_against_one_balance_both_visibilities(world: World) -> None:
    """Six sessions of one member stake 3 YAP each against 10 YAP at the same moment in an Open and a names-hidden
    market: exactly three are accepted, the rest INSUFFICIENT_BALANCE, the balance never negative, escrows exact."""
    w = world
    (alice, _b, _c, _d, _e), cid = five(w)
    pat = w.member("Pat", fund=10 * YAP)
    w.join(cid, pat)
    open_m, hidden_m = make_market(w, alice, cid), make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    tabs = [w.second_client(pat) for _ in range(6)]
    calls = [(lambda t=t, mid=(open_m.id if i % 2 else hidden_m.id): predict(t, mid, "YES", 3 * YAP))
             for i, t in enumerate(tabs)]  # fmt: skip
    results = parallel(*calls)
    statuses = sorted((r.status_code, code(r) if r.status_code != 201 else "") for r in results)
    assert statuses == [(201, "")] * 3 + [(422, "INSUFFICIENT_BALANCE")] * 3, statuses
    assert w.balance(pat) == YAP
    escrows = w.rows("SELECT sum(balance) FROM ledger_account WHERE kind = 'MARKET_ESCROW'")
    assert escrows == [(9 * YAP,)]
    w.assert_invariants()


def _lock_market_then(w: World, mid: UUID, hold: float, then: Callable[[], Any]) -> tuple[Any, float]:
    """Hold the market row lock in a separate transaction for ``hold`` seconds while ``then`` runs; returns its
    result and how long it waited (lock-wait proof)."""
    started = threading.Event()

    def holder() -> None:
        with w.tx() as tx:
            core.lock_market(tx, mid)
            started.set()
            time.sleep(hold)

    t = threading.Thread(target=holder)
    t.start()
    started.wait()
    t0 = time.monotonic()
    out = then()
    waited = time.monotonic() - t0
    t.join()
    return out, waited


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_t_conc_01_46_prediction_racing_closure_both_orders(world: World, visibility: str) -> None:
    """On a stopped test clock at ``close_at − 1 ms`` and ``close_at + 1 ms``. Order 1: another transaction holds the
    market lock; the prediction waits for it (lock-wait proof: it blocks for the holder's duration) and is accepted
    with ``t < close_at``; the close that follows includes it in C3. Order 2: the closing ``advance`` holds the lock
    at ``close_at + 1 ms``; the waiting prediction is then ``MARKET_CLOSED`` and writes nothing. Never both, never
    lost."""
    w = world
    (alice, bob, carol, _d, _e), cid = five(w)
    m1 = make_market(w, alice, cid, visibility=visibility)
    m2 = make_market(w, alice, cid, visibility=visibility)
    assert m1.close_at < m2.close_at
    with frozen_clock(w, m1.close_at - timedelta(milliseconds=1)):
        r1, waited = _lock_market_then(w, m1.id, 0.6, lambda: predict(bob, m1.id, "YES", YAP))
    assert waited >= 0.5, waited
    assert r1.status_code == 201, r1.text
    assert w.scalar("SELECT t FROM prediction WHERE market_id = %s", m1.id) == m1.close_at - timedelta(milliseconds=1)
    with frozen_clock(w, m2.close_at + timedelta(milliseconds=1)):

        def close_holder() -> None:
            with w.tx() as tx:
                core.advance(tx, w.ctx, core.lock_market(tx, m2.id), frozen=core.Frozen.SKIP)
                time.sleep(0.6)

        t = threading.Thread(target=close_holder)
        t.start()
        time.sleep(0.15)
        t0 = time.monotonic()
        r2 = predict(carol, m2.id, "NO", YAP)
        waited2 = time.monotonic() - t0
        t.join()
    assert code(r2) == "MARKET_CLOSED" and waited2 >= 0.3, (r2.text, waited2)
    assert w.scalar("SELECT count(*) FROM prediction WHERE market_id = %s", m2.id) == 0
    assert w.scalar("SELECT status FROM market WHERE id = %s", m2.id) == "CLOSED"
    w.advance_clock((m1.close_at - w.now()).total_seconds() + 1)
    w.run_worker()
    entry = w.scalar("SELECT payload FROM log_entry WHERE entry_type = 'MARKET_CLOSED' AND source_id = %s", m1.id)
    cp = json.loads(bytes(entry))["checkpoint"]
    if visibility == "OPEN":
        assert cp["leaf_count"] == "1"
    else:
        assert cp["leaf_count"] is None and cp["tree_size"] == "8"
        assert w.scalar("SELECT count(*) FROM private_leaf WHERE market_id = %s", m1.id) == 1


def test_t_conc_03_concurrent_duplicates_apply_once(world: World) -> None:
    w = world
    (alice, bob, _c, _d, _e), cid = five(w)
    for vis in ("OPEN", "NAMES_HIDDEN"):
        m = make_market(w, alice, cid, visibility=vis)
        key = uuid4()
        tabs = [w.second_client(bob) for _ in range(4)]
        results = parallel(*[(lambda t=t, mid=m.id, k=key: predict(t, mid, "YES", 2 * YAP, key=k)) for t in tabs])
        done = [r for r in results if r.status_code == 201]
        assert done and all(r.content == done[0].content for r in done), [r.text for r in results]
        assert all(r.status_code in (201, 409) for r in results)
        assert w.scalar("SELECT count(*) FROM prediction WHERE market_id = %s", m.id) == 1
        assert w.scalar("SELECT count(*) FROM receipt r JOIN prediction p ON p.id = r.source_id "
                        "WHERE p.market_id = %s", m.id) == 1  # fmt: skip
        replay = predict(bob, m.id, "YES", 2 * YAP, key=key)
        assert replay.status_code == 201 and replay.content == done[0].content
        assert replay.headers["Idempotent-Replayed"] == "true"
        reused = predict(bob, m.id, "YES", 3 * YAP, key=key)
        assert code(reused) == "IDEMPOTENCY_KEY_REUSED"
    assert w.balance(bob) == 96 * YAP


# --- authorization, closed communities, declarations, rate limits --------------------------------------------------------


def test_unauthorized_market_access_is_the_same_404_everywhere(world: World) -> None:
    w = world
    (alice, bob, carol, _d, _e), cid = five(w)
    outsider = w.member("Olga", fund=10 * YAP)
    other_cid = w.community(outsider, [w.member("Quinn")])
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert predict(bob, m.id, "YES", YAP).status_code == 201
    strip = ("request_id", "instance", "server_time")

    def body(r: Any) -> dict[str, Any]:
        return {k: v for k, v in r.json().items() if k not in strip}

    unknown = uuid4()
    for path, write in (
        ("predictions", True), ("forecast-revisions", True), ("quote?side=YES&stake=1000000", False),
        ("predictions", False), ("inclusion-proofs", False),
    ):  # fmt: skip
        answers = []
        for mid in (m.id, unknown):
            if write:
                payload = {"side": "YES", "stake": "1000000"} if path == "predictions" else {"probability": 50}
                r = outsider.post(f"/api/v1/markets/{mid}/{path}", payload)
            else:
                r = outsider.get(f"/api/v1/markets/{mid}/{path}")
            assert r.status_code == 404 and code(r) == "NOT_FOUND", (path, r.text)
            answers.append(body(r))
        assert answers[0] == answers[1], path
    # a member who left loses access on the next request; their position stays
    with w.tx() as tx:
        tx.execute("UPDATE membership SET status = 'LEFT', left_at = yb_now() WHERE community_id = %s AND user_id = %s",
                   (cid, bob.user_id))  # fmt: skip
    assert predict(bob, m.id, "YES", YAP).status_code == 404
    assert bob.get(f"/api/v1/markets/{m.id}/predictions").status_code == 404
    assert bob.get("/api/v1/users/me/predictions").json()["data"] == []
    assert w.scalar("SELECT count(*) FROM market_position WHERE user_id = %s", bob.user_id) == 1
    # the community filter of a foreign community is an empty page, never an error
    assert carol.get("/api/v1/users/me/predictions", community_id=str(other_cid)).json()["data"] == []


def test_closed_community_markets_accept_no_predictions_or_forecasts(world: World) -> None:
    """A community can close only when nothing is open (D60); a settled market of a closed community refuses every
    prediction and forecast with the public MARKET_CLOSED, and B's reads keep working for members."""
    w = world
    (alice, bob, _c, _d, _e), cid = five(w)
    m = make_market(w, alice, cid)
    assert predict(bob, m.id, "YES", YAP).status_code == 201
    with w.tx() as tx:
        from yapbet.markets import commitments  # noqa: PLC0415

        commitments.void_settlement(tx, w.ctx, core.lock_market(tx, m.id), void_cause="CREATOR_CANCELLED", t=tx.now())
        tx.execute("UPDATE community SET closed_at = yb_now() WHERE id = %s", (cid,))
    assert code(predict(bob, m.id, "YES", YAP)) == "MARKET_CLOSED"
    assert code(forecast(bob, m.id, 50)) == "MARKET_CLOSED"
    assert bob.get(f"/api/v1/markets/{m.id}/predictions").status_code == 200
    assert w.balance(bob) == 100 * YAP


def test_d76_influence_declarations_on_first_participation_only(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    for vis in ("OPEN", "NAMES_HIDDEN"):
        m = make_market(w, alice, cid, visibility=vis)
        before = ledger_snapshot(w, m.id)
        missing = predict(bob, m.id, "YES", YAP, declaration=None)
        assert missing.status_code == 422 and code(missing) == "INFLUENCE_DECLARATION_REQUIRED"
        assert ledger_snapshot(w, m.id) == before and w.scalar("SELECT last_seq FROM market WHERE id = %s", m.id) == 0
        zero = forecast(carol, m.id, 40, declaration=None)  # zero-stake first forecast requires it too
        assert code(zero) == "INFLUENCE_DECLARATION_REQUIRED"
        assert predict(bob, m.id, "YES", YAP, declaration="YES").status_code == 201
        assert predict(bob, m.id, "YES", YAP, declaration=None).status_code == 201  # later: optional
        assert forecast(carol, m.id, 40, declaration="UNSURE").status_code == 201
        assert forecast(carol, m.id, 45, declaration=None).status_code == 201
        assert predict(dave, m.id, "NO", YAP, declaration="UNSURE").status_code == 201  # never blocks
        assert predict(erin, m.id, "NO", YAP, declaration="NO").status_code == 201
        # declarations never enter a receipt, leaf or commitment of B
        for (body,) in w.rows("SELECT body FROM receipt r WHERE convert_from(body, 'UTF8')::jsonb ->> 'item_id' = %s",
                              str(m.id)):  # fmt: skip
            text = bytes(body).decode()
            assert "influence" not in text and "UNSURE" not in text and '"declaration"' not in text
    hidden_logs = w.rows("SELECT payload FROM log_entry WHERE community_id = %s", cid)
    assert not any(b"UNSURE" in bytes(p) or b"influence" in bytes(p) for (p,) in hidden_logs)


def test_rate_limits_refuse_with_429_and_apply_nothing(world: World) -> None:
    w = world
    (alice, bob, _c, _d, _e), cid = five(w)
    m = make_market(w, alice, cid)
    w.app.state.rate_limits = limits.RateLimits({**limits.CATALOG, "prediction.user_minute": limits.Rule(2, limits.MINUTE),
                                                 "forecast_revision.user_market_hour": limits.Rule(2, limits.HOUR)})  # fmt: skip
    assert predict(bob, m.id, "YES", YAP).status_code == 201
    assert predict(bob, m.id, "YES", YAP).status_code == 201
    before = ledger_snapshot(w, m.id)
    key = uuid4()
    third = predict(bob, m.id, "YES", YAP, key=key)
    assert third.status_code == 429 and code(third) == "RATE_LIMITED" and int(third.headers["Retry-After"]) >= 1
    assert ledger_snapshot(w, m.id) == before
    w.advance_clock(61)
    retry = predict(bob, m.id, "YES", YAP, key=key)  # the key was not consumed by the refusal
    assert retry.status_code == 201
    assert forecast(bob, m.id, 50).status_code == 201
    assert forecast(bob, m.id, 55).status_code == 201
    assert code(forecast(bob, m.id, 60)) == "RATE_LIMITED"
    other = make_market(w, alice, cid)
    assert forecast(bob, other.id, 60).status_code == 201  # per market


# --- B's per-person lists ---------------------------------------------------------------------------------------------------


def test_list_market_predictions_open_pages_and_names_hidden_fixed_empty_page(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _e), cid = five(w)
    m = make_market(w, alice, cid)
    for who, side in ((bob, "YES"), (carol, "NO"), (dave, "NO"), (bob, "YES")):
        assert predict(who, m.id, side, YAP).status_code == 201
    assert forecast(carol, m.id, 20).status_code == 201
    first = alice.get(f"/api/v1/markets/{m.id}/predictions", limit=3).json()
    assert first["visibility"] == "OPEN" and len(first["data"]) == 3 and first["next_cursor"]
    assert [r["probability"] for r in first["data"]] == [None, 20, None]
    # concurrent insert between pages: keyset on seq keeps the order stable, nothing repeated or skipped
    assert predict(dave, m.id, "NO", YAP).status_code == 201
    rest = alice.get(f"/api/v1/markets/{m.id}/predictions", limit=3, cursor=first["next_cursor"]).json()
    ids = [r["prediction_id"] for r in first["data"] + rest["data"]]
    assert len(ids) == len(set(ids)) == 5
    bad = bob.get(f"/api/v1/markets/{m.id}/predictions", cursor=first["next_cursor"])  # another user's cursor
    assert code(bad) == "INVALID_CURSOR"

    nh = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    pages = []
    for who in (alice, bob, carol):
        r = who.get(f"/api/v1/markets/{nh.id}/predictions")
        pages.append({k: v for k, v in r.json().items() if k != "server_time"})
    assert predict(bob, nh.id, "YES", YAP).status_code == 201
    pages.append({k: v for k, v in carol.get(f"/api/v1/markets/{nh.id}/predictions").json().items()
                  if k != "server_time"})  # fmt: skip
    close_now(w, nh)
    pages.append({k: v for k, v in bob.get(f"/api/v1/markets/{nh.id}/predictions").json().items()
                  if k != "server_time"})  # fmt: skip
    assert all(p == {"visibility": "NAMES_HIDDEN", "data": [], "next_cursor": None} for p in pages)


def test_list_my_predictions_own_positions_only(world: World) -> None:
    w = world
    (alice, bob, carol, _d, _e), cid = five(w)
    m1, m2 = make_market(w, alice, cid), make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert predict(bob, m1.id, "YES", 2 * YAP, probability=60).status_code == 201
    assert predict(bob, m2.id, "NO", 3 * YAP).status_code == 201
    assert predict(carol, m1.id, "NO", 4 * YAP).status_code == 201
    assert forecast(carol, m2.id, 10).status_code == 201  # zero-stake: no position, not listed
    page = bob.get("/api/v1/users/me/predictions", limit=1).json()
    assert len(page["data"]) == 1 and page["next_cursor"]
    rest = bob.get("/api/v1/users/me/predictions", limit=1, cursor=page["next_cursor"]).json()
    items = {i["market"]["market_id"]: i for i in page["data"] + rest["data"]}
    assert set(items) == {str(m1.id), str(m2.id)}
    assert (items[str(m1.id)]["current_probability"], items[str(m1.id)]["outcome"]) == (60, "PENDING")
    assert items[str(m2.id)]["market"]["visibility"] == "NAMES_HIDDEN"
    assert [i["market"]["market_id"] for i in carol.get("/api/v1/users/me/predictions").json()["data"]] == [str(m1.id)]
    with w.tx() as tx:
        from yapbet.markets import commitments  # noqa: PLC0415

        commitments.void_settlement(tx, w.ctx, core.lock_market(tx, m1.id), void_cause="CREATOR_CANCELLED", t=tx.now())
    settled = bob.get("/api/v1/users/me/predictions", state="SETTLED").json()["data"]
    assert [(i["outcome"], i["payout"], i["net"]) for i in settled] == [("REFUNDED", str(2 * YAP), "0")]
    assert [i["market"]["market_id"] for i in bob.get("/api/v1/users/me/predictions", state="ACTIVE").json()["data"]
            ] == [str(m2.id)]  # fmt: skip
    assert code(bob.get("/api/v1/users/me/predictions", state="OPEN")) == "VALIDATION_FAILED"


def test_place_prediction_service_refuses_an_unknown_market(world: World) -> None:
    w = world
    (_a, bob, _c, _d, _e), _cid = five(w)
    with pytest.raises(NotFound), w.tx() as tx:
        predictions.place_prediction(tx, w.ctx, market_id=uuid4(), user_id=bob.user_id, side="YES", stake=YAP)


def test_t_sec_57_permission_matrix_rows_21_and_22(world: World) -> None:
    """Auth §7.2 row 21 (place a prediction) and row 22 (revise own forecast; zero-stake forecast, c30), per role:
    owner, admin, member, creator ✓; resolver c9; participant ✓; subject c10; named reviewer c11 (names hidden ✗,
    Open ✓); staff (OPR, MOD) ✗ (not members: the generic 404). Each role is checked with the conditional policy off
    and, for c9/c10, on."""
    from tests.api.test_b_isolation import _staff  # noqa: PLC0415 - the M1.5 staff session helper

    w = world
    owner, admin, member, creator, resolver, subject, reviewer = (
        w.member(n, fund=50 * YAP) for n in ("Owner", "Admin", "Member", "Creator", "Resolver", "Subject", "Reviewer")
    )
    cid = w.community(owner, [admin, member, creator, resolver, subject, reviewer])
    with w.tx() as tx:
        tx.execute(
            "UPDATE membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s", (cid, admin.user_id)
        )
    opr, mod = _staff(w, "OPERATOR"), _staff(w, "MODERATOR")
    want = {"Owner": "OK", "Admin": "OK", "Member": "OK", "Creator": "OK", "Resolver": "RESOLVER_CANNOT_PREDICT",
            "Subject": "SUBJECT_CANNOT_PREDICT", "OPERATOR": "NOT_FOUND", "MODERATOR": "NOT_FOUND"}  # fmt: skip
    for vis, rv in (("OPEN", "OK"), ("NAMES_HIDDEN", "NOT_ELIGIBLE")):
        for row in (21, 22):
            m = make_market(w, creator, cid, visibility=vis, resolver=resolver, reviewer=reviewer, subject=subject)
            for who in (owner, admin, member, creator, resolver, subject, reviewer, opr, mod):
                r = predict(who, m.id, "YES", YAP) if row == 21 else forecast(who, m.id, 50)
                got = "OK" if r.status_code == 201 else code(r)
                assert got == {**want, "Reviewer": rv}[who.name], (vis, row, who.name, r.text)
            # participant (row 21 → a position; row 22 → revising it)
            assert (predict(member, m.id, "YES", YAP, declaration=None) if row == 21 else forecast(member, m.id, 55,
                    declaration=None)).status_code == 201  # fmt: skip
    # c9 and c10 on: the resolver and the subject may predict and forecast
    allowed = w.community(owner, [member, resolver, subject, creator], resolver_may_predict=True)
    m = make_market(w, creator, allowed, resolver=resolver, subject=subject, subject_may_predict=True)
    assert predict(resolver, m.id, "YES", YAP).status_code == 201
    assert forecast(subject, m.id, 30).status_code == 201
    assert predict(subject, m.id, "NO", YAP, declaration=None).status_code == 201
