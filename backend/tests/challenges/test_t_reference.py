"""Independent reference cases as the oracle (M1.7 integration contracts §4, D91; owner acceptance): the figures of the
contract's table were computed outside the application and are **literals** here (no arithmetic of the production code,
no formula in the assertion of the matched stake): for each case every ending moves exactly the documented YAP —
a confirmed ``YES`` and ``NO``, an ``INVALID`` outcome, a mutual cancel and the H9 void — through the real operations, with
the escrow at zero, one settlement row (none for the cancel) and balances equal to the literals. ``TOO_SMALL`` and
``a·F > 2⁶³`` have their own cases."""

from __future__ import annotations

from uuid import UUID

import pytest

from tests.challenges.b_support import cancel_consent
from tests.challenges.support import Pair, accept, accepted, closed, create, pair, propose
from tests.markets.world import World

pytestmark = pytest.mark.db

# name: (a, c, F, A, a − A) — the contract's table (§4), literals
CASES = {
    "CH-E01": (1_000_000, 600_000, 600_000, 1_000_000, 0),
    "CH-E02": (1_000_000, 600_000, 250_000, 416_666, 583_334),
    "CH-E08": (100_000, 70_000, 40_000, 57_142, 42_858),
    "CH-E09": (25_000_000, 10_000_000, 9_999_999, 24_999_997, 3),
    "CH-E10": (300_000, 300_000, 300_000, 300_000, 0),
    "CH-E11": (300_000, 200_000, 100_000, 150_000, 150_000),
    "M17-6": (9_000_000_001, 9_000_000_003, 7_000_000_011, 7_000_000_009, 1_999_999_992),  # a·F > 2⁶³, by hand
    "M17-1": (7, 3, 2, 4, 3),
    "M17-2": (1_000_001, 3, 3, 1_000_001, 0),
    "M17-3": (10_000_000, 3_000_000, 1_000_000, 3_333_333, 6_666_667),
    "M17-4": (1, 1, 1, 1, 0),
}
FUND = 10**11  # 100 000 YAP; the stake cap of the schema is at most 10 000 YAP


def balances(p: Pair) -> tuple[int, int]:
    return p.w.balance(p.proposer), p.w.balance(p.opponent)


def escrow(w: World, chid: str) -> int:
    return int(w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                        UUID(chid)))  # fmt: skip


@pytest.mark.parametrize("name", list(CASES))
def test_every_ending_of_every_reference_case_moves_exactly_the_documented_yap(world: World, name: str) -> None:
    w = world
    a, c, f, am, released = CASES[name]
    p = pair(w, fund=FUND, stake_cap=10**10)

    def fresh() -> str:
        start = balances(p)
        s = accepted(p, a=a, c=c, f=f)
        assert s.a_matched == am  # the stored A is the literal of the table
        assert w.scalar("SELECT a_matched FROM challenge WHERE id = %s", UUID(s.chid)) == am
        assert balances(p) == (start[0] - am, start[1] - f)  # a − A went back at acceptance, F is staked
        assert w.scalar("SELECT count(*) FROM posting WHERE challenge_id = %s AND kind = 'CHALLENGE_RELEASE'",
                        UUID(s.chid)) == (1 if released else 0)  # fmt: skip
        assert escrow(w, s.chid) == am + f
        return s.chid

    def closed_proposed(outcome: str) -> str:
        s = closed(p, a=a, c=c, f=f)
        assert propose(p.proposer, s.chid, outcome).status_code == 200
        return s.chid

    def settle(chid: str) -> None:
        assert w.second_client(p.opponent).post(f"/api/v1/challenges/{chid}/confirmation").status_code == 200
        assert escrow(w, chid) == 0
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)) == 1

    # YES (the proposer's side): the proposer gets the whole pot A + F, i.e. wins F; the opponent loses F
    before = balances(p)
    settle(closed_proposed("YES"))
    assert balances(p) == (before[0] + f, before[1] - f)  # net of the stakes: +F / −F

    # NO: the opponent wins A (the proposer's matched stake), the proposer loses A
    before = balances(p)
    settle(closed_proposed("NO"))
    assert balances(p) == (before[0] - am, before[1] + am)

    # INVALID: both stakes come back, nothing is won or lost
    before = balances(p)
    settle(closed_proposed("INVALID"))
    assert balances(p) == before

    # mutual cancel: A to the proposer and F to the opponent, no settlement row
    before = balances(p)
    chid = fresh()
    assert cancel_consent(p.proposer, chid).status_code == 200
    assert cancel_consent(w.second_client(p.opponent), chid).status_code == 200
    assert balances(p) == before and escrow(w, chid) == 0
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)) == 0

    # H9: nobody proposes within 14 days of close_at → an event void refunds both (last: it moves the clock far)
    before = balances(p)
    s = closed(p, a=a, c=c, f=f)
    w.advance_clock(14 * 86400 + 60)
    w.run_worker()
    assert balances(p) == before and escrow(w, s.chid) == 0
    assert w.scalar("SELECT void_cause FROM settlement WHERE challenge_id = %s", UUID(s.chid)) == "RESOLVER_UNAVAILABLE"
    assert w.run_worker() == 0  # no second refund


def test_a_matched_stake_below_one_yip_is_too_small_and_moves_nothing(world: World) -> None:
    """M17-5: a = 1, c = 3, F = 1 → floor(1/3) = 0 → ``TOO_SMALL`` (before any stale-terms check), nothing moves."""
    w = world
    p = pair(w, fund=FUND, stake_cap=10**10)
    ch = create(w, p.proposer, p.cid, p.opponent, a=1, c=3)
    resp = accept(p.opponent, ch["challenge_id"], 1, 1)
    assert resp.status_code == 422 and resp.json()["code"] == "TOO_SMALL"
    assert escrow(w, ch["challenge_id"]) == 1 and w.balance(p.opponent) == FUND
