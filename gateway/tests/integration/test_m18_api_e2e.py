# ruff: noqa: E501  # long assertion lines keep each independent expectation readable next to its message
"""M1.8 acceptance over HTTP on the REAL pinned localnet (T-ACC-M18; M1.8 integration contracts §10, §14, §15; plan §8.3
and §10; the M1.2, M1.3, M1.5, M1.6 and M1.7 scenarios stay the regressions next to it).

Real processes, as deployed: PostgreSQL 18, ``yapbet-migrate`` (the template), ``yapbet-api`` (uvicorn),
``yapbet-worker`` (chain ingest, withdrawals, ``advance_due`` with the M1.8 wiring: the market time exits M10, M12,
M14a, M15, M16, the community-closure cascade and the challenge time transitions), ``yapbet-gateway serve`` against the
pinned 4-validator + full-node YapChain localnet. Every member and staff action goes through the public HTTP API;
operator-only steps (freeze flags, the staff accounts) through ``yapbet-admin``; chain steps through the YapChain CLI
and the node RPC.

The flow (contracts §3, §7, §14, §15; plan §8.3): deposits on chain (sealed codes) fund every stake; two communities.
Market settlement and refund paths, each with every figure computed in the test from independent Python integers
(never from production arithmetic): resolver proposal confirmed by silence (``YES`` and ``NO``), one-sided refund,
``INVALID`` proposal, event-time cutoff, fallback proposal by an eligible admin (an admin with a position refused),
``CLOSED`` without a proposal voided at ``resolve_by + 144 h`` (also replayed in one pass after a worker outage),
disputes decided by the named reviewer (``CONFIRM``, ``CHANGE``, ``INVALID``), reviewer silence then a member vote
(majority, tie, no votes), a market without a named reviewer (straight to the vote), too few voters (void), a join,
a names-hidden dispute (tally only), admin cancel (``OPEN`` and ``CLOSED``), moderation removal of markets and
challenges (directly and through a report; content hidden everywhere; own receipts and audit access kept); challenges:
H13 joint decider, arbiter refusal followed by a joint decider or a void, nominee silence; staff closure of a community
with unresolved markets and challenges in both visibilities under ``settlement_frozen`` (``financially_complete`` false
until the cascade is done), a second worker and a repeated closure; decisions racing the timeout; a worker killed with
due items and restarted; replayed ``Idempotency-Key``s; the financial freeze (due voids and tallies wait, moderation
and decisions are refused, the lift settles identically); a leak crawl of every names-hidden market as every role;
unauthorized access; the operator identity reveal (step-up, case; refusals; no identity in the idempotency record);
receipts, ``VOTE`` receipts, ``votes_root`` and every settlement commitment of every settled market and challenge
recomputed with ``libs/canonical``; every log entry and receipt validated against its JSON schema; a withdrawal
``FINAL`` on chain; ``invariant_check`` and the gateway reconciliation PASS with no escrow holding YAP.

FAKE here (stated in the evidence): email delivery (``outbox.jsonl``), the test clock (owner-role offset of
``yb_now()``), test-generated keys and secrets, fictional users, the genesis-funded localnet key ``alice`` as the
faucet stand-in. No fake chain, no SQL write to a domain table; database reads only observe and are labelled.

Evidence: ``$YAPBET_M18_EVIDENCE`` (default: the test's tmp dir), sanitized — no codes, tokens, e-mail addresses,
deposit codes, cookies, secrets or revealed identities; real-chain identifiers and heights only.
"""

from __future__ import annotations

import json
import re
import secrets
import signal
import subprocess
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_m12_e2e import BACKEND_BIN, FEE_FLOAT_MEMO, GRANT_MEMO, YAP, new_key, wait
from tests.integration.test_m13_api_e2e import (
    DAY,
    OPERATOR_ID,
    VERIFY_SCRIPT,
    Browser,
    Resp,
    ok,
    pool_payouts,
    problem,
    scenario_world,
)
from tests.integration.test_m15_api_e2e import _bootstrap
from tests.integration.test_m16_api_e2e import _iso, _sanitize
from tests.integration.test_m17_api_e2e import M17
from tests.pgharness import GatewayTestDb
from yapbet_gateway.pin import YapChainPin

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]

W = "/api/v1/users/me/wallet"
HOUR = 3600
MIN = 60
DISPUTE_WINDOW = timedelta(hours=24)  # the community policy of this test (PT24H)
REVIEWER_WINDOW = timedelta(hours=72)  # contracts §3.3, restated independently of production
VOTE_WINDOW = timedelta(hours=48)
FALLBACK_AFTER = timedelta(hours=72)
VOID_AFTER = timedelta(hours=144)
AGREEMENT_WINDOW = timedelta(hours=48)
TERMINAL_C = ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")
_ID_PATH = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

DISPLAY = {
    "Owner": "Olga Orlova",
    "Gina": "Galina Gorbunova",
    "Bob": "Boris Baranov",
    "Carol": "Anna Chernova",
    "Dave": "Dmitri Davidov",
    "Erin": "Elena Egorova",
    "Frank": "Fedor Fomin",
    "Hank": "Hanna Hartmann",
    "Jack": "Jakob Jansen",
    "Ivy": "Ivan Ivanov",
}
MEMBERS = ("Owner", "Gina", "Bob", "Carol", "Dave", "Erin", "Frank", "Hank", "Jack")
STAKERS = ("Owner", "Gina", "Bob", "Carol", "Dave", "Erin", "Frank", "Hank", "Jack")


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class M18(M17):
    """The M1.7 scenario world with the M1.8 helpers."""

    def heartbeat(self) -> datetime | None:
        rows = self.q("SELECT max(beat_at) FROM worker_heartbeat")
        return rows[0][0] if rows else None

    def worker_passes(self, n: int = 6) -> None:
        """Let the running worker complete ``n`` more loop passes (observed through its heartbeat, one per second)
        instead of sleeping blindly: used to show that a frozen wait does not settle although the worker is alive."""
        seen: list[datetime] = []

        def beats() -> bool:
            beat = self.heartbeat()
            if beat is not None and (not seen or beat != seen[-1]):
                seen.append(beat)
            return len(seen) > n

        wait(beats, 60, f"{n} worker heartbeats", interval=0.2)


def _finish(w: M18) -> None:
    """Sanitise (as M1.6) and keep the evidence compact: the request log is aggregated, not listed one by one."""
    _sanitize(w)
    grouped: Counter[tuple[str, str, int, str]] = Counter()
    for r in w.requests:
        path = _ID_PATH.sub("{id}", str(r["path"]))
        grouped[(str(r["method"]), path, int(r["status"]), str(r.get("code", "")))] += 1
    w.evidence["requests"] = {
        "total": len(w.requests),
        "by_route": [
            {"method": m, "path": p, "status": s, **({"code": c} if c else {}), "count": n}
            for (m, p, s, c), n in sorted(grouped.items())
        ],
    }
    text = json.dumps(w.evidence, default=str)
    assert "@" not in text, "an address-like value reached the evidence"
    for name in DISPLAY.values():
        assert name not in text, "a revealed or display identity reached the evidence"


@pytest.fixture
def m18(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[M18]:
    with scenario_world(
        M18,
        gateway_db,
        pin,
        tmp_path,
        evidence_var="YAPBET_M18_EVIDENCE",
        evidence_name="m18-evidence.json",
        finish=_finish,
    ) as w:
        try:
            yield w
        finally:
            for p in w.extra_workers:
                if p.poll() is None:
                    p.send_signal(signal.SIGTERM)
                    p.wait(timeout=30)


def norm(r: Resp) -> tuple[int, Any, dict[str, str]]:
    """Status, body and headers without the per-request fields (request id, instance, server time, dates, counters)."""
    body = {k: v for k, v in r.body.items() if k not in ("request_id", "instance", "server_time")}
    headers = {
        k: v for k, v in r.headers.items() if k not in ("x-request-id", "date") and not k.startswith("ratelimit")
    }
    return r.status, body, headers


def test_m18_acceptance_over_http_on_the_real_localnet(m18: M18) -> None:
    w = m18
    ev = w.evidence
    ev["real_chain"] = True
    ev["pin"] = {
        "repository": w.pin.repository,
        "commit": w.pin.commit,
        "images": sorted(i.image for i in w.pin.images.values()),
    }
    ev["fake_vs_real"] = {
        "real": [
            "YapChain localnet at the pin (4 validators + own full node)",
            "gateway signing via the CLI bridge",
            "PostgreSQL 18",
            "yapbet-api (uvicorn) over HTTP",
            "yapbet-worker (advance_due with the M1.8 time exits M10, M12, M14a, M15, M16, the closure cascade and "
            "the challenge transitions; SIGKILL and restart; two workers at once)",
            "yapbet-gateway serve",
            "yapbet-admin (CLI): staff accounts and the settlement_frozen flag",
        ],
        "fake": [
            "email delivery: development file sink outbox.jsonl",
            "test clock (owner-role offset of yb_now())",
            "test-generated keys and secrets",
            "fictional users",
            "localnet genesis key 'alice' as the faucet",
        ],
        "observed_from_db_not_written": [
            "chain_tx rows",
            "posting kinds and keys per market and challenge",
            "settlement rows and commitments",
            "ledger escrow balances",
            "dispute_vote rows (salt and time) as inputs of the independent votes_root recomputation",
            "market pseudonym labels (the identity reveal subject)",
            "the idempotency record of the identity reveal (it must carry no identity)",
            "membership cmids (as expectations only)",
        ],
    }
    heights: dict[str, int] = {}
    aliases: dict[str, str] = ev.setdefault("aliases", {})

    # ============ 0. deployment bootstrap, processes ===============================================================
    boot = _bootstrap(w)
    operator_email = f"operator.{uuid.uuid4().hex[:6]}@example.test"
    op = w.admin("create-staff", "--email", operator_email, "--display-name", "Operator", "--role", "OPERATOR")
    operator_id = op["user_id"]
    moderator_email = f"moderator.{uuid.uuid4().hex[:6]}@example.test"
    mod = w.admin(
        "create-staff",
        "--email",
        moderator_email,
        "--display-name",
        "Moderator",
        "--role",
        "MODERATOR",
        "--granted-by",
        operator_id,
    )
    boot["staff"] = {"operator": op["role"], "moderator": mod["role"]}
    boot["grant_policy_v1"] = w.admin("publish-grant-policy", "--operator", operator_id)
    boot["seal_deposit_codes"] = w.admin("seal-deposit-codes")
    ev["bootstrap"] = boot
    w.start_worker()
    w.start_gateway()
    w.start_api()
    keys = ok(w.browser("Public").get("/api/v1/verification/keys"))

    # ============ 1. reserve funding ================================================================================
    grant_fund = w.send("alice", w.hot, 1100 * YAP, memo=GRANT_MEMO)  # welcome grants of every member, with a margin
    fee_fund = w.send("carol", w.hot, 20 * YAP, memo=FEE_FLOAT_MEMO)
    heights["grant_budget_funding"] = w.executed(grant_fund)
    heights["operator_fee_float"] = w.executed(fee_fund)

    def deposit(txid: str) -> Any:
        rows = w.q(
            "SELECT status::text, purpose::text, user_id::text FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(txid)
        )
        return rows[0] if rows else None

    wait(
        lambda: (
            deposit(grant_fund) is not None
            and deposit(fee_fund) is not None
            and deposit(grant_fund)[0] == deposit(fee_fund)[0] == "CREDITED"
        ),
        120,
        "funding credited",
    )
    w.snapshot("1 funding")

    # ============ 2. people, communities, grants ====================================================================
    policy = {
        "min_stake": str(1 * YAP),
        "stake_cap": str(200 * YAP),
        "dispute_window": "PT24H",
        "challenges_enabled": True,
        "members_may_invite": False,
    }
    people: dict[str, Browser] = {}
    for name in ("Owner", "Ivy"):
        people[name] = w.sign_up_named(name, DISPLAY[name])
    owner, ivy = people["Owner"], people["Ivy"]
    cid = ok(
        owner.post(
            "/api/v1/communities",
            {"name": "Office forecasts", "locale": "en", "description": "Weekly questions.", "policy": policy},
        ),
        201,
    )["community_id"]
    ok(
        ivy.post(
            "/api/v1/communities",
            {"name": "Elsewhere", "locale": "en", "description": "Another community.", "policy": policy},
        ),
        201,
    )
    for name in MEMBERS[1:]:
        people[name] = w.sign_up_named(name, DISPLAY[name])
    hank = people["Hank"]
    cid2 = ok(
        hank.post(
            "/api/v1/communities",
            {"name": "Closing soon", "locale": "en", "description": "Closed by staff.", "policy": policy},
        ),
        201,
    )["community_id"]
    w.advance(7 * DAY + 1, "SEC-GR3: communities older than 24 h, inviter accounts older than 7 days")
    w.live_all()
    invite = ok(owner.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 20, "expires_in": "P30D"}), 201)
    invite2 = ok(hank.post(f"/api/v1/communities/{cid2}/invitations", {"max_uses": 20, "expires_in": "P30D"}), 201)
    hrv = ok(w.browser("Anon").get(f"/api/v1/invitations/{invite['code']}")).get("house_rules_version", 1)
    grants: dict[str, str] = {}
    for name in MEMBERS[1:]:
        joined = ok(people[name].post(f"/api/v1/invitations/{invite['code']}/join", {"house_rules_version": hrv}), 201)
        grants[name] = joined["welcome_grant"]["status"]
    for name in ("Bob", "Carol", "Erin", "Frank"):
        ok(people[name].post(f"/api/v1/invitations/{invite2['code']}/join", {"house_rules_version": hrv}), 201)
    bob, carol, dave, erin, _frank, jack, gina = (
        people[n] for n in ("Bob", "Carol", "Dave", "Erin", "Frank", "Jack", "Gina")
    )
    ev["communities"] = {"main": {"community_id": cid, "members": 9}, "closing": {"community_id": cid2, "members": 5}}
    ev["welcome_grants"] = grants
    member_ids = {n: w.member_id(owner, cid, DISPLAY[n]) for n in MEMBERS}
    member_ids2 = {n: w.member_id(hank, cid2, DISPLAY[n]) for n in ("Hank", "Bob", "Carol", "Erin", "Frank")}
    etag = owner.get(f"/api/v1/communities/{cid}").headers["etag"]
    ok(
        owner.request(
            "PUT",
            f"/api/v1/communities/{cid}/members/{member_ids['Gina']}/role",
            {"role": "ADMIN"},
            key=True,
            extra_headers={"If-Match": etag},
        )
    )
    ev["roles"] = {"Owner": "OWNER", "Gina": "ADMIN", "others": "MEMBER"}
    w.snapshot("2 communities, joins, grants")

    # staff sessions (the test clock moves: log in again after a jump through ``live_all``)
    opb = w.browser("Operator")
    opb.email = operator_email
    w.log_in(opb)
    mdb = w.browser("Moderator")
    mdb.email = moderator_email
    w.log_in(mdb)

    # ============ 3. deposits on chain (sealed codes): every stake of this test is funded by one ===================
    payer = f"m18members{uuid.uuid4().hex[:6]}"
    w.cfg["addresses"][payer] = new_key(w.cfg, w.pin.yapchain_image.image, payer)
    heights["member_wallet_funded"] = w.executed(w.send("alice", w.addr[payer], 1000 * YAP))
    w.step_up(bob)
    aid = ok(bob.post(f"{W}/addresses", {"address": w.addr["bob"], "label": "own CLI wallet"}), 201)["address_id"]
    w.advance(2 * DAY, "the address is older than 24 h before a deposit verifies it")
    w.live_all()
    deposits: dict[str, Any] = {}
    plan = [("Bob", "bob", 20)] + [(n, payer, 100) for n in STAKERS]
    for name, sender_key, amount in plan:
        b = people[name]
        code = ok(b.get(f"{W}/deposit-instructions"))["deposit_code"]
        txid = w.send(sender_key, w.hot, amount * YAP, memo=code)  # attribution by the member's sealed code (memo)
        h = w.executed(txid)
        wait(lambda txid=txid, b=b: deposit(txid) == ("CREDITED", "MEMBER", b.user_id), 120, f"{name} credited")
        deposits.setdefault(name, []).append({"yap_tx_id": txid, "height": h, "amount": amount * YAP})
        heights[f"deposit_{name.lower()}_{len(deposits[name])}"] = h
    ev["deposits"] = deposits
    w.snapshot("3 deposits on chain")

    def avail(b: Browser) -> int:
        return int(ok(b.get(W))["balance"]["available"])

    baseline = {n: avail(people[n]) for n in STAKERS}
    nets: Counter[str] = Counter()  # independent expectation: the net change of each member over every settled item

    # ============ helpers: markets ==================================================================================
    t0 = w.now()
    ev["clock_origin_t0"] = _iso(t0)
    close_late = t0 + timedelta(hours=2)  # close_main: every main-community market closes here (resolve_by = close_at)
    close_early = t0 + timedelta(minutes=25)
    comms = {"main": (cid, member_ids), "closing": (cid2, member_ids2)}
    mk: dict[str, dict[str, Any]] = {}
    receipts_made: list[dict[str, str]] = []
    mark_texts: set[str] = set()  # private marker strings (dispute reasons, evidence, decisions) for the leak crawl

    def market_status(tag: str) -> str:
        return w.market_status(mk[tag]["id"])

    def mview(who: Browser, tag: str) -> dict[str, Any]:
        out: dict[str, Any] = ok(who.get(f"/api/v1/markets/{mk[tag]['id']}"))
        return out

    def place(tag: str, who: str, side: str, stake: int, **extra: Any) -> dict[str, Any]:
        rec = mk[tag]
        first = who not in {p["who"] for p in rec["preds"]}
        body = {"side": side, "stake": str(stake), **({"influence_declaration": "NO"} if first else {}), **extra}
        data = ok(people[who].post(f"/api/v1/markets/{rec['id']}/predictions", body), 201)
        receipts_made.append({"who": who, "market_id": rec["id"], "receipt_id": data["receipt"]["receipt_id"]})
        rec["preds"].append({"who": who, "side": side, "stake": stake, "at": ts(data["accepted_at"])})
        return dict(data)

    def new_market(
        tag: str,
        creator: str,
        stakes: list[tuple[str, str, int]],
        *,
        vis: str = "OPEN",
        comm: str = "main",
        reviewer: str | None = None,
        subject: str | None = None,
        early: bool = False,
        close: datetime | None = None,
    ) -> dict[str, Any]:
        cmt, mids = comms[comm]
        close = close or (close_early if early else close_late)
        body: dict[str, Any] = {
            "question": f"Will case {tag} come true before the deadline?",
            "yes_criteria": "The team announces it in the weekly notes.",
            "source": "The weekly notes",
            "close_at": _iso(close),
            "resolve_by": _iso(close),
            "ambiguity_rule": "INVALID",
            "prohibited_categories_confirmed": True,
            "influence_declaration": "NO",
        }
        if reviewer:
            body["reviewer_member_id"] = mids[reviewer]
        if vis == "NAMES_HIDDEN":
            body.update(visibility="NAMES_HIDDEN", subject_member_id=mids[subject or ""])
        data = ok(people[creator].post(f"/api/v1/communities/{cmt}/markets", body), 201)
        mid = data["market_id"]
        aliases[mid] = tag
        rec = {
            "tag": tag,
            "id": mid,
            "vis": vis,
            "comm": comm,
            "cid": cmt,
            "resolver": creator,
            "reviewer": reviewer,
            "subject": subject,
            "close": close,
            "stakes": stakes,
            "preds": [],
            "forecasters": [],
        }
        mk[tag] = rec
        assert data["resolver"]["member_id"] == mids[creator] and (data.get("reviewer") or {}).get("member_id") == (
            mids[reviewer] if reviewer else None
        ), data
        if vis == "NAMES_HIDDEN":
            assert data["status"] == "PENDING_CONSENT"
            draft = ok(people[subject or ""].get(f"/api/v1/markets/{mid}"))["consent_draft"]
            opened = ok(
                people[subject or ""].post(f"/api/v1/markets/{mid}/consent", {"draft_hash": draft["draft_hash"]})
            )
            assert opened["status"] == "OPEN"
        else:
            assert data["status"] == "OPEN", data
        roles = {creator, reviewer, subject} - {None}
        for who, side, stake in stakes:
            assert who not in roles, (tag, who, "a role holder has no position")
            place(tag, who, side, stake)
        return rec

    def forecast(tag: str, who: str, p: int) -> None:
        data = ok(
            people[who].post(
                f"/api/v1/markets/{mk[tag]['id']}/forecast-revisions",
                {"probability": p, "influence_declaration": "NO"},
            ),
            201,
        )
        receipts_made.append({"who": who, "market_id": mk[tag]["id"], "receipt_id": data["receipt"]["receipt_id"]})
        mk[tag]["forecasters"].append(who)

    y = YAP
    # --- 4. the main community: every market of the scenario, staked on chain-funded balances ----------------------
    new_market(
        "P1",
        "Bob",
        [("Carol", "YES", 10 * y), ("Dave", "NO", 5 * y + 1), ("Erin", "YES", 3_333_333), ("Frank", "NO", 2 * y)],
    )
    new_market(
        "P2",
        "Carol",
        [("Dave", "YES", 4 * y), ("Erin", "NO", 6 * y), ("Frank", "NO", 1_500_001), ("Hank", "YES", 2_500_000)],
    )
    new_market("P3", "Hank", [("Bob", "YES", 3 * y), ("Carol", "NO", 2 * y), ("Owner", "YES", 1 * y)])
    new_market("P4a", "Jack", [("Bob", "YES", 2 * y), ("Carol", "NO", 3 * y), ("Dave", "YES", 1_000_001)])
    new_market("P5", "Dave", [("Bob", "YES", 3 * y), ("Carol", "NO", 2 * y), ("Erin", "YES", 1 * y)])
    new_market("O1", "Erin", [("Bob", "YES", 2_500_000), ("Carol", "YES", 3_500_000), ("Frank", "YES", 1 * y)])
    new_market(
        "E1",
        "Frank",
        [("Bob", "YES", 4 * y), ("Carol", "NO", 3 * y), ("Dave", "YES", 5 * y), ("Hank", "NO", 2_000_001)],
    )
    new_market("A1", "Jack", [("Dave", "YES", 2 * y), ("Erin", "NO", 2 * y), ("Hank", "YES", 1 * y)])
    new_market("A2", "Hank", [("Carol", "YES", 2 * y), ("Frank", "NO", 1 * y)])
    new_market(
        "D1",
        "Bob",
        [("Carol", "YES", 5 * y), ("Dave", "NO", 4 * y), ("Erin", "YES", 2 * y), ("Frank", "NO", 3 * y)],
        reviewer="Jack",
    )
    new_market(
        "D2", "Bob", [("Carol", "YES", 6 * y), ("Dave", "NO", 2 * y), ("Erin", "NO", 2_000_001)], reviewer="Jack"
    )
    new_market("D3", "Hank", [("Carol", "YES", 3 * y), ("Dave", "NO", 3 * y), ("Frank", "YES", 1 * y)], reviewer="Jack")
    new_market(
        "D4",
        "Bob",
        [("Carol", "YES", 4 * y), ("Dave", "NO", 5 * y), ("Erin", "YES", 2 * y), ("Frank", "NO", 1_000_001)],
        reviewer="Hank",
    )
    forecast("D4", "Jack", 40)  # a zero-stake forecast: Jack is no voter in D4 (reputation §2.5)
    new_market("D5", "Jack", [("Carol", "YES", 3 * y), ("Dave", "NO", 3 * y), ("Erin", "NO", 1 * y)], reviewer="Hank")
    new_market("D6", "Jack", [("Carol", "YES", 2 * y), ("Dave", "NO", 2 * y)], reviewer="Hank")
    new_market(
        "D7",
        "Bob",
        [
            (n, "YES" if i % 2 else "NO", 1 * y + i)
            for i, n in enumerate(("Gina", "Carol", "Dave", "Erin", "Frank", "Hank", "Jack"))
        ],
    )
    new_market("D8", "Bob", [("Carol", "YES", 4 * y), ("Dave", "NO", 2 * y), ("Erin", "NO", 2 * y)])
    new_market("D9", "Frank", [("Carol", "YES", 2 * y), ("Dave", "NO", 2 * y), ("Erin", "YES", 1 * y)], reviewer="Jack")
    new_market(
        "N1",
        "Bob",
        [
            ("Carol", "YES", 4_000_011),
            ("Dave", "NO", 3_000_013),
            ("Frank", "YES", 2_000_017),
            ("Hank", "NO", 2_000_019),
        ],
        vis="NAMES_HIDDEN",
        subject="Erin",
    )
    new_market(
        "N2",
        "Frank",
        [("Carol", "YES", 3_000_023), ("Dave", "NO", 2_000_029), ("Jack", "YES", 2_000_031)],
        vis="NAMES_HIDDEN",
        subject="Hank",
    )
    new_market(
        "N3",
        "Bob",
        [
            ("Carol", "YES", 5_000_037),
            ("Dave", "NO", 2_000_041),
            ("Frank", "YES", 3_000_043),
            ("Hank", "NO", 1_000_047),
        ],
        vis="NAMES_HIDDEN",
        subject="Erin",
    )
    new_market("X1", "Hank", [("Carol", "YES", 2 * y), ("Dave", "NO", 3 * y)])
    new_market("X2", "Frank", [("Carol", "YES", 2 * y), ("Dave", "NO", 2 * y)], reviewer="Jack")
    # --- the closing community: unresolved markets in both visibilities (contracts §15.1) --------------------------
    new_market("K1", "Hank", [("Bob", "YES", 3 * y), ("Carol", "NO", 2 * y)], comm="closing")
    new_market("K2", "Hank", [("Carol", "YES", 2_500_000), ("Erin", "NO", 1_500_000)], comm="closing", early=True)
    new_market(
        "K3", "Hank", [("Bob", "YES", 2 * y), ("Carol", "NO", 3 * y)], comm="closing", early=True, reviewer="Frank"
    )
    new_market(
        "K4",
        "Hank",
        [("Bob", "YES", 2_000_053), ("Carol", "NO", 1_000_059)],
        comm="closing",
        vis="NAMES_HIDDEN",
        subject="Erin",
    )
    new_market(
        "K5",
        "Hank",
        [("Bob", "YES", 2_000_061), ("Carol", "NO", 2_000_067), ("Erin", "YES", 1_000_071)],
        comm="closing",
        early=True,
        vis="NAMES_HIDDEN",
        subject="Frank",
    )
    w.snapshot("4 markets created and staked")

    for tag, rec in mk.items():  # the pool of every market is in its escrow, nothing else
        escrow = int(
            w.one(
                "SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s",
                uuid.UUID(rec["id"]),
            )
        )
        assert escrow == sum(s for _, _, s in rec["stakes"]), tag

    # ============ helpers: challenges ===============================================================================
    ch: dict[str, dict[str, Any]] = {}

    def chv(who: Browser, tag: str) -> dict[str, Any]:
        out: dict[str, Any] = ok(who.get(f"/api/v1/challenges/{ch[tag]['id']}"))
        return out

    def ch_status(tag: str) -> str:
        return str(w.one("SELECT status::text FROM challenge WHERE id = %s", uuid.UUID(ch[tag]["id"])))

    def new_challenge(
        tag: str,
        proposer: str,
        opponent: str,
        a: int,
        c: int,
        *,
        comm: str = "main",
        arbiter: str | None = None,
        early: bool = True,
        accept: int | None = None,
        arbiter_ok: bool | None = None,
        side: str = "YES",
    ) -> None:
        cmt, mids = comms[comm]
        now = w.now()
        body: dict[str, Any] = {
            "opponent_member_id": mids[opponent],
            "claim": f"Case {tag}: the office coffee machine is repaired by Friday.",
            "yes_criteria": "A repaired machine is serving coffee on Friday morning.",
            "source": "The facility team's weekly note",
            "proposer_side": side,
            "proposer_stake": str(a),
            "asked_stake": str(c),
            "accept_deadline": _iso(now + timedelta(minutes=16 if early else 90)),
            "close_at": _iso(now + timedelta(minutes=20 if early else 120)),
            "prohibited_categories_confirmed": True,
        }
        if arbiter:
            body["arbiter_member_id"] = mids[arbiter]
        v = ok(people[proposer].post(f"/api/v1/communities/{cmt}/challenges", body), 201)
        aliases[v["challenge_id"]] = tag
        ch[tag] = {
            "id": v["challenge_id"],
            "comm": comm,
            "cid": cmt,
            "proposer": proposer,
            "opponent": opponent,
            "arbiter": arbiter,
            "a": a,
            "c": c,
            "f": None,
            "A": None,
            "accept_deadline": ts(body["accept_deadline"]),
            "close_at": ts(body["close_at"]),
        }
        if accept is not None:
            f = accept
            matched = a * f // c  # A = floor(a·F/c): recomputed here, never imported
            q = ok(people[opponent].get(f"/api/v1/challenges/{v['challenge_id']}/quote", amount=str(f)))
            assert q["terms"] == {"terms_version": 1, "matched_stake": str(matched)}, (tag, q)
            body2: dict[str, Any] = {"amount": str(f), "terms": q["terms"]}
            if arbiter:
                body2["accept_arbiter"] = bool(arbiter_ok)
            acc = ok(people[opponent].post(f"/api/v1/challenges/{v['challenge_id']}/acceptance", body2))
            assert (acc["status"], acc["matched_stake"], acc["released_to_proposer"]) == (
                "ACCEPTED",
                str(matched),
                str(a - matched),
            ), (tag, acc)
            ch[tag].update(f=f, A=matched)

    def ch_text(label: str) -> str:
        marker = f"private-{label}-{secrets.token_hex(4)}"
        mark_texts.add(marker)
        return marker

    def ch_propose(tag: str, outcome: str) -> None:
        who = ch[tag]["proposer"]
        v = ok(
            people[who].post(
                f"/api/v1/challenges/{ch[tag]['id']}/outcome-proposal",
                {"outcome": outcome, "evidence": [{"kind": "NOTE", "text": "Checked on site."}]},
            )
        )
        assert v["status"] == "PROPOSED", v

    def ch_disagree(tag: str, who: str) -> dict[str, Any]:
        marker = ch_text(f"cdispute-{tag}")
        v = ok(
            people[who].post(
                f"/api/v1/challenges/{ch[tag]['id']}/disagreement",
                {"reason": f"The log I checked says otherwise. {marker}"},
            )
        )
        assert v["status"] == "DISPUTED", v
        out: dict[str, Any] = v["dispute"]
        return out

    def ch_nominate(tag: str, who: str, nominee: str, expect: int = 200) -> Resp:
        mids = comms[ch[tag]["comm"]][1]
        return people[who].post(
            f"/api/v1/challenges/{ch[tag]['id']}/decider-nomination", {"nominee_member_id": mids[nominee]}
        )

    # --- 5. challenges: all are created and accepted now (T0); the early ones close 20 minutes in -------------------
    new_challenge("H1", "Bob", "Carol", 5 * y, 5 * y, accept=5 * y)  # no arbiter: H13 joint decider decides
    new_challenge(
        "H2", "Erin", "Frank", 4 * y, 4 * y, arbiter="Dave", accept=4 * y, arbiter_ok=True
    )  # arbiter declines
    new_challenge(
        "H3", "Gina", "Jack", 3 * y, 3 * y, arbiter="Hank", accept=3 * y, arbiter_ok=True
    )  # refuses, no agreement
    new_challenge("H4", "Dave", "Hank", 2 * y, 2 * y, accept=2 * y)  # a nominee who never decides
    new_challenge("H5", "Frank", "Gina", 2 * y + 1, 2 * y + 1, accept=2 * y + 1)  # one nomination only
    new_challenge("CM1", "Erin", "Jack", 2 * y, 2 * y, early=False)  # OPEN, removed by staff
    new_challenge("CM2", "Carol", "Erin", 3 * y, 3 * y, early=False, accept=3 * y)  # ACCEPTED, removed by a report
    new_challenge("Q1", "Bob", "Carol", 3 * y, 3 * y, comm="closing", early=False)  # OPEN
    new_challenge("Q2", "Erin", "Frank", 2 * y, 2 * y, comm="closing", early=False, accept=2 * y)  # ACCEPTED
    new_challenge("Q3", "Frank", "Bob", 2 * y, 2 * y, comm="closing", arbiter="Carol", accept=2 * y, arbiter_ok=True)
    new_challenge("Q4", "Carol", "Erin", 1 * y, 1 * y, comm="closing", accept=1 * y)
    w.snapshot("5 challenges created and accepted")

    # ============ 6. phase two: 31 minutes in — the early markets and challenges have closed ===========================
    w.jump(31 * MIN, "past close_at of the early markets and challenges (and before every late one)")
    for tag in ("K2", "K3", "K5"):
        wait(lambda tag=tag: market_status(tag) == "CLOSED", 90, f"{tag} CLOSED")
    for tag in ("H1", "H2", "H3", "H4", "H5", "Q3", "Q4"):
        wait(lambda tag=tag: ch_status(tag) == "CLOSED", 90, f"{tag} CLOSED")
    for tag in mk:
        assert market_status(tag) == ("CLOSED" if tag in ("K2", "K3", "K5") else "OPEN"), tag
    for tag in ("CM1", "CM2", "Q1", "Q2"):
        assert ch_status(tag) in ("OPEN", "ACCEPTED"), tag

    # --- bookkeeping of results: expectations come from independent integers, never from production -------------
    ch_expect: dict[str, dict[str, Any]] = {}  # tag -> the settlement a challenge must show
    mk_expect: dict[str, dict[str, Any]] = {}  # tag -> the settlement a market must show
    deciding_paths: dict[str, str] = {}  # challenge id -> deciding entry type (CF §5.8a), for the verifier
    market_causes: dict[str, str | None] = {}  # market id -> void cause (None: a decision or a proposal)

    def posted(kind: str, tag: str) -> list[str]:
        col = "market_id" if kind == "M" else "challenge_id"
        item = mk[tag]["id"] if kind == "M" else ch[tag]["id"]
        return sorted(
            str(k)
            for (k,) in w.q(f"SELECT kind::text FROM posting WHERE {col} = %s", uuid.UUID(item))  # noqa: S608
        )

    def ch_escrow(tag: str) -> int:
        return int(
            w.one(
                "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                uuid.UUID(ch[tag]["id"]),
            )
        )

    def mk_escrow(tag: str) -> int:
        return int(
            w.one(
                "SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s",
                uuid.UUID(mk[tag]["id"]),
            )
        )

    def ch_settled(
        tag: str,
        *,
        kind: str,
        outcome: str,
        payouts: tuple[int, int | None],
        decided_by: str,
        decision: str | None,
        void_cause: str | None,
        deciding: str,
    ) -> None:
        """The settlement of a challenge (contracts §4, §7.2, §15) from the API of each party, the ledger and the
        independent figures: lines, summary, commitments equal to the settlement row, one terminal posting, no YAP
        left in the escrow, both parties' settlement receipts."""
        m = ch[tag]
        opened_only = m["f"] is None  # an OPEN challenge voided: the proposer's line only (CH-E12)
        staked = [m["a"]] if opened_only else [m["A"], m["f"]]
        who_ = [m["proposer"]] if opened_only else [m["proposer"], m["opponent"]]
        pay = [payouts[0]] if opened_only else [payouts[0], payouts[1]]
        assert sum(pay) == sum(staked), (tag, pay, staked)  # conservation, independent of production
        for viewer in (m["proposer"], m["opponent"]):
            s = ok(people[viewer].get(f"/api/v1/challenges/{m['id']}/settlement"))
            assert s["state"] == "SETTLED", s
            summ = s["summary"]
            assert (summ["kind"], summ["outcome"], summ["void_cause"], summ["scored"]) == (
                kind, outcome, void_cause, False,
            ), (tag, summ)  # fmt: skip
            assert [int(ln["payout"]) for ln in s["lines"]] == pay, (tag, s["lines"])
            assert [int(ln["staked"]) for ln in s["lines"]] == staked, (tag, s["lines"])
            assert [ln["member"]["display_name"] for ln in s["lines"]] == [DISPLAY[x] for x in who_], (tag, s["lines"])
            assert (s["decided_by"], s["decision"]) == (decided_by, decision), (tag, s)
            assert s["deciding_entry"]["entry_type"] == deciding, (tag, s["deciding_entry"])
            row = w.q(
                "SELECT encode(input_commitment, 'hex'), encode(output_commitment, 'hex') FROM settlement "
                "WHERE challenge_id = %s",
                uuid.UUID(m["id"]),
            )
            assert row == [(s["input_commitment"], s["output_commitment"])], tag
        assert int(w.one("SELECT count(*) FROM settlement WHERE challenge_id = %s", uuid.UUID(m["id"]))) == 1, tag
        terminal = [k for k in posted("C", tag) if k in ("REFUND", "SETTLEMENT")]
        assert terminal == ["REFUND" if kind == "EVENT_VOID" else "SETTLEMENT"], (tag, terminal)
        assert ch_escrow(tag) == 0, (tag, "a terminal challenge holds no YAP")
        locked = [m["a"]] if opened_only else [m["A"], m["f"]]
        nets[m["proposer"]] += pay[0] - locked[0]
        if not opened_only:
            nets[m["opponent"]] += pay[1] - locked[1]
        deciding_paths[m["id"]] = deciding
        ch_expect[tag] = {
            "kind": kind, "outcome": outcome, "payouts": list(pay), "decided_by": decided_by, "decision": decision,
            "void_cause": void_cause, "deciding_entry": deciding,
        }  # fmt: skip
        chid = uuid.UUID(m["id"])
        got = {
            (str(u), str(src))
            for u, src in w.q(
                "SELECT user_id, source_id FROM receipt WHERE receipt_type = 'CHALLENGE' AND source_id = %s",
                uuid.uuid5(chid, "settled"),
            )
        }
        want = {(people[x].user_id, str(uuid.uuid5(chid, "settled"))) for x in (m["proposer"], m["opponent"])}
        assert got == want, (tag, "both parties hold a settlement receipt")

    # --- 6a. challenge H13 (joint decider) and the arbiter refusal --------------------------------------------------
    def log_entries(community: str = cid, viewer: Browser = owner) -> list[dict[str, Any]]:
        """The whole community log, paged by ``from_index`` (the log has no cursor)."""
        out: list[dict[str, Any]] = []
        while True:
            page = ok(viewer.get(f"/api/v1/communities/{community}/log/entries", from_index=len(out), limit=100))
            out.extend(e["record"] for e in page)
            if len(page) < 100:
                return out

    def log_len() -> int:
        return len(log_entries())

    ch_propose("H1", "YES")
    d = ch_disagree("H1", "Carol")
    assert d["decider_source"] == "NONE_YET" and ts(d["agreement_deadline"]) - ts(d["disagreed_at"]) == AGREEMENT_WINDOW
    assert chv(bob, "H1")["actions"] == ["NOMINATE_DECIDER"] and chv(carol, "H1")["actions"] == ["NOMINATE_DECIDER"]
    problem(ch_nominate("H1", "Gina", "Jack"), 403, "NOT_PARTICIPANT")  # a non-party cannot nominate
    problem(ch_nominate("H1", "Bob", "Carol"), 400, "VALIDATION_FAILED")  # the opponent is no decider
    ok(ch_nominate("H1", "Bob", "Jack"))
    v = ok(ch_nominate("H1", "Carol", "Dave"))  # different nominees: no agreement yet
    assert v["dispute"]["decider"] is None and v["dispute"]["decider_source"] == "NONE_YET"
    before = log_len()
    v = ok(ch_nominate("H1", "Carol", "Jack"))  # the latest nomination of a party counts: now they agree
    assert v["dispute"]["decider_source"] == "JOINT_NOMINATION" and v["dispute"]["decider"]["is_me"] is False
    assert ts(v["dispute"]["decider_deadline"]) - ts(v["dispute"]["disagreed_at"]) >= timedelta(hours=72)
    assert log_len() == before + 1  # CHALLENGE_DECIDER_ASSIGNED
    assert chv(jack, "H1")["actions"] == ["DECIDE"] and chv(bob, "H1")["actions"] == []
    assert (
        "nominations" not in (chv(gina, "H1").get("dispute") or {}) or chv(gina, "H1")["dispute"]["nominations"] == []
    )
    problem(
        carol.post(f"/api/v1/challenges/{ch['H1']['id']}/decision", {"decision": "CONFIRM", "reason": "x"}),
        403,
        "NOT_PARTICIPANT",
    )  # only the assigned nominee decides
    marker = ch_text("cdecision-H1")
    decided = ok(
        jack.post(
            f"/api/v1/challenges/{ch['H1']['id']}/decision",
            {"decision": "CHANGE", "outcome": "NO", "reason": f"The facility log says no. {marker}"},
        )
    )
    assert decided["status"] == "SETTLED" and decided["dispute"]["decision"]["decided_by_kind"] == "DECIDER"
    ch_settled(
        "H1", kind="WINNER", outcome="NO", payouts=(0, 10 * y), decided_by="DECIDER", decision="CHANGE",
        void_cause=None, deciding="CHALLENGE_DECIDER_ASSIGNED",
    )  # fmt: skip

    ch_propose("H2", "YES")
    ch_disagree("H2", "Frank")
    assert chv(dave, "H2")["actions"] == ["DECIDE", "DECLINE_ARBITRATION"] and chv(erin, "H2")["actions"] == []
    problem(erin.post(f"/api/v1/challenges/{ch['H2']['id']}/arbitration-refusal"), 403, "NOT_PARTICIPANT")
    problem(gina.post(f"/api/v1/challenges/{ch['H2']['id']}/arbitration-refusal"), 403, "NOT_PARTICIPANT")
    before = log_len()
    declined = ok(dave.post(f"/api/v1/challenges/{ch['H2']['id']}/arbitration-refusal"))
    assert declined["dispute"]["arbiter_declined"] is True and declined["dispute"]["decider"] is None
    assert ts(declined["dispute"]["agreement_deadline"]) - w.now() <= AGREEMENT_WINDOW  # 48 h from the refusal
    assert log_len() == before, "no community-log entry for an arbiter refusal (D118)"
    assert chv(erin, "H2")["actions"] == ["NOMINATE_DECIDER"] and chv(erin, "H2")["dispute"]["arbiter_declined"] is True
    assert "arbiter_declined" not in chv(gina, "H2")["dispute"]  # parties and the arbiter only
    problem(
        dave.post(f"/api/v1/challenges/{ch['H2']['id']}/decision", {"decision": "CONFIRM", "reason": "x"}),
        403,
        "NOT_PARTICIPANT",
    )
    problem(dave.post(f"/api/v1/challenges/{ch['H2']['id']}/arbitration-refusal"), 409, "INVALID_STATE")  # at most once
    problem(ch_nominate("H2", "Erin", "Dave"), 400, "VALIDATION_FAILED")  # the arbiter who declined is no nominee
    ok(ch_nominate("H2", "Erin", "Owner"))
    assigned = ok(ch_nominate("H2", "Frank", "Owner"))
    assert assigned["dispute"]["decider_source"] == "JOINT_NOMINATION"
    decided = ok(
        owner.post(f"/api/v1/challenges/{ch['H2']['id']}/decision", {"decision": "CONFIRM", "reason": "Confirmed."})
    )
    assert decided["status"] == "SETTLED"
    ch_settled(
        "H2", kind="WINNER", outcome="YES", payouts=(8 * y, 0), decided_by="DECIDER", decision="CONFIRM",
        void_cause=None, deciding="CHALLENGE_DECIDER_ASSIGNED",
    )  # fmt: skip

    # H3: the arbiter declines, the parties do not agree: void at the refusal + 48 h (H15); H5: one nomination only
    ch_propose("H3", "YES")
    ch_disagree("H3", "Jack")
    h3_declined = ok(people["Hank"].post(f"/api/v1/challenges/{ch['H3']['id']}/arbitration-refusal"))
    ch["H3"]["void_at"] = ts(h3_declined["dispute"]["agreement_deadline"])
    ok(ch_nominate("H3", "Gina", "Owner"))  # Jack does not agree
    ch_propose("H5", "YES")
    h5 = ch_disagree("H5", "Gina")
    ok(ch_nominate("H5", "Frank", "Jack"))
    ch["H5"]["void_at"] = ts(h5["agreement_deadline"])
    # H4: a matching pair of nominations assigns Owner, who never decides: void at the assignment + 72 h
    ch_propose("H4", "YES")
    ch_disagree("H4", "Hank")
    ok(ch_nominate("H4", "Dave", "Owner"))
    h4 = ok(ch_nominate("H4", "Hank", "Owner"))
    ch["H4"]["void_at"] = ts(h4["dispute"]["decider_deadline"])
    w.snapshot("6a challenge H13, arbiter refusal, nominations")

    # --- 6b. the closing community: proposals and disputes, so that the staff closure meets every state ---------------
    def evidence(text: str) -> list[dict[str, str]]:
        return [{"kind": "NOTE", "text": text}, {"kind": "LINK", "url": "https://facility.example/notes"}]

    def propose(tag: str, outcome: str, **extra: Any) -> Resp:
        rec = mk[tag]
        r = people[rec["resolver"]].post(
            f"/api/v1/markets/{rec['id']}/resolution",
            {"outcome": outcome, "evidence": evidence(f"Checked {tag}."), **extra},
        )
        return r

    def dispute(tag: str, who: str, ground: str = "WRONG_OUTCOME", label: str = "") -> Resp:
        marker = ch_text(f"mdispute-{tag}{label}")
        return people[who].post(
            f"/api/v1/markets/{mk[tag]['id']}/disputes",
            {"ground": ground, "reason": f"The notes say otherwise. {marker}"},
        )

    ok(propose("K2", "YES"), 201)
    ok(propose("K3", "YES"), 201)
    d_k3 = ok(dispute("K3", "Carol"), 201)
    assert d_k3["decider"]["step"] == "NAMED_REVIEWER" and d_k3["status"] == "OPEN", d_k3
    ok(propose("K5", "NO"), 201)
    ch_propose("Q3", "YES")
    ch_disagree("Q3", "Bob")
    ch_propose("Q4", "YES")
    for tag, want in (("K2", "PROPOSED"), ("K3", "DISPUTED"), ("K5", "PROPOSED"), ("K1", "OPEN"), ("K4", "OPEN")):
        assert market_status(tag) == want, tag
    for tag, want in (("Q1", "OPEN"), ("Q2", "ACCEPTED"), ("Q3", "DISPUTED"), ("Q4", "PROPOSED")):
        assert ch_status(tag) == want, tag
    w.snapshot("6b closing community: every state of market and challenge")

    # --- 6c. staff moderation (contracts §3.2 M8, §3.9, §7.5): directly and through a report ------------------------
    def mk_settled(
        tag: str,
        *,
        kind: str,
        outcome: str,
        void_cause: str | None,
        payouts: dict[str, int],
        reason: str | None = None,
        late: dict[str, int] | None = None,
    ) -> None:
        """The settlement of a market (contracts §4, §7.2) from the API of every participant, the ledger and the
        independent figures; both visibilities; one terminal posting; no YAP left in the escrow."""
        rec = mk[tag]
        staked: Counter[str] = Counter()
        for who, _side, stake in rec["stakes"]:
            staked[who] += stake
        late = late or {}
        assert sum(payouts.values()) == sum(staked.values()) and set(payouts) == set(staked), (tag, payouts, staked)
        sides = {who: side for who, side, _ in rec["stakes"]}
        observer = "Owner" if rec["comm"] == "main" else "Hank"  # a member without a position
        for viewer in sorted({*staked, observer} if rec["vis"] == "OPEN" else staked):
            s = ok(people[viewer].get(f"/api/v1/markets/{rec['id']}/settlement"))
            assert s["state"] == "SETTLED" and s["visibility"] == rec["vis"], (tag, viewer, s)
            summ = s["summary"]
            assert (summ["kind"], summ["outcome"], summ["void_cause"]) == (kind, outcome, void_cause), (tag, summ)
            if reason:
                assert summ["reason"] == reason, (tag, summ)
            if rec["vis"] == "OPEN":
                got = {ln["member"]["display_name"]: ln for ln in s["lines"]}
                assert set(got) == {DISPLAY[x] for x in staked}, (tag, got.keys())
                for who in staked:
                    ln = got[DISPLAY[who]]
                    assert (int(ln["staked"]), int(ln["payout"]), int(ln["late_refund"])) == (
                        staked[who], payouts[who], late.get(who, 0),
                    ), (tag, who, ln)  # payout is the amount received, late_refund the cutoff part of it  # fmt: skip
                    if late.get(who) == staked[who]:
                        assert ln["outcome"] == "LATE_REFUNDED", (tag, who, ln)  # fully refunded by the cutoff
                    assert int(ln["net"]) == payouts[who] - staked[who] and ln["side"] == sides[who], (tag, who, ln)
            else:
                line = s["my_line"]
                assert line is not None and (int(line["staked"]), int(line["payout"])) == (
                    staked[viewer], payouts[viewer],
                ), (tag, viewer, line)  # fmt: skip
        if rec["vis"] == "NAMES_HIDDEN":
            assert ok(people[observer].get(f"/api/v1/markets/{rec['id']}/settlement"))["my_line"] is None, tag
        mid = uuid.UUID(rec["id"])
        assert int(w.one("SELECT count(*) FROM settlement WHERE market_id = %s", mid)) == 1, tag
        terminal = [k for k in posted("M", tag) if k in ("REFUND", "SETTLEMENT")]
        assert terminal == ["REFUND" if kind in ("EVENT_VOID", "ONE_SIDED_REFUND", "NO_STAKES") else "SETTLEMENT"], (
            tag,
            terminal,
        )
        keys = {
            k
            for (k,) in w.q(
                "SELECT idempotency_key FROM posting WHERE market_id = %s AND kind IN ('REFUND','SETTLEMENT')", mid
            )
        }
        assert keys == {f"settle:{rec['id']}"}, (tag, keys)
        assert mk_escrow(tag) == 0, (tag, "a settled market holds no YAP")
        for who in staked:
            nets[who] += payouts[who] - staked[who]
        market_causes[rec["id"]] = void_cause
        mk_expect[tag] = {
            "kind": kind,
            "outcome": outcome,
            "void_cause": void_cause,
            "payouts": dict(payouts),
            "late": dict(late),
        }

    def refunds(tag: str) -> dict[str, int]:
        out: Counter[str] = Counter()
        for who, _side, stake in mk[tag]["stakes"]:
            out[who] += stake
        return dict(out)

    def void_settled(tag: str, cause: str) -> None:
        mk_settled(
            tag, kind="EVENT_VOID", outcome="CANCELLED", void_cause=cause, payouts=refunds(tag), reason="CANCELLED"
        )

    def removed_text_absent(label: str, needle: str, who_list: tuple[str, ...] = MEMBERS) -> None:
        """A removed item's texts appear in no ordinary list, feed, task or notification (contracts §7.1)."""
        for name in who_list:
            for path in (
                f"/api/v1/communities/{cid}/markets",
                f"/api/v1/communities/{cid}/challenges",
                f"/api/v1/communities/{cid}/activity",
                "/api/v1/users/me/tasks",
                "/api/v1/users/me/notifications",
                "/api/v1/users/me/predictions",
                "/api/v1/users/me/challenges",
            ):
                page = people[name].get(path, limit=100)
                assert page.status == 200, (name, path, page.status)
                assert needle not in page.raw.decode("utf-8", "replace"), (label, name, path)

    def staff_up(b: Browser) -> None:
        w.step_up(b)

    def report(who: str, cmt: str, ttype: str, tid: str, category: str = "SPAM") -> dict[str, Any]:
        out: dict[str, Any] = ok(
            people[who].post(
                f"/api/v1/communities/{cmt}/reports", {"target": {"type": ttype, "id": tid}, "category": category}
            ),
            201,
        )
        return out

    comment_ids: dict[str, str] = {}
    for ctag, who, text in (
        ("c1", "Dave", "A comment to be hidden by an admin."),
        ("c2", "Erin", "A comment to be reported."),
        ("c3", "Frank", "A comment removed by staff."),
        ("c4", "Hank", "A comment that stays."),
    ):
        c = ok(people[who].post(f"/api/v1/markets/{mk['P1']['id']}/comments", {"text": text}), 201)
        comment_ids[ctag] = c["comment_id"]
        mark_texts.add(text)
    ok(carol.post(f"/api/v1/markets/{mk['X1']['id']}/comments", {"text": "Comment on the removed market."}), 201)

    staff_up(mdb)
    assert (
        mdb.post(f"/api/v1/staff/markets/{mk['X1']['id']}/removal", {"reason": ""}).status == 400
    )  # a reason is required
    r = mdb.post(f"/api/v1/staff/markets/{mk['X1']['id']}/removal", {"reason": "Spam question, removed."})
    removal = ok(r)
    assert removal["action"] == "REMOVED" and removal["target"] == {"type": "MARKET", "id": mk["X1"]["id"]}
    assert "lines" not in json.dumps(removal) and DISPLAY["Carol"] not in json.dumps(removal)  # no participant, no line
    log_idx_x1 = int(removal["log_index"])
    problem(mdb.post(f"/api/v1/staff/markets/{mk['X1']['id']}/removal", {"reason": "again"}), 409, "INVALID_STATE")
    void_settled("X1", "MODERATION_REMOVED")
    x1 = mview(carol, "X1")
    assert x1["removed"] is True and x1["question"] == "" and x1["my_position"]["outcome"] == "REFUNDED"
    assert mview(owner, "X1")["removed"] is True
    removed_text_absent("X1", "case X1")
    activity = carol.get(f"/api/v1/communities/{cid}/activity", limit=100).raw.decode()
    assert mk["X1"]["id"] not in "".join(  # its comments leave the activity feed (contracts §14.1)
        json.dumps(a) for a in json.loads(activity)["data"] if a["kind"] == "COMMENTED"
    )
    assert log_entries()[log_idx_x1]["entry"]["type"] == "MODERATION_ACTION"
    assert log_entries()[log_idx_x1]["payload"]["target_type"] == "MARKET"
    # the author is told the category only (D113); members hold their own receipts of the stakes (kept)
    notices = [n for n in w.pages(hank, "/api/v1/users/me/notifications") if n["kind"] == "CONTENT_REMOVED"]
    assert len(notices) == 1 and notices[0]["params"] == {"category": "OTHER"}, notices

    removal = ok(
        mdb.post(f"/api/v1/staff/challenges/{ch['CM1']['id']}/removal", {"reason": "Spam challenge, removed."})
    )
    assert removal["target"] == {"type": "CHALLENGE", "id": ch["CM1"]["id"]}
    ch_settled(
        "CM1", kind="EVENT_VOID", outcome="CANCELLED", payouts=(2 * y, None), decided_by="NONE", decision=None,
        void_cause="MODERATION_REMOVED", deciding="MODERATION_ACTION",
    )  # fmt: skip
    cm1 = chv(erin, "CM1")
    assert cm1["removed"] is True and cm1["claim"] == "" and cm1["status"] == "SETTLED"

    # report -> staff queue -> actioned (a challenge and a comment) and dismissed (a market)
    rp = report("Erin", cid, "CHALLENGE", ch["CM2"]["id"])
    assert rp["status"] == "OPEN" and rp["handled_by"] == "STAFF" and "reporter_user_id" not in rp
    again = erin.post(
        f"/api/v1/communities/{cid}/reports",
        {"target": {"type": "CHALLENGE", "id": ch["CM2"]["id"]}, "category": "SPAM"},
    )
    assert again.status == 200 and again.data["report_id"] == rp["report_id"]  # a repeat returns the existing report
    rp_c = report("Carol", cid, "COMMENT", comment_ids["c2"], "HARASSMENT")
    rp_d = report("Carol", cid, "MARKET", mk["P2"]["id"], "MISLEADING_RULES")
    for stranger in (ivy,):
        assert (
            stranger.post(
                f"/api/v1/communities/{cid}/reports",
                {"target": {"type": "MARKET", "id": mk["P2"]["id"]}, "category": "SPAM"},
            ).status
            == 404
        )
    staff_up(opb)
    queue = w.pages(opb, "/api/v1/staff/reports")
    assert {q["report_id"] for q in queue} == {rp["report_id"], rp_c["report_id"], rp_d["report_id"]}
    assert all(q["reporter_user_id"] for q in queue)  # the reporter's identity is staff-only
    assert [q["report_id"] for q in w.pages(mdb, "/api/v1/staff/reports")] == [q["report_id"] for q in queue]
    for member in (carol, erin):
        assert member.get("/api/v1/staff/reports").status == 404
    decided = ok(
        opb.post(
            f"/api/v1/staff/reports/{rp['report_id']}/decision", {"action": "MARK_ACTIONED", "reason": "Spam, removed."}
        )
    )
    assert decided["status"] == "ACTIONED"
    ch_settled(
        "CM2", kind="EVENT_VOID", outcome="CANCELLED", payouts=(3 * y, 3 * y), decided_by="NONE", decision=None,
        void_cause="MODERATION_REMOVED", deciding="MODERATION_ACTION",
    )  # fmt: skip
    assert chv(carol, "CM2")["removed"] is True
    notices = [n for n in w.pages(carol, "/api/v1/users/me/notifications") if n["kind"] == "CONTENT_REMOVED"]
    assert [n["params"] for n in notices] == [{"category": "SPAM"}], notices  # the category only, never the reporter
    removed_text_absent("CM1/CM2", "Case CM")
    ok(
        opb.post(
            f"/api/v1/staff/reports/{rp_c['report_id']}/decision", {"action": "MARK_ACTIONED", "reason": "Harassment."}
        )
    )
    dismissed = ok(
        opb.post(
            f"/api/v1/staff/reports/{rp_d['report_id']}/decision",
            {"action": "DISMISS", "reason": "The rules are clear."},
        )
    )
    assert (
        dismissed["status"] == "DISMISSED"
        and market_status("P2") == "OPEN"
        and not mview(owner, "P2").get("removed", False)
    )
    ok(gina.post(f"/api/v1/markets/{mk['P1']['id']}/comments/{comment_ids['c1']}/hide", {"reason": "Off topic."}))
    ok(mdb.post(f"/api/v1/staff/comments/{comment_ids['c3']}/removal", {"reason": "Insult."}))
    listed = {c["comment_id"]: c for c in w.pages(dave, f"/api/v1/markets/{mk['P1']['id']}/comments")}
    assert [listed[comment_ids[k]]["state"] for k in ("c1", "c2", "c3", "c4")] == [
        "REMOVED",
        "REMOVED",
        "REMOVED",
        "VISIBLE",
    ]
    assert all("text" not in listed[comment_ids[k]] for k in ("c1", "c2", "c3")) and listed[comment_ids["c4"]]["text"]
    audit = w.pages(opb, "/api/v1/staff/audit-events", limit=100)
    actions = Counter(e["action"] for e in audit)
    assert actions["STAFF_MARKET_REMOVED"] == 1 and actions["STAFF_CHALLENGE_REMOVED"] == 2, actions
    assert actions["CHALLENGE_ARBITER_DECLINED"] == 2 and actions["COMMENT_HIDDEN"] >= 1, actions  # audit access kept
    ev["moderation"] = {"audit_actions": dict(sorted(actions.items())), "reports": {"actioned": 2, "dismissed": 1}}
    w.snapshot("6c moderation: direct and through reports")

    # --- 6c2. admin cancel of an OPEN market (M7) -----------------------------------------------------------------
    problem(bob.post(f"/api/v1/markets/{mk['A2']['id']}/cancellation", {"reason": "No."}), 403, "FORBIDDEN")
    problem(
        owner.post(f"/api/v1/markets/{mk['P3']['id']}/cancellation", {"reason": "No."}), 403, "NOT_ELIGIBLE"
    )  # own position
    problem(ivy.post(f"/api/v1/markets/{mk['A2']['id']}/cancellation", {"reason": "No."}), 404, "NOT_FOUND")
    problem(gina.post(f"/api/v1/markets/{mk['A2']['id']}/cancellation", {}), 400, "VALIDATION_FAILED")  # a reason
    cancel_key = str(uuid.uuid4())
    cancelled = ok(
        gina.post(
            f"/api/v1/markets/{mk['A2']['id']}/cancellation", {"reason": "Unresolvable question."}, key=cancel_key
        )
    )
    assert cancelled["status"] == "SETTLED"
    replay = gina.post(
        f"/api/v1/markets/{mk['A2']['id']}/cancellation", {"reason": "Unresolvable question."}, key=cancel_key
    )
    assert replay.status == 200 and replay.headers.get("idempotent-replayed") == "true"
    problem(gina.post(f"/api/v1/markets/{mk['A2']['id']}/cancellation", {"reason": "Again."}), 409, "INVALID_STATE")
    void_settled("A2", "ADMIN_CANCELLED")

    # --- 6d. staff closure of the closing community under settlement_frozen (contracts §3.7, §15.1) ----------------
    closing_markets = ("K1", "K2", "K3", "K4", "K5")
    closing_challenges = ("Q1", "Q2", "Q3", "Q4")
    w.step_up(hank)
    etag = hank.get(f"/api/v1/communities/{cid2}").headers["etag"]
    problem(
        hank.request(
            "POST",
            f"/api/v1/communities/{cid2}/closure",
            {"confirm_name": "Closing soon"},
            key=True,
            extra_headers={"If-Match": etag},
        ),
        409,
        "INVALID_STATE",
    )  # the owner keeps the refusal while obligations exist (D60, D110)
    assert not ok(hank.get(f"/api/v1/communities/{cid2}")).get("closed_at")
    freeze = w.admin(
        "raise-freeze", "--flag", "settlement_frozen", "--operator", operator_id,
        "--reason", "operator pause during the M1.8 closure acceptance",
    )  # fmt: skip
    staff_up(opb)
    log2_before = len(log_entries(cid2, hank))
    notified_before = {
        n: sum(1 for x in w.pages(people[n], "/api/v1/users/me/notifications") if x["kind"] == "COMMUNITY_CLOSED")
        for n in ("Hank", "Bob", "Carol", "Erin", "Frank")
    }
    for member in (hank, bob):  # the staff operation does not exist for members, nor for non-staff owners
        assert member.post(f"/api/v1/staff/communities/{cid2}/closure", {"reason": "x"}).status == 404
    assert mdb.post(f"/api/v1/staff/communities/{cid2}/closure", {"reason": "x"}).status == 404  # OPERATOR only (c7)
    closure_key = str(uuid.uuid4())
    closed = ok(
        opb.post(
            f"/api/v1/staff/communities/{cid2}/closure",
            {"reason": "Staff closure for the acceptance."},
            key=closure_key,
        )
    )
    prog = closed["progress"]
    assert closed["closed_by"] == "STAFF" and closed["audit_event_id"]
    assert (prog["pending_markets"], prog["pending_challenges"], prog["voided_markets"], prog["voided_challenges"]) == (
        5,
        4,
        0,
        0,
    ), prog
    assert (
        prog["waiting_for_freeze"] is True and prog["financially_complete"] is False and prog["escrows_holding"] == 9
    ), prog
    entry = log_entries(cid2, hank)[closed["log_index"]]
    assert entry["entry"]["type"] == "MODERATION_ACTION", entry  # D117: the staff closure entry
    assert (entry["payload"]["target_type"], entry["payload"]["target_id"], entry["payload"]["action"], entry["payload"]["reason_code"]) == (
        "COMMUNITY", cid2, "REMOVE", "STAFF_CLOSURE",
    ), entry  # fmt: skip
    assert "Staff closure for the acceptance." not in json.dumps(entry)  # names no staff account and no reason
    assert len(log_entries(cid2, hank)) == log2_before + 1
    mod_view = ok(mdb.get(f"/api/v1/staff/communities/{cid2}/closure"))
    assert mod_view["progress"] == prog and mod_view["log_index"] == closed["log_index"]
    assert (
        bob.get(f"/api/v1/staff/communities/{cid2}/closure").status == 404
        and mdb.get(f"/api/v1/staff/communities/{cid}/closure").status == 404
    )
    problem(
        bob.post(
            f"/api/v1/communities/{cid2}/markets",
            {
                "question": "Will anything open here?",
                "yes_criteria": "x",
                "source": "x",
                "close_at": _iso(w.now() + timedelta(hours=1)),
                "resolve_by": _iso(w.now() + timedelta(hours=1)),
                "ambiguity_rule": "INVALID",
                "prohibited_categories_confirmed": True,
                "influence_declaration": "NO",
            },
        ),
        409,
        "COMMUNITY_CLOSED",
    )
    before_state = {t: (market_status(t), mk_escrow(t)) for t in closing_markets}
    before_state |= {t: (ch_status(t), ch_escrow(t)) for t in closing_challenges}
    w.worker_passes(6)  # a live worker, a settlement freeze: every void waits
    assert {t: (market_status(t), mk_escrow(t)) for t in closing_markets} | {
        t: (ch_status(t), ch_escrow(t)) for t in closing_challenges
    } == before_state
    for t in (*closing_markets,):
        assert int(w.one("SELECT count(*) FROM settlement WHERE market_id = %s", uuid.UUID(mk[t]["id"]))) == 0, t
    for t in closing_challenges:
        assert int(w.one("SELECT count(*) FROM settlement WHERE challenge_id = %s", uuid.UUID(ch[t]["id"]))) == 0, t
    again = ok(opb.post(f"/api/v1/staff/communities/{cid2}/closure", {"reason": "Another attempt."}))  # a new key
    assert again["progress"] == prog and again["log_index"] == closed["log_index"]
    replay = opb.post(
        f"/api/v1/staff/communities/{cid2}/closure", {"reason": "Staff closure for the acceptance."}, key=closure_key
    )
    assert replay.status == 200 and replay.headers.get("idempotent-replayed") == "true"
    assert len(log_entries(cid2, hank)) == log2_before + 1  # a retry appends, audits and notifies nothing more
    assert {
        n: sum(1 for x in w.pages(people[n], "/api/v1/users/me/notifications") if x["kind"] == "COMMUNITY_CLOSED")
        for n in notified_before
    } == {n: c + 1 for n, c in notified_before.items()}
    second = w.spawn_worker("worker-m18-second")  # two workers will race for the cascade once the freeze lifts
    w.extra_workers = [second]  # type: ignore[attr-defined]
    pass_closure = w.pass_now("before lifting settlement_frozen (closure waiting)")
    lift = w.admin(
        "lift-freeze", "--flag", "settlement_frozen", "--operator", operator_id,
        "--reason", "pause over: reconciliation passed",
    )  # fmt: skip
    wait(
        lambda: ok(mdb.get(f"/api/v1/staff/communities/{cid2}/closure"))["progress"]["financially_complete"],
        120,
        "the closure cascade",
    )
    final_prog = ok(mdb.get(f"/api/v1/staff/communities/{cid2}/closure"))["progress"]
    assert final_prog == {
        "pending_markets": 0,
        "pending_challenges": 0,
        "voided_markets": 5,
        "voided_challenges": 4,
        "escrows_holding": 0,
        "waiting_for_freeze": False,
        "financially_complete": True,
    }, final_prog
    second.send_signal(signal.SIGTERM)
    second.wait(timeout=30)
    w.extra_workers = []  # type: ignore[attr-defined]
    for t in closing_markets:
        void_settled(t, "COMMUNITY_CLOSED")
        assert market_status(t) == "SETTLED"
    for t, pay in (("Q1", (3 * y, None)), ("Q2", (2 * y, 2 * y)), ("Q3", (2 * y, 2 * y)), ("Q4", (1 * y, 1 * y))):
        ch_settled(t, kind="EVENT_VOID", outcome="CANCELLED", payouts=pay, decided_by="NONE", decision=None, void_cause="COMMUNITY_CLOSED", deciding="MODERATION_ACTION")  # fmt: skip
    ev["staff_closure"] = {
        "log_index": closed["log_index"], "first_response": prog, "complete": final_prog,
        "freeze": {"raised": freeze, "lifted": lift, "reserve_pass_before_lift": pass_closure},
        "second_worker": True, "repeat_and_replay_changed_nothing": True,
    }  # fmt: skip
    w.snapshot("6d staff closure under freeze, cascade after the lift (two workers)")

    # ============ 7. phase three: the main markets close (close_main), proposals, disputes, decisions, votes ===============
    # every main market has resolve_by = close_at = close_main: fallback from close_main + 72 h, void at close_main + 144 h (contracts §3.3)
    close_main = close_late
    w.advance_to(close_main + timedelta(minutes=1), "past close_at of every main market (t1)")
    main_open = [t for t, r in mk.items() if r["comm"] == "main" and t not in mk_expect]
    for tag in main_open:
        wait(lambda tag=tag: market_status(tag) == "CLOSED", 90, f"{tag} CLOSED")
    ev["timeline"] = {
        "C": _iso(close_main),
        "fallback_from": _iso(close_main + FALLBACK_AFTER),
        "void_at": _iso(close_main + VOID_AFTER),
    }
    for tag in main_open:
        v = mview(owner, tag)
        assert (
            ts(v["resolve_fallback_at"]) == close_main + FALLBACK_AFTER
            and ts(v["resolve_void_at"]) == close_main + VOID_AFTER
        ), tag

    tasks_bob = {(t["kind"], t["ref"]["id"]) for t in w.pages(bob, "/api/v1/users/me/tasks")}
    for tag in ("P1", "D1", "D2", "D4", "D8", "N1", "N3", "D7"):
        assert ("RESOLVE_MARKET", mk[tag]["id"]) in tasks_bob, tag  # the resolver's task after M5
    assert not any(
        k == "FALLBACK_RESOLVE_MARKET"
        for k, _ in {(t["kind"], t["ref"]["id"]) for t in w.pages(gina, "/api/v1/users/me/tasks")}
    )
    kinds_bob = {n["kind"] for n in w.pages(bob, "/api/v1/users/me/notifications")}
    assert "MARKET_CLOSED_RESOLVE" in kinds_bob

    # --- 7a. proposals (M9) and their refusals ----------------------------------------------------------------------
    def res_ok(r: Resp) -> dict[str, Any]:
        v: dict[str, Any] = ok(r, 201)
        assert v["status"] == "PROPOSED" and v["resolution"]["proposer_role"] in ("RESOLVER", "FALLBACK_ADMIN"), v
        assert ts(v["resolution"]["window_ends_at"]) - ts(v["resolution"]["proposed_at"]) == DISPUTE_WINDOW, v
        return v

    ev_in = evidence("x")
    problem(
        gina.post(f"/api/v1/markets/{mk['P1']['id']}/resolution", {"outcome": "YES", "evidence": ev_in}),
        409,
        "INVALID_STATE",
    )  # before the fallback only the resolver
    problem(
        carol.post(f"/api/v1/markets/{mk['P1']['id']}/resolution", {"outcome": "YES", "evidence": ev_in}),
        403,
        "NOT_ELIGIBLE",
    )
    problem(
        bob.post(f"/api/v1/markets/{mk['P1']['id']}/resolution", {"outcome": "YES", "evidence": []}),
        400,
        "VALIDATION_FAILED",
    )
    inv = problem(
        people["Dave"].post(
            f"/api/v1/markets/{mk['P5']['id']}/resolution",
            {"outcome": "INVALID", "evidence": ev_in, "event_time": _iso(close_main - timedelta(minutes=10))},
        ),
        400,
        "VALIDATION_FAILED",
    )
    assert inv.body["errors"][0] == {
        "code": "NOT_ALLOWED",
        "message": "an INVALID proposal has no event time",
        "pointer": "/event_time",
    }
    late = problem(
        people["Frank"].post(
            f"/api/v1/markets/{mk['E1']['id']}/resolution",
            {"outcome": "YES", "evidence": ev_in, "event_time": _iso(close_main + timedelta(minutes=10))},
        ),
        400,
        "VALIDATION_FAILED",
    )
    assert late.body["errors"][0]["code"] == "TOO_LATE" and late.body["errors"][0]["pointer"] == "/event_time"
    problem(
        gina.post(f"/api/v1/markets/{mk['P3']['id']}/resolution", {"outcome": "YES", "evidence": ev_in}),
        409,
        "INVALID_STATE",
    )  # the fallback has not begun
    problem(
        ivy.post(f"/api/v1/markets/{mk['P1']['id']}/resolution", {"outcome": "YES", "evidence": ev_in}),
        404,
        "NOT_FOUND",
    )
    key_p1 = str(uuid.uuid4())
    res_ok(
        bob.post(
            f"/api/v1/markets/{mk['P1']['id']}/resolution",
            {"outcome": "YES", "evidence": evidence("Checked P1.")},
            key=key_p1,
        )
    )
    replay = bob.post(
        f"/api/v1/markets/{mk['P1']['id']}/resolution",
        {"outcome": "YES", "evidence": evidence("Checked P1.")},
        key=key_p1,
    )
    assert replay.status == 201 and replay.headers.get("idempotent-replayed") == "true"
    problem(
        bob.post(f"/api/v1/markets/{mk['P1']['id']}/resolution", {"outcome": "NO", "evidence": ev_in}),
        409,
        "INVALID_STATE",
    )  # one proposal
    e1_event_time = mk["E1"]["preds"][2]["at"]  # the third prediction (Dave's): from this instant a prediction is late
    for tag, outcome, extra in (
        ("P2", "NO", {}), ("P5", "INVALID", {}), ("O1", "YES", {}), ("E1", "YES", {"event_time": _iso(e1_event_time)}),
        ("D1", "YES", {}), ("D2", "YES", {}), ("D3", "NO", {}), ("D4", "NO", {}), ("D5", "YES", {}), ("D6", "INVALID", {}),
        ("D7", "YES", {}), ("D8", "YES", {}), ("D9", "YES", {}), ("N1", "NO", {}), ("N2", "YES", {}), ("N3", "YES", {}),
        ("X2", "YES", {}),
    ):  # fmt: skip
        v = res_ok(propose(tag, outcome, **extra))
        mk[tag]["proposed"] = (outcome, ts(v["resolution"]["proposed_at"]))
    mk["P1"]["proposed"] = ("YES", ts(mview(owner, "P1")["resolution"]["proposed_at"]))
    assert ts(mview(owner, "E1")["resolution"]["event_time"]) == e1_event_time
    assert mview(owner, "N1")["resolution"]["proposer_role"] == "RESOLVER"

    # --- 7b. admin cancel of a CLOSED market without a resolver (M7) --------------------------------------------------
    cancelled = ok(gina.post(f"/api/v1/markets/{mk['A1']['id']}/cancellation", {"reason": "The resolver is gone."}))
    assert cancelled["status"] == "SETTLED"
    void_settled("A1", "ADMIN_CANCELLED")

    # --- 7c. disputes (M11), joins (M13), refusals --------------------------------------------------------------------
    def dview(who: str, tag: str) -> dict[str, Any]:
        out: dict[str, Any] = ok(people[who].get(f"/api/v1/markets/{mk[tag]['id']}/dispute"))
        return out

    dis = {}
    problem(
        gina.post(f"/api/v1/markets/{mk['D1']['id']}/disputes", {"ground": "OTHER", "reason": "x"}),
        403,
        "NOT_PARTICIPANT",
    )
    problem(
        bob.post(f"/api/v1/markets/{mk['D1']['id']}/disputes", {"ground": "OTHER", "reason": "x"}), 403, "NOT_ELIGIBLE"
    )  # the proposer
    dis["D1"] = ok(dispute("D1", "Dave"), 201)
    assert dis["D1"]["status"] == "OPEN" and dis["D1"]["decider"]["step"] == "NAMED_REVIEWER"
    assert ts(dis["D1"]["decider"]["step_deadline"]) - ts(dis["D1"]["opened_at"]) == REVIEWER_WINDOW
    assert dis["D1"]["decider"]["reviewer"]["member_id"] == member_ids["Jack"]
    key_join = str(uuid.uuid4())
    join_body = {"ground": "EVIDENCE_INSUFFICIENT", "reason": f"I join: {ch_text('mjoin-D1')}"}
    joined = people["Frank"].post(f"/api/v1/markets/{mk['D1']['id']}/disputes", join_body, key=key_join)
    assert joined.status == 201 and len(joined.data["claims"]) == 2
    jr = people["Frank"].post(f"/api/v1/markets/{mk['D1']['id']}/disputes", join_body, key=key_join)
    assert jr.status == 201 and jr.headers.get("idempotent-replayed") == "true"  # a replayed key: nothing joined twice
    problem(
        people["Frank"].post(f"/api/v1/markets/{mk['D1']['id']}/disputes", {"ground": "OTHER", "reason": "x"}),
        409,
        "ALREADY_CLAIMANT",
    )
    problem(
        people["Dave"].post(f"/api/v1/markets/{mk['D1']['id']}/disputes", {"ground": "OTHER", "reason": "x"}),
        409,
        "ALREADY_CLAIMANT",
    )
    problem(
        bob.post(f"/api/v1/markets/{mk['D1']['id']}/disputes", {"ground": "OTHER", "reason": "x"}), 403, "NOT_ELIGIBLE"
    )
    for tag, who, ground in (("D2", "Erin", "WRONG_OUTCOME"), ("D3", "Carol", "SHOULD_BE_INVALID"), ("D4", "Carol", "WRONG_OUTCOME"),
                             ("D5", "Dave", "WRONG_OUTCOME"), ("D6", "Carol", "WRONG_OUTCOME"), ("D7", "Carol", "WRONG_OUTCOME"),
                             ("D8", "Dave", "WRONG_OUTCOME"), ("N1", "Carol", "WRONG_OUTCOME"), ("X2", "Dave", "WRONG_OUTCOME")):  # fmt: skip
        dis[tag] = ok(dispute(tag, who, ground), 201)
        assert market_status(tag) == "DISPUTED", tag
    # reviewer step: named reviewer, 72 h from the opening, an own-eligibility flag only
    for tag, reviewer in (
        ("D1", "Jack"),
        ("D2", "Jack"),
        ("D3", "Jack"),
        ("D4", "Hank"),
        ("D5", "Hank"),
        ("D6", "Hank"),
        ("X2", "Jack"),
    ):
        d = dview(reviewer, tag)
        assert (d["status"], d["decider"]["step"], d["decider"]["i_am_eligible"]) == ("OPEN", "NAMED_REVIEWER", True), (
            tag,
            d["decider"],
        )
        assert ts(d["decider"]["step_deadline"]) - ts(d["opened_at"]) == REVIEWER_WINDOW and not d.get("vote_ends_at")
        mk[tag]["reviewer_deadline"] = ts(d["decider"]["step_deadline"])
    # D7: no named reviewer and fewer than two eligible members: the dispute has no decider and is voided (M16)
    # D8 / N1: no named reviewer: straight to the vote (D107); the window is 48 h from the opening
    for tag in ("D8", "N1"):
        d = dis[tag]
        assert d["status"] == "VOTING" and d["decider"]["step"] == "VOTE" and d["decider"]["reviewer"] is None, (tag, d)
        assert ts(d["vote_ends_at"]) - ts(d["opened_at"]) == VOTE_WINDOW and not d.get("decision"), (tag, d)
        mk[tag]["vote_ends"] = ts(d["vote_ends_at"])
    wait(lambda: market_status("D7") == "SETTLED", 90, "D7 voided (no eligible voters)")
    void_settled("D7", "NO_ELIGIBLE_REVIEWER")
    assert ok(carol.get(f"/api/v1/markets/{mk['D7']['id']}/dispute"))["status"] == "DECIDED"
    ev["no_eligible_voters"] = {"market": "D7", "void_cause": "NO_ELIGIBLE_REVIEWER", "eligible_members": 1}

    # --- 7d. the named reviewer decides (M14): CONFIRM, CHANGE, INVALID, with refusals ----------------------------------
    tasks_jack = {(t["kind"], t["ref"]["id"]) for t in w.pages(jack, "/api/v1/users/me/tasks")}
    for tag in ("D1", "D2", "D3"):
        assert ("DECIDE_DISPUTE", mk[tag]["id"]) in tasks_jack, tag
    kinds_jack = [n["kind"] for n in w.pages(jack, "/api/v1/users/me/notifications")]
    assert kinds_jack.count("DISPUTE_NEEDS_DECIDER") >= 3
    dec = lambda tag, who, body, **kw: people[who].post(f"/api/v1/markets/{mk[tag]['id']}/dispute/decision", body, **kw)  # noqa: E731
    d_body = {"decision": "CONFIRM", "reason": "Confirmed."}
    problem(dec("D1", "Gina", d_body), 403, "NOT_ELIGIBLE")  # only the named reviewer decides
    problem(dec("D1", "Hank", d_body), 403, "NOT_ELIGIBLE")  # a reviewer of another market is nobody here
    problem(dec("D1", "Carol", d_body), 403, "NOT_ELIGIBLE")
    refusal = problem(
        dec("D6", "Hank", d_body), 400, "VALIDATION_FAILED"
    )  # CONFIRM of an INVALID proposal (S0 defect fix)
    assert refusal.body["errors"][0]["pointer"] == "/decision" and refusal.body["errors"][0]["code"] == "NOT_ALLOWED"
    problem(
        dec("D2", "Jack", {"decision": "CHANGE", "reason": "x", "outcome": "YES"}), 400, "VALIDATION_FAILED"
    )  # CHANGE to the proposed outcome
    key_dec = str(uuid.uuid4())
    d1_body = {"decision": "CONFIRM", "reason": f"Confirmed. {ch_text('mdecision-D1')}"}
    done = ok(dec("D1", "Jack", d1_body, key=key_dec))
    assert done["status"] == "SETTLED"
    rep = dec("D1", "Jack", d1_body, key=key_dec)
    assert rep.status == 200 and rep.headers.get("idempotent-replayed") == "true"
    mk_settled(
        "D1",
        kind="WINNER",
        outcome="YES",
        void_cause=None,
        payouts=pool_payouts(mk["D1"]["stakes"], "YES"),
        reason="WINNER",
    )
    done = ok(dec("D2", "Jack", {"decision": "CHANGE", "outcome": "NO", "reason": "The notes say no."}))
    assert done["status"] == "SETTLED" and done["settlement_summary"]["outcome"] == "NO"
    mk_settled(
        "D2",
        kind="WINNER",
        outcome="NO",
        void_cause=None,
        payouts=pool_payouts(mk["D2"]["stakes"], "NO"),
        reason="WINNER",
    )
    done = ok(dec("D3", "Jack", {"decision": "INVALID", "reason": "The question is ambiguous."}))
    mk_settled("D3", kind="EVENT_VOID", outcome="INVALID", void_cause=None, payouts=refunds("D3"), reason="INVALID")
    problem(dec("D2", "Jack", d_body), 409, "INVALID_STATE")  # a second decision

    # --- 7e. moderation of disputed and proposed markets (M8): directly and through a report -----------------------------
    staff_up(mdb)
    ok(mdb.post(f"/api/v1/staff/markets/{mk['X2']['id']}/removal", {"reason": "Defamatory question."}))
    void_settled("X2", "MODERATION_REMOVED")
    assert (
        mview(carol, "X2")["removed"] is True and dview("Dave", "X2").get("claims", [{"reason": ""}])[0]["reason"] == ""
    )
    removed_text_absent("X2", "case X2")
    rp_n2 = report("Dave", cid, "MARKET", mk["N2"]["id"], "PERSONAL_DATA")
    staff_up(opb)
    ok(
        opb.post(
            f"/api/v1/staff/reports/{rp_n2['report_id']}/decision",
            {"action": "MARK_ACTIONED", "reason": "Personal data."},
        )
    )
    void_settled("N2", "MODERATION_REMOVED")
    assert mview(carol, "N2")["removed"] is True
    removed_text_absent("N2", "case N2")
    notices = [
        n["params"]
        for n in w.pages(people["Frank"], "/api/v1/users/me/notifications")
        if n["kind"] == "CONTENT_REMOVED"
    ]
    assert Counter(n["category"] for n in notices) == {"OTHER": 2, "PERSONAL_DATA": 1}, notices  # X2, comment c3, N2
    assert all(set(n) == {"category"} for n in notices)  # the category only

    # --- 7f. the vote of D8 (V1): eligibility from own facts, secrecy until the close ---------------------------------
    for who, want in (
        ("Owner", True),
        ("Gina", True),
        ("Jack", True),
        ("Hank", True),
        ("Frank", True),
        ("Carol", False),
        ("Bob", False),
        ("Dave", False),
        ("Erin", False),
    ):
        assert dview(who, "D8")["decider"]["i_am_eligible"] is want, who
    tasks_owner = {(t["kind"], t["ref"]["id"]) for t in w.pages(owner, "/api/v1/users/me/tasks")}
    assert ("VOTE", mk["D8"]["id"]) in tasks_owner
    assert not {("VOTE", mk["D8"]["id"])} & {
        (t["kind"], t["ref"]["id"]) for t in w.pages(carol, "/api/v1/users/me/tasks")
    }
    assert "VOTE_OPENED" in [n["kind"] for n in w.pages(owner, "/api/v1/users/me/notifications")]

    def vote(who: str, tag: str, v: str, **kw: Any) -> Resp:
        return people[who].post(f"/api/v1/markets/{mk[tag]['id']}/dispute/votes", {"vote": v}, **kw)

    refusals_v = [
        vote(n, "D8", "YES") for n in ("Carol", "Bob", "Dave", "Erin")
    ]  # position, resolver, claimant, position
    for r in refusals_v:
        problem(r, 403, "NOT_ELIGIBLE")
    assert (
        len({json.dumps(norm(r)[1], sort_keys=True) for r in refusals_v}) == 1
    )  # one body: only the caller's own reason
    problem(ivy.post(f"/api/v1/markets/{mk['D8']['id']}/dispute/votes", {"vote": "YES"}), 404, "NOT_FOUND")
    problem(vote("Jack", "D4", "YES"), 409, "INVALID_STATE")  # no vote is open on D4 (the reviewer step)
    problem(vote("Owner", "D8", "MAYBE"), 400, "VALIDATION_FAILED")
    key_vote = str(uuid.uuid4())
    d8_votes = (("Owner", "INVALID"), ("Gina", "INVALID"), ("Jack", "INVALID"), ("Hank", "NO"), ("Frank", "NO"))
    for who, v in d8_votes:
        rec = ok(vote(who, "D8", v, key=key_vote if who == "Owner" else True), 201)
        assert rec["my_vote"] == v and rec["market_id"] == mk["D8"]["id"]
    problem(vote("Owner", "D8", "YES"), 409, "ALREADY_VOTED")  # a vote is final
    rv = vote("Owner", "D8", "INVALID", key=key_vote)
    assert rv.status == 201 and rv.headers.get("idempotent-replayed") == "true"
    d_owner, d_carol = dview("Owner", "D8"), dview("Carol", "D8")
    assert d_owner["my_vote"] == "INVALID" and d_carol["my_vote"] is None
    for dd in (d_owner, d_carol):  # votes are secret until the close: neither a list nor a tally
        assert dd["status"] == "VOTING" and not dd.get("votes") and not dd.get("vote_tally") and dd["decision"] is None
    problem(
        jack.post(f"/api/v1/markets/{mk['D8']['id']}/dispute/decision", {"decision": "INVALID", "reason": "x"}),
        409,
        "INVALID_STATE",
    )  # the vote decides
    mk["D8"]["votes"] = list(d8_votes)
    # D9, the last dispute opened: its reviewer deadline is the latest, the race of phase five happens there
    dis["D9"] = ok(dispute("D9", "Dave"), 201)
    mk["D9"]["reviewer_deadline"] = ts(dis["D9"]["decider"]["step_deadline"])
    for tag in ("D4", "D5", "D6", "D9"):
        assert market_status(tag) == "DISPUTED" and mk[tag]["reviewer_deadline"] <= mk["D9"]["reviewer_deadline"], tag
    w.snapshot("7 t1: proposals, disputes, reviewer decisions, moderation, D8 vote")

    # ============ 8. phase four: undisputed proposals settle by silence (M12); the worker was killed first ==========
    pending_m12 = ("P1", "P2", "P5", "O1", "E1", "N3")
    last_window = max(mk[t]["proposed"][1] for t in pending_m12 if "proposed" in mk[t]) + DISPUTE_WINDOW
    w.kill_worker()  # SIGKILL: no clean shutdown
    w.advance(
        ((last_window + timedelta(minutes=3)) - w.now()).total_seconds(),
        "t2: every undisputed window has ended (worker down)",
    )
    states = {t: w.market_status(mk[t]["id"]) for t in pending_m12}
    assert set(states.values()) == {"PROPOSED"}, f"nothing moves without a worker: {states}"
    assert all(len(posted("M", t)) == len(mk[t]["stakes"]) for t in pending_m12)  # only the stakes are posted
    for tag in ("D4", "D5", "D6", "D9"):
        assert market_status(tag) == "DISPUTED"
    w.start_worker()  # the start-up pass settles whatever is due
    w.live_all()
    for tag in pending_m12:
        wait(lambda tag=tag: market_status(tag) == "SETTLED", 120, f"{tag} SETTLED by silence")
    assert (
        market_status("D8") == "DISPUTED" and dview("Carol", "D8")["status"] == "VOTING"
    )  # the vote never closes early
    mk_settled(
        "P1",
        kind="WINNER",
        outcome="YES",
        void_cause=None,
        payouts=pool_payouts(mk["P1"]["stakes"], "YES"),
        reason="WINNER",
    )
    mk_settled(
        "P2",
        kind="WINNER",
        outcome="NO",
        void_cause=None,
        payouts=pool_payouts(mk["P2"]["stakes"], "NO"),
        reason="WINNER",
    )
    mk_settled("P5", kind="EVENT_VOID", outcome="INVALID", void_cause=None, payouts=refunds("P5"), reason="INVALID")
    mk_settled(
        "O1", kind="ONE_SIDED_REFUND", outcome="YES", void_cause=None, payouts=refunds("O1"), reason="NO_LOSING_STAKE"
    )
    eligible = [
        (who, side, stake)
        for who, side, stake in mk["E1"]["stakes"]
        if mk["E1"]["preds"][[p["who"] for p in mk["E1"]["preds"]].index(who)]["at"] < e1_event_time
    ]
    late_stake = {who: stake for who, _s, stake in mk["E1"]["stakes"] if (who, _s, stake) not in eligible}
    assert eligible == mk["E1"]["stakes"][:2] and set(late_stake) == {
        "Dave",
        "Hank",
    }  # the bound is exclusive: t ≥ event time is late
    e1_pay = {**{who: 0 for who, _, _ in mk["E1"]["stakes"]}, **pool_payouts(eligible, "YES")}
    for who, stake in late_stake.items():
        e1_pay[who] += stake
    mk_settled("E1", kind="WINNER", outcome="YES", void_cause=None, payouts=e1_pay, reason="WINNER", late=late_stake)
    assert e1_pay == {"Bob": 7 * y, "Carol": 0, "Dave": 5 * y, "Hank": 2_000_001}  # by hand: the pool 7 YAP to Bob
    s_e1 = ok(owner.get(f"/api/v1/markets/{mk['E1']['id']}/settlement"))
    assert ts(s_e1["summary"]["event_time"]) == e1_event_time
    mk_settled(
        "N3",
        kind="WINNER",
        outcome="YES",
        void_cause=None,
        payouts=pool_payouts(mk["N3"]["stakes"], "YES"),
        reason="WINNER",
    )
    w.worker_passes(4)  # the worker keeps running: a repeated pass is a no-op
    for tag in pending_m12:
        assert len([k for k in posted("M", tag) if k in ("REFUND", "SETTLEMENT")]) == 1, tag
    ev["worker_restart_m12"] = {
        "killed_with": "SIGKILL",
        "due_markets": list(pending_m12),
        "worker_runs": w.worker_runs,
        "settled_once": True,
    }
    w.snapshot("8 t2: silence settlements after a worker restart")

    # N1 (names hidden): the vote of the electorate; participants, subject and resolver are no voters
    for who, want in (
        ("Owner", True),
        ("Gina", True),
        ("Jack", True),
        ("Carol", False),
        ("Dave", False),
        ("Frank", False),
        ("Hank", False),
        ("Erin", False),
        ("Bob", False),
    ):
        assert dview(who, "N1")["decider"]["i_am_eligible"] is want, ("N1", who)
    n1_votes = (("Owner", "NO"), ("Gina", "YES"), ("Jack", "YES"))
    for who, v in n1_votes:
        ok(vote(who, "N1", v), 201)
    problem(vote("Erin", "N1", "YES"), 403, "NOT_ELIGIBLE")  # the subject
    nh_view = dview("Owner", "N1")
    assert nh_view["visibility"] == "NAMES_HIDDEN" and not nh_view.get("vote_tally") and nh_view["my_vote"] == "NO"

    # ============ 9. phase five: reviewer silence (M14a), fallback proposal (M9b), a decision racing the deadline ===
    assert market_status("D4") == "DISPUTED" and dview("Hank", "D4")["decider"]["step"] == "NAMED_REVIEWER"
    race_at = mk["D9"]["reviewer_deadline"]
    w.advance_to(
        race_at - timedelta(seconds=6),
        "t3: five seconds before D9's reviewer deadline (every earlier reviewer is late)",
    )
    t3 = w.now()
    for tag in ("D4", "D5", "D6"):
        wait(lambda tag=tag: dview("Carol", tag)["status"] == "VOTING", 90, f"{tag} vote opened (M14a)")
        d = dview("Carol", tag)
        assert d["decider"]["step"] == "VOTE" and d["decider"]["i_am_eligible"] is False, (tag, d["decider"])
        opened_at = ts(d["vote_ends_at"]) - VOTE_WINDOW
        assert mk[tag]["reviewer_deadline"] <= opened_at <= t3 + timedelta(seconds=30), (
            tag,
            opened_at,
        )  # the recorded application time
        mk[tag]["vote_ends"] = ts(d["vote_ends_at"])
    problem(
        people["Hank"].post(
            f"/api/v1/markets/{mk['D4']['id']}/dispute/decision", {"decision": "CONFIRM", "reason": "Late."}
        ),
        409,
        "INVALID_STATE",
    )  # the reviewer is late: the vote decides
    # the fallback proposal: own facts only (an owner with a position is refused; an admin without one proposes)
    problem(
        owner.post(f"/api/v1/markets/{mk['P3']['id']}/resolution", {"outcome": "YES", "evidence": ev_in}),
        403,
        "NOT_ELIGIBLE",
    )
    fb_tasks = {(t["kind"], t["ref"]["id"]) for t in w.pages(gina, "/api/v1/users/me/tasks")}
    assert ("FALLBACK_RESOLVE_MARKET", mk["P3"]["id"]) in fb_tasks and (
        "FALLBACK_RESOLVE_MARKET",
        mk["P4a"]["id"],
    ) in fb_tasks
    fb_owner = {(t["kind"], t["ref"]["id"]) for t in w.pages(owner, "/api/v1/users/me/tasks")}
    assert ("FALLBACK_RESOLVE_MARKET", mk["P3"]["id"]) not in fb_owner and (
        "FALLBACK_RESOLVE_MARKET",
        mk["P4a"]["id"],
    ) in fb_owner
    fb = res_ok(
        gina.post(
            f"/api/v1/markets/{mk['P3']['id']}/resolution",
            {"outcome": "YES", "evidence": evidence("Checked P3 as the fallback.")},
        )
    )
    assert (
        fb["resolution"]["proposer_role"] == "FALLBACK_ADMIN"
        and fb["resolution"]["proposed_by"]["member_id"] == member_ids["Gina"]
    )
    p3_proposed = ts(fb["resolution"]["proposed_at"])
    problem(
        people["Hank"].post(f"/api/v1/markets/{mk['P3']['id']}/resolution", {"outcome": "NO", "evidence": ev_in}),
        409,
        "INVALID_STATE",
    )  # one proposal only
    # votes: D4 majority YES against the proposed NO; D5 a tie; D6 nobody votes
    problem(vote("Jack", "D4", "YES"), 403, "NOT_ELIGIBLE")  # a zero-stake forecast is a position
    d4_votes = (("Owner", "YES"), ("Gina", "YES"), ("Hank", "NO"))  # the silent reviewer may vote
    d5_votes = (("Owner", "YES"), ("Gina", "NO"))
    for tag, votes_ in (("D4", d4_votes), ("D5", d5_votes)):
        for who, v in votes_:
            ok(vote(who, tag, v), 201)
        mk[tag]["votes"] = list(votes_)
    assert {"VOTE_OPENED"} <= {n["kind"] for n in w.pages(people["Hank"], "/api/v1/users/me/notifications")}
    # D8 and N1 closed at their own 48 h (the vote never closes early, and an un-frozen tally settles at once)
    for tag in ("D8", "N1"):
        wait(lambda tag=tag: market_status(tag) == "SETTLED", 120, f"{tag} tallied (M15)")
    d8 = dview("Carol", "D8")
    assert (
        d8["status"] == "DECIDED"
        and d8["decision"]["decided_by_kind"] == "VOTE"
        and d8["decision"]["decision"] == "INVALID"
    )
    assert sorted((x["voter"]["display_name"], x["vote"]) for x in d8["votes"]) == sorted(
        (DISPLAY[n], v) for n, v in d8_votes
    )  # an Open market lists the votes
    mk_settled("D8", kind="EVENT_VOID", outcome="INVALID", void_cause=None, payouts=refunds("D8"), reason="INVALID")
    n1 = dview("Owner", "N1")
    assert (
        n1["decision"]["decided_by_kind"] == "VOTE"
        and n1["decision"]["decision"] == "CHANGE"
        and n1["decision"]["outcome"] == "YES"
    )
    assert n1["vote_tally"] == {"YES": 2, "NO": 1, "INVALID": 0} and not n1.get(
        "votes"
    )  # a names-hidden market: the tally only
    mk_settled(
        "N1",
        kind="WINNER",
        outcome="YES",
        void_cause=None,
        payouts=pool_payouts(mk["N1"]["stakes"], "YES"),
        reason="WINNER",
    )
    mk["D8"]["votes_by"] = list(d8_votes)
    mk["N1"]["votes"] = list(n1_votes)

    # the H13 deadlines of phase two have passed (H3, H5: refusal/disagreement + 48 h; H4: assignment + 72 h): void, once
    for tag in ("H3", "H4", "H5"):
        wait(lambda tag=tag: ch_status(tag) == "SETTLED", 120, f"{tag} voided (H15)")
        assert ch[tag]["void_at"] <= w.now(), tag
    for tag, deciding in (
        ("H3", "CHALLENGE_DISPUTED"),
        ("H5", "CHALLENGE_DISPUTED"),
        ("H4", "CHALLENGE_DECIDER_ASSIGNED"),
    ):
        m_ = ch[tag]
        ch_settled(
            tag, kind="EVENT_VOID", outcome="CANCELLED", payouts=(m_["A"], m_["f"]), decided_by="NONE", decision=None,
            void_cause="CHALLENGE_NO_AGREEMENT", deciding=deciding,
        )  # fmt: skip
    assert (
        ok(people["Hank"].get(f"/api/v1/challenges/{ch['H3']['id']}"))["dispute"]["decision"] is None
    )  # no verdict row after H15

    # the decision racing M14a at the reviewer's deadline of D9: the market lock serialises them (contracts §3.8)
    start = time.monotonic()
    deadline_in = (race_at - w.now()).total_seconds()
    results: list[Resp] = []

    def attacker(offset: float) -> Callable[[], Resp]:
        def fire() -> Resp:
            time.sleep(max(0.0, start + deadline_in + offset - time.monotonic()))
            r = jack.post(
                f"/api/v1/markets/{mk['D9']['id']}/dispute/decision", {"decision": "CONFIRM", "reason": "A close call."}
            )
            results.append(r)
            return r

        return fire

    with ThreadPoolExecutor(4) as pool:
        for f in [pool.submit(attacker(o)) for o in (-0.15, -0.05, 0.05, 0.15)]:
            f.result()
    accepted = [r for r in results if r.status == 200]
    assert len(results) == 4 and len(accepted) <= 1, [(r.status, r.code) for r in results]
    assert {r.code for r in results if r.status != 200} <= {"DISPUTE_WINDOW_CLOSED", "INVALID_STATE"}, [
        (r.status, r.code) for r in results
    ]
    if accepted:  # the decision landed first
        mk_settled(
            "D9",
            kind="WINNER",
            outcome="YES",
            void_cause=None,
            payouts=pool_payouts(mk["D9"]["stakes"], "YES"),
            reason="WINNER",
        )
        d9_path = "reviewer"
    else:  # M14a won: the vote opened, the late decision is refused
        wait(lambda: dview("Carol", "D9")["status"] == "VOTING", 90, "D9 vote opened")
        mk["D9"]["vote_ends"] = ts(dview("Carol", "D9")["vote_ends_at"])
        d9_path = "vote"
    assert int(w.one("SELECT count(*) FROM settlement WHERE market_id = %s", uuid.UUID(mk["D9"]["id"]))) == (
        1 if accepted else 0
    )
    ev["race_at_deadline"] = {
        "market": "D9",
        "attempts": 4,
        "accepted_decisions": len(accepted),
        "refusal_codes": sorted({str(r.code) for r in results if r.status != 200}),
        "winner": d9_path,
    }
    w.snapshot("9 t3: M14a, fallback proposal, N1/D8 tallies, the race on D9")

    # P3: the fallback proposal settles by silence; no one touched it, the worker does it once
    w.advance_to(p3_proposed + DISPUTE_WINDOW + timedelta(minutes=3), "t3b: the fallback proposal's window ended")
    wait(lambda: market_status("P3") == "SETTLED", 120, "P3 SETTLED by silence")
    mk_settled(
        "P3",
        kind="WINNER",
        outcome="YES",
        void_cause=None,
        payouts=pool_payouts(mk["P3"]["stakes"], "YES"),
        reason="WINNER",
    )
    assert ok(owner.get(f"/api/v1/markets/{mk['P3']['id']}"))["resolution"]["proposer_role"] == "FALLBACK_ADMIN"

    # ============ 10. the financial freeze: due tallies and a void wait, settling actions are refused ===============
    freeze_a = w.admin(
        "raise-freeze", "--flag", "settlement_frozen", "--operator", operator_id,
        "--reason", "operator pause during the M1.8 tally and void acceptance",
    )  # fmt: skip
    vote_markets = [t for t in ("D4", "D5", "D6", "D9") if market_status(t) == "DISPUTED" and "vote_ends" in mk[t]]
    assert {"D4", "D5", "D6"} <= set(vote_markets)
    w.advance_to(
        max(mk[t]["vote_ends"] for t in vote_markets) + timedelta(minutes=3), "t4: every vote window ended (frozen)"
    )
    frozen_amounts = {t: mk_escrow(t) for t in (*vote_markets, "P4a")}
    w.worker_passes(6)  # a live worker: the tallies wait
    for tag in vote_markets:
        assert market_status(tag) == "DISPUTED" and mk_escrow(tag) == frozen_amounts[tag], tag
        assert int(w.one("SELECT count(*) FROM settlement WHERE market_id = %s", uuid.UUID(mk[tag]["id"]))) == 0, tag
        assert dview("Carol", tag)["decision"] is None and dview("Carol", tag)["status"] == "VOTING"  # visible wait
    late_vote = vote("Owner", "D6", "YES")
    assert late_vote.status == 409 and late_vote.code in ("DISPUTE_WINDOW_CLOSED", "INVALID_STATE"), (
        late_vote.status,
        late_vote.code,
    )
    staff_up(mdb)
    problem(
        mdb.post(f"/api/v1/staff/markets/{mk['D6']['id']}/removal", {"reason": "Removal during a freeze."}),
        503,
        "SETTLEMENT_FROZEN",
    )  # M8 refused
    problem(
        gina.post(f"/api/v1/markets/{mk['P4a']['id']}/cancellation", {"reason": "Cancel during a freeze."}),
        503,
        "SETTLEMENT_FROZEN",
    )  # M7 refused
    assert (
        market_status("D6") == "DISPUTED" and market_status("P4a") == "CLOSED" and not mview(owner, "D6").get("removed")
    )
    w.advance_to(
        close_main + VOID_AFTER + timedelta(minutes=2),
        "t5: past void_at = resolve_by + 144 h with settlement_frozen on",
    )
    w.worker_passes(6)
    assert (
        market_status("P4a") == "CLOSED" and mk_escrow("P4a") == frozen_amounts["P4a"]
    )  # M10 waits, visibly: no actions left
    late_proposal = problem(
        jack.post(f"/api/v1/markets/{mk['P4a']['id']}/resolution", {"outcome": "YES", "evidence": ev_in}),
        409,
        "INVALID_STATE",
    )  # M10 wins at the instant, also while the void waits
    assert late_proposal.status == 409 and "PROPOSE" not in mview(jack, "P4a")["actions"]
    assert int(w.one("SELECT count(*) FROM resolution WHERE market_id = %s", uuid.UUID(mk["P4a"]["id"]))) == 0
    pass_freeze = w.pass_now("before lifting settlement_frozen (tallies and a void waiting)")
    lift_a = w.admin(
        "lift-freeze", "--flag", "settlement_frozen", "--operator", operator_id,
        "--reason", "pause over: reconciliation passed",
    )  # fmt: skip
    for tag in (*vote_markets, "P4a"):
        wait(lambda tag=tag: market_status(tag) == "SETTLED", 120, f"{tag} SETTLED after the lift")
    mk_settled(
        "D4",
        kind="WINNER",
        outcome="YES",
        void_cause=None,
        payouts=pool_payouts(mk["D4"]["stakes"], "YES"),
        reason="WINNER",
    )
    mk_settled("D5", kind="EVENT_VOID", outcome="INVALID", void_cause=None, payouts=refunds("D5"), reason="INVALID")
    mk_settled("D6", kind="EVENT_VOID", outcome="INVALID", void_cause=None, payouts=refunds("D6"), reason="INVALID")
    if "D9" in vote_markets:
        mk_settled("D9", kind="EVENT_VOID", outcome="INVALID", void_cause=None, payouts=refunds("D9"), reason="INVALID")
    void_settled("P4a", "RESOLVER_UNAVAILABLE")
    d4 = dview("Carol", "D4")
    assert d4["decision"]["decided_by_kind"] == "VOTE" and d4["decision"]["decision"] == "CHANGE"
    assert sorted((x["voter"]["display_name"], x["vote"]) for x in d4["votes"]) == sorted(
        (DISPLAY[n], v) for n, v in d4_votes
    )
    d5, d6 = dview("Carol", "D5"), dview("Carol", "D6")
    assert (
        d5["decision"]["decision"] == d6["decision"]["decision"] == "INVALID" and d6.get("votes", []) == []
    )  # tie; no votes
    ev["settlement_frozen"] = {
        "raised": freeze_a, "lifted": lift_a, "reserve_pass_before_lift": pass_freeze,
        "waited_unchanged": sorted((*vote_markets, "P4a")),
        "refused": ["M8 removal 503", "M7 admin cancel 503", "late vote after vote_ends_at", "proposal at void_at INVALID_STATE"],
    }  # fmt: skip
    w.snapshot("10 freeze: tallies (M15) and a void (M10) waited and settled identically")

    # ============ 11. the void replayed in ONE pass after a worker outage (OPEN -> CLOSED -> M10) ====================
    w.live_all()
    p4b_close = w.now() + timedelta(minutes=20)
    new_market(
        "P4b", "Jack", [("Bob", "YES", 2 * y), ("Carol", "NO", 3 * y), ("Dave", "YES", 1_000_001)], close=p4b_close
    )
    w.kill_worker()
    w.advance(
        ((p4b_close + VOID_AFTER + timedelta(minutes=10)) - w.now()).total_seconds(),
        "t6: worker down from before close_at to after void_at",
    )
    assert market_status("P4b") == "OPEN" and len(posted("M", "P4b")) == 3
    w.start_worker()
    w.live_all()
    wait(lambda: market_status("P4b") == "SETTLED", 120, "P4b replayed OPEN -> CLOSED -> void in one pass")
    void_settled("P4b", "RESOLVER_UNAVAILABLE")
    types_ = [
        (e["entry"]["type"], e["entry"]["index"]) for e in log_entries() if mk["P4b"]["id"] in json.dumps(e["payload"])
    ]
    assert [t for t, _ in types_] == [
        "MARKET_OPENED",
        "PREDICTION_ACCEPTED",
        "PREDICTION_ACCEPTED",
        "PREDICTION_ACCEPTED",
        "MARKET_CLOSED",
        "MARKET_SETTLED",
    ], types_
    assert refunds("P4b") == {"Bob": 2 * y, "Carol": 3 * y, "Dave": 1_000_001}  # identical to the frozen twin P4a
    ev["worker_outage_replay"] = {
        "market": "P4b",
        "path": "OPEN -> CLOSED -> M10 in one pass",
        "worker_runs": w.worker_runs,
    }
    w.snapshot("11 void replay after an outage")

    # ============ 12. the identity reveal (D116, contracts §7.7): operator, step-up, case ==========================
    rp_n3 = report(
        "Dave", cid, "MARKET", mk["N3"]["id"], "PERSONAL_DATA"
    )  # the case: an open report on a live names-hidden market
    n3_pmid = w.one(
        "SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s",
        uuid.UUID(mk["N3"]["id"]),
        uuid.UUID(carol.user_id),
    )
    reveal_body = {
        "market_id": mk["N3"]["id"], "pseudonym": int(n3_pmid), "report_id": rp_n3["report_id"], "ground": "G2",
        "justification": "A report on a names-hidden market alleges personal data; the account must be identified.",
    }  # fmt: skip
    reveal_url = "/api/v1/staff/identity-reveals"
    for who in (carol, ivy, mdb):  # members, non-members and the moderator never see the operation
        assert who.post(reveal_url, reveal_body).status == 404
    anon = w.browser("Anon2")
    assert (
        anon.post(reveal_url, reveal_body, key=True).status == 404
    )  # staff routes are hidden from everyone without a staff session
    w.advance(6 * MIN, "SEC-ST3: the operator's authentication is older than 5 minutes")
    problem(opb.post(reveal_url, reveal_body), 403, "STEP_UP_REQUIRED")  # no step-up: refused, nothing revealed
    w.live_all()
    staff_up(opb)
    problem(opb.post(reveal_url, {**reveal_body, "justification": "too short"}), 400, "VALIDATION_FAILED")
    problem(opb.post(reveal_url, {**reveal_body, "ground": "G9"}), 400, "VALIDATION_FAILED")
    bad_case = opb.post(reveal_url, {**reveal_body, "report_id": str(uuid.uuid4())})
    assert bad_case.status in (400, 404), (bad_case.status, bad_case.body)  # no case: disabled
    reveal_key = str(uuid.uuid4())
    revealed = ok(opb.post(reveal_url, reveal_body, key=reveal_key), 201)
    assert (revealed["display_name"], revealed["email"]) == (DISPLAY["Carol"], carol.email) and revealed[
        "user_id"
    ] == carol.user_id
    reveal_ref = {k: v for k, v in revealed.items() if k not in ("display_name", "email", "user_id")}
    assert revealed["user_notified"] is True and "IDENTITY_REVEALED" in [
        n["kind"] for n in w.pages(carol, "/api/v1/users/me/notifications")
    ]
    stored = w.q("SELECT response_body::text FROM idempotency_record WHERE key = %s", uuid.UUID(reveal_key))
    assert (
        len(stored) == 1
        and DISPLAY["Carol"] not in stored[0][0]
        and carol.email not in stored[0][0]
        and carol.user_id not in stored[0][0]
    )  # a reference only
    replay = opb.post(reveal_url, reveal_body, key=reveal_key)
    assert replay.status in (200, 201) and replay.headers.get("idempotent-replayed") == "true"
    assert not {"display_name", "email", "user_id"} & set(replay.data), "no identity in an idempotent replay"
    assert replay.data["reveal_id"] == revealed["reveal_id"]
    audit = w.pages(opb, "/api/v1/staff/audit-events", limit=100)
    reveals = [e for e in audit if "REVEAL" in e["action"]]
    assert (
        len(reveals) == 1 and DISPLAY["Carol"] not in json.dumps(audit) and carol.email not in json.dumps(audit)
    )  # the audit has no identity
    assert "uuid" not in str(reveal_ref) and DISPLAY["Carol"] not in json.dumps(w.requests[-5:], default=str)
    ev["identity_reveal"] = {
        "operator_only": True,
        "step_up_required": True,
        "case_required": True,
        "audit_events": len(reveals),
        "idempotency_record_has_identity": False,
    }

    # ============ 13. unauthorized access: uniform 404 / 403 / 401 per contract ====================================
    ghost = str(uuid.uuid4())
    mid_, chid_ = mk["P1"]["id"], ch["H1"]["id"]
    member_routes = (
        ("POST", "/api/v1/markets/{}/resolution", {"outcome": "YES", "evidence": ev_in}),
        ("POST", "/api/v1/markets/{}/disputes", {"ground": "OTHER", "reason": "x"}),
        ("GET", "/api/v1/markets/{}/dispute", None),
        ("POST", "/api/v1/markets/{}/dispute/decision", {"decision": "CONFIRM", "reason": "x"}),
        ("POST", "/api/v1/markets/{}/dispute/votes", {"vote": "YES"}),
        ("POST", "/api/v1/markets/{}/cancellation", {"reason": "x"}),
        ("GET", "/api/v1/markets/{}/settlement", None),
    )
    for method, tpl, body in member_routes:  # a non-member: the byte-identical 404 for a real and a non-existing market
        real = ivy.request(method, tpl.format(mid_), body, key=True if method == "POST" else None)
        none = ivy.request(method, tpl.format(ghost), body, key=True if method == "POST" else None)
        assert real.status == none.status == 404 and norm(real) == norm(none), (method, tpl)
    for tpl, body in (
        ("/api/v1/challenges/{}/decider-nomination", {"nominee_member_id": ghost}),
        ("/api/v1/challenges/{}/arbitration-refusal", None),
        ("/api/v1/challenges/{}/decision", {"decision": "CONFIRM", "reason": "x"}),
    ):
        real, none = ivy.post(tpl.format(chid_), body), ivy.post(tpl.format(ghost), body)
        assert real.status == none.status == 404 and norm(real) == norm(none), tpl
    staff_routes = (
        ("POST", f"/api/v1/staff/markets/{mid_}/removal", {"reason": "x"}),
        ("POST", f"/api/v1/staff/challenges/{chid_}/removal", {"reason": "x"}),
        ("POST", f"/api/v1/staff/comments/{comment_ids['c4']}/removal", {"reason": "x"}),
        ("GET", "/api/v1/staff/reports", None),
        ("GET", f"/api/v1/staff/reports/{rp_n2['report_id']}", None),
        ("POST", f"/api/v1/staff/reports/{rp_n2['report_id']}/decision", {"action": "DISMISS", "reason": "x"}),
        ("POST", f"/api/v1/staff/communities/{cid}/closure", {"reason": "x"}),
        ("GET", f"/api/v1/staff/communities/{cid2}/closure", None),
        ("GET", "/api/v1/staff/audit-events", None),
    )
    for method, path, body in staff_routes:
        outcomes = {
            name: norm(b.request(method, path, body, key=True if method == "POST" else None))
            for name, b in (("member", carol), ("owner", owner), ("outsider", ivy))
        }
        assert {o[0] for o in outcomes.values()} == {404}, (path, {k: v[0] for k, v in outcomes.items()})
        assert len({json.dumps(o[1], sort_keys=True) for o in outcomes.values()}) == 1, (
            path
        )  # one 404 for every non-staff principal
        assert anon.request(method, path, body, key=True if method == "POST" else None).status == 404, path
    assert mdb.post(f"/api/v1/staff/communities/{cid}/closure", {"reason": "x"}).status == 404  # operator only
    staff_up(mdb)
    assert mdb.get("/api/v1/staff/audit-events", limit=10).status == 200  # a moderator reads the audit log
    ev["unauthorized_access"] = {
        "member_routes_non_member": "404 byte-identical (real == non-existing)",
        "staff_routes_non_staff": "404 for member, owner, outsider",
        "no_session": "404 (route hiding)",
        "moderator_on_operator_routes": 404,
    }

    # ============ 14. the leak crawl of every names-hidden market as every role (PRV, T-PRV-07) ====================
    nh_tags = [t for t, r in mk.items() if r["vis"] == "NAMES_HIDDEN"]
    items_main = log_entries()
    items_closing = log_entries(cid2, hank)
    log_of = {"main": items_main, "closing": items_closing}
    votes_of = {t: dict(mk[t].get("votes", [])) for t in nh_tags}
    crawled = 0
    markers_total = 0
    for tag in nh_tags:
        rec = mk[tag]
        mids_ = comms[rec["comm"]][1]
        public = {rec["resolver"], rec["subject"], rec.get("reviewer")}
        for staker, _side, _stake in rec["stakes"]:
            assert staker not in public
        stakers = {who for who, _, _ in rec["stakes"]}
        viewers: dict[str, Browser] = {n: people[n] for n in MEMBERS if n in comms[rec["comm"]][1]}
        viewers |= {"Ivy": ivy, "Operator": opb, "Moderator": mdb, "Anonymous": anon}
        marker_of: dict[str, dict[str, str]] = {}
        for staker in stakers:
            uid = uuid.UUID(people[staker].user_id)
            pm = w.q(
                "SELECT pmid::text, label FROM market_pseudonym WHERE market_id = %s AND user_id = %s",
                uuid.UUID(rec["id"]),
                uid,
            )
            cm = w.one(
                "SELECT cmid FROM membership_cmid WHERE community_id = %s AND user_id = %s", uuid.UUID(rec["cid"]), uid
            )
            stake_value = str(sum(st for who, _, st in rec["stakes"] if who == staker))
            marker_of[staker] = {
                "user_id": people[staker].user_id, "member_id": mids_[staker], "cmid": str(cm), "display_name": '"' + DISPLAY[staker] + '"',
                **({"pmid": pm[0][0]} if pm else {}), "stake": f'"{stake_value}"',
            }  # fmt: skip
            markers_total += len(marker_of[staker]) + (1 if pm else 0)
        paths = [
            f"/api/v1/markets/{rec['id']}", f"/api/v1/markets/{rec['id']}/predictions", f"/api/v1/markets/{rec['id']}/comments",
            f"/api/v1/markets/{rec['id']}/settlement", f"/api/v1/markets/{rec['id']}/inclusion-proofs",
            f"/api/v1/markets/{rec['id']}/quote?side=YES&stake=1000000", f"/api/v1/markets/{rec['id']}/dispute",
            f"/api/v1/markets/{rec['id']}/my-influence-declaration", f"/api/v1/communities/{rec['cid']}/markets",
            f"/api/v1/communities/{rec['cid']}/activity", f"/api/v1/communities/{rec['cid']}/log/entries",
            "/api/v1/users/me/predictions", "/api/v1/users/me/receipts", "/api/v1/users/me/tasks", "/api/v1/users/me/notifications",
        ]  # fmt: skip
        for name, viewer in viewers.items():
            for path in paths:
                r = viewer.request(
                    "GET",
                    path,
                    query={"limit": 100}
                    if path.endswith(
                        (
                            "/markets",
                            "/activity",
                            "/entries",
                            "predictions",
                            "receipts",
                            "tasks",
                            "notifications",
                            "comments",
                        )
                    )
                    else None,
                )
                crawled += 1
                text = r.raw.decode("utf-8", "replace") + json.dumps(r.headers)
                if rec["id"] not in path and r.status == 200:
                    # a community-wide or personal list legitimately names members through other items: look at the
                    # items about this market only
                    body_ = json.loads(r.raw)["data"]
                    text = (
                        json.dumps([x for x in body_ if rec["id"] in json.dumps(x)])
                        if isinstance(body_, list)
                        else text
                    )
                flat = text.replace(" ", "")
                if name in ("Ivy", "Operator", "Moderator") and (rec["cid"] in path or rec["id"] in path):
                    assert r.status == 404, (tag, name, path, r.status)  # staff and outsiders hold no membership
                if name == "Anonymous":
                    assert r.status in (401, 403), (tag, path, r.status)
                for staker, mk_ in marker_of.items():
                    if staker == name:
                        continue  # one's own data is one's own
                    for kind, value in mk_.items():
                        assert value not in flat, (tag, name, path, staker, kind)
        # votes: only the voter's own ballot is ever shown; the votes of others and their identities never are
        for voter, v in votes_of[tag].items():
            for name, viewer in viewers.items():
                if name in ("Anonymous", "Ivy", "Operator", "Moderator"):
                    continue
                dv = viewer.get(f"/api/v1/markets/{rec['id']}/dispute")
                if dv.status == 200:
                    my = dv.data.get("my_vote")
                    assert (
                        my is None
                        or (name == voter and my == v)
                        or (name in votes_of[tag] and my == votes_of[tag][name])
                    ), (tag, name)
                    assert not dv.data.get("votes"), (tag, name, "an names-hidden market never lists votes")
                crawled += 1
    # the community log: no entry about a names-hidden market names a participant (cmid), a pseudonym or a vote
    for tag in nh_tags:
        rec = mk[tag]
        about = [e for e in log_of[rec["comm"]] if rec["id"] in json.dumps(e["payload"])]
        blob = json.dumps(about)
        for staker, _s, _st in rec["stakes"]:
            cm = str(
                w.one(
                    "SELECT cmid FROM membership_cmid WHERE community_id = %s AND user_id = %s",
                    uuid.UUID(rec["cid"]),
                    uuid.UUID(people[staker].user_id),
                )
            )
            assert cm not in blob, (tag, staker)
        for voter in votes_of[tag]:
            cm = str(
                w.one(
                    "SELECT cmid FROM membership_cmid WHERE community_id = %s AND user_id = %s",
                    uuid.UUID(rec["cid"]),
                    uuid.UUID(people[voter].user_id),
                )
            )
            assert cm not in blob, (tag, voter, "a names-hidden vote names no voter")
        claimant_users = {"N1": {"Carol"}}.get(tag, set())  # a claimant is named by pseudonym only (contracts §7.1)
        for uid_, pm in w.q(
            "SELECT user_id::text, pmid::text FROM market_pseudonym WHERE market_id = %s", uuid.UUID(rec["id"])
        ):
            holders = [e["entry"]["type"] for e in about if pm in json.dumps(e["payload"])]
            if uid_ in {people[n].user_id for n in claimant_users}:
                assert set(holders) <= {"DISPUTE_OPENED", "DISPUTE_JOINED"} and holders, (tag, holders)
            else:
                assert not holders, (tag, "a non-claimant's pseudonym is in the log", holders)
    decided_n1 = next(
        e["payload"]
        for e in items_main
        if e["entry"]["type"] == "DISPUTE_DECIDED" and e["payload"]["market_id"] == mk["N1"]["id"]
    )
    assert (
        decided_n1["votes"] == []
        and decided_n1["tally"] == {"yes": "2", "no": "1", "invalid": "0"}
        and decided_n1["votes_root"]
    )
    ev["leak_crawl"] = {
        "names_hidden_markets": len(nh_tags),
        "viewer_roles": "every member, outsider, operator, moderator, anonymous",
        "requests": crawled,
        "markers": markers_total,
        "findings": 0,
    }

    # ============ 15. everything terminal; escrows empty; no duplicate settlement, refund or release ================
    assert w.q("SELECT id::text FROM market WHERE status NOT IN ('SETTLED','REJECTED')") == []
    assert (
        w.q(
            "SELECT id::text FROM challenge WHERE status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL')"
        )
        == []
    )
    assert (
        int(
            w.one(
                "SELECT count(*) FROM ledger_account WHERE kind IN ('MARKET_ESCROW','CHALLENGE_ESCROW') AND balance <> 0"
            )
        )
        == 0
    )
    assert (
        w.q("SELECT market_id FROM settlement WHERE market_id IS NOT NULL GROUP BY market_id HAVING count(*) > 1") == []
    )
    assert (
        w.q(
            "SELECT challenge_id FROM settlement WHERE challenge_id IS NOT NULL GROUP BY challenge_id HAVING count(*) > 1"
        )
        == []
    )
    assert (
        w.q(
            "SELECT market_id FROM posting WHERE market_id IS NOT NULL AND kind IN ('REFUND','SETTLEMENT') GROUP BY market_id HAVING count(*) > 1"
        )
        == []
    )
    assert (
        w.q(
            "SELECT challenge_id FROM posting WHERE challenge_id IS NOT NULL AND kind IN ('REFUND','SETTLEMENT') GROUP BY challenge_id HAVING count(*) > 1"
        )
        == []
    )
    assert {r[0] for r in w.q("SELECT id::text FROM market")} == {r["id"] for r in mk.values()}
    settled_markets = {t for t in mk if market_status(t) == "SETTLED"}
    assert settled_markets == set(mk_expect) == set(mk), set(mk) ^ set(mk_expect)
    assert (
        {r[0] for r in w.q("SELECT id::text FROM challenge WHERE status = 'SETTLED'")}
        == set(deciding_paths)
        == {ch[t]["id"] for t in ch_expect}
    )
    # every member's balance: the baseline plus the independent net of every market and challenge (all terminal)
    for name in STAKERS:
        assert avail(people[name]) == baseline[name] + nets[name], (
            name,
            avail(people[name]),
            baseline[name],
            nets[name],
        )
    ev["independent_nets_yip"] = dict(sorted(nets.items()))
    for t in mk:  # a void never moves a stake to another member (SEC-ST8): every payout line is the member's own stake
        if mk_expect[t]["void_cause"]:
            assert mk_expect[t]["payouts"] == refunds(t), t
    for t, e in ch_expect.items():  # the operator never picks a challenge winner (D115)
        if e["void_cause"] in ("MODERATION_REMOVED", "COMMUNITY_CLOSED"):
            m_ = ch[t]
            assert (
                e["outcome"] == "CANCELLED"
                and e["decided_by"] == "NONE"
                and e["payouts"] == ([m_["a"]] if m_["f"] is None else [m_["A"], m_["f"]])
            ), t
    w.snapshot("15 all items terminal")

    # ============ 16. receipts, VOTE receipts, the logs and every settlement commitment (libs/canonical) ============
    def verify_community(label: str, community: str, members: tuple[str, ...], observer: Browser) -> dict[str, Any]:
        items = log_entries(community, observer)
        latest = ok(observer.get(f"/api/v1/communities/{community}/log/heads/latest"))
        heads = [{k: latest[k] for k in ("record", "key_id", "signature")}]
        rec_in, kinds_seen, proofs = [], Counter(), []
        for name in members:
            b = people[name]
            for r in w.pages(b, "/api/v1/users/me/receipts", community_id=community):
                got = ok(b.get(f"/api/v1/receipts/{r['receipt_id']}"))
                kinds_seen[r["kind"]] += 1
                rec_in.append(
                    {
                        "envelope": {k: got[k] for k in ("record", "key_id", "signature")},
                        "item_id": got["record"]["item_id"],
                        "recipient": got["record"]["recipient"],
                    }
                )
                heads.append({k: got["head"][k] for k in ("record", "key_id", "signature")})
        for r_ in mk.values():
            if r_["cid"] == community and r_["vis"] == "NAMES_HIDDEN":
                for who in {x for x, _, _ in r_["stakes"]}:
                    for pr in w.pages(people[who], f"/api/v1/markets/{r_['id']}/inclusion-proofs"):
                        leaf = ok(people[who].get(f"/api/v1/receipts/{pr['receipt_id']}"))["record"]["leaf"]
                        proofs.append({"market_id": r_["id"], "record": pr["record"], "leaf": leaf})
        open_markets = [t for t, r_ in mk.items() if r_["cid"] == community and r_["vis"] == "OPEN"]
        rows_ = {
            str(i or c_): {"input_commitment": bytes(a).hex(), "output_commitment": bytes(o).hex()}
            for i, c_, a, o in w.q(
                "SELECT market_id, challenge_id, input_commitment, output_commitment FROM settlement WHERE community_id = %s",
                uuid.UUID(community),
            )
        }
        vin, vout = w.tmp / f"verify-in-{label}.json", w.tmp / f"verify-out-{label}.json"
        vin.write_text(
            json.dumps({
                "operator_id": OPERATOR_ID, "community_id": community, "key_set": keys, "items": items, "heads": heads,
                "receipts": rec_in, "rules": {mk[t]["id"]: w.rules_fields(community, mk[t]["id"]) for t in open_markets},
                "settlement_rows": rows_, "proofs": proofs,
                "challenge_paths": {c_["id"]: deciding_paths[c_["id"]] for c_ in ch.values() if c_["cid"] == community and c_["id"] in deciding_paths},
            }),
            encoding="utf-8",
        )  # fmt: skip
        vr = subprocess.run(
            [str(BACKEND_BIN / "python"), "-I", str(VERIFY_SCRIPT), str(vin), str(vout)],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        assert vr.returncode == 0, vr.stdout + vr.stderr
        verified = json.loads(vout.read_text(encoding="utf-8"))
        assert verified["schema_validated"]["log_entries"] == len(items) and len(verified["receipts"]) == len(rec_in)
        assert {m_["market_id"] for m_ in verified["markets"]} == {mk[t]["id"] for t in open_markets}, label
        nh_here = {r_["id"] for t, r_ in mk.items() if r_["cid"] == community and r_["vis"] == "NAMES_HIDDEN"}
        assert {m_["market_id"] for m_ in verified["names_hidden_markets"]} == nh_here, label
        settled_c = {c_["id"] for c_ in ch.values() if c_["cid"] == community}
        assert {c_["challenge_id"] for c_ in verified["challenges"]} == settled_c, label
        kinds = Counter(c_["deciding_entry_type"] for c_ in verified["challenges"])
        assert kinds == Counter(deciding_paths[i] for i in settled_c), (label, kinds)
        for m_ in verified["markets"]:  # the void cause the log committed equals the one the test expects
            assert mk_expect[aliases[m_["market_id"]]]["outcome"] in (m_["outcome"], "CANCELLED"), m_["market_id"]
        return {
            "log": verified["log"], "schema_validated": verified["schema_validated"], "receipts_verified": len(verified["receipts"]),
            "receipt_kinds": dict(sorted(kinds_seen.items())), "open_markets_recomputed": len(verified["markets"]),
            "names_hidden_markets_committed": len(verified["names_hidden_markets"]), "names_hidden_own_proofs": len(verified["names_hidden_proofs"]),
            "challenges_verified": len(verified["challenges"]), "deciding_entries": dict(sorted(kinds.items())),
            "votes_root_recomputations": [{k: v_ for k, v_ in x.items() if k != "dispute_id"} for x in verified["votes"]],
            "commitments": {
                aliases[x["challenge_id"]]: {"deciding_entry": x["deciding_entry_type"], "input_commitment": x["input_commitment"], "output_commitment": x["output_commitment"]}
                for x in sorted(verified["challenges"], key=lambda x: aliases[x["challenge_id"]])
            } | {
                aliases[x["market_id"]]: {"input_commitment": x["input_commitment"], "output_root": x["output_root"]}
                for x in sorted(verified["names_hidden_markets"] + verified["markets"], key=lambda x: aliases[x["market_id"]])
            },
        }  # fmt: skip

    ev["canonical_verification"] = {
        "main": verify_community("main", cid, MEMBERS, owner),
        "closing": verify_community("closing", cid2, ("Hank", "Bob", "Carol", "Erin", "Frank"), hank),
    }
    cv = ev["canonical_verification"]
    voted = {"D4": 3, "D5": 2, "D8": 5, "N1": 3}
    assert sorted(x["votes"] for x in cv["main"]["votes_root_recomputations"] if x["votes"]) == sorted(
        v for v in voted.values()
    ), cv["main"]["votes_root_recomputations"]
    assert cv["main"]["receipt_kinds"].get("VOTE") == sum(voted.values())

    # ============ 17. a withdrawal FINAL on chain =====================================================================
    w.live_all()
    w.step_up(bob)
    gross = 20 * YAP
    quote = ok(bob.get(f"{W}/withdrawal-quote", address_id=aid, amount=str(gross)))
    wd = ok(bob.post(f"{W}/withdrawals", {"address_id": aid, "amount": str(gross), "fee": quote["fees"]["fee"]}), 201)
    assert (wd["status"], wd["review_required"]) in (("REQUESTED", False), ("APPROVED", False)), wd
    wid = wd["withdrawal_id"]
    wait(lambda: bob.get(f"{W}/withdrawals/{wid}").data["status"] == "FINAL", 240, "the withdrawal FINAL")
    final = ok(bob.get(f"{W}/withdrawals/{wid}"))
    heights["withdrawal_final"] = int(
        w.one("SELECT height FROM chain_tx WHERE yap_tx_id = %s", bytes.fromhex(final["yap_tx_id"]))
    )
    ev["withdrawal"] = {
        "status": final["status"],
        "yap_tx_id": final["yap_tx_id"],
        "height": heights["withdrawal_final"],
        "net_amount": final.get("net_amount"),
    }
    w.snapshot("17 withdrawal FINAL")

    # ============ 18. invariant_check and the reserve reconciliation =================================================
    rec = w.pass_now("final")
    assert rec["chain_balance"] == rec["mirror_balance"], rec
    inv = w.admin("invariant-check")
    assert inv["ok"] is True, inv
    assert (
        int(
            w.one(
                "SELECT count(*) FROM ledger_account WHERE kind IN ('MARKET_ESCROW','CHALLENGE_ESCROW') AND balance <> 0"
            )
        )
        == 0
    )
    ev["reconciliation"] = {"gateway_run": rec, "invariant_check": {"ok": inv["ok"], "failures": inv["failures"]}}
    ev["heights"] = heights
    ev["markets"] = {
        t: {"id": r["id"], "visibility": r["vis"], "community": r["comm"], "resolver": r["resolver"], "reviewer": r["reviewer"],
            "stakes": [[who, side, stake] for who, side, stake in r["stakes"]], "result": mk_expect[t]}
        for t, r in sorted(mk.items())
    }  # fmt: skip
    ev["challenges"] = {
        t: {"id": m_["id"], "community": m_["comm"], "proposer": m_["proposer"], "opponent": m_["opponent"], "arbiter": m_["arbiter"], "a": m_["a"], "c": m_["c"], "F": m_["f"], "A": m_["A"], "result": ch_expect[t]}
        for t, m_ in sorted(ch.items())
    }  # fmt: skip
    ev["scenario_coverage"] = {
        "proposal_confirmed_by_silence": ["P1 (YES)", "P2 (NO)"], "one_sided_refund": ["O1"], "invalid_proposal": ["P5"], "event_time_cutoff": ["E1"],
        "fallback_admin_proposal": ["P3"], "no_proposal_void_M10": ["P4a (frozen wait)", "P4b (one-pass replay after an outage)"],
        "reviewer_decisions": ["D1 CONFIRM", "D2 CHANGE", "D3 INVALID", "D9 (racing M14a)"],
        "reviewer_timeout_then_vote": ["D4 majority", "D5 tie", "D6 no votes"], "no_reviewer_straight_to_vote": ["D8", "N1 (names hidden, tally only)"],
        "fewer_than_two_voters": ["D7"], "join_dispute": ["D1"], "admin_cancel": ["A1 (CLOSED)", "A2 (OPEN)"],
        "moderation_removal": ["X1 (direct, OPEN)", "X2 (direct, DISPUTED)", "N2 (report, names hidden)", "CM1 (direct, OPEN challenge)", "CM2 (report, ACCEPTED challenge)"],
        "challenges": ["H1 joint decider decides", "H2 arbiter refusal then joint decider", "H3 refusal then void", "H4 nominee silent void", "H5 one nomination void"],
        "staff_closure": ["K1..K5 and Q1..Q4 under settlement_frozen, second worker, repeated closure"],
    }  # fmt: skip
    ev["final"] = {
        "chain": {"hot": w.adapter.account(w.hot).balance, "height": w.adapter.network_identity().height},
        "ledger_reserve_mirror_db": -int(w.one("SELECT sum(balance) FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES')")),
        "process_runs": {"api": w.api_runs, "worker": w.worker_runs, "gateway": w.gateway_runs},
        "frozen_flags": w.q("SELECT name FROM system_flag WHERE active"),
        "markets": len(mk), "challenges": len(ch),
    }  # fmt: skip
    assert ev["final"]["frozen_flags"] == []
    assert ev["final"]["chain"]["hot"] == ev["final"]["ledger_reserve_mirror_db"]
    ev["open_points_for_the_coordinator"] = [
        "listComments of a market removed by staff still returns the member comments' texts (contracts section 14.1 masks the market, its activity items and its comments in the activity feed; section 7.1 says every view): a privacy/policy question, not changed here",
    ]  # fmt: skip
