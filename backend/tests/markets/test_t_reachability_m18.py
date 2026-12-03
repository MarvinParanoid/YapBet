"""Acceptance criterion *no reachable funded state lacks a safe resolution or refund path*, extended to the M1.8 states
(M1.8 integration contracts §3.6, §3.10, §10.1 stream D). Every funded **market** state and the two new **challenge**
states (H13 nominee assigned, arbiter refusal) are enumerated with every freeze combination
(none / ``settlement_frozen`` / ``exposure_frozen`` / ``withdrawals_frozen`` / all three) and the documented exit is
exercised on real PostgreSQL 18:

* **the time exit**: under the clock alone (a freeze lifted at the end is the only outside action) every state ends terminal
  with zero escrow and the independent figures (stakes: Bob YES 30, Carol NO 20 → NO wins 50, or exact refunds);
  while ``settlement_frozen`` a settling step (M10, M12, M15, M16, CC; H9, H11, H15) is an *intentional frozen wait*: status
  and escrow unchanged, ``next_due_at`` in the past, no ``settlement`` row; the non-settling steps (M5 close, M14a vote
  opening) still run; nothing else waits;
* **the party and staff exits** (§3.6): refused while ``settlement_frozen`` (admin cancel M7, moderation removal M8,
  reviewer decision M14) or continuing (propose, dispute, vote); a refusal changes nothing and the same call succeeds after
  the lift;
* **the contract table** (§3.10) is compared with :data:`DOCUMENTED`, the table this test enumerates from."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b8_support import STATES, build_disputed_arbiter, close_community, remove_market, staff_member
from tests.challenges.support import pair
from tests.challenges.test_t_reachability import FLAGS, FREEZES, freeze, lift
from tests.markets.a18_support import dispute, propose, vote
from tests.markets.s0_support import YAP, Cast, cast, close_market, make_market, place
from tests.markets.world import World, code
from tests.moderation.support import comment  # noqa: F401 - keeps the moderation support importable with the suite

pytestmark = pytest.mark.db

MARKET_STATES = (
    "OPEN",
    "CLOSED",
    "PROPOSED",
    "DISPUTED reviewer step",
    "DISPUTED vote",
    "DISPUTED no decider",
    "CLOSED COMMUNITY",
)
CHALLENGE_STATES = ("DISPUTED nominee", "DISPUTED arbiter refused", "CLOSED COMMUNITY")
START = 100 * YAP

# state -> (contract row prefix, time exit, party/staff exits, under settlement_frozen), compared with §3.10 by substring
DOCUMENTED: dict[str, tuple[str, str, str, str]] = {
    "OPEN": ("Market `OPEN`", "M5 at `close_at`", "creator cancel, M7, M8", "M5 continues; M6–M8 refused"),
    "CLOSED": ("Market `CLOSED`", "**M10 void at `resolve_by + 144 h`**", "M9, M9b, M7, M8", "M10 waits"),
    "PROPOSED": ("Market `PROPOSED`", "M12 at `window_ends_at`", "M11, M8", "M12 waits; M11 continues"),
    "DISPUTED reviewer step": (
        "Market `DISPUTED`, reviewer step",
        "**M14a at `decider_deadline`** → vote or void",
        "M14, M13, M8",
        "M14 refused; the vote opens; a void waits",
    ),
    "DISPUTED no decider": ("Market `DISPUTED`, no decider", "**M16 immediately**", "M8", "waits"),
    "DISPUTED vote": ("Market `DISPUTED`, `VOTING`", "**M15 at `vote_ends_at`**", "V1, M8", "M15 waits; V1 continues"),
    "CLOSED COMMUNITY": (
        "Any non-terminal item of a closed community",
        "**CC void**",
        "—",
        "waits",
    ),
    "CHALLENGES": (
        "Challenge `OPEN` … `DISPUTED`",
        "H5, H7, H9, H11, H15 (M1.7); H13 and the refusal only shorten or re-bound",
        "party exits, moderation",
        "settling steps wait",
    ),
}

STAKES = {"bob": ("YES", 30 * YAP), "carol": ("NO", 20 * YAP)}


def test_the_contract_documents_every_market_state_and_the_challenge_row() -> None:
    text = (Path(__file__).parents[3] / "docs/spec/m1.8-integration-contracts.md").read_text(encoding="utf-8")
    assert "### 3.10 Reachability: no stranded escrow" in text
    section = text.split("### 3.10 Reachability: no stranded escrow", 1)[1].split("\n## ", 1)[0]
    for state, (prefix, time_exit, party, frozen) in DOCUMENTED.items():
        row = next((ln for ln in section.splitlines() if ln.startswith(f"| {prefix} |")), None)
        assert row is not None, f"state {state} is not documented"
        for cell in (time_exit, party, frozen):
            assert cell in row, (state, cell)
    assert set(MARKET_STATES) <= set(DOCUMENTED)  # every enumerated market state has its documented row
    # the enumeration is complete: every funded market status, and every dispute sub-state, is a row of the table
    assert {"OPEN", "CLOSED", "PROPOSED"} <= set(MARKET_STATES) and sum(
        s.startswith("DISPUTED") for s in MARKET_STATES
    ) == 3


def build_market(w: World, state: str) -> tuple[Any, Cast]:
    """The funded state through the real operations (Bob YES 30, Carol NO 20; Alice proposes NO)."""
    if state == "DISPUTED no decider":  # a community too small for a vote: Alice (resolver), Bob and Carol only
        people = [w.member("Alice"), w.member("Bob", fund=START), w.member("Carol", fund=START)]
        cid = w.community(people[0], people[1:])
        c = Cast(w, cid, *people, people[0], people[0], people[0])  # type: ignore[arg-type]
    else:
        c = cast(w, fund=START)
    reviewer = c.erin if state == "DISPUTED reviewer step" else None
    creator = c.alice if state == "DISPUTED no decider" else c.dave  # the owner cancels as an admin, not as the creator
    m = make_market(w, creator, c.cid, reviewer=reviewer, resolver=c.alice)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    if state == "OPEN":
        return m, c
    if state == "CLOSED COMMUNITY":
        close_community(w, c.cid)
        return m, c
    m = close_market(w, m)
    if state == "CLOSED":
        return m, c
    assert propose(c.alice, m, "NO").status_code == 201
    if state == "PROPOSED":
        return m, c
    assert dispute(c.bob, m).status_code == 201
    return m, c


def drive(w: World, market_id: Any) -> None:
    """The clock and the worker alone, until nothing moves any more (a frozen wait or the end)."""
    for _ in range(16):
        status, due = w.rows("SELECT status, next_due_at FROM market WHERE id = %s", market_id)[0]
        if status == "SETTLED":
            return
        before = (status, due, w.scalar("SELECT status FROM dispute WHERE market_id = %s", market_id))
        w.advance_clock(max(0.0, (due - w.now()).total_seconds()) + 5)
        w.run_worker()
        w.run_worker()  # a duplicate run changes nothing the first did not
        after = w.rows("SELECT status, next_due_at FROM market WHERE id = %s", market_id)[0]
        if (after[0], after[1], w.scalar("SELECT status FROM dispute WHERE market_id = %s", market_id)) == before:
            return


def escrow(w: World, market_id: Any) -> int:
    return int(
        w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", market_id)
    )


def terminal_postings(w: World, market_id: Any) -> int:
    return int(
        w.scalar("SELECT count(*) FROM posting WHERE market_id = %s AND kind IN ('SETTLEMENT', 'REFUND')", market_id)
    )


def expected_end(state: str) -> tuple[int, int]:
    """(Bob, Carol) after the end: NO wins the 50 pool only when the proposal stands undisputed (M12); every other path is
    an exact refund (no proposal: M10; nobody votes: INVALID; no eligible decider: M16; closed community: CC; OPEN: M10)."""
    if state == "PROPOSED":
        return START - 30 * YAP, START + 30 * YAP  # Carol: NO 20 stake + Bob's 30
    return START, START


@pytest.mark.parametrize("freeze_name", list(FREEZES))
@pytest.mark.parametrize("state", MARKET_STATES)
def test_every_market_state_under_every_freeze_reaches_a_terminal_state_with_zero_escrow(
    world: World, state: str, freeze_name: str
) -> None:
    w = world
    m, c = build_market(w, state)
    active = FREEZES[freeze_name]
    freeze(w, active)
    drive(w, m.id)
    status = str(w.scalar("SELECT status FROM market WHERE id = %s", m.id))
    settling_frozen = FLAGS.SETTLEMENT_FROZEN in active
    if settling_frozen:  # an intentional frozen wait, bounded by the lift; amounts untouched; nothing else waits
        assert status in ("OPEN", "CLOSED", "PROPOSED", "DISPUTED"), status
        if state == "OPEN":
            assert status == "CLOSED"  # M5 is not settling and ran; the follow-up M10 waits
        assert escrow(w, m.id) == 50 * YAP and terminal_postings(w, m.id) == 0
        assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", m.id) == 0
        assert w.scalar("SELECT next_due_at FROM market WHERE id = %s", m.id) <= w.now()
        if state == "DISPUTED reviewer step":  # M14a is not settling: the vote opened, its tally waits
            assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
        lift(w, active)
        w.run_worker()
    else:
        lift(w, active)
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "SETTLED"
    assert escrow(w, m.id) == 0
    assert (w.balance(c.bob), w.balance(c.carol)) == expected_end(state)  # the wait changed no amount
    assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", m.id) == 1
    assert terminal_postings(w, m.id) == 1
    assert w.run_worker() == 0  # a duplicate run after the end: no second refund or payout
    assert terminal_postings(w, m.id) == 1
    w.assert_invariants()


@pytest.mark.parametrize("freeze_name", ["none", "settlement"])
def test_party_and_staff_exits_follow_the_freeze_matrix(world: World, freeze_name: str) -> None:
    """§3.6: refused while ``settlement_frozen`` — admin cancel (M7), moderation removal (M8), reviewer decision (M14);
    continuing — proposals (M9), disputes (M11) and votes (V1). A refusal commits nothing; after the lift the same call works."""
    w = world
    active = FREEZES[freeze_name]
    frozen = FLAGS.SETTLEMENT_FROZEN in active
    staff = staff_member(w, "MODERATOR")

    def attempt(call: Any, ok: bool) -> Any:
        before = w.rows("SELECT id, status FROM market ORDER BY id")
        settled_before = w.scalar("SELECT count(*) FROM settlement")
        freeze(w, active)
        r = call()
        if ok or not frozen:
            assert r.status_code in (200, 201), r.text
        else:
            assert r.status_code == 503 and code(r) == "SETTLEMENT_FROZEN", r.text
            assert w.rows("SELECT id, status FROM market ORDER BY id") == before  # nothing committed
            assert w.scalar("SELECT count(*) FROM settlement") == settled_before
        lift(w, active)
        return r

    # M7 and M8 on open markets of two communities, M14 on a disputed one, M9/M11/V1 continue
    m7, c7 = build_market(w, "OPEN")
    r = attempt(lambda: c7.alice.post(f"/api/v1/markets/{m7.id}/cancellation", {"reason": "Unresolvable."}), False)
    if frozen:
        assert c7.alice.post(f"/api/v1/markets/{m7.id}/cancellation", {"reason": "Unresolvable."}).status_code == 200
    m8, _ = build_market(w, "OPEN")
    attempt(lambda: remove_market(staff, str(m8.id)), False)
    if frozen:
        assert remove_market(staff, str(m8.id)).status_code == 200
    m9, c9 = build_market(w, "CLOSED")
    attempt(lambda: propose(c9.alice, m9, "NO"), True)  # a proposal moves no YAP: it continues
    attempt(lambda: dispute(c9.bob, m9), True)  # so does opening a dispute
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m9.id) == "VOTING"
    attempt(lambda: vote(c9.dave, m9, "YES"), True)  # and a vote
    m14, c14 = build_market(w, "DISPUTED reviewer step")
    decision = {"decision": "CONFIRM", "reason": "The source confirms."}
    attempt(lambda: c14.erin.post(f"/api/v1/markets/{m14.id}/dispute/decision", decision), False)
    if frozen:
        assert c14.erin.post(f"/api/v1/markets/{m14.id}/dispute/decision", decision).status_code == 200
    assert r is not None


# --- challenges: the two M1.8 states and the closure ----------------------------------------------------------------------


def build_challenge(w: World, state: str) -> tuple[Any, str]:
    p = pair(w, fund=START)
    if state == "DISPUTED nominee":
        chid = STATES["DISPUTED_NOMINEE"][0](w, p)
    elif state == "DISPUTED arbiter refused":
        chid = build_disputed_arbiter(w, p)
        resp = p.third.post(f"/api/v1/challenges/{chid}/arbitration-refusal")
        assert resp.status_code == 200, resp.text
    else:
        chid = STATES["ACCEPTED"][0](w, p)
        close_community(w, p.cid)
    return p, chid


A_M = (1_000_000 * 250_000) // 600_000  # independent: floor(a·F/c) = 416 666 (CH-E02)


@pytest.mark.parametrize("freeze_name", list(FREEZES))
@pytest.mark.parametrize("state", CHALLENGE_STATES)
def test_every_new_challenge_state_under_every_freeze_reaches_a_terminal_state_with_zero_escrow(
    world: World, state: str, freeze_name: str
) -> None:
    w = world
    p, chid = build_challenge(w, state)
    active = FREEZES[freeze_name]
    freeze(w, active)
    for _ in range(12):
        status, due = w.rows("SELECT status, next_due_at FROM challenge WHERE id = %s", UUID(chid))[0]
        if status == "SETTLED":
            break
        w.advance_clock(max(0.0, (due - w.now()).total_seconds()) + 5)
        w.run_worker()
        w.run_worker()
        after = w.rows("SELECT status, next_due_at FROM challenge WHERE id = %s", UUID(chid))[0]
        if after == (status, due):
            break
    status = str(w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(chid)))
    if FLAGS.SETTLEMENT_FROZEN in active:  # H15 and the closure void wait: bounded by the lift
        assert (
            status
            in (
                "ACCEPTED",
                "CLOSED",
                "DISPUTED",
            )  # CC wins over H7: an accepted challenge of a closed community stays put
            and w.scalar(
                "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", UUID(chid)
            )
            == A_M + 250_000
        )
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)) == 0
        lift(w, active)
        w.run_worker()
    else:
        lift(w, active)
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(chid)) == "SETTLED"
    assert w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                    UUID(chid)) == 0  # fmt: skip
    assert (w.balance(p.proposer), w.balance(p.opponent)) == (START, START)  # exact refunds, nothing else moved
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)) == 1
    assert w.run_worker() == 0
    w.assert_invariants()
