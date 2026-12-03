"""Acceptance criterion 3 (M1.7 integration contracts §3.7, §3.8, §10.2): *no reachable funded challenge state lacks a safe
resolution or refund path*. Every funded state is enumerated with every freeze combination and the documented exit is
exercised:

* **the time exit** — under the clock alone (a freeze lifted at the end is the only outside action) every state ends
  in a terminal state with zero escrow; while ``settlement_frozen`` a settling step (H9, H11, H15) is an *intentional
  frozen wait*: the status and the escrow are unchanged, ``next_due_at`` is in the past, the read model offers no
  action, and after the lift the settlement is exactly the one an unfrozen run produces (independently computed
  balances); nothing else may wait;
* **the party exits** — decline, withdraw, mutual cancel, confirm, disagree, the arbiter's decision, propose: allowed
  or refused (``SETTLEMENT_FROZEN``, ``RESERVE_FROZEN``) exactly as §3.6 says, a refusal changes nothing and the same
  call succeeds after the lift;
* **a party or the arbiter leaving** the community in every state (REQ-C6: positions stay and settle) does not strand
  anything, and the leaver can no longer act.

The contract table (§3.8) is generated from the same data as :data:`DOCUMENTED`; ``test_the_contract_documents_every_state``
fails if a state or exit goes undocumented."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b_support import cancel_consent, decline, receipts_of, status_of, withdraw
from tests.challenges.c_support import decide, disagree
from tests.challenges.support import (
    YAP,
    Pair,
    Scenario,
    accept,
    accepted,
    closed,
    create,
    matched,
    pair,
    propose,
)
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.world import World
from yapbet.freeze import flags

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
FUND = 100 * YAP
FLAGS = flags.FreezeFlag
FREEZES: dict[str, frozenset[flags.FreezeFlag]] = {
    "none": frozenset(),
    "settlement": frozenset({FLAGS.SETTLEMENT_FROZEN}),
    "exposure": frozenset({FLAGS.EXPOSURE_FROZEN}),
    "withdrawals": frozenset({FLAGS.WITHDRAWALS_FROZEN}),
    "all": frozenset(FLAGS),
}
STATES = ("OPEN", "ACCEPTED", "ACCEPTED+1 consent", "CLOSED", "PROPOSED", "DISPUTED+arbiter", "DISPUTED")

# state -> (time exit, party exits, what a frozen settlement does to the time exit)
DOCUMENTED: dict[str, tuple[str, str, str]] = {
    "OPEN": (
        "H5 expiry at `accept_deadline` releases `a`",
        "decline (opponent), withdraw (proposer), accept (not while `exposure_frozen`)",
        "continues: no settling step",
    ),
    "ACCEPTED": (
        "H7 close at `close_at`, then as `CLOSED`",
        "mutual cancel (both consents; refused while `settlement_frozen`)",
        "H7 continues; the follow-up H9 waits",
    ),
    "ACCEPTED+1 consent": (
        "H7 close; the single consent lapses unused",
        "second consent (refused while `settlement_frozen`)",
        "H7 continues; the follow-up H9 waits",
    ),
    "CLOSED": (
        "H9 void at `close_at + 14 d` (refund `A`, `F`)",
        "propose (either party, until the H9 deadline; continues while frozen)",
        "**waits** (frozen wait)",
    ),
    "PROPOSED": (
        "H11 at `window_ends_at` settles the proposal (silence confirms)",
        "confirm (refused while `settlement_frozen`), disagree (continues)",
        "**waits** (frozen wait)",
    ),
    "DISPUTED+arbiter": (
        "H15 void at `decider_deadline` (72 h)",
        "arbiter decides (refused while `settlement_frozen`)",
        "**waits** (frozen wait)",
    ),
    "DISPUTED": ("H15 void at `agreement_deadline` (48 h)", "none in M1.7 (H13 is M1.8)", "**waits** (frozen wait)"),
}
WAITING = {"CLOSED", "PROPOSED", "DISPUTED"}  # the only statuses that may wait for a lift
TERMINAL = {"SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL"}


def build(w: World, p: Pair, state: str) -> Scenario:
    """The funded state through the real operations (an arbiter is named and accepted only for ``DISPUTED+arbiter``)."""
    if state == "OPEN":
        ch = create(w, p.proposer, p.cid, p.opponent, a=A, c=C)
        return Scenario(p, str(ch["challenge_id"]), A, C, 0, 0)
    if state in ("ACCEPTED", "ACCEPTED+1 consent"):
        s = accepted(p, a=A, c=C, f=F)
        if state.endswith("consent"):
            assert cancel_consent(p.proposer, s.chid).status_code == 200
        return s
    arbiter = p.third if state == "DISPUTED+arbiter" else None
    s = closed(p, a=A, c=C, f=F, arbiter=arbiter)
    if state == "CLOSED":
        return s
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    if state == "PROPOSED":
        return s
    assert disagree(p.opponent, s.chid).status_code == 200
    return s


def freeze(w: World, names: frozenset[flags.FreezeFlag]) -> None:
    for flag in names:
        _freeze(w, flag)


def lift(w: World, names: frozenset[flags.FreezeFlag]) -> None:
    for flag in names:
        _lift(w, flag)


def balances(w: World, p: Pair) -> tuple[int, int]:
    return w.balance(p.proposer), w.balance(p.opponent)


def expected_end(state: str) -> tuple[str, tuple[int, int]]:
    """The terminal status and the proposer's and opponent's balances after the time exit (independent reference:
    ``A = floor(a·F/c)``; start balance ``FUND``; proposer side YES)."""
    am = matched(A, C, F)
    assert am == 416_666  # CH-E02 of contracts §4: the figures are fixed outside the application
    if state == "OPEN":
        return "EXPIRED", (FUND, FUND)
    if state == "PROPOSED":  # H11: the proposed YES settles, the proposer wins the pot A + F
        return "SETTLED", (FUND + F, FUND - F)
    return "SETTLED", (FUND, FUND)  # a void (H9, H15) refunds both


def escrow(w: World, chid: str) -> int:
    return int(w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                        UUID(chid)))  # fmt: skip


def drive_by_the_clock(w: World, chid: str) -> None:
    """The clock and the worker alone, until nothing changes any more."""
    for _ in range(12):
        status, due = w.rows("SELECT status, next_due_at FROM challenge WHERE id = %s", UUID(chid))[0]
        if status in TERMINAL:
            return
        before = (status, due)
        w.advance_clock(max(0.0, (due - w.now()).total_seconds()) + 5)
        w.run_worker()
        w.run_worker()  # a duplicate run changes nothing the first did not
        after = w.rows("SELECT status, next_due_at FROM challenge WHERE id = %s", UUID(chid))[0]
        if after == before:  # nothing moved although due: a wait
            return


# --- the time exit ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("freeze_name", list(FREEZES))
@pytest.mark.parametrize("state", STATES)
def test_every_state_under_every_freeze_reaches_a_terminal_state_with_zero_escrow(
    world: World, state: str, freeze_name: str
) -> None:
    w = world
    p = pair(w, fund=FUND)
    s = build(w, p, state)
    active = FREEZES[freeze_name]
    freeze(w, active)
    drive_by_the_clock(w, s.chid)
    status = status_of(w, s.chid)
    waits = FLAGS.SETTLEMENT_FROZEN in active and state != "OPEN"
    if waits:
        # an intentional frozen wait, bounded by the lift; amounts untouched; visible; no stranded state
        assert status in WAITING, status
        assert escrow(w, s.chid) == s.a_matched + F
        assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", UUID(s.chid)) <= w.now()
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(s.chid)) == 0
        for who in (p.proposer, p.opponent, p.third):
            view = w.second_client(who).get(f"/api/v1/challenges/{s.chid}").json()["data"]
            assert view["status"] == status and view["actions"] == []  # "waiting for the settlement to be processed"
        lift(w, active)
        w.run_worker()
    else:
        lift(w, active)
    want_status, want_balances = expected_end(state)
    assert status_of(w, s.chid) == want_status
    assert escrow(w, s.chid) == 0
    assert balances(w, p) == want_balances  # the wait changed no amount
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(s.chid)) == (
        0 if want_status == "EXPIRED" else 1
    )
    assert w.run_worker() == 0  # the duplicate run after the end: nothing, no second refund or release
    kinds = [k for k, _ in w.postings(challenge_id=UUID(s.chid))]
    assert sum(k in ("REFUND", "SETTLEMENT") for k in kinds) <= 1 and kinds.count("CHALLENGE_RELEASE") <= 2


# --- the party exits ---------------------------------------------------------------------------------------------------


def exit_call(state: str, p: Pair, chid: str, which: str, am: int) -> Any:
    return {
        "decline": lambda: decline(p.opponent, chid),
        "withdraw": lambda: withdraw(p.proposer, chid),
        "accept": lambda: accept(p.opponent, chid, F, am),
        "consent1": lambda: cancel_consent(p.proposer, chid),
        "consent2": lambda: cancel_consent(p.opponent, chid),
        "propose": lambda: propose(p.opponent, chid, "NO"),
        "confirm": lambda: p.opponent.post(f"/api/v1/challenges/{chid}/confirmation"),
        "disagree": lambda: disagree(p.opponent, chid),
        "decide": lambda: decide(p.third, chid, "INVALID"),
    }[which]()


# (state, exit) -> terminal status afterwards (``None``: not terminal) and whether `settlement_frozen` refuses it
PARTY_EXITS: list[tuple[str, str, str | None, bool]] = [
    ("OPEN", "decline", "DECLINED", False),
    ("OPEN", "withdraw", "WITHDRAWN", False),
    ("ACCEPTED", "consent1", None, True),  # the first consent is refused too (D92) and records nothing
    ("ACCEPTED+1 consent", "consent2", "CANCELLED_MUTUAL", True),
    ("CLOSED", "propose", None, False),
    ("PROPOSED", "confirm", "SETTLED", True),
    ("PROPOSED", "disagree", None, False),
    ("DISPUTED+arbiter", "decide", "SETTLED", True),
]


@pytest.mark.parametrize("freeze_name", list(FREEZES))
@pytest.mark.parametrize(("state", "which", "terminal", "refused_when_settlement_frozen"), PARTY_EXITS)
def test_the_party_exits_are_allowed_or_refused_exactly_as_documented(
    world: World,
    *,
    state: str,
    which: str,
    terminal: str | None,
    refused_when_settlement_frozen: bool,
    freeze_name: str,
) -> None:
    w = world
    p = pair(w, fund=FUND)
    s = build(w, p, state)
    active = FREEZES[freeze_name]
    freeze(w, active)
    consents = "SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s"
    before = (status_of(w, s.chid), escrow(w, s.chid), balances(w, p))
    recorded = w.scalar(consents, UUID(s.chid))
    resp = exit_call(state, p, s.chid, which, s.a_matched)
    if refused_when_settlement_frozen and FLAGS.SETTLEMENT_FROZEN in active:
        assert resp.status_code == 503 and resp.json()["code"] == "SETTLEMENT_FROZEN", resp.text
        assert (status_of(w, s.chid), escrow(w, s.chid), balances(w, p)) == before  # nothing committed (D92)
        assert w.scalar(consents, UUID(s.chid)) == recorded  # nothing recorded either (not even a first consent)
        lift(w, active)
        resp = exit_call(state, p, s.chid, which, s.a_matched)  # the same call succeeds after the lift
    else:
        lift(w, active)
    assert resp.status_code == 200, resp.text
    if terminal is not None:
        assert status_of(w, s.chid) == terminal and escrow(w, s.chid) == 0
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(s.chid)) == (
            1 if terminal == "SETTLED" else 0
        )
    else:
        assert escrow(w, s.chid) == s.a_matched + F  # still funded and still has its time exit
        assert w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", UUID(s.chid)) is not None


@pytest.mark.parametrize("freeze_name", ["none", "exposure"])
def test_an_open_challenge_under_exposure_frozen_refuses_acceptance_and_keeps_every_exit(
    world: World, freeze_name: str
) -> None:
    w = world
    p = pair(w, fund=FUND)
    s = build(w, p, "OPEN")
    active = FREEZES[freeze_name]
    freeze(w, active)
    resp = exit_call("OPEN", p, s.chid, "accept", matched(A, C, F))
    if active:
        assert resp.status_code == 503 and resp.json()["code"] == "RESERVE_FROZEN"
        assert status_of(w, s.chid) == "OPEN" and escrow(w, s.chid) == A
        assert withdraw(p.proposer, s.chid).status_code == 200  # the way out stays open
        assert escrow(w, s.chid) == 0 and w.balance(p.proposer) == FUND
    else:
        assert resp.status_code == 200
    lift(w, active)


def test_a_disputed_challenge_without_an_arbiter_has_no_party_exit_only_the_clock(world: World) -> None:
    w = world
    p = pair(w, fund=FUND)
    s = build(w, p, "DISPUTED")
    for who in (p.third, p.proposer, p.opponent):  # nobody decides (the arbiter, if any, was declined or not named)
        resp = decide(who, s.chid, "INVALID")
        assert resp.status_code == 403 and resp.json()["code"] == "NOT_PARTICIPANT", resp.text
    assert status_of(w, s.chid) == "DISPUTED"
    w.advance_clock(48 * 3600 + 60)
    w.run_worker()
    assert status_of(w, s.chid) == "SETTLED" and escrow(w, s.chid) == 0 and balances(w, p) == (FUND, FUND)


# --- a party or the arbiter leaves (REQ-C6: positions stay and settle) ---------------------------------------------------


@pytest.mark.parametrize("leaver", ["proposer", "opponent", "arbiter"])
@pytest.mark.parametrize("state", STATES)
def test_a_party_or_the_arbiter_leaving_strands_nothing(world: World, state: str, leaver: str) -> None:
    w = world
    p = pair(w, fund=FUND)
    s = build(w, p, state)
    who = {"proposer": p.proposer, "opponent": p.opponent, "arbiter": p.third}[leaver]
    assert who.post(f"/api/v1/communities/{p.cid}/leave", {}).status_code in (200, 204)
    gone = who.get(f"/api/v1/challenges/{s.chid}")
    assert gone.status_code == 404  # a former member sees and does nothing (byte-identical 404)
    assert who.post(f"/api/v1/challenges/{s.chid}/decision", {"decision": "INVALID", "reason": "r"}).status_code == 404
    drive_by_the_clock(w, s.chid)
    want_status, want_balances = expected_end(state)
    assert status_of(w, s.chid) == want_status
    assert escrow(w, s.chid) == 0
    assert balances(w, p) == want_balances  # the leaver's YAP is paid out like anybody's
    assert w.run_worker() == 0


def test_an_arbiter_who_left_cannot_decide_and_the_dispute_voids_at_the_deadline(world: World) -> None:
    w = world
    p = pair(w, fund=FUND)
    s = build(w, p, "DISPUTED+arbiter")
    assert p.third.post(f"/api/v1/communities/{p.cid}/leave", {}).status_code in (200, 204)
    assert decide(p.third, s.chid, "INVALID").status_code == 404
    assert status_of(w, s.chid) == "DISPUTED" and escrow(w, s.chid) == s.a_matched + F
    # a party still sees the dispute and its deadline: the exit is the clock
    view = p.proposer.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert view["dispute"]["decider_deadline"] is not None
    w.advance_clock(72 * 3600 + 60)
    w.run_worker()
    assert status_of(w, s.chid) == "SETTLED" and escrow(w, s.chid) == 0 and balances(w, p) == (FUND, FUND)
    assert {r["user_id"] for r in receipts_of(w, s.chid) if r["source_id"] != UUID(s.chid)} >= {
        p.proposer.user_id,
        p.opponent.user_id,
    }


def test_the_contract_documents_every_state_and_exit() -> None:
    """§3.8 of the contract carries the table of :data:`DOCUMENTED` (rows are compared by state name and exit text)."""
    text = (Path(__file__).parents[3] / "docs/spec/m1.7-integration-contracts.md").read_text(encoding="utf-8")
    assert "### 3.8 No stranded escrow" in text
    section = text.split("### 3.8 No stranded escrow", 1)[1].split("\n## ", 1)[0]
    for state, (time_exit, party, frozen) in DOCUMENTED.items():
        row = next((ln for ln in section.splitlines() if ln.startswith(f"| `{state}` |")), None)
        assert row is not None, f"state {state} is not documented"
        for cell in (time_exit, party, frozen):
            assert cell in row, (state, cell)
    assert set(DOCUMENTED) == set(STATES)
