"""The economic vectors replayed through the database path (M1.3 contracts §7.3): every pool case of
``pool-settlement.json`` the slice can produce (outcomes ``YES``/``NO``/``INVALID`` without an event time) and
every challenge case of ``challenge-settlement.json`` made of acceptance + resolution or expiry runs through the
services (create → predictions/acceptance with their postings → close → proposal → ``advance`` → settlement) and is
compared posting by posting, entry by entry, with the vector, plus the settlement row and its lines.
Cases outside the slice (cancellations, event-time cutoffs, decline, withdraw, mutual cancel, moderation, the
no-proposal timeout) are listed by id and skipped by rule, not silently."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.markets.world import DAY, World
from tests.support import factories as f
from yapbet.challenges import outcome as challenge_outcome
from yapbet.challenges import service as challenges
from yapbet.markets import lifecycle, predictions, resolution_slice
from yapbet.resolution.errors import TooSmall
from yapbet.resolution.proposals import EvidenceIn

pytestmark = pytest.mark.db

VECTORS = Path(__file__).resolve().parents[3] / "docs" / "spec" / "vectors" / "economics"
EVIDENCE = [EvidenceIn("NOTE", "Recorded by the vector replay.")]


def _load(name: str) -> list[dict[str, Any]]:
    return list(json.loads((VECTORS / name).read_text(encoding="utf-8"))["cases"])


def pool_cases() -> tuple[list[dict[str, Any]], list[str]]:
    run, skipped = [], []
    for case in _load("pool-settlement.json"):
        res = case["resolution"]
        if case["policy"] is None or res["event_time_us"] is not None or res["outcome"] == "CANCELLED":
            skipped.append(case["id"])
        else:
            run.append(case)
    return run, skipped


def challenge_cases() -> tuple[list[dict[str, Any]], list[str]]:
    run, skipped = [], []
    for case in _load("challenge-settlement.json"):
        ops = [s["op"] for s in case["steps"]]
        resolvable = ops == ["ACCEPT", "RESOLVE"] and case["steps"][1]["outcome"] in ("YES", "NO", "INVALID")
        if case["policy"] is not None and (resolvable or ops in (["EXPIRE"], ["ACCEPT", "EXPIRE"])):
            run.append(case)
        else:
            skipped.append(case["id"])
    return run, skipped


def _users(w: World, case: dict[str, Any], names: list[str]) -> dict[str, UUID]:
    users: dict[str, UUID] = {}
    for name in names:
        with w.tx() as tx:
            users[name] = f.create_user(tx)
        amount = int(case["funding"].get(name, 0))
        if amount:
            with w.tx() as tx:  # one ledger lock per transaction
                f.credit_member_deposit(tx, w.owner, w.reserve, users[name], amount)
    return users


def _community(w: World, users: dict[str, UUID], policy: dict[str, Any]) -> UUID:
    from tests.markets.world import Member  # noqa: PLC0415 - members without HTTP clients

    people = [Member(n, u, None, None) for n, u in users.items()]  # type: ignore[arg-type]
    return w.community(people[0], people[1:], min_stake=policy["min_stake"], stake_cap=policy["stake_cap"])


def _entries(
    w: World, labels: dict[UUID, str], *, market_id: UUID | None = None, challenge_id: UUID | None = None
) -> list[tuple[str, dict[str, int]]]:
    rows = w.rows(
        """SELECT p.id, p.kind, a.kind, a.user_id, e.amount FROM posting p
             JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
            WHERE p.market_id = %s OR p.challenge_id = %s ORDER BY p.t, p.id""",
        market_id,
        challenge_id,
    )
    out: dict[UUID, tuple[str, dict[str, int]]] = {}
    for pid, kind, akind, user, amount in rows:
        label = "escrow" if akind in ("MARKET_ESCROW", "CHALLENGE_ESCROW") else labels[UUID(str(user))]
        out.setdefault(pid, (str(kind), {}))[1][label] = int(amount)
    return list(out.values())


def _expected(case: dict[str, Any]) -> list[tuple[str, dict[str, int]]]:
    out = []
    for p in case["expected"]["postings"]:
        if p["kind"] == "DEPOSIT_CREDIT":
            continue
        entries = {}
        for e in p["entries"]:
            account = e["account"]
            entries["escrow" if account.startswith(("market:", "challenge:")) else account.split(":", 1)[1]] = e[
                "amount"
            ]
        out.append((p["kind"], entries))
    return out


def _drain(w: World) -> None:
    while w.run_worker():
        pass


def test_pool_vectors_through_the_database(world: World) -> None:
    w = world
    cases, skipped = pool_cases()
    assert len(cases) >= 100 and {"POOL-E07", "POOL-E09", "POOL-E12", "POOL-E19", "POOL-E03", "POOL-E01"} <= {
        c["id"] for c in cases
    }
    assert set(skipped) >= {"POOL-E02", "POOL-E13", "POOL-E14", "POOL-E21"}
    markets_by_case: dict[str, tuple[UUID, dict[UUID, str], UUID]] = {}
    for case in cases:
        names = ["resolver", "watcher", *dict.fromkeys(p["member"] for p in case["predictions"])]
        users = _users(w, case, names)
        cid = _community(w, users, case["policy"])
        with w.tx() as tx:
            now = tx.now()
            m, _ = lifecycle.create(
                tx,
                w.ctx,
                community_id=cid,
                user_id=users["resolver"],
                question="Vector replay market?",
                yes_criteria="As the vector says.",
                source="The vector",
                close_at=now + timedelta(minutes=20),
                resolve_by=now + timedelta(days=2),
                ambiguity_rule="INVALID",
                resolver_member_id=None,
                reviewer_member_id=None,
            )
        for p in sorted(case["predictions"], key=lambda p: p["seq"]):
            with w.tx() as tx:
                predictions.place_prediction(
                    tx,
                    w.ctx,
                    market_id=m.id,
                    user_id=users[p["member"]],
                    side=p["side"],
                    stake=int(p["stake"]),
                    declaration="NO",  # D76
                )
        markets_by_case[case["id"]] = (m.id, {u: n for n, u in users.items()}, users["resolver"])
    w.advance_clock(21 * 60)
    _drain(w)
    for case in cases:
        mid, _, resolver = markets_by_case[case["id"]]
        with w.tx() as tx:
            resolution_slice.propose(
                tx, w.ctx, market_id=mid, user_id=resolver, outcome=case["resolution"]["outcome"], evidence=EVIDENCE
            )
    w.advance_clock(DAY)
    _drain(w)
    for case in cases:
        mid, labels, _ = markets_by_case[case["id"]]
        exp = case["expected"]["settlement"]
        assert _entries(w, labels, market_id=mid) == _expected(case), case["id"]
        row = w.rows(
            """SELECT settlement_kind, settlement_reason, outcome, scored, total, eligible_total, late_refund_total,
                      winning_pool, losing_pool, residual, posting_id IS NOT NULL FROM settlement WHERE market_id = %s""",
            mid,
        )
        void = exp["settlement_kind"] == "EVENT_VOID"
        assert row == [
            (
                exp["settlement_kind"],
                exp["settlement_reason"],
                exp["outcome"],
                exp["scored"],
                exp["total"],
                exp["eligible_total"],
                exp["late_refund_total"],
                None if void else exp["winning_pool"],
                None if void else exp["losing_pool"],
                exp["residual"],
                exp["posting_kind"] is not None,
            )
        ], case["id"]
        got = {
            labels[UUID(str(u))]: (int(p), int(r), int(a))
            for u, p, r, a in w.rows(
                """SELECT l.user_id, l.payout, l.residual_share, l.amount FROM settlement_line l
                     JOIN settlement s ON s.id = l.settlement_id WHERE s.market_id = %s""",
                mid,
            )
        }
        assert got == {
            ln["member"]: (ln["payout"], ln["residual_share"], ln["amount"]) for ln in case["expected"]["lines"]
        }, case["id"]


def test_challenge_vectors_through_the_database(world: World) -> None:
    w = world
    cases, skipped = challenge_cases()
    assert {"CH-E01", "CH-E02", "CH-E03", "CH-E04", "CH-E07", "CH-E09", "CH-E13"} <= {c["id"] for c in cases}
    assert {"CH-E05", "CH-E06", "CH-E08", "CH-E10", "CH-E11", "CH-E12", "CH-E14"} <= set(skipped)
    items: dict[str, tuple[UUID, dict[UUID, str], dict[str, UUID]]] = {}
    for case in cases:
        users = _users(w, case, ["p", "o"])
        cid = _community(w, users, case["policy"])
        with w.tx() as tx:
            now = tx.now()
            ch = challenges.create(
                tx,
                w.ctx,
                community_id=cid,
                user_id=users["p"],
                opponent_member_id=UUID(w.member_id(cid, _member(users["o"]))),
                claim="Vector replay challenge",
                yes_criteria="As the vector says.",
                source="The vector",
                proposer_side=case["proposer_side"],
                a=int(case["a"]),
                c=int(case["c"]),
                accept_deadline=now + timedelta(hours=1),
                close_at=now + timedelta(hours=2),
            )
        step, result = case["steps"][0], case["expected"]["step_results"][0]["result"]
        if step["op"] == "ACCEPT":
            f_amount = int(step["amount"])
            a_m = challenges.matched(ch.a, ch.c, f_amount)
            if result == "OK":
                with w.tx() as tx:
                    challenges.accept(
                        tx,
                        w.ctx,
                        challenge_id=ch.id,
                        user_id=users["o"],
                        f=f_amount,
                        terms_version=1,
                        matched_stake=a_m,
                    )
            else:
                assert result == "TOO_SMALL" and a_m == 0
                with pytest.raises(TooSmall), w.tx() as tx:
                    challenges.accept(
                        tx, w.ctx, challenge_id=ch.id, user_id=users["o"], f=f_amount, terms_version=1, matched_stake=1
                    )
        items[case["id"]] = (ch.id, {u: n for n, u in users.items()}, users)
    w.advance_clock(2 * 3600)
    _drain(w)  # expiry of the unaccepted, closure of the accepted
    for case in cases:
        chid, _, users = items[case["id"]]
        if case["steps"][-1]["op"] == "RESOLVE":
            with w.tx() as tx:
                challenge_outcome.propose(
                    tx,
                    w.ctx,
                    challenge_id=chid,
                    user_id=users["p"],
                    outcome=case["steps"][-1]["outcome"],
                    evidence=EVIDENCE,
                )
            with w.tx() as tx:
                challenge_outcome.confirm(tx, w.ctx, challenge_id=chid, user_id=users["o"])
    for case in cases:
        chid, labels, _ = items[case["id"]]
        exp = case["expected"]
        assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == exp["status"], case["id"]
        assert _entries(w, labels, challenge_id=chid) == _expected(case), case["id"]
        if exp["settlement"] is not None:
            s = exp["settlement"]
            row = w.rows(
                """SELECT settlement_kind, settlement_reason, outcome, scored, total, residual
                              FROM settlement WHERE challenge_id = %s""",
                chid,
            )
            assert row == [
                (s["settlement_kind"], s["settlement_reason"], s["outcome"], s["scored"], s["total"], s["residual"])
            ], case["id"]
            lines = {
                labels[UUID(str(u))]: (int(st), int(a))
                for u, st, a in w.rows(
                    """SELECT l.user_id, l.stake_total, l.amount FROM settlement_line l JOIN settlement s
                     ON s.id = l.settlement_id WHERE s.challenge_id = %s""",
                    chid,
                )
            }
            assert lines == {ln["member"]: (ln["matched_stake"], ln["amount"]) for ln in s["lines"]}, case["id"]


def _member(user: UUID) -> Any:
    from tests.markets.world import Member  # noqa: PLC0415

    return Member("o", user, None, None)  # type: ignore[arg-type]
