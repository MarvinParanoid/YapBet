"""The challenge leak suite (M1.7 stream D; owner acceptance requirements; contracts §7.1, §7.6, §8.2, D93, D94, D96, D99,
D101; privacy PRV-E1/E2, PRV-G5): every mounted ``GET`` route that can carry challenge data is driven as every role
across the challenge states, and every response is scanned for the secrets the visibility table (§7.1) does not allow
that role to see.

Roles: the proposer P, the opponent O, the named and accepted arbiter R, an unrelated arbiter U (of another challenge),
other members (M, the owner), a member blocked by P (BL), a former member, a non-member and both staff roles. States:
open, accepted, closed, proposed, disputed, settled (by the arbiter's decision), plus a held and a rejected request.

Secrets (distinctive tokens written into the texts): the dispute reason and the disagreement's evidence note (D99:
parties and the deciding arbiter only), the decision reason, the claim of a held request (the submitter only), the staff
note (staff only), the claim text of a published challenge (members only), the other members' user ids, e-mail addresses
and receipt ids; and structurally the probabilities (D94: ``my_probability`` of the caller only, never ``proposer_``,
``opponent_`` or ``party_`` fields of another member). Differential tests: a held, rejected or approved request changes
nothing other members see until it is published; preferences change nothing others see; a blocked member sees exactly
what any member sees; the four causes of ``NOT_ELIGIBLE`` are one byte-identical answer that does not depend on held
requests; concurrent state changes never show a reader an intermediate state. Timing is **report-only** (no claim that
timing channels are eliminated)."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.a_support import norm, post, prefs_get, prefs_put
from tests.challenges.c_support import decide, disagree
from tests.challenges.support import create, matched
from tests.challenges.test_f_challenges import challenge_body
from tests.markets.a_support import Staff
from tests.markets.a_support import decide as staff_decide
from tests.markets.world import YAP, Member, World
from tests.privacy import leak
from tests.support.auth import login
from tests.test_m13_foundation import _openapi_operations
from tests.test_m16_foundation import M17_OWNERS, M18_OWNERS

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
HOLD_CLAIM = "Ivan will be arrested this year"
CHALLENGE_OPERATIONS = sorted(op for op, owner in M17_OWNERS.items() if owner in ("A7", "B7", "C7"))
STAGES = ("open", "accepted", "closed", "proposed", "disputed", "settled")
PROBABILITY = {"P": 73, "O": 37, "M": 81, "BL": 19}  # private forecasts (D94)


# --- the cast and the secrets ---------------------------------------------------------------------------------------------


def token(label: str) -> str:
    return f"zq{label}{uuid4().hex[:10]}"


@dataclass
class Cast:
    w: World
    cid: UUID
    owner: Member
    p: Member
    o: Member
    r: Member  # the arbiter of CH1
    u: Member  # the arbiter of CH2 (unrelated to CH1)
    m: Member  # an ordinary member; proposer of CH2
    bl: Member  # blocked by P; opponent of CH2
    left: Member  # a former member
    outsider: Member
    operator: Member
    moderator: Member
    ch1: str = ""
    ch2: str = ""
    held_id: str = ""
    tokens: dict[str, str] = field(default_factory=dict)
    seen: list[tuple[str, str]] = field(default_factory=list)  # (method, url) of every request the scenario made

    def roles(self) -> dict[str, Member]:
        return {"owner": self.owner, "P": self.p, "O": self.o, "R": self.r, "U": self.u, "M": self.m, "BL": self.bl,
                "former": self.left, "outsider": self.outsider, "staff OPERATOR": self.operator,
                "staff MODERATOR": self.moderator}  # fmt: skip

    def members(self) -> list[Member]:
        return [self.owner, self.p, self.o, self.r, self.u, self.m, self.bl]


def cast(w: World) -> Cast:
    names = ["owner", "p", "o", "r", "u", "m", "bl", "left"]
    people = {n: w.member(f"{n.capitalize()}{uuid4().hex[:4]}", fund=300 * YAP) for n in names}
    cid = w.community(people["owner"], [people[n] for n in names[1:]])
    outsider = w.member(f"Out{uuid4().hex[:4]}", fund=YAP)
    c = Cast(w, cid, *[people[n] for n in names[:-1]], people["left"], outsider,  # type: ignore[arg-type]
             leak.staff_member(w, "OPERATOR"), leak.staff_member(w, "MODERATOR"))  # fmt: skip
    c.tokens = {
        k: token(k) for k in ("claim1", "claim2", "yes1", "dr1", "dr2", "ev1", "ev2", "xr1", "xr2", "held", "note")
    }
    return c


def go(c: Cast, who: Member, method: str, url: str, body: Any = None, **kw: Any) -> Any:
    """Every request of the scenario, recorded (the coverage test maps them onto the operations)."""
    c.seen.append((method, url))
    if method == "GET":
        return who.get(url, **kw)
    if method == "PUT":
        return who.client.put(url, json=body, headers=who.session.write_headers(key=uuid4()))
    return who.post(url, body, **kw)


def make(c: Cast, who: Member, opponent: Member, **kw: Any) -> str:
    """``createChallenge`` through the recorded driver; returns the new challenge's id."""
    r = go(c, who, "POST", f"/api/v1/communities/{c.cid}/challenges",
           challenge_body(c.w, c.cid, opponent, **{"a": A, "c": C, **kw}))  # fmt: skip
    assert r.status_code == 201, r.text
    return str(r.json()["data"]["challenge_id"])


def build(c: Cast) -> None:
    """Both challenges (state ``open``) and a pending held request of P (``c.held_id``)."""
    w, t = c.w, c.tokens
    c.left.post(f"/api/v1/communities/{c.cid}/leave", {})  # the former member leaves
    # P blocks BL and keeps accepting (D93: global, never visible to anyone else)
    assert go(c, c.p, "PUT", f"/api/v1/communities/{c.cid}/me/challenge-preferences",
              {"accepting_challenges": True, "blocked_member_ids": [w.member_id(c.cid, c.bl)]}).status_code == 200  # fmt: skip
    c.ch1 = make(
        c,
        c.p,
        c.o,
        probability=PROBABILITY["P"],
        claim=f"Will the bus arrive early {t['claim1']}",
        yes_criteria=f"On time {t['yes1']}",
        arbiter_member_id=w.member_id(c.cid, c.r),
    )
    c.ch2 = make(
        c,
        c.m,
        c.bl,
        probability=PROBABILITY["M"],
        claim=f"Will the train leave late {t['claim2']}",
        arbiter_member_id=w.member_id(c.cid, c.u),
    )
    # a held request of P (D79: no row, no log entry, nobody else sees it) and its rejection with a staff note
    held = post(c.p, w, c.cid, c.o, claim=f"{HOLD_CLAIM} {t['held']}", probability=44)
    assert held.status_code == 202, held.text
    c.held_id = held.json()["data"]["review_request_id"]


def advance(c: Cast, stage: str) -> None:
    w, t = c.w, c.tokens
    if stage == "accepted":
        assert go(c, c.o, "POST", f"/api/v1/challenges/{c.ch1}/acceptance", {
            "amount": str(F), "terms": {"terms_version": 1, "matched_stake": str(matched(A, C, F))},
            "accept_arbiter": True, "probability": PROBABILITY["O"]}).status_code == 200  # fmt: skip
        assert go(c, c.bl, "POST", f"/api/v1/challenges/{c.ch2}/acceptance", {
            "amount": str(F), "terms": {"terms_version": 1, "matched_stake": str(matched(A, C, F))},
            "accept_arbiter": True, "probability": PROBABILITY["BL"]}).status_code == 200  # fmt: skip
    elif stage == "closed":
        w.advance_clock(7200 + 1)
        w.run_worker()
    elif stage == "proposed":
        for who, chid in ((c.p, c.ch1), (c.m, c.ch2)):
            assert go(c, who, "POST", f"/api/v1/challenges/{chid}/outcome-proposal",
                      {"outcome": "YES", "evidence": [{"kind": "LINK", "url": "https://transit.example/log"}]}).status_code == 200  # fmt: skip
    elif stage == "disputed":
        for who, chid, dr, ev in ((c.o, c.ch1, t["dr1"], t["ev1"]), (c.bl, c.ch2, t["dr2"], t["ev2"])):
            r = go(
                c,
                who,
                "POST",
                f"/api/v1/challenges/{chid}/disagreement",
                {"reason": f"The record differs {dr}", "evidence": [{"kind": "NOTE", "text": f"Source {ev}"}]},
            )
            assert r.status_code == 200, r.text
    elif stage == "settled":
        assert go(c, c.r, "POST", f"/api/v1/challenges/{c.ch1}/decision",
                  {"decision": "CONFIRM", "reason": f"Confirmed {t['xr1']}"}).status_code == 200  # fmt: skip
        assert go(c, c.u, "POST", f"/api/v1/challenges/{c.ch2}/decision",
                  {"decision": "CHANGE", "outcome": "NO", "reason": f"Changed {t['xr2']}"}).status_code == 200  # fmt: skip


def reject_held(c: Cast) -> None:
    staff = Staff(c.w)
    r = staff_decide(staff, c.held_id, "REJECT", c.tokens["note"], rejection_category="X8",
                     author_message="Challenges about a person being arrested are not allowed here.")  # fmt: skip
    assert r.status_code == 200, r.text
    c.seen.append(("POST", "/api/v1/staff/review-requests"))


# --- what each role may see ------------------------------------------------------------------------------------------------

MEMBERS = {"owner", "P", "O", "R", "U", "M", "BL"}
ALLOWED: dict[str, set[str]] = {
    "claim1": set(MEMBERS), "claim2": set(MEMBERS), "yes1": set(MEMBERS),  # terms: every active member (REQ-H6)
    "dr1": {"P", "O", "R"}, "ev1": {"P", "O", "R"}, "xr1": {"P", "O", "R"},  # D99 (the decider R, accepted at H2)
    "dr2": {"M", "BL", "U"}, "ev2": {"M", "BL", "U"}, "xr2": {"M", "BL", "U"},
    "held": {"P", "staff OPERATOR", "staff MODERATOR"},  # the submitter and the staff queue (D79)
    "note": {"staff OPERATOR", "staff MODERATOR"},  # the staff note is audit-only (D84)
}  # fmt: skip


def routes(c: Cast) -> list[tuple[str, dict[str, str]]]:
    """Every ``GET`` route that can carry challenge data, with its query variants."""
    cid, base = c.cid, "/api/v1"
    out: list[tuple[str, dict[str, str]]] = []
    for chid in (c.ch1, c.ch2):
        out += [(f"{base}/challenges/{chid}", {}), (f"{base}/challenges/{chid}/settlement", {}),
                (f"{base}/challenges/{chid}/quote", {"amount": str(F)})]  # fmt: skip
    out += [(f"{base}/communities/{cid}/challenges", {"view": v, "limit": "50"}) for v in ("ACTIVE", "ENDED", "MINE")]
    out += [(f"{base}/users/me/challenges", {}), (f"{base}/users/me/challenges", {"state": "ENDED"}),
            (f"{base}/communities/{cid}/activity", {"limit": "100"}), (f"{base}/communities/{cid}/log/entries", {"limit": "100"}),
            (f"{base}/communities/{cid}/log/heads", {}), (f"{base}/communities/{cid}/members", {}),
            (f"{base}/communities/{cid}", {}), (f"{base}/communities/{cid}/me/challenge-preferences", {}),
            (f"{base}/users/me/review-requests", {}), (f"{base}/users/me/receipts", {}),
            (f"{base}/users/me/wallet/history", {}), (f"{base}/staff/review-requests", {}),
            (f"{base}/staff/audit-events", {})]  # fmt: skip
    for (rid,) in c.w.rows("SELECT id FROM receipt WHERE community_id = %s", cid):  # anyone's receipt by id
        out.append((f"{base}/receipts/{rid}", {}))
    for (eid,) in c.w.rows("SELECT id FROM evidence_item WHERE community_id = %s", cid):
        out += [(f"{base}/evidence/{eid}", {}), (f"{base}/evidence/{eid}/content", {})]
    return out


def others_of(c: Cast, role: str) -> dict[str, list[str]]:
    """The forbidden identifiers of every other member: user id, e-mail (staff may see user data on their own routes)."""
    mine = c.roles()[role].user_id
    ids: list[str] = []
    for member in [*c.members(), c.left, c.outsider]:
        if member.user_id == mine:
            continue
        email = c.w.scalar("SELECT email FROM app_user WHERE id = %s", member.user_id)
        ids += [str(member.user_id), str(member.user_id).replace("-", ""), *([str(email)] if email else [])]
    receipts = [str(r) for (r,) in c.w.rows("SELECT id FROM receipt WHERE user_id <> %s", mine)]
    return {"identity": ids, "receipts": receipts}


def probability_findings(role: str, text: str, where: str, status: int) -> list[str]:
    """Structural check of D94: ``my_probability`` only of the caller, never another member's forecast field, and a
    receipt's ``party_probability`` only in the caller's own receipts (a ``200`` of the receipt routes)."""
    try:
        doc = json.loads(text)
    except ValueError:
        return []
    own = PROBABILITY.get(role)
    in_receipts = status == 200 and ("/users/me/receipts" in where or "/receipts/" in where)
    found: list[str] = []

    def walk(v: Any, path: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if k in ("proposer_probability", "opponent_probability"):
                    found.append(f"{where}: {path}/{k} is another member's forecast")
                if k == "my_probability" and x is not None and x != own:
                    found.append(f"{where}: {path}/my_probability={x} is not the caller's own forecast")
                if k == "party_probability" and x is not None and not (in_receipts and str(x) == str(own)):
                    found.append(f"{where}: {path}/party_probability={x} outside the caller's own receipts")
                walk(x, f"{path}/{k}")
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}/{i}")

    walk(doc, "")
    return found


def crawl(c: Cast) -> list[str]:
    """Drive every route as every role and return the findings (empty = clean)."""
    findings: list[str] = []
    for who in c.roles().values():  # the clock moved by hours between the stages: a fresh session for every role
        who.session = login(who.client, c.w.pool, who.user_id)
    owner_of = {str(rid): user for rid, user in c.w.rows("SELECT id, user_id FROM receipt")}
    for role, who in c.roles().items():
        banned = {k for k in ALLOWED if role not in ALLOWED[k]}
        forbidden = others_of(c, role)
        hidden = role in ("outsider", "former", "staff OPERATOR", "staff MODERATOR")
        for url, query in routes(c):
            resp = who.client.get(url, params=query or None)
            where = f"[{role}] GET {url} {query or ''} -> {resp.status_code}"
            text = resp.text + "\n" + "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
            findings += [f"{where}: secret {k} appears" for k in sorted(banned) if c.tokens[k] in text]
            if not role.startswith("staff"):  # staff reads user data on its own routes by design
                findings += [f"{where}: another member's identifier {v}" for v in forbidden["identity"] if v in text]
            findings += [f"{where}: another member's receipt id {v}" for v in forbidden["receipts"] if v in text]
            findings += probability_findings(role, resp.text, where, resp.status_code)
            if (
                hidden
                and ("/challenges/" in url or url.startswith(f"/api/v1/communities/{c.cid}"))
                and (resp.status_code != 404)
            ):
                findings.append(f"{where}: a non-member, a former member or a staff session must get 404")
            if "/api/v1/receipts/" in url:  # a receipt is the recipient's only
                mine = owner_of[url.rsplit("/", 1)[1]] == who.user_id
                if (resp.status_code == 200) != mine:
                    findings.append(f"{where}: receipt readable by a non-recipient or refused to its recipient")
    return findings


# --- the crawl, state by state ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("stage", STAGES)
def test_t_prv_challenges_no_secret_reaches_a_role_that_may_not_see_it(world: World, stage: str) -> None:
    w = world
    c = cast(w)
    build(c)
    for s in STAGES[1 : STAGES.index(stage) + 1]:
        advance(c, s)
    assert crawl(c) == []  # with the held request still pending
    reject_held(c)  # the rejection adds the staff note to the audit channel; the submitter sees only the category
    assert crawl(c) == []


def test_the_suite_is_not_vacuous_it_finds_a_planted_secret(world: World) -> None:
    """Sanity: a secret shown to a role that may not see it is reported (the allow-list is what makes the suite pass)."""
    w = world
    c = cast(w)
    build(c)
    for s in STAGES[1:5]:
        advance(c, s)
    c.tokens["dr1"] = c.tokens["claim1"]  # pretend the public claim text were the dispute reason
    flagged = crawl(c)
    assert any("[M]" in f and "secret dr1 appears" in f for f in flagged)
    assert any("[BL]" in f and "secret dr1 appears" in f for f in flagged)
    assert not any("[P]" in f and "secret dr1" in f for f in flagged)  # the parties may see the reason


def pattern(template: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\{[a-z_]+\}", "[^/?]+", template) + "$")


def test_every_challenge_operation_is_driven_by_the_suite(world: World) -> None:
    """Acceptance: the 16 operations of M1.7 are all exercised by the leak scenario — the reads by the crawl, the writes by
    the recorded driver — so a new operation without a drive fails here."""
    w = world
    c = cast(w)
    build(c)
    for s in STAGES[1:]:
        advance(c, s)
    # decline, withdraw and mutual cancel need an OPEN or an ACCEPTED challenge: throw-away ones
    first = make(c, c.p, c.o, claim="Will it rain on Monday afternoon")
    assert go(c, c.o, "POST", f"/api/v1/challenges/{first}/decline").status_code == 200
    second = make(c, c.p, c.o, claim="Will it rain on Tuesday afternoon")
    assert go(c, c.p, "POST", f"/api/v1/challenges/{second}/withdrawal").status_code == 200
    third = make(c, c.m, c.bl, claim="Will it rain on Friday afternoon", accept_in=5000, close_in=20000)
    assert go(c, c.bl, "POST", f"/api/v1/challenges/{third}/acceptance",
              {"amount": str(C), "terms": {"terms_version": 1, "matched_stake": str(A)}}).status_code == 200  # fmt: skip
    assert go(c, c.m, "POST", f"/api/v1/challenges/{third}/cancel-consent").status_code == 200
    fourth = make(c, c.m, c.bl, claim="Will it rain on Saturday afternoon", accept_in=1000, close_in=2000)
    assert go(c, c.bl, "POST", f"/api/v1/challenges/{fourth}/acceptance",
              {"amount": str(C), "terms": {"terms_version": 1, "matched_stake": str(A)}}).status_code == 200  # fmt: skip
    w.advance_clock(2001)
    w.run_worker()
    for who in c.roles().values():
        who.session = login(who.client, w.pool, who.user_id)
    assert go(c, c.m, "POST", f"/api/v1/challenges/{fourth}/outcome-proposal",
              {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "n"}]}).status_code == 200  # fmt: skip
    assert go(c, c.bl, "POST", f"/api/v1/challenges/{fourth}/confirmation").status_code == 200
    templates = {route: op for op, route in _openapi_operations().items() if op in CHALLENGE_OPERATIONS}
    assert len(CHALLENGE_OPERATIONS) == 16 and not set(CHALLENGE_OPERATIONS) & set(M18_OWNERS)
    requests = list(c.seen) + [("GET", url) for url, _q in routes(c)]  # the crawl performs every route of ``routes``
    driven = {op for (method, template), op in templates.items() for m, url in requests
              if m == method and pattern(template).match(url)}  # fmt: skip
    assert driven == set(CHALLENGE_OPERATIONS), sorted(set(CHALLENGE_OPERATIONS) - driven)
    assert crawl(c) == []  # and the leak suite stays clean after those too


# --- held, rejected and approved requests change nothing other members see ------------------------------------------------------


def snapshot(c: Cast, members: list[Member]) -> dict[str, dict[str, Any]]:
    """Normalised responses of the community-wide reads as seen by each member."""
    cid, base = c.cid, "/api/v1"
    urls: list[tuple[str, dict[str, str]]] = [
        (f"{base}/communities/{cid}", {}), (f"{base}/communities/{cid}/activity", {"limit": "100"}),
        (f"{base}/communities/{cid}/log/entries", {"limit": "100"}), (f"{base}/communities/{cid}/log/heads", {}),
        (f"{base}/communities/{cid}/members", {}), (f"{base}/users/me/challenges", {}),
        *[(f"{base}/communities/{cid}/challenges", {"view": v, "limit": "100"}) for v in ("ACTIVE", "ENDED", "MINE")],
    ]  # fmt: skip
    out: dict[str, dict[str, Any]] = {}
    for m in members:
        reads: dict[str, Any] = {}
        for url, query in urls:
            r = m.client.get(url, params=query or None)
            reads[f"{url}?{query}"] = (r.status_code, leak.normalise(r.text))
        out[m.name] = reads
    return out


COUNTS = ("SELECT (SELECT count(*) FROM challenge), (SELECT count(*) FROM log_entry), (SELECT count(*) FROM posting), "
          "(SELECT count(*) FROM ledger_account), (SELECT count(*) FROM receipt), (SELECT count(*) FROM notification), "
          "(SELECT count(*) FROM outbox_message)")  # fmt: skip


def test_a_held_then_rejected_request_changes_nothing_anyone_else_sees_and_no_counter_moves(world: World) -> None:
    w = world
    c = cast(w)
    others = [m for m in c.members() if m.user_id != c.p.user_id]
    before = snapshot(c, others)
    counters = w.rows(COUNTS)
    balance = w.balance(c.p)
    held = post(c.p, w, c.cid, c.o, claim=f"{HOLD_CLAIM} {c.tokens['held']}", probability=51)
    assert held.status_code == 202, held.text
    rid = held.json()["data"]["review_request_id"]
    assert snapshot(c, others) == before  # nobody else sees the held request: not the opponent, not an arbiter
    assert w.balance(c.p) == balance  # no YAP moved
    staff = Staff(w)
    assert staff_decide(staff, rid, "REJECT", c.tokens["note"], rejection_category="X8",
                        author_message="Not allowed here.").status_code == 200  # fmt: skip
    assert snapshot(c, others) == before  # nor its rejection
    assert w.rows(COUNTS) == counters  # no row, entry, posting, account, receipt, notification or outbox message
    mine = c.p.get("/api/v1/users/me/review-requests").json()["data"]
    assert [(r["kind"], r["status"]) for r in mine] == [("CHALLENGE", "REJECTED")]
    assert c.tokens["note"] not in json.dumps(mine) and "matched" not in json.dumps(mine)


def test_an_approved_request_appears_only_when_published_and_then_as_any_challenge(world: World) -> None:
    w = world
    c = cast(w)
    others = [m for m in c.members() if m.user_id != c.p.user_id]
    before = snapshot(c, others)
    held = post(c.p, w, c.cid, c.o, claim=f"{HOLD_CLAIM} {c.tokens['held']}", probability=51)
    assert held.status_code == 202
    assert snapshot(c, others) == before
    staff = Staff(w)
    approved = staff_decide(staff, held.json()["data"]["review_request_id"], "APPROVE", c.tokens["note"])
    assert approved.status_code == 200 and approved.json()["data"]["status"] == "APPROVED", approved.text
    chid = w.scalar("SELECT id FROM challenge")
    for m in others:  # published: every member sees the challenge, with the claim, but no staff note, no probability
        view = m.get(f"/api/v1/challenges/{chid}")
        assert view.status_code == 200 and c.tokens["note"] not in view.text
        assert view.json()["data"].get("my_probability") is None  # nobody else sees a forecast
    assert c.p.get(f"/api/v1/challenges/{chid}").json()["data"]["my_probability"] == 51  # only the author's own


# --- preferences and blocks are private ----------------------------------------------------------------------------------------


def test_preferences_and_blocks_change_nothing_any_other_member_sees(world: World) -> None:
    w = world
    c = cast(w)
    others = [m for m in c.members() if m.user_id != c.p.user_id]
    before = snapshot(c, others)
    assert prefs_put(c.p, c.cid, False, [w.member_id(c.cid, c.bl), w.member_id(c.cid, c.m)]).status_code == 200
    assert snapshot(c, others) == before  # a block or a switch-off is invisible in every read of everybody else
    assert prefs_put(c.p, c.cid, True, []).status_code == 200
    assert snapshot(c, others) == before
    assert prefs_put(c.p, c.cid, True, [w.member_id(c.cid, c.bl)]).status_code == 200
    mine = prefs_get(c.bl, c.cid)  # the blocked member's own preferences do not reveal the block
    assert mine.json()["data"] == {"accepting_challenges": True, "blocked_member_ids": []}
    for text in (prefs_get(c.o, c.cid).text, prefs_get(c.bl, c.cid).text):
        assert w.member_id(c.cid, c.bl) not in text and w.cmid(c.cid, c.bl) not in text


def test_a_blocked_member_sees_exactly_what_any_other_member_sees(world: World) -> None:
    w = world
    c = cast(w)
    build(c)  # P blocked BL
    for s in STAGES[1:5]:
        advance(c, s)
    assert prefs_get(c.p, c.cid).json()["data"]["blocked_member_ids"] == [w.member_id(c.cid, c.bl)]
    twin = c.u  # an ordinary member in CH1, like BL (neither is a party or the arbiter of CH1)
    a, b = c.bl.get(f"/api/v1/challenges/{c.ch1}"), twin.get(f"/api/v1/challenges/{c.ch1}")
    assert a.status_code == b.status_code == 200
    assert leak.normalise(a.text) == leak.normalise(b.text)  # the plain member view, byte for byte after normalisation
    for view in ("ACTIVE", "ENDED"):
        la = c.bl.get(f"/api/v1/communities/{c.cid}/challenges", view=view, limit="100").json()["data"]
        lb = twin.get(f"/api/v1/communities/{c.cid}/challenges", view=view, limit="100").json()["data"]
        assert [x for x in la if x["challenge_id"] == c.ch1] == [x for x in lb if x["challenge_id"] == c.ch1]
    assert "block" not in a.text.lower()


# --- errors do not depend on hidden data -------------------------------------------------------------------------------------------


def decline(m: Member, chid: str) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/decline")


def test_not_eligible_is_one_byte_identical_answer_independent_of_held_requests(
    world: World, record_property: Any
) -> None:
    w = world
    c = cast(w)
    switch_off, blocker, cooled, capped = c.o, c.r, c.m, c.u  # one opponent for each of the four causes
    assert prefs_put(switch_off, c.cid, False, []).status_code == 200  # (1) the opponent's switch is off
    assert prefs_put(blocker, c.cid, True, [w.member_id(c.cid, c.p)]).status_code == 200  # (2) the opponent blocked P
    for _ in range(2):  # (3) cooldown: two declined challenges of P to M within 7 days
        chid = create(w, c.p, c.cid, cooled, a=YAP, c=YAP)["challenge_id"]
        assert decline(cooled, str(chid)).status_code == 200
    for _ in range(3):  # (4) the pair cap: three OPEN challenges of P to U
        create(w, c.p, c.cid, capped, a=YAP, c=YAP)
    answers: dict[str, str] = {}
    times: dict[str, float] = {}
    for cause, opp in (("switch", switch_off), ("block", blocker), ("cooldown", cooled), ("cap", capped)):
        t0 = time.perf_counter()
        r = post(c.p, w, c.cid, opp, a=YAP, c=YAP)
        times[cause] = time.perf_counter() - t0
        assert r.status_code == 403 and r.json()["code"] == "NOT_ELIGIBLE", (cause, r.text)
        status, body, headers = norm(r)
        body.pop("instance", None)
        answers[cause] = json.dumps([status, body, headers], sort_keys=True)
    assert len(set(answers.values())) == 1  # one answer for all four causes: bytes, headers and status
    text = answers["block"].lower().replace("not_eligible", "")
    for word in ("block", "cooldown", "cap", "switch", "limit", "pair", "declin", "held", "pending"):
        assert word not in text, word
    # the answer does not depend on P's held requests either (they are no row and count for nothing); a day later
    # the daily limit of creations is fresh, the switch-off persists
    w.advance_clock(25 * 3600)
    c.p.session = login(c.p.client, w.pool, c.p.user_id)
    for _ in range(3):
        assert post(c.p, w, c.cid, c.bl, claim=f"{HOLD_CLAIM} {uuid4().hex[:6]}").status_code == 202
    again = post(c.p, w, c.cid, switch_off, a=YAP, c=YAP)
    status, body, headers = norm(again)
    body.pop("instance", None)
    assert json.dumps([status, body, headers], sort_keys=True) == answers["switch"]
    # timing: report-only, no claim (the contract documents the residual)
    report = {k: round(v * 1000, 1) for k, v in times.items()}
    record_property("not_eligible_latency_ms", report)
    print("NOT_ELIGIBLE latency (ms, report only, no claim):", report)


def norm_404(r: Any) -> str:
    return json.dumps({k: v for k, v in r.json().items() if k not in ("request_id", "instance", "server_time")},
                      sort_keys=True)  # fmt: skip


def test_unknown_foreign_and_hidden_challenges_answer_the_same_404(world: World) -> None:
    """A non-member, a former member and both staff roles get the byte-identical ``404`` for an existing challenge, an
    unknown id and a challenge of another community (reads and writes); a held request has no id to probe."""
    w = world
    c = cast(w)
    build(c)
    other = w.member(f"Other{uuid4().hex[:4]}", fund=100 * YAP)
    partner = w.member(f"Partner{uuid4().hex[:4]}", fund=100 * YAP)
    other_cid = w.community(other, [partner])
    foreign = str(create(w, other, other_cid, partner, a=A, c=C)["challenge_id"])
    terms = {"amount": str(F), "terms": {"terms_version": 1, "matched_stake": str(matched(A, C, F))}}
    for who in (c.outsider, c.left, c.operator, c.moderator):
        reads = {norm_404(who.get(f"/api/v1/challenges/{x}")) for x in (c.ch1, uuid4(), foreign)}
        assert len(reads) == 1, (who.name, reads)
        for x in (c.ch1, uuid4(), foreign):
            assert who.get(f"/api/v1/challenges/{x}").status_code == 404
            assert who.get(f"/api/v1/challenges/{x}/settlement").status_code == 404
        writes = {norm_404(who.post(f"/api/v1/challenges/{x}/acceptance", terms)) for x in (c.ch1, uuid4(), foreign)}
        assert len(writes) == 1, (who.name, writes)
        decisions = {norm_404(who.post(f"/api/v1/challenges/{x}/decision", {"decision": "INVALID", "reason": "r"}))
                     for x in (c.ch1, uuid4(), foreign)}  # fmt: skip
        assert len(decisions) == 1, (who.name, decisions)


# --- concurrent state changes never expose an intermediate state --------------------------------------------------------------------


def test_concurrent_state_changes_never_show_a_reader_an_intermediate_state(world: World) -> None:
    """While the parties move the challenges through every state, readers poll as an ordinary member, a blocked member,
    the unrelated arbiter and the arbiter. Every response is one consistent state (never an acceptance without its
    figures, a settled challenge without its settlement, a proposal that is not there, a dispute reason for a role that
    may not see it) and never carries a secret."""
    w = world
    c = cast(w)
    build(c)
    stop = threading.Event()
    seen: list[tuple[str, str, int, str]] = []
    lock = threading.Lock()
    readers = {"M": c.m, "BL": c.bl, "U": c.u, "R": c.r}
    urls = [f"/api/v1/challenges/{c.ch1}", f"/api/v1/communities/{c.cid}/challenges?view=ACTIVE",
            f"/api/v1/communities/{c.cid}/challenges?view=ENDED", f"/api/v1/communities/{c.cid}/activity"]  # fmt: skip

    def read(role: str, who: Member) -> None:
        mine = w.second_client(who)
        while not stop.is_set():
            for url in urls:
                r = mine.client.get(url)
                with lock:
                    seen.append((role, url, r.status_code, r.text))
            time.sleep(0.002)

    threads = [threading.Thread(target=read, args=(role, who)) for role, who in readers.items()]
    for t in threads:
        t.start()
    try:
        for stage in STAGES[1:]:
            advance(c, stage)
            time.sleep(0.15)
    finally:
        stop.set()
        for t in threads:
            t.join(30)
    assert len(seen) > 100
    funded = ("ACCEPTED", "CLOSED", "PROPOSED", "DISPUTED", "SETTLED")
    for role, url, status, text in seen:
        assert status == 200, (role, url, status, text[:200])
        for key in ("dr1", "ev1", "xr1", "dr2", "ev2", "xr2", "held", "note"):
            if role not in ALLOWED[key]:
                assert c.tokens[key] not in text, (role, url, key)
        assert probability_findings(role, text, f"[{role}] GET {url}", status) == []
        data = json.loads(text)["data"]
        for ch in data if isinstance(data, list) else [data]:
            if "challenge_id" not in ch:
                continue  # an activity item
            st = ch["status"]
            assert (st == "SETTLED") == (ch["settlement_summary"] is not None), (role, st)
            assert (st in funded) == ("matched_stake" in ch and "accepted_amount" in ch), (
                role,
                st,
            )  # figures with status
            assert (st in ("PROPOSED", "DISPUTED", "SETTLED")) == (ch["proposal"] is not None), (role, st)
            assert (st in ("DISPUTED", "SETTLED")) == (ch["dispute"] is not None), (role, st)
            if ch["dispute"] is not None:
                sees = (role == "R" and ch["challenge_id"] == c.ch1) or (role == "U" and ch["challenge_id"] == c.ch2) \
                    or (role == "BL" and ch["challenge_id"] == c.ch2) or (role == "M" and ch["challenge_id"] == c.ch2)  # fmt: skip
                if not sees:  # D99 for everyone else
                    assert ch["dispute"]["reason"] == "" and ch["dispute"]["evidence"] == [], (role, st)
    assert c.m.get(f"/api/v1/challenges/{c.ch1}").json()["data"]["status"] == "SETTLED"


# --- the write side of the permission matrix (rows 31-39, 43) --------------------------------------------------------------------------


def test_write_operations_are_refused_to_every_role_that_may_not_use_them(world: World) -> None:
    """Every write operation as every role in the state where it is meaningful: the allowed role succeeds, the other party
    gets ``FORBIDDEN`` where the contract says so, any other member (the arbiter included for party actions, the parties
    for the decision) ``NOT_PARTICIPANT``, a non-member, former member or staff session the byte-identical ``404``; a
    refused call changes nothing. Rows 37 and 43 (M1.8) keep the route-hiding 404 and the body-after-membership order."""
    w = world
    c = cast(w)
    build(c)
    chid = c.ch1
    roles = c.roles()
    terms = {"amount": str(F), "terms": {"terms_version": 1, "matched_stake": str(matched(A, C, F))},
             "accept_arbiter": True}  # fmt: skip
    hidden = {"former", "outsider", "staff OPERATOR", "staff MODERATOR"}

    def sweep(path: str, body: dict[str, Any] | None, allowed: set[str], forbidden: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        state = w.rows("SELECT status, f, a_matched FROM challenge WHERE id = %s", UUID(chid))
        postings = w.scalar("SELECT count(*) FROM posting")
        for role, who in roles.items():
            if role in allowed:
                continue
            r = w.second_client(who).post(f"/api/v1/challenges/{chid}/{path}", body)
            want = (
                (404, "NOT_FOUND") if role in hidden else (403, "FORBIDDEN" if role in forbidden else "NOT_PARTICIPANT")
            )
            assert (r.status_code, r.json().get("code")) == want, (path, role, r.status_code, r.text)
        assert w.rows("SELECT status, f, a_matched FROM challenge WHERE id = %s", UUID(chid)) == state
        assert w.scalar("SELECT count(*) FROM posting") == postings  # a refused call moves no YAP

    sweep("acceptance", terms, {"O"}, forbidden={"P"})  # row 32: the opponent only; the proposer is FORBIDDEN
    sweep("decline", None, {"O"}, forbidden={"P"})  # row 32
    sweep("withdrawal", None, {"P"}, forbidden={"O"})  # row 33
    assert go(c, c.o, "POST", f"/api/v1/challenges/{chid}/acceptance", terms).status_code == 200
    sweep("cancel-consent", None, {"P", "O"})  # row 34: the parties only, never the arbiter or any member
    w.advance_clock(7200 + 1)
    w.run_worker()
    proposal = {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "n"}]}
    sweep("outcome-proposal", proposal, {"P", "O"})  # row 35
    assert go(c, c.p, "POST", f"/api/v1/challenges/{chid}/outcome-proposal", proposal).status_code == 200
    sweep("confirmation", None, {"O"}, forbidden={"P"})  # row 36: the other party only
    sweep("disagreement", {"reason": "r"}, {"O"}, forbidden={"P"})
    assert disagree(c.o, chid).status_code == 200
    sweep("decision", {"decision": "INVALID", "reason": "r"}, {"R"})  # row 38: the accepted arbiter only (parties ✗)
    assert decide(c.r, chid, "INVALID").status_code == 200
    for role, who in roles.items():  # row 31: every active member creates; staff, non-members, former members: 404
        opponent = c.m if role != "M" else c.u
        r = w.second_client(who).post(f"/api/v1/communities/{c.cid}/challenges",
                                      challenge_body(w, c.cid, opponent, a=YAP, c=YAP))  # fmt: skip
        assert r.status_code == (201 if role in MEMBERS else 404), (role, r.status_code, r.text)
    for role, who in roles.items():  # row 39: blocks and the switch are every active member's own, nobody else's
        r = prefs_put(w.second_client(who), c.cid, True, [])
        assert r.status_code == (200 if role in MEMBERS else 404), (role, r.status_code, r.text)
    # rows 37 and 43 (M1.8, mounted by the integration). An empty body shows the precedence without moving anything:
    # membership and staff hiding (404) come before the body (400)
    for role, who in roles.items():
        r = w.second_client(who).post(f"/api/v1/challenges/{chid}/decider-nomination", {})
        assert r.status_code == (404 if role in hidden else 400), (role, r.status_code)
        r = w.second_client(who).post(f"/api/v1/staff/challenges/{chid}/removal", {})
        assert r.status_code == (400 if role.startswith("staff") else 404), (role, r.status_code)
