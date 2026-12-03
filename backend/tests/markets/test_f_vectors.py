"""The economic vectors replayed through the database path (M1.3 contracts §7.3; M1.7 integration contracts §10): every
pool case of ``pool-settlement.json`` the slice can produce (outcomes ``YES``/``NO``/``INVALID`` without an event time)
and every challenge case of ``challenge-settlement.json`` (the 150 seeded ``CH-R`` cases and ``CH-E01…``) runs through
the services — create → acceptance, decline, withdraw, expiry, mutual cancel (both consents, one consent that lapses),
proposal and confirmation, an unresolved disagreement (``CHALLENGE_NO_AGREEMENT``, H15) and the no-proposal timeout (H9) —
and is compared posting by posting, entry by entry, with the vector, plus the settlement row and its lines.
Not replayed here, and where each runs instead: the pool ``CANCELLED`` cases and the event-time ``cutoff-settlement.json``
cases (``test_t_vectors_m18.py``: every case through its own real exit, both visibilities), the challenge cases of
``MODERATION_REMOVE`` (``challenges/test_b8_vectors.py``) and ``CH-E14`` (its stakes of about 10^12 yip exceed the schema's
maximum ``stake_cap`` of 10^10 yip, so no community can host it; its arithmetic is recomputed independently below; the three
pool cases without a policy, ``POOL-E14``, ``POOL-E15`` and ``POOL-E21``, are pure replay by the same rule)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.markets.world import DAY, World
from tests.support import factories as f
from yapbet.challenges import core, disputes, exits
from yapbet.challenges import lifecycle as challenges
from yapbet.challenges import outcome as challenge_outcome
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


SUPPORTED = (
    ["ACCEPT", "RESOLVE"],  # YES / NO / INVALID (proposal + confirmation) or CANCELLED (unresolved disagreement, H15)
    ["EXPIRE"],
    ["ACCEPT", "EXPIRE"],
    ["DECLINE"],
    ["WITHDRAW"],
    ["ACCEPT", "CANCEL_CONSENT", "CANCEL_CONSENT"],
    ["ACCEPT", "CANCEL_CONSENT", "RESOLVE"],  # one consent lapses at close, then proposal and confirmation
    ["ACCEPT", "NO_PROPOSAL_TIMEOUT"],  # H9
)


def challenge_cases() -> tuple[list[dict[str, Any]], list[str]]:
    run, skipped = [], []
    for case in _load("challenge-settlement.json"):
        ops = [s["op"] for s in case["steps"]]
        if case["policy"] is not None and ops in SUPPORTED:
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


def _create(w: World, cid: UUID, users: dict[str, UUID], case: dict[str, Any]) -> Any:
    with w.tx() as tx:
        now = tx.now()
        return challenges.create(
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


def _accept(w: World, ch: Any, users: dict[str, UUID], step: dict[str, Any], result: str) -> None:
    f_amount = int(step["amount"])
    a_m = challenges.matched(ch.a, ch.c, f_amount)
    if result == "OK":
        with w.tx() as tx:
            challenges.accept(
                tx, w.ctx, challenge_id=ch.id, user_id=users["o"], f=f_amount, terms_version=1, matched_stake=a_m
            )
    else:
        assert result == "TOO_SMALL" and a_m == 0
        with pytest.raises(TooSmall), w.tx() as tx:
            challenges.accept(
                tx, w.ctx, challenge_id=ch.id, user_id=users["o"], f=f_amount, terms_version=1, matched_stake=1
            )


def _propose_and_confirm(w: World, chid: UUID, users: dict[str, UUID], outcome: str) -> None:
    with w.tx() as tx:
        challenge_outcome.propose(tx, w.ctx, challenge_id=chid, user_id=users["p"], outcome=outcome, evidence=EVIDENCE)
    with w.tx() as tx:
        challenge_outcome.confirm(tx, w.ctx, challenge_id=chid, user_id=users["o"])


def _disagree(w: World, cid: UUID, chid: UUID, users: dict[str, UUID]) -> None:
    """A proposal the opponent disputes (the real H12) and nobody resolves: H15 voids it after 48 h."""
    del cid
    with w.tx() as tx:
        challenge_outcome.propose(tx, w.ctx, challenge_id=chid, user_id=users["p"], outcome="YES", evidence=EVIDENCE)
    with w.tx() as tx:
        disputes.disagree(
            tx, w.ctx, challenge_id=chid, user_id=users["o"], reason="The record says otherwise.", evidence=EVIDENCE
        )


def test_challenge_vectors_through_the_database(world: World) -> None:
    w = world
    cases, skipped = challenge_cases()
    assert len(cases) == 148 and {"CH-E01", "CH-E02", "CH-E03", "CH-E04", "CH-E05", "CH-E06", "CH-E07"} <= {
        c["id"] for c in cases
    }
    assert {"CH-E08", "CH-E09", "CH-E10", "CH-E11", "CH-E13"} <= {c["id"] for c in cases}
    # only MODERATION_REMOVE (M1.8) and CH-E14 (policy: null, beyond the schema's stake_cap) are skipped, by rule
    all_cases = {c["id"]: c for c in _load("challenge-settlement.json")}
    moderation = {i for i, c in all_cases.items() if any(st["op"] == "MODERATION_REMOVE" for st in c["steps"])}
    assert set(skipped) == moderation | {"CH-E14"} and len(moderation) == 17
    assert all_cases["CH-E14"]["policy"] is None
    items: dict[str, tuple[UUID, UUID, dict[UUID, str], dict[str, UUID]]] = {}
    for case in cases:
        users = _users(w, case, ["p", "o"])
        cid = _community(w, users, case["policy"])
        ch = _create(w, cid, users, case)
        results = [r["result"] for r in case["expected"]["step_results"]]
        for step, result in zip(case["steps"], results, strict=True):
            if step["op"] == "ACCEPT":
                _accept(w, ch, users, step, result)
            elif step["op"] in ("DECLINE", "WITHDRAW"):
                actor = users["o"] if step["op"] == "DECLINE" else users["p"]
                with w.tx() as tx:
                    (exits.decline if step["op"] == "DECLINE" else exits.withdraw)(
                        tx, w.ctx, challenge_id=ch.id, user_id=actor
                    )
            elif step["op"] == "CANCEL_CONSENT":
                with w.tx() as tx:
                    exits.consent_to_cancel(tx, w.ctx, challenge_id=ch.id, user_id=users[step["by"]])
        items[case["id"]] = (cid, ch.id, {u: n for n, u in users.items()}, users)
    w.advance_clock(2 * 3600)
    _drain(w)  # expiry of the unaccepted, closure of the accepted (lapsing every single consent)
    for case in cases:
        cid, chid, _, users = items[case["id"]]
        last = case["steps"][-1]
        if last["op"] != "RESOLVE":
            continue
        if last["outcome"] in ("YES", "NO", "INVALID"):
            _propose_and_confirm(w, chid, users, last["outcome"])
        elif last["void_cause"] == "CHALLENGE_NO_AGREEMENT":
            _disagree(w, cid, chid, users)
        else:  # ADMIN_CANCELLED: no M1.7 path (no operator or staff action moves member YAP): the void alone, through core
            assert last["void_cause"] == "ADMIN_CANCELLED"
            with w.tx() as tx:
                ch = core.get(tx, chid)
                assert ch is not None
                core.settle_void(
                    tx,
                    w.ctx,
                    ch,
                    void_cause="ADMIN_CANCELLED",
                    deciding=("CHALLENGE_CLOSED", chid),
                    resolution_id=None,
                    dispute_id=None,
                    t=tx.now(),
                )
    w.advance_clock(15 * 86400)  # the 48 h disagreement windows (H15) and the 14 d no-proposal deadline (H9)
    _drain(w)
    seen = {"NO_PROPOSAL_TIMEOUT": 0, "CANCEL_CONSENT": 0, "DECLINE": 0, "WITHDRAW": 0, "NO_AGREEMENT": 0, "ADMIN": 0}
    for case in cases:
        _, chid, labels, _ = items[case["id"]]
        exp = case["expected"]
        ops = [st["op"] for st in case["steps"]]
        for key in ("NO_PROPOSAL_TIMEOUT", "CANCEL_CONSENT", "DECLINE", "WITHDRAW"):
            seen[key] += key in ops
        if ops[-1] == "RESOLVE" and case["steps"][-1]["outcome"] == "CANCELLED":
            seen["ADMIN" if case["steps"][-1]["void_cause"] == "ADMIN_CANCELLED" else "NO_AGREEMENT"] += 1
        assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == exp["status"], case["id"]
        assert _entries(w, labels, challenge_id=chid) == _expected(case), case["id"]
        if exp["settlement"] is None:  # decline, withdraw, expiry, mutual cancel: no settlement row
            assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", chid) == 0, case["id"]
        if exp["settlement"] is not None:
            s = exp["settlement"]
            row = w.rows(
                """SELECT settlement_kind, settlement_reason, outcome, scored, total, residual, void_cause
                              FROM settlement WHERE challenge_id = %s""",
                chid,
            )
            assert row == [
                (
                    s["settlement_kind"],
                    s["settlement_reason"],
                    s["outcome"],
                    s["scored"],
                    s["total"],
                    s["residual"],
                    s["void_cause"],
                )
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
        # every challenge ends with the vector's balances: escrow 0 and each member's YAP back or paid out
        _, _, _, users = items[case["id"]]
        after = exp["balances_after"]
        assert (
            w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", chid)
            == after["challenge:ch"]
        ), case["id"]
        for name in ("p", "o"):
            got = w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", users[name])
            assert got == after[f"member:{name}"], (case["id"], name)
    assert seen == {
        "NO_PROPOSAL_TIMEOUT": 1,
        "CANCEL_CONSENT": 15,
        "DECLINE": 13,
        "WITHDRAW": 16,
        "NO_AGREEMENT": 8,
        "ADMIN": 2,
    }
    assert len(cases) == len(all_cases) - len(skipped) == 148
    seeded = [c for c in cases if c["id"].startswith("CH-R")]
    assert len(seeded) == 135 and sum(1 for i in moderation if i.startswith("CH-R")) == 15  # of the 150 seeded cases


def test_ch_e14_arithmetic_is_recomputed_independently() -> None:
    """CH-E14 (a·F > 2^63) cannot be hosted by any policy; its figures are recomputed with Python integers here."""
    case = next(c for c in _load("challenge-settlement.json") if c["id"] == "CH-E14")
    a, c, f_amount = int(case["a"]), int(case["c"]), int(case["steps"][0]["amount"])
    assert a * f_amount > 2**63
    a_m = (a * f_amount) // c
    assert a_m == 2_142_857_142_861 == case["expected"]["a_matched"]
    assert a - a_m == 857_142_857_140 == case["expected"]["released_at_accept"]
    assert (
        a_m + f_amount == 7_142_857_142_872 == case["expected"]["settlement"]["total"]
    )  # NO: the opponent wins it all


def _member(user: UUID) -> Any:
    from tests.markets.world import Member  # noqa: PLC0415

    return Member("o", user, None, None)  # type: ignore[arg-type]
