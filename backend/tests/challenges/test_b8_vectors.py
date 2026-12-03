# ruff: noqa: F811
"""M1.8 stream B: the 17 ``MODERATION_REMOVE`` challenge vectors (``CH-E12``, ``CH-E16`` and 15 seeded cases;
contracts §4.2) through the database path: the challenge is created and (for ``CH-E16``) accepted with the real
operations, a MODERATOR removes it through ``staffRemoveChallenge``, and the postings, the settlement row, the lines and the
final balances equal the vector's figures — which come from ``docs/spec/vectors/economics/challenge-settlement.json``,
never from production code. Together with ``test_challenge_vectors_through_the_database`` this completes the 148 + 17
challenge cases (``CH-E14`` stays pure-replay by rule)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b8_support import (
    b8world,  # noqa: F401 - the fixture
    remove_challenge,
    staff_member,
    verify_challenge_commitments,
)
from tests.markets.test_f_vectors import _accept, _community, _create, _entries, _expected, _load, _users
from tests.markets.world import World

pytestmark = pytest.mark.db

CASES = [c for c in _load("challenge-settlement.json") if any(s["op"] == "MODERATION_REMOVE" for s in c["steps"])]


def test_the_vector_set_has_the_seventeen_moderation_cases() -> None:
    ids = [c["id"] for c in CASES]
    assert len(ids) == 17 and {"CH-E12", "CH-E16"} <= set(ids)
    assert sum(i.startswith("CH-R") for i in ids) == 15
    # the vectors only ever pair MODERATION_REMOVE with an ACCEPT before it (CH-E16) or nothing (OPEN)
    assert {tuple(s["op"] for s in c["steps"]) for c in CASES} == {
        ("MODERATION_REMOVE",),
        ("ACCEPT", "MODERATION_REMOVE"),
    }


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_moderation_vector_through_the_database(b8world: World, case: dict[str, Any]) -> None:
    w = b8world
    users = _users(w, case, ["p", "o"])
    cid = _community(w, users, case["policy"])
    ch = _create(w, cid, users, case)
    results = [r["result"] for r in case["expected"]["step_results"]]
    for step, result in zip(case["steps"], results, strict=True):
        if step["op"] == "ACCEPT":
            _accept(w, ch, users, step, result)
        else:
            assert step["op"] == "MODERATION_REMOVE" and result == "OK"
            resp = remove_challenge(staff_member(w, "MODERATOR"), str(ch.id), "Breaks the house rules.")
            assert resp.status_code == 200, resp.text
    exp = case["expected"]
    labels = {u: n for n, u in users.items()}
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", ch.id) == exp["status"] == "SETTLED"
    assert _entries(w, labels, challenge_id=ch.id) == _expected(case)  # lock, accept, release and the one REFUND
    s = exp["settlement"]
    assert w.rows(
        """SELECT settlement_kind, settlement_reason, outcome, scored, total, residual, void_cause
             FROM settlement WHERE challenge_id = %s""",
        ch.id,
    ) == [(s["settlement_kind"], s["settlement_reason"], s["outcome"], s["scored"], s["total"], s["residual"],
           s["void_cause"])]  # fmt: skip
    lines = {
        labels[UUID(str(u))]: (int(st), int(a))
        for u, st, a in w.rows(
            "SELECT l.user_id, l.stake_total, l.amount FROM settlement_line l JOIN settlement s"
            " ON s.id = l.settlement_id WHERE s.challenge_id = %s",
            ch.id,
        )
    }
    assert lines == {ln["member"]: (ln["matched_stake"], ln["amount"]) for ln in s["lines"]}
    after = exp["balances_after"]
    assert (
        w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", ch.id) == 0
    )
    for name in ("p", "o"):
        got = w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", users[name])
        assert got == after[f"member:{name}"], name
    paid = {n: lines[n][1] if n in lines else 0 for n in ("p", "o")}
    paid["p"] += exp["released_at_accept"] or 0  # the unaccepted part of a was released at the acceptance
    assert paid == exp["returned_total"]  # the vector's refunds, member by member (nothing to the other side)
    action = w.scalar("SELECT id FROM moderation_action WHERE target_id = %s", ch.id)
    verify_challenge_commitments(w, cid, str(ch.id), "MODERATION_ACTION", action)
