"""T-SEC-25 rows of the M1.8 operations (auth-and-security §7.2; M1.8 integration contracts §3.4, §10.1 stream D): every new
operation against the roles of the permission matrix, through the API on real PostgreSQL 18.

Rows: 12 (c7: ``staffCloseCommunity`` — operator only), 20 (admin cancel), 26 (propose, fallback c13), 27 (open or join a dispute
c15), 29 (decide, reviewer c17), 30 (vote, eligible member c18), 37 (nominate a decider), 38 (decide a disputed challenge: arbiter
and, after H13, the nominee c20), the arbiter's refusal (D118, a party-less, arbiter-only act), 40 (report), 41 (handle a
report), 43 (remove a market or challenge), 46 (reveal an identity: operator only, c12) and the evidence and own-data reads.

An answer is *denied* when it is ``404`` (a hidden resource or a route that does not exist for the role) or ``403`` (not
eligible); *allowed* is anything else below 500 that is not ``401``, a ``2xx`` when the cell is ``✓`` or its condition holds.
Each cell runs on a fresh state (an allowed call changes it)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.b8_support import STATES, build_disputed_arbiter
from tests.challenges.c_support import outsider as make_outsider
from tests.challenges.support import pair
from tests.markets.a18_support import dispute, propose, vote, vworld
from tests.markets.s0_support import YAP, advance_to, close_market, make_market, place
from tests.markets.world import Member, World
from tests.moderation.support import report
from tests.privacy import leak

pytestmark = pytest.mark.db
world = vworld  # the shared world with every M1.8 router mounted

NOTE = [{"kind": "NOTE", "text": "Announced."}]


class Roles:
    """The roles of the matrix in one community: OW owner, AD admin, ME plain member, Cr creator, Rs resolver, Pa/Pb
    participants, Rv reviewer, El1/El2 eligible voters, OPR/MOD staff, OUT a non-member."""

    def __init__(self, w: World) -> None:
        self.w = w
        mk = lambda name: w.member(name, fund=100 * YAP)  # noqa: E731
        self.ow, self.ad, self.me, self.cr, self.rs, self.pa, self.pb, self.rv, self.el1, self.el2 = (
            mk(n) for n in ("OW", "AD", "ME", "CR", "RS", "PA", "PB", "RV", "EL1", "EL2")
        )
        self.cid = w.community(
            self.ow, [self.ad, self.me, self.cr, self.rs, self.pa, self.pb, self.rv, self.el1, self.el2]
        )
        w.owner.execute(
            "UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s",
            (self.cid, self.ad.user_id),
        )
        self.opr = leak.staff_member(w, "OPERATOR")
        self.mod = leak.staff_member(w, "MODERATOR")
        self.out = make_outsider(w)

    def market(self, state: str, *, visibility: str = "OPEN") -> Any:
        """OPEN / CLOSED / PROPOSED / REVIEWER (disputed, reviewer step) / VOTING (disputed, no reviewer)."""
        w = self.w
        reviewer = self.rv if state == "REVIEWER" else None
        m = make_market(w, self.cr, self.cid, visibility=visibility, resolver=self.rs, reviewer=reviewer)
        place(m, self.pa, "YES", 30 * YAP)
        place(m, self.pb, "NO", 20 * YAP)
        if state == "OPEN":
            return m
        m = close_market(w, m)
        if state == "CLOSED":
            return m
        assert propose(self.rs, m, "NO").status_code == 201
        if state == "PROPOSED":
            return m
        assert dispute(self.pa, m).status_code == 201
        return m


def outcome(r: Any) -> str:
    if r.status_code in (403, 404):
        return "denied"
    assert r.status_code < 500 and r.status_code != 401, (r.status_code, r.text)
    return "allowed"


def check(
    w: World, row: str, build: Callable[[Roles], Any], call: Callable[[Roles, Member | Any, Any], Any],
    expect: dict[str, str],
) -> int:  # fmt: skip
    """Run ``call`` as every role of ``expect`` on its own fresh state; return the number of cells checked."""
    n = 0
    for role, want in expect.items():
        roles = Roles(w)
        state = build(roles)
        caller = getattr(roles, role)
        r = call(roles, caller, state)
        got = outcome(r)
        assert got == want, (row, role, want, got, r.status_code, r.text[:200])
        if want == "allowed":
            assert r.status_code in (200, 201, 202), (row, role, r.status_code, r.text[:200])
        n += 1
    return n


ALL_MEMBERS = ("ow", "ad", "me", "cr", "rs", "pa", "pb", "rv", "el1", "el2")
HIDDEN_FROM = ("opr", "mod", "out")  # staff hold no membership; a non-member sees nothing


def test_row_12_staff_close_community_is_for_operators_only(world: World) -> None:
    w = world
    expect = {"opr": "allowed", "mod": "denied", "ow": "denied", "ad": "denied", "me": "denied", "out": "denied"}
    n = check(w, "12", lambda r: None, lambda r, who, _s: who.post(f"/api/v1/staff/communities/{r.cid}/closure",
                                                                    {"reason": "Prohibited content."}), expect)  # fmt: skip
    assert n == 6


def test_row_20_admin_cancel(world: World) -> None:
    w = world
    expect = {"ow": "allowed", "ad": "allowed", "me": "denied", "rs": "denied", "pa": "denied", "rv": "denied",
              "opr": "denied", "mod": "denied", "out": "denied"}  # fmt: skip
    # a market created by someone else (Cr), with predictions, no position held by OW or AD (c8)
    check(w, "20", lambda r: r.market("CLOSED"), lambda r, who, m: who.post(f"/api/v1/markets/{m.id}/cancellation",
                                                                              {"reason": "Unresolvable."}), expect)  # fmt: skip


def test_row_26_propose_the_outcome(world: World) -> None:
    w = world
    body = {"outcome": "NO", "evidence": NOTE}
    # the named resolver proposes at once; OW and AD only from resolve_by + 72 h (c13); everyone else is denied
    check(w, "26 resolver", lambda r: r.market("CLOSED"), lambda r, who, m: who.post(f"/api/v1/markets/{m.id}/resolution", body),
          {"rs": "allowed", "me": "denied", "pa": "denied", "pb": "denied", "rv": "denied", "cr": "denied", "opr": "denied",
           "mod": "denied", "out": "denied"})  # fmt: skip

    def fallback(r: Roles, who: Any, m: Any) -> Any:
        advance_to(r.w, r.w.scalar("SELECT resolve_by + interval '72 hours' FROM market WHERE id = %s", m.id), 5)
        for person in (r.ow, r.ad, r.me, r.cr, r.rs, r.pa, r.pb, r.rv, r.el1, r.el2):
            from tests.support.auth import login  # noqa: PLC0415

            person.session = login(person.client, r.w.pool, person.user_id)
        return who.post(f"/api/v1/markets/{m.id}/resolution", body)

    check(
        w,
        "26 fallback c13",
        lambda r: r.market("CLOSED"),
        fallback,
        {"ow": "allowed", "ad": "allowed", "me": "denied", "pa": "denied"},
    )
    # before resolve_by + 72 h the owner's proposal is refused by state, not by role (409): c13 not yet met
    roles = Roles(w)
    m = roles.market("CLOSED")
    r = roles.ow.post(f"/api/v1/markets/{m.id}/resolution", body)
    assert r.status_code == 409 and r.json()["code"] == "INVALID_STATE", r.text


def test_row_27_open_or_join_a_dispute(world: World) -> None:
    w = world
    check(w, "27", lambda r: r.market("PROPOSED"), lambda r, who, m: dispute(who, m),
          {"pa": "allowed", "pb": "allowed", "rs": "denied", "me": "denied", "ow": "denied", "ad": "denied", "rv": "denied",
           "el1": "denied", "cr": "denied", "opr": "denied", "mod": "denied", "out": "denied"})  # fmt: skip


def test_row_29_decide_a_dispute_is_for_the_named_reviewer(world: World) -> None:
    w = world
    body = {"decision": "INVALID", "reason": "The source is unclear."}
    check(w, "29", lambda r: r.market("REVIEWER"), lambda r, who, m: who.post(f"/api/v1/markets/{m.id}/dispute/decision", body),
          {"rv": "allowed", "rs": "denied", "pa": "denied", "pb": "denied", "me": "denied", "ow": "denied", "ad": "denied",
           "el1": "denied", "cr": "denied", "opr": "denied", "mod": "denied", "out": "denied"})  # fmt: skip


def test_row_30_vote_on_a_dispute_is_for_the_eligible(world: World) -> None:
    w = world
    check(w, "30", lambda r: r.market("VOTING"), lambda r, who, m: vote(who, m, "YES"),
          {"el1": "allowed", "el2": "allowed", "ow": "allowed", "ad": "allowed", "me": "allowed", "rv": "allowed",
           "cr": "allowed", "rs": "denied", "pa": "denied", "pb": "denied", "opr": "denied", "mod": "denied", "out": "denied"})  # fmt: skip


def challenge_scene(w: World, state: str) -> tuple[Any, str]:
    p = pair(w)
    return p, STATES[state][0](w, p)


def test_rows_37_and_38_and_the_arbiter_refusal(world: World) -> None:
    w = world

    # 37: a party nominates a decider in a dispute without an arbiter; nobody else does
    def nominate(p: Any, who: Member, chid: str) -> Any:
        return who.post(
            f"/api/v1/challenges/{chid}/decider-nomination", {"nominee_member_id": w.member_id(p.cid, p.owner)}
        )

    for role, want in (("proposer", "allowed"), ("opponent", "allowed"), ("third", "denied"), ("owner", "denied")):
        p, chid = challenge_scene(w, "DISPUTED_NO_DECIDER")
        r = nominate(p, getattr(p, role) if role != "owner" else p.third, chid)
        if role == "owner":  # the owner is the nominee: use the third member as the caller instead
            r = nominate(p, p.third, chid)
        assert outcome(r) == want, ("37", role, r.status_code, r.text)
    p, chid = challenge_scene(w, "DISPUTED_NO_DECIDER")
    assert outcome(nominate(p, make_outsider(w), chid)) == "denied"
    assert outcome(nominate(p, leak.staff_member(w, "OPERATOR"), chid)) == "denied"
    # 38: the arbiter decides; the parties and everybody else do not
    body = {"decision": "INVALID", "reason": "I compared both sources and the record is unclear."}
    for role, want in (("third", "allowed"), ("proposer", "denied"), ("opponent", "denied"), ("owner", "denied")):
        p, chid = challenge_scene(w, "DISPUTED_ARBITER")
        r = getattr(p, role).post(f"/api/v1/challenges/{chid}/decision", body)
        assert outcome(r) == want, ("38", role, r.status_code, r.text)
    p, chid = challenge_scene(w, "DISPUTED_ARBITER")
    for who in (make_outsider(w), leak.staff_member(w, "MODERATOR")):
        assert outcome(who.post(f"/api/v1/challenges/{chid}/decision", body)) == "denied"
    # 38 c20: after H13 the jointly selected nominee decides, the arbiter-less parties do not
    p, chid = challenge_scene(w, "DISPUTED_NOMINEE")
    assert outcome(p.proposer.post(f"/api/v1/challenges/{chid}/decision", body)) == "denied"
    assert outcome(p.owner.post(f"/api/v1/challenges/{chid}/decision", body)) == "denied"
    assert outcome(p.third.post(f"/api/v1/challenges/{chid}/decision", body)) == "allowed"
    # D118: only the arbiter refuses; after the refusal the arbiter cannot nominate (excluded) nor decide
    for role, want in (("third", "allowed"), ("proposer", "denied"), ("opponent", "denied"), ("owner", "denied")):
        p, chid = challenge_scene(w, "DISPUTED_ARBITER")
        r = getattr(p, role).post(f"/api/v1/challenges/{chid}/arbitration-refusal")
        assert outcome(r) == want, ("refusal", role, r.status_code, r.text)
    p = pair(w)
    chid = build_disputed_arbiter(w, p)
    assert p.third.post(f"/api/v1/challenges/{chid}/arbitration-refusal").status_code == 200
    assert outcome(nominate(p, p.third, chid)) == "denied"  # Ar ✗: not a party
    assert outcome(p.third.post(f"/api/v1/challenges/{chid}/decision", body)) == "denied"
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(chid)) == "DISPUTED"


def test_row_40_every_member_may_report_and_nobody_else(world: World) -> None:
    w = world
    expect = dict.fromkeys(ALL_MEMBERS, "allowed") | dict.fromkeys(HIDDEN_FROM, "denied")
    check(w, "40", lambda r: r.market("OPEN"), lambda r, who, m: report(who, r.cid, "MARKET", m.id, "SPAM"), expect)


def test_rows_41_and_43_staff_handle_reports_and_remove_items(world: World) -> None:
    w = world

    def filed(r: Roles) -> tuple[Any, str]:
        m = r.market("OPEN")
        rid = report(r.me, r.cid, "MARKET", m.id, "SPAM").json()["data"]["report_id"]
        return m, rid

    # 41: handle reports — staff only; owners and admins have no community-rule routing (D113)
    for who, want in (("opr", "allowed"), ("mod", "allowed"), ("ow", "denied"), ("ad", "denied"), ("me", "denied"),
                      ("out", "denied")):  # fmt: skip
        roles = Roles(w)
        _, rid = filed(roles)
        r = getattr(roles, who).post(
            f"/api/v1/staff/reports/{rid}/decision", {"action": "DISMISS", "reason": "Reviewed by staff."}
        )
        assert outcome(r) == want, ("41", who, r.status_code, r.text)
    # 43: remove a market or a challenge (event void) — staff only
    reason = {"reason": "It breaks the house rules."}
    for who, want in (("opr", "allowed"), ("mod", "allowed"), ("ow", "denied"), ("ad", "denied"), ("cr", "denied"),
                      ("rs", "denied"), ("pa", "denied"), ("out", "denied")):  # fmt: skip
        roles = Roles(w)
        m = roles.market("OPEN")
        r = getattr(roles, who).post(f"/api/v1/staff/markets/{m.id}/removal", reason)
        assert outcome(r) == want, ("43 market", who, r.status_code, r.text)
    for who, want in (("opr", "allowed"), ("mod", "allowed"), ("proposer", "denied"), ("opponent", "denied"),
                      ("owner", "denied"), ("third", "denied")):  # fmt: skip
        p, chid = challenge_scene(w, "ACCEPTED")
        caller = (
            leak.staff_member(w, "OPERATOR" if who == "opr" else "MODERATOR")
            if who in ("opr", "mod")
            else getattr(p, who)
        )
        r = caller.post(f"/api/v1/staff/challenges/{chid}/removal", reason)
        assert outcome(r) == want, ("43 challenge", who, r.status_code, r.text)


def test_row_46_reveal_an_identity_is_for_the_operator_only(world: World) -> None:
    from tests.moderation.test_reveal import Scene  # noqa: PLC0415

    w = world
    scene = Scene(w)
    from tests.markets.a_support import Staff  # noqa: PLC0415

    for who, want in (("mod", "denied"), ("ow", "denied"), ("ad", "denied"), ("me", "denied"), ("opr", "allowed")):
        caller = {"mod": Staff(w, "MODERATOR"), "opr": scene.operator, "ow": scene.c.alice, "ad": scene.c.bob,
                  "me": scene.c.carol}[who]  # fmt: skip
        r = scene.reveal(staff=caller, key=uuid4())
        assert outcome(r) == want, ("46", who, r.status_code, r.text)


def test_evidence_and_own_data_reads_follow_membership_and_need_a_session(world: World) -> None:
    w = world
    roles = Roles(w)
    m = roles.market("PROPOSED", visibility="NAMES_HIDDEN")
    evidence = w.scalar(
        "SELECT e.id FROM evidence_item e JOIN resolution r ON r.id = e.resolution_id WHERE r.market_id = %s", m.id
    )
    for who in ALL_MEMBERS:
        assert getattr(roles, who).get(f"/api/v1/evidence/{evidence}").status_code == 200, who  # members read it
    for who in HIDDEN_FROM:
        assert outcome(getattr(roles, who).get(f"/api/v1/evidence/{evidence}")) == "denied", who  # nobody else does
    from fastapi.testclient import TestClient  # noqa: PLC0415

    anon = TestClient(w.app, raise_server_exceptions=False)
    for path in ("/api/v1/users/me/tasks", "/api/v1/users/me/notifications", f"/api/v1/evidence/{evidence}"):
        assert anon.get(path).status_code == 401, path
    for path in (f"/api/v1/staff/communities/{roles.cid}/closure", "/api/v1/staff/reports"):  # staff routes hide
        assert anon.get(path).status_code in (401, 404), path
    for who in (*ALL_MEMBERS, "opr", "mod", "out"):  # tasks and notifications are the caller's own, for any account
        for path in ("/api/v1/users/me/tasks", "/api/v1/users/me/notifications"):
            assert getattr(roles, who).get(path).status_code == 200, (who, path)
    for who in ALL_MEMBERS:
        assert getattr(roles, who).get(f"/api/v1/staff/communities/{roles.cid}/closure").status_code == 404, who
