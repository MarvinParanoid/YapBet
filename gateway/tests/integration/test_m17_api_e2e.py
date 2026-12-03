"""M1.7 acceptance over HTTP on the REAL pinned localnet (T-ACC-M17; M1.7 integration contracts §10.2 item 1, §14; the
M1.3 scenario and the M1.5 and M1.6 acceptances stay the regressions next to it).

Real processes, as deployed: PostgreSQL 18, ``yapbet-migrate`` (the template), ``yapbet-api`` (uvicorn),
``yapbet-worker`` (chain ingest, withdrawals, ``advance_due`` with the M1.7 wiring: every challenge time transition
H5, H7, H9, H11 and H15, outbox with the development file mail sink), ``yapbet-gateway serve`` against the pinned
4-validator + full-node YapChain localnet. Every member and staff action goes through the public HTTP API; operator
steps (freeze flags) through ``yapbet-admin``; chain steps through the YapChain CLI and the node RPC.

The flow (contracts §3, §4, §7, plan §8.2): deposits on chain (sealed codes) and welcome grants; challenges C1-C22 in
one community covering partial and full acceptance with the exact release of ``a - A`` (every figure computed in the
test, never taken from production arithmetic), ``TOO_SMALL`` and ``TERMS_CHANGED``, decline, withdraw, expiry, mutual
cancellation, the no-proposal void H9, confirmation, silence, disagreement with an arbiter (``CHANGE`` and ``INVALID``,
and the arbiter's silence H15), disagreement without an arbiter (H15), a ``settlement_frozen`` wait lifted once, a
decision racing the worker at the deadline, a worker killed with due transitions pending and restarted, two workers at
once, replayed idempotency keys; a held challenge approved by staff (audit-only) and one rejected (author-facing
reason only); block, switch-off, cooldown and pair cap as one byte-identical ``NOT_ELIGIBLE``; the daily rate limit;
authorization by role and state; the receipts of contracts §7.2 and both settlement commitments of every settled
challenge recomputed with ``libs/canonical`` (D90 mapping); every log entry and receipt validated against its JSON
schema; a leak crawl of every challenge as every other member and as staff; a withdrawal ``FINAL`` on chain;
``invariant_check`` and the gateway reconciliation PASS.

FAKE here (stated in the evidence): email delivery (``outbox.jsonl``), the test clock (owner-role offset of
``yb_now()``), test-generated keys and secrets, fictional users, the genesis-funded localnet key ``alice`` as the
faucet stand-in. No fake chain, no SQL write to a domain table; database reads only observe and are labelled.

Evidence: ``$YAPBET_M17_EVIDENCE`` (default: the test's tmp dir), sanitized — no codes, tokens, e-mail addresses,
deposit codes, cookies or secrets; real-chain identifiers and heights only.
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
    problem,
    scenario_world,
)
from tests.integration.test_m15_api_e2e import _bootstrap
from tests.integration.test_m16_api_e2e import M16, _iso, _sanitize
from tests.pgharness import GatewayTestDb
from yapbet_gateway.pin import YapChainPin

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]

W = "/api/v1/users/me/wallet"
HOUR = 3600
TERMINAL = ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")
NO_PROPOSAL_WINDOW = timedelta(days=14)  # contracts §3.3 (an independent restatement, not an import)
DISPUTE_WINDOW = timedelta(hours=24)  # the community policy of this test (PT24H)

DISPLAY = {
    "Owner": "Olga Orlova",
    "Bob": "Boris Baranov",
    "Carol": "Anna Chernova",
    "Dave": "Dmitri Davidov",
    "Erin": "Elena Egorova",
    "Frank": "Fedor Fomin",
    "Hank": "Hanna Hartmann",
    "Ivy": "Ivan Ivanov",
}
LOCK, ACCEPT_P, RELEASE, REFUND, PAYOUT = (
    "CHALLENGE_LOCK",
    "CHALLENGE_ACCEPT",
    "CHALLENGE_RELEASE",
    "REFUND",
    "SETTLEMENT",
)
KEYS = {k: str(uuid.uuid4()) for k in ("c1-create-key", "c1-accept-key", "c19-decline-key", "c1-decide-key")}
HELD_KEYWORD_CLAIM = "Ivan will be arrested this year"  # X8 keyword: held, never rejected (D77/D80)
STAFF_NOTE = "internal: matched X8, ask legal (never shown to members)"
REJECT_NOTE = "internal: member named, reject (never shown to members)"
REJECT_MESSAGE = "Please do not name other members in a challenge."
_CODE_PATH = re.compile(r"/(invitations)/[A-Za-z0-9_-]{8,}")
_ID_PATH = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class M17(M16):
    """The M1.6 scenario world with the M1.7 helpers."""

    extra_workers: list[subprocess.Popen[bytes]] = []  # noqa: RUF012 - replaced per test, never mutated in place

    def sign_up_named(self, key: str, display: str) -> Browser:
        b = self.browser(key)
        b.email = f"{key.lower()}.{secrets.token_hex(3)}@example.test"
        ok(b.post("/api/v1/auth/login-requests", {"email": b.email, "locale": "en"}, key=None), 202)
        v = ok(b.post("/api/v1/auth/login-requests/verify", {"code": self.code(b.email, "signup_code")}, key=None))
        assert v["status"] == "SIGNUP_REQUIRED", v
        body = {
            "signup_ticket": v["signup_ticket"],
            "display_name": display,
            "locale": "en",
            "age_confirmed": True,
            "terms_version": "2026-12",
        }
        s = ok(b.post("/api/v1/auth/signup", body, key=None), 201)
        b.csrf, b.user_id = s["csrf_token"], s["user"]["user_id"]
        self.names[b.user_id] = key
        return b

    def live_all(self) -> None:
        """After a clock jump sessions may have expired on the test clock: sign in again (public flow)."""
        for b in list(self.browsers.values()):
            if b.user_id and b.get("/api/v1/auth/session").status != 200:
                self.log_in(b)

    def advance_to(self, instant: datetime, why: str) -> None:
        seconds = (instant - self.now()).total_seconds()
        assert seconds > 0, (instant, why)
        self.advance(seconds, why)
        self.live_all()

    def jump(self, seconds: float, why: str) -> None:
        self.advance(seconds, why)
        self.live_all()

    def spawn_worker(self, worker_id: str) -> subprocess.Popen[bytes]:
        log = (self.tmp / f"worker-{worker_id}.log").open("ab")
        env = self.backend_env(
            YAPBET_WORKER_ID=worker_id,
            YAPBET_WORKER_POLL_SECONDS="0.5",
            YAPBET_WORKER_HEARTBEAT_SECONDS="1",
            YAPBET_CHAIN_POLL_SECONDS="0.5",
            YAPBET_INVARIANT_INTERVAL_SECONDS="3600",
        )
        return subprocess.Popen([str(BACKEND_BIN / "yapbet-worker")], env=env, stdout=log, stderr=log)

    def kill_worker(self) -> None:
        """SIGKILL (no clean shutdown): what a crash leaves behind."""
        assert self.worker is not None
        self.worker.send_signal(signal.SIGKILL)
        self.worker.wait(timeout=30)
        self.worker = None


def _finish(w: M17) -> None:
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


@pytest.fixture
def m17(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[M17]:
    with scenario_world(
        M17,
        gateway_db,
        pin,
        tmp_path,
        evidence_var="YAPBET_M17_EVIDENCE",
        evidence_name="m17-evidence.json",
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


def test_m17_acceptance_over_http_on_the_real_localnet(m17: M17) -> None:
    w = m17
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
            "yapbet-worker (advance_due with the M1.7 "
            "time transitions H5, H7, H9, H11, H15; SIGKILL and restart; two workers at once)",
            "yapbet-gateway serve",
            "yapbet-admin (CLI): the settlement_frozen flag",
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
            "posting kinds and keys per challenge",
            "settlement rows and commitments",
            "receipt source ids",
            "resolution and dispute ids",
            "ledger escrow balances",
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
    boot["operator"] = {"user_id": operator_id, "role": op["role"]}
    boot["grant_policy_v1"] = w.admin("publish-grant-policy", "--operator", operator_id)
    boot["seal_deposit_codes"] = w.admin("seal-deposit-codes")
    ev["bootstrap"] = boot
    w.start_worker()
    w.start_gateway()
    w.start_api()
    keys = ok(w.browser("Public").get("/api/v1/verification/keys"))

    # ============ 1. reserve funding ================================================================================
    grant_fund = w.send("alice", w.hot, 700 * YAP, memo=GRANT_MEMO)  # six 100 YAP grants and a margin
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

    # ============ 2. people, community, grants ======================================================================
    owner = w.sign_up_named("Owner", DISPLAY["Owner"])
    ivy = w.sign_up_named("Ivy", DISPLAY["Ivy"])  # never joins the community: a non-member of it
    community = ok(
        owner.post(
            "/api/v1/communities",
            {
                "name": "Office challenges",
                "locale": "en",
                "description": "Weekly bets between colleagues.",
                "policy": {
                    "min_stake": str(1 * YAP),
                    "stake_cap": str(200 * YAP),
                    "dispute_window": "PT24H",
                    "challenges_enabled": True,
                    "members_may_invite": False,
                },
            },
        ),
        201,
    )
    cid = community["community_id"]
    other = ok(
        ivy.post(
            "/api/v1/communities",
            {
                "name": "Elsewhere",
                "locale": "en",
                "description": "Another community.",
                "policy": {
                    "min_stake": str(1 * YAP),
                    "stake_cap": str(200 * YAP),
                    "dispute_window": "PT24H",
                    "challenges_enabled": True,
                    "members_may_invite": False,
                },
            },
        ),
        201,
    )
    other_cid = other["community_id"]  # Ivy is a member of her own community only
    w.advance(7 * DAY + 1, "SEC-GR3: community older than 24 h, inviter account older than 7 days")
    w.live_all()
    invite = ok(owner.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 10, "expires_in": "P30D"}), 201)
    hrv = ok(w.browser("Anon").get(f"/api/v1/invitations/{invite['code']}")).get("house_rules_version", 1)
    people: dict[str, Browser] = {"Owner": owner, "Ivy": ivy}
    grants: dict[str, str] = {}
    for name in ("Bob", "Carol", "Dave", "Erin", "Frank", "Hank"):
        b = w.sign_up_named(name, DISPLAY[name])
        joined = ok(b.post(f"/api/v1/invitations/{invite['code']}/join", {"house_rules_version": hrv}), 201)
        grants[name] = joined["welcome_grant"]["status"]
        people[name] = b
    bob, carol, dave, erin, frank, hank = (people[n] for n in ("Bob", "Carol", "Dave", "Erin", "Frank", "Hank"))
    ev["community"] = {"community_id": cid, "members": 7, "welcome_grants": grants}
    member_ids = {n: w.member_id(owner, cid, DISPLAY[n]) for n in DISPLAY if n != "Ivy"}
    cmids = {
        n: str(
            w.one(
                "SELECT cmid FROM membership_cmid WHERE community_id = %s AND user_id = %s",
                uuid.UUID(cid),
                uuid.UUID(people[n].user_id),
            )
        )
        for n in member_ids
    }
    w.snapshot("2 community, joins, grants")

    # ============ 3. deposits on chain (sealed codes) ================================================================
    payer = f"m17members{uuid.uuid4().hex[:6]}"
    w.cfg["addresses"][payer] = new_key(w.cfg, w.pin.yapchain_image.image, payer)
    heights["member_wallet_funded"] = w.executed(w.send("alice", w.addr[payer], 300 * YAP))
    w.step_up(bob)
    aid = ok(bob.post(f"{W}/addresses", {"address": w.addr["bob"], "label": "own CLI wallet"}), 201)["address_id"]
    w.advance(2 * DAY, "the address is older than 24 h before a deposit verifies it")
    w.live_all()
    deposits: dict[str, Any] = {}
    plan = (
        ("Bob", "bob", 20),
        ("Bob", payer, 60),
        ("Carol", payer, 60),
        ("Dave", payer, 20),
        ("Erin", payer, 40),
        ("Frank", payer, 40),
        ("Hank", payer, 5),
    )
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

    baseline = {n: avail(people[n]) for n in ("Bob", "Carol", "Dave", "Erin", "Frank", "Hank")}
    nets: Counter[str] = Counter()  # independent expectation: net change of each member from the challenges

    # ============ helpers ==========================================================================================
    ch: dict[str, str] = {}  # tag -> challenge id
    bodies: dict[str, dict[str, Any]] = {}  # tag -> the createChallenge body
    decision_markers: dict[str, str] = {}
    meta: dict[str, dict[str, Any]] = {}
    paths: dict[str, str] = {}  # chid -> deciding entry type of the settlement (D90), independent of production
    expected_log: dict[str, list[str]] = {}
    expected_receipts: dict[str, list[tuple[str, str]]] = {}
    texts: dict[str, set[str]] = {}  # private marker text -> members allowed to see it on its challenge
    texts_of: dict[str, str] = {}  # private marker text -> challenge id
    private_probabilities: dict[tuple[str, str], int] = {}

    def view(who: Browser, tag: str) -> dict[str, Any]:
        out: dict[str, Any] = ok(who.get(f"/api/v1/challenges/{ch[tag]}"))
        return out

    def status(tag: str) -> str:
        return str(view(owner, tag)["status"])

    def wait_status(tag: str, want: str, timeout: float = 90) -> None:
        wait(lambda: status(tag) == want, timeout, f"{tag} {want}")

    def create(
        tag: str,
        proposer: str,
        opponent: str,
        a: int,
        c: int,
        *,
        accept_in: int = HOUR,
        close_in: int = 2 * HOUR,
        arbiter: str | None = None,
        side: str = "YES",
        probability: int | None = None,
        claim: str | None = None,
        key: str | bool = True,
    ) -> dict[str, Any]:
        now = w.now()
        body: dict[str, Any] = {
            "opponent_member_id": member_ids[opponent],
            "claim": claim or f"Case {tag}: the office coffee machine is repaired by Friday.",
            "yes_criteria": "A repaired machine is serving coffee on Friday morning.",
            "source": "The facility team's weekly note",
            "proposer_side": side,
            "proposer_stake": str(a),
            "asked_stake": str(c),
            "accept_deadline": _iso(now + timedelta(seconds=accept_in)),
            "close_at": _iso(now + timedelta(seconds=close_in)),
            "prohibited_categories_confirmed": True,
        }
        if arbiter:
            body["arbiter_member_id"] = member_ids[arbiter]
        if probability is not None:
            body["probability"] = probability
            private_probabilities[(tag, proposer)] = probability
        v = ok(people[proposer].post(f"/api/v1/communities/{cid}/challenges", body, key=key), 201)
        bodies[tag] = body
        ch[tag] = v["challenge_id"]
        aliases[v["challenge_id"]] = tag
        meta[tag] = {
            "proposer": proposer,
            "opponent": opponent,
            "arbiter": arbiter,
            "a": a,
            "c": c,
            "side": side,
            "accept_deadline": ts(body["accept_deadline"]),
            "close_at": ts(body["close_at"]),
        }
        assert v["status"] == "OPEN" and v["proposer_stake"] == str(a) and v["asked_stake"] == str(c), v
        return dict(v)

    def accept(
        tag: str, f: int, *, arbiter_ok: bool | None = None, probability: int | None = None, key: str | bool = True
    ) -> dict[str, Any]:
        m = meta[tag]
        a_matched = m["a"] * f // m["c"]  # A = floor(a·F/c): recomputed here, never imported (contracts §4)
        opp, prop = people[m["opponent"]], people[m["proposer"]]
        b_opp, b_prop = avail(opp), avail(prop)
        q = ok(opp.get(f"/api/v1/challenges/{ch[tag]}/quote", amount=str(f)))
        assert q["terms"] == {"terms_version": 1, "matched_stake": str(a_matched)}, (tag, q)
        body: dict[str, Any] = {"amount": str(f), "terms": q["terms"]}
        if arbiter_ok is not None:
            body["accept_arbiter"] = arbiter_ok
        if probability is not None:
            body["probability"] = probability
            private_probabilities[(tag, m["opponent"])] = probability
        v = ok(opp.post(f"/api/v1/challenges/{ch[tag]}/acceptance", body, key=key))
        assert (v["status"], v["accepted_amount"], v["matched_stake"], v["released_to_proposer"]) == (
            "ACCEPTED",
            str(f),
            str(a_matched),
            str(m["a"] - a_matched),
        ), (tag, v)  # a − A released exactly
        assert avail(opp) == b_opp - f and avail(prop) == b_prop + (m["a"] - a_matched), tag
        m.update(f=f, A=a_matched, arbiter_accepted=arbiter_ok)
        return dict(v)

    def settle_nets(tag: str, proposer_payout: int, opponent_payout: int) -> None:
        m = meta[tag]
        nets[m["proposer"]] += proposer_payout - m["A"]
        nets[m["opponent"]] += opponent_payout - m["f"]

    def posted(tag: str) -> list[str]:
        return sorted(
            str(k) for (k,) in w.q("SELECT kind::text FROM posting WHERE challenge_id = %s", uuid.UUID(ch[tag]))
        )

    def keyed(tag: str) -> set[str]:
        return {
            str(k) for (k,) in w.q("SELECT idempotency_key FROM posting WHERE challenge_id = %s", uuid.UUID(ch[tag]))
        }

    def escrow(tag: str) -> int:
        return int(
            w.one(
                "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                uuid.UUID(ch[tag]),
            )
        )

    def settlement_rows(tag: str) -> int:
        return int(w.one("SELECT count(*) FROM settlement WHERE challenge_id = %s", uuid.UUID(ch[tag])))

    def log_entries(viewer: Browser = owner) -> list[dict[str, Any]]:
        """The whole community log, paged by ``from_index`` (the log has no cursor)."""
        out: list[dict[str, Any]] = []
        while True:
            page = ok(viewer.get(f"/api/v1/communities/{cid}/log/entries", from_index=len(out), limit=100))
            out.extend(e["record"] for e in page)
            if len(page) < 100:
                return out

    def log_count() -> int:
        return len(log_entries())

    def check_ledger(tag: str, *kinds: str, escrow_zero: bool = True) -> None:
        got = posted(tag)
        assert got == sorted(kinds), (tag, got, sorted(kinds))
        assert keyed(tag) <= {f"challenge:{ch[tag]}:{s}" for s in ("lock", "accept", "release", "settle")}, tag
        assert len(keyed(tag)) == len(got), (tag, "one posting per key")
        if escrow_zero:
            assert escrow(tag) == 0, (tag, "a terminal challenge holds no YAP")

    def settlement_check(
        tag: str,
        *,
        kind: str,
        outcome: str,
        payouts: tuple[int, int],
        decided_by: str,
        decision: str | None,
        void_cause: str | None,
        deciding: str,
        reason: str | None = None,
    ) -> None:
        m = meta[tag]
        for who in (m["proposer"], m["opponent"]):
            s = ok(people[who].get(f"/api/v1/challenges/{ch[tag]}/settlement"))
            assert s["state"] == "SETTLED", s
            summ = s["summary"]
            assert (summ["kind"], summ["outcome"], summ["void_cause"], summ["scored"]) == (
                kind,
                outcome,
                void_cause,
                False,
            )
            if reason:
                assert summ["reason"] == reason, summ
            lines = s["lines"]
            assert [int(ln["payout"]) for ln in lines] == list(payouts), (tag, lines)
            assert [int(ln["staked"]) for ln in lines] == [m["A"], m["f"]], (tag, lines)
            assert [int(ln["net"]) for ln in lines] == [payouts[0] - m["A"], payouts[1] - m["f"]], (tag, lines)
            assert all(ln["scored"] is False and ln["late_refund"] == "0" for ln in lines), lines
            assert (s["decided_by"], s["decision"]) == (decided_by, decision), (tag, s)
            assert s["deciding_entry"]["entry_type"] == deciding, (tag, s["deciding_entry"])
            row = w.q(
                "SELECT encode(input_commitment, 'hex'), encode(output_commitment, 'hex') FROM settlement "
                "WHERE challenge_id = %s",
                uuid.UUID(ch[tag]),
            )
            assert row == [(s["input_commitment"], s["output_commitment"])], tag
        assert settlement_rows(tag) == 1 and sum(payouts) == m["A"] + m["f"], tag
        assert view(owner, tag)["status"] == "SETTLED"
        paths[ch[tag]] = deciding
        settle_nets(tag, *payouts)
        meta[tag]["result"] = {
            "kind": kind,
            "outcome": outcome,
            "payouts": list(payouts),
            "decided_by": decided_by,
            "decision": decision,
            "void_cause": void_cause,
            "deciding_entry": deciding,
        }

    def set_receipts(tag: str, *items: tuple[str, str]) -> None:
        expected_receipts[tag] = sorted(items)

    def receipt_labels(tag: str) -> list[tuple[str, str]]:
        chid = uuid.UUID(ch[tag])
        named = {chid: "create/accept"}
        named.update(
            {
                uuid.uuid5(chid, x): x
                for x in ("decline", "withdraw", "released", "cancel-consent", "settled", "confirm", "decide")
            }
        )
        named.update(
            {uuid.UUID(str(i)): "propose" for (i,) in w.q("SELECT id FROM resolution WHERE challenge_id = %s", chid)}
        )
        named.update(
            {uuid.UUID(str(i)): "disagree" for (i,) in w.q("SELECT id FROM dispute WHERE challenge_id = %s", chid)}
        )
        rows = w.q(
            "SELECT user_id, source_id FROM receipt WHERE receipt_type = 'CHALLENGE' AND source_id = ANY(%s)",
            list(named),
        )
        return sorted((w.names[str(u)], named[uuid.UUID(str(s))]) for u, s in rows)

    def check_receipts(tag: str) -> None:
        """Exactly the receipts of contracts §7.2/§14. Tolerated extra: the proposer's ``released`` receipt of the
        partial acceptance's ``a − A`` (a later addition at H2, flagged to the coordinator): everything else exact."""
        got, want = receipt_labels(tag), expected_receipts[tag]
        assert len(got) == len(set(got)), (tag, got)
        m = meta[tag]
        extra_ok = {(m["proposer"], "released")} if m.get("A") is not None and m["A"] < m["a"] else set()
        assert set(want) <= set(got) and set(got) - set(want) <= extra_ok, (tag, got, want)

    def mine(who: Browser) -> list[str]:
        return [x["challenge_id"] for x in w.pages(who, "/api/v1/users/me/challenges")]

    def proposal_body(outcome: str, marker: str = "") -> dict[str, Any]:
        return {
            "outcome": outcome,
            "evidence": [
                {"kind": "NOTE", "text": f"Checked on site. {marker}".strip()},
                {"kind": "LINK", "url": "https://facility.example/notes"},
            ],
        }

    def private_text(tag: str, label: str, allowed: set[str]) -> str:
        marker = f"private-{label}-{secrets.token_hex(4)}"
        texts[marker] = allowed
        texts_of[marker] = ch[tag]
        return marker

    def propose(tag: str, who: str, outcome: str) -> dict[str, Any]:
        v = ok(people[who].post(f"/api/v1/challenges/{ch[tag]}/outcome-proposal", proposal_body(outcome)))
        window = ts(v["proposal"]["window_ends_at"]) - ts(v["proposal"]["proposed_at"])
        assert v["status"] == "PROPOSED" and window == DISPUTE_WINDOW, v
        return dict(v)

    def disagree(tag: str, who: str, *, decider: str | None) -> dict[str, Any]:
        m = meta[tag]
        allowed = {m["proposer"], m["opponent"]} | ({decider} if decider else set())
        reason = private_text(tag, f"dispute-{tag}", allowed)
        v = ok(
            people[who].post(
                f"/api/v1/challenges/{ch[tag]}/disagreement",
                {
                    "reason": f"The log I checked says otherwise. {reason}",
                    "evidence": [{"kind": "NOTE", "text": f"Photo taken on the day. {reason}-evidence"}],
                },
            )
        )
        texts[f"{reason}-evidence"] = allowed
        texts_of[f"{reason}-evidence"] = ch[tag]
        d = v["dispute"]
        assert v["status"] == "DISPUTED" and d["reason"].endswith(reason), v
        disagreed = ts(d["disagreed_at"])
        if decider:
            assert d["decider_source"] == "ARBITER" and d["agreement_deadline"] is None
            assert ts(d["decider_deadline"]) - disagreed == timedelta(hours=72)  # DECISION_WINDOW
        else:
            assert d["decider_source"] == "NONE_YET" and d["decider_deadline"] is None
            assert ts(d["agreement_deadline"]) - disagreed == timedelta(hours=48)  # NO_AGREEMENT_WINDOW
        return dict(v)

    def decide(tag: str, decision: str, outcome: str | None, key: str | bool = True) -> Resp:
        m = meta[tag]
        if tag not in decision_markers:
            decision_markers[tag] = private_text(
                tag, f"decision-{tag}", {m["proposer"], m["opponent"], m["arbiter"] or ""}
            )
        body: dict[str, Any] = {"decision": decision, "reason": f"My reading of the notes. {decision_markers[tag]}"}
        if outcome:
            body["outcome"] = outcome
        return people["Dave"].post(f"/api/v1/challenges/{ch[tag]}/decision", body, key=key)

    def refused(r: Resp, status_: int, code: str) -> None:
        problem(r, status_, code)

    def race(*calls: Callable[[], Resp]) -> list[Resp]:
        with ThreadPoolExecutor(len(calls)) as pool:
            return [f.result() for f in [pool.submit(c) for c in calls]]

    deadline_wait = 120.0

    # ============ 4. phase one: creations, acceptances, exits, eligibility =========================================
    t0 = w.now()
    ev["clock_origin_t0"] = _iso(t0)
    # --- 4a. C1: partial acceptance with an arbiter; stale terms, TOO_SMALL; replayed keys; private probabilities --
    created = create(
        "C1", "Bob", "Carol", 10 * YAP, 20 * YAP, arbiter="Dave", probability=70, key=KEYS["c1-create-key"]
    )
    n_challenges = int(w.one("SELECT count(*) FROM challenge"))
    path_create = f"/api/v1/communities/{cid}/challenges"
    same = bob.post(path_create, bodies["C1"], key=KEYS["c1-create-key"])  # the same key and body: the stored response
    assert same.status == 201 and same.headers.get("idempotent-replayed") == "true"
    assert same.data["challenge_id"] == ch["C1"]
    problem(
        bob.post(path_create, {**bodies["C1"], "proposer_stake": str(10 * YAP + 1)}, key=KEYS["c1-create-key"]),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )  # the same key, another body
    assert int(w.one("SELECT count(*) FROM challenge")) == n_challenges and posted("C1") == [LOCK]
    assert created["arbiter"]["member_id"] == member_ids["Dave"] and created["my_probability"] == 70
    assert ok(carol.get(f"/api/v1/challenges/{ch['C1']}"))["my_probability"] is None  # the other side's is never shown
    assert view(carol, "C1")["actions"] == ["ACCEPT", "DECLINE"] and view(bob, "C1")["actions"] == ["WITHDRAW"]
    assert view(owner, "C1")["actions"] == [] and view(dave, "C1")["actions"] == []
    stale = problem(
        carol.post(
            f"/api/v1/challenges/{ch['C1']}/acceptance",
            {
                "amount": str(10 * YAP),
                "terms": {"terms_version": 1, "matched_stake": str(5 * YAP + 1)},
                "accept_arbiter": True,
            },
        ),
        409,
        "TERMS_CHANGED",
    )
    assert stale.params["current_terms"] == {"terms_version": 1, "matched_stake": str(5 * YAP)}, stale.body
    problem(
        carol.post(
            f"/api/v1/challenges/{ch['C1']}/acceptance",
            {"amount": str(10 * YAP), "terms": {"terms_version": 1, "matched_stake": str(5 * YAP)}},
        ),
        400,
        "VALIDATION_FAILED",
    )  # accept_arbiter is required iff an arbiter is named (§8.5)
    assert posted("C1") == [LOCK]
    pre_log = log_count()
    accepted = accept("C1", 10 * YAP, arbiter_ok=True, probability=30, key=KEYS["c1-accept-key"])
    assert accepted["arbiter_accepted"] is True and accepted["my_probability"] == 30
    postings_after = posted("C1")
    again = carol.post(
        f"/api/v1/challenges/{ch['C1']}/acceptance",
        {
            "amount": str(10 * YAP),
            "terms": {"terms_version": 1, "matched_stake": str(5 * YAP)},
            "accept_arbiter": True,
            "probability": 30,
        },
        key=KEYS["c1-accept-key"],
    )  # the same key and body: the stored response, nothing applied twice
    assert again.status == 200 and again.headers.get("idempotent-replayed") == "true"
    assert posted("C1") == postings_after and log_count() == pre_log + 1
    assert view(bob, "C1")["released_to_proposer"] == str(5 * YAP)
    check_ledger("C1", LOCK, ACCEPT_P, RELEASE, escrow_zero=False)
    assert escrow("C1") == 15 * YAP  # A + F
    expected_log["C1"] = [
        "CHALLENGE_CREATED",
        "CHALLENGE_ACCEPTED",
        "CHALLENGE_CLOSED",
        "CHALLENGE_OUTCOME_PROPOSED",
        "CHALLENGE_DISPUTED",
        "CHALLENGE_SETTLED",
    ]
    set_receipts(
        "C1",
        ("Bob", "create/accept"),
        ("Carol", "create/accept"),
        ("Bob", "propose"),
        ("Carol", "disagree"),
        ("Dave", "decide"),
        ("Bob", "settled"),
        ("Carol", "settled"),
    )

    # --- 4b. C19: TOO_SMALL (M17-5: a=1, c=3, F=1 → floor(1/3) = 0), then the opponent declines ------------------
    create("C19", "Bob", "Carol", 1, 3)
    problem(
        carol.post(
            f"/api/v1/challenges/{ch['C19']}/acceptance",
            {"amount": "1", "terms": {"terms_version": 1, "matched_stake": "1"}},
        ),
        422,
        "TOO_SMALL",
    )
    assert view(carol, "C19")["status"] == "OPEN" and posted("C19") == [LOCK]
    # unauthorized by role, on an OPEN challenge (contracts §7.1, §8.2)
    for who, want in (
        (dave, "NOT_PARTICIPANT"),
        (erin, "NOT_PARTICIPANT"),
        (owner, "NOT_PARTICIPANT"),
        (bob, "FORBIDDEN"),
    ):
        problem(
            who.post(
                f"/api/v1/challenges/{ch['C19']}/acceptance",
                {"amount": "3", "terms": {"terms_version": 1, "matched_stake": "1"}},
            ),
            403,
            want,
        )
    problem(bob.post(f"/api/v1/challenges/{ch['C19']}/decline"), 403, "FORBIDDEN")  # the proposer cannot decline
    problem(carol.post(f"/api/v1/challenges/{ch['C19']}/withdrawal"), 403, "FORBIDDEN")  # the opponent cannot withdraw
    for who in (erin, dave):
        problem(who.post(f"/api/v1/challenges/{ch['C19']}/decline"), 403, "NOT_PARTICIPANT")
        problem(who.post(f"/api/v1/challenges/{ch['C19']}/withdrawal"), 403, "NOT_PARTICIPANT")
    b_bob = avail(bob)
    declined = ok(carol.post(f"/api/v1/challenges/{ch['C19']}/decline", key=KEYS["c19-decline-key"]))
    assert declined["status"] == "DECLINED"  # silent: no reason is asked or shown (SEC-CH2)
    replayed = carol.post(f"/api/v1/challenges/{ch['C19']}/decline", key=KEYS["c19-decline-key"])
    assert replayed.status == 200 and replayed.headers.get("idempotent-replayed") == "true"
    assert avail(bob) == b_bob + 1
    check_ledger("C19", LOCK, RELEASE)
    expected_log["C19"] = ["CHALLENGE_CREATED", "CHALLENGE_DECLINED"]
    set_receipts("C19", ("Bob", "create/accept"), ("Carol", "decline"), ("Bob", "released"))

    # --- 4c. C2 decline, C3 withdraw, C4 (expires in phase two) ---------------------------------------------------
    create("C2", "Frank", "Erin", 3 * YAP, 3 * YAP)
    b_frank = avail(frank)
    assert ok(erin.post(f"/api/v1/challenges/{ch['C2']}/decline"))["status"] == "DECLINED"
    assert avail(frank) == b_frank + 3 * YAP
    check_ledger("C2", LOCK, RELEASE)
    expected_log["C2"] = ["CHALLENGE_CREATED", "CHALLENGE_DECLINED"]
    set_receipts("C2", ("Frank", "create/accept"), ("Erin", "decline"), ("Frank", "released"))
    create("C3", "Frank", "Carol", 2 * YAP, 4 * YAP)
    b_frank = avail(frank)
    assert ok(frank.post(f"/api/v1/challenges/{ch['C3']}/withdrawal"))["status"] == "WITHDRAWN"
    assert avail(frank) == b_frank + 2 * YAP
    problem(
        carol.post(
            f"/api/v1/challenges/{ch['C3']}/acceptance",
            {"amount": str(4 * YAP), "terms": {"terms_version": 1, "matched_stake": str(2 * YAP)}},
        ),
        409,
        "INVALID_STATE",
    )  # the loser of the race
    check_ledger("C3", LOCK, RELEASE)
    expected_log["C3"] = ["CHALLENGE_CREATED", "CHALLENGE_WITHDRAWN"]
    set_receipts("C3", ("Frank", "create/accept"), ("Frank", "withdraw"))
    create("C4", "Frank", "Erin", 3 * YAP, 3 * YAP, accept_in=20 * 60, close_in=HOUR)  # expires: SEC-CH4 cooldown count
    expected_log["C4"] = ["CHALLENGE_CREATED", "CHALLENGE_EXPIRED"]
    set_receipts("C4", ("Frank", "create/accept"), ("Frank", "released"))

    # --- 4d. C5: mutual cancellation (CH-E08), one consent, then both ----------------------------------------------
    create("C5", "Bob", "Carol", 100_000, 70_000)
    accept("C5", 40_000, key=True)
    assert (meta["C5"]["A"], meta["C5"]["a"] - meta["C5"]["A"]) == (57_142, 42_858)  # CH-E08, computed outside
    before = log_count()
    first = ok(bob.post(f"/api/v1/challenges/{ch['C5']}/cancel-consent"))
    assert first["status"] == "ACCEPTED" and [c_["member_id"] for c_ in first["cancel_consents"]] == [member_ids["Bob"]]
    assert log_count() == before  # no log entry, so no receipt for the first consent (§14)
    assert ok(bob.post(f"/api/v1/challenges/{ch['C5']}/cancel-consent"))["status"] == "ACCEPTED"  # idempotent per party
    assert "CONSENT_TO_CANCEL" not in view(bob, "C5")["actions"] and "CONSENT_TO_CANCEL" in view(carol, "C5")["actions"]
    problem(erin.post(f"/api/v1/challenges/{ch['C5']}/cancel-consent"), 403, "NOT_PARTICIPANT")
    b_bob, b_carol = avail(bob), avail(carol)
    done = ok(carol.post(f"/api/v1/challenges/{ch['C5']}/cancel-consent"))
    assert done["status"] == "CANCELLED_MUTUAL"
    assert (avail(bob), avail(carol)) == (b_bob + 57_142, b_carol + 40_000)  # the refunds A and F, exactly
    assert settlement_rows("C5") == 0  # no settlement row for a mutual cancel
    check_ledger("C5", LOCK, ACCEPT_P, RELEASE, REFUND)
    expected_log["C5"] = ["CHALLENGE_CREATED", "CHALLENGE_ACCEPTED", "CHALLENGE_CANCELLED"]
    set_receipts(
        "C5",
        ("Bob", "create/accept"),
        ("Carol", "create/accept"),
        ("Carol", "cancel-consent"),
        ("Bob", "settled"),
        ("Carol", "settled"),
    )

    # --- 4e. the accepted set for the later phases -----------------------------------------------------------------
    create("C6", "Erin", "Carol", 300_000, 200_000)  # CH-E11 (H9 void)
    accept("C6", 100_000)
    assert (meta["C6"]["A"], meta["C6"]["a"] - meta["C6"]["A"]) == (150_000, 150_000)
    create("C7", "Dave", "Bob", 2 * YAP, 2 * YAP, close_in=30 * DAY, accept_in=HOUR)  # the cancel under a freeze later
    accept("C7", 2 * YAP)
    create("C8", "Bob", "Carol", 6 * YAP, 6 * YAP)  # full acceptance, confirmation
    accept("C8", 6 * YAP)
    create("C9", "Erin", "Frank", 1_000_000, 600_000)  # CH-E02: silence
    accept("C9", 250_000)
    assert (meta["C9"]["A"], meta["C9"]["a"] - meta["C9"]["A"]) == (416_666, 583_334)
    create("C10", "Bob", "Frank", 300_000, 300_000, arbiter="Dave")  # CH-E10; the arbiter is named but not accepted
    accept("C10", 300_000, arbiter_ok=False)
    assert view(bob, "C10")["arbiter_accepted"] is False  # not a terms change: terms_version stays 1
    assert view(bob, "C10")["terms_version"] == 1
    create("C11", "Carol", "Bob", 5 * YAP, 5 * YAP, arbiter="Dave")  # the arbiter decides INVALID
    accept("C11", 5 * YAP, arbiter_ok=True)
    create("C12", "Erin", "Bob", 7, 3, arbiter="Dave")  # M17-1: A = 4, release 3; the arbiter stays silent
    accept("C12", 2, arbiter_ok=True)
    assert (meta["C12"]["A"], meta["C12"]["a"] - meta["C12"]["A"]) == (4, 3)
    create("C13", "Frank", "Bob", 3 * YAP, 3 * YAP, arbiter="Dave")  # decision refused under a freeze, then void
    accept("C13", 3 * YAP, arbiter_ok=True)
    create("C20", "Erin", "Dave", 10 * YAP, 3 * YAP)  # M17-3: A = 3 333 333, release 6 666 667
    accept("C20", 1 * YAP)
    assert (meta["C20"]["A"], meta["C20"]["a"] - meta["C20"]["A"]) == (3_333_333, 6_666_667)
    create("C21", "Dave", "Frank", 2 * YAP, 4 * YAP)  # two workers at once, H9
    accept("C21", 3 * YAP)
    assert meta["C21"]["A"] == 1_500_000
    w.snapshot("4 phase one: accepted set")

    # --- 4f. a held challenge approved by staff (audit-only); one rejected (author-facing reason only) -------------
    def seen_by(m: Browser) -> list[Any]:
        out = [
            ok(m.get(p))
            for p in (
                f"/api/v1/communities/{cid}/challenges?view=ACTIVE",
                f"/api/v1/communities/{cid}/challenges?view=ENDED",
                f"/api/v1/communities/{cid}/activity",
            )
        ]
        return [*out, [e["entry"]["index"] for e in log_entries()], mine(m)]

    for_ = {n: seen_by(people[n]) for n in ("Carol", "Dave", "Owner")}
    log_before_hold, bal_before_hold = log_count(), avail(bob)
    held_body = {
        "opponent_member_id": member_ids["Carol"],
        "claim": HELD_KEYWORD_CLAIM,
        "yes_criteria": "A report of the arrest appears in the news.",
        "source": "The local news",
        "proposer_side": "YES",
        "proposer_stake": str(1 * YAP),
        "asked_stake": str(1 * YAP),
        "accept_deadline": _iso(w.now() + timedelta(hours=1)),
        "close_at": _iso(w.now() + timedelta(hours=2)),
        "prohibited_categories_confirmed": True,
        "probability": 44,
    }
    held = bob.post(f"/api/v1/communities/{cid}/challenges", held_body)
    assert held.status == 202, held.body
    rr = held.data["review_request_id"]
    assert held.data["kind"] == "CHALLENGE" and held.data["status"] == "PENDING" and held.data["created_item"] is None
    assert "probability" not in json.dumps(held.data)
    assert {n: seen_by(people[n]) for n in ("Carol", "Dave", "Owner")} == for_  # nothing visible, not to the opponent
    assert log_count() == log_before_hold and avail(bob) == bal_before_hold  # no log entry, no YAP
    assert int(w.one("SELECT count(*) FROM challenge WHERE claim = %s", HELD_KEYWORD_CLAIM)) == 0
    held_b = bob.post(
        f"/api/v1/communities/{cid}/challenges",
        {
            **held_body,
            "opponent_member_id": member_ids["Erin"],
            "claim": f"{DISPLAY['Frank']} will win the chess game on Friday",
            "yes_criteria": "He wins the game played on Friday.",
            "source": "The scoresheet",
        },
    )
    assert held_b.status == 202, held_b.body  # a third member's full name holds (the parties' names are exempt)
    rr_b = held_b.data["review_request_id"]
    opb = w.browser("Operator")
    opb.email = operator_email
    w.log_in(opb)
    queue = ok(opb.get("/api/v1/staff/review-requests"))
    assert sorted(q["review_request"]["review_request_id"] for q in queue) == sorted([rr, rr_b])
    staff_item = next(q for q in queue if q["review_request"]["review_request_id"] == rr)
    assert staff_item["review_request"]["kind"] == "CHALLENGE" and "probability" not in staff_item["payload"]
    decided = ok(
        opb.post(f"/api/v1/staff/review-requests/{rr}/decision", {"decision": "APPROVE", "staff_note": STAFF_NOTE})
    )
    assert decided["status"] == "APPROVED" and decided["created_item"]["id"]
    held_id = decided["created_item"]["id"]
    ch["H1"] = held_id
    aliases[held_id] = "H1"
    private_probabilities[("H1", "Bob")] = 44
    meta["H1"] = {"proposer": "Bob", "opponent": "Carol", "arbiter": None, "a": 1 * YAP, "c": 1 * YAP}
    entries = log_entries()[log_before_hold:]
    assert [e["entry"]["type"] for e in entries] == ["CHALLENGE_CREATED"]  # publication only: nothing about the review
    assert STAFF_NOTE not in json.dumps(entries) and view(bob, "H1")["status"] == "OPEN"
    assert view(bob, "H1")["my_probability"] == 44 and view(carol, "H1")["my_probability"] is None
    audit = ok(opb.get("/api/v1/staff/audit-events", limit=50))
    approved = [e for e in audit if e["action"] == "STAFF_REVIEW_REQUEST_APPROVED"]
    assert len(approved) == 1 and approved[0]["target"] == {"type": "REVIEW_REQUEST", "id": rr}
    assert avail(bob) == bal_before_hold - 1 * YAP  # the lock of a happened at approval
    assert ok(bob.post(f"/api/v1/challenges/{held_id}/withdrawal"))["status"] == "WITHDRAWN"
    assert avail(bob) == bal_before_hold
    check_ledger("H1", LOCK, RELEASE)
    expected_log["H1"] = ["CHALLENGE_CREATED", "CHALLENGE_WITHDRAWN"]
    set_receipts("H1", ("Bob", "create/accept"), ("Bob", "withdraw"))
    erin_before, carol_before = seen_by(erin), seen_by(carol)
    rejected = ok(
        opb.post(
            f"/api/v1/staff/review-requests/{rr_b}/decision",
            {"decision": "REJECT", "staff_note": REJECT_NOTE, "author_message": REJECT_MESSAGE},
        )
    )
    assert rejected["status"] == "REJECTED" and REJECT_NOTE not in json.dumps(rejected)
    mine_rr = ok(bob.get("/api/v1/users/me/review-requests", community_id=cid))
    rej = next(x for x in mine_rr if x["review_request_id"] == rr_b)
    assert (rej["status"], rej["author_message"]) == ("REJECTED", REJECT_MESSAGE) and REJECT_NOTE not in json.dumps(
        mine_rr
    )
    assert seen_by(erin) == erin_before and seen_by(carol) == carol_before  # nothing member-visible
    assert int(w.one("SELECT count(*) FROM challenge WHERE claim LIKE %s", "%will win the chess game%")) == 0
    audit = ok(opb.get("/api/v1/staff/audit-events", limit=50))
    assert [e["action"] for e in audit if e["action"] == "STAFF_REVIEW_REQUEST_REJECTED"] == [
        "STAFF_REVIEW_REQUEST_REJECTED"
    ]
    held_b_text = f"{DISPLAY['Frank']} will win the chess game on Friday"
    ev["review"] = {
        "held_status": 202,
        "approved": decided["status"],
        "log_after_approval": ["CHALLENGE_CREATED"],
        "audit_actions": ["STAFF_REVIEW_REQUEST_APPROVED", "STAFF_REVIEW_REQUEST_REJECTED"],
        "rejected_author_facing_only": True,
    }
    w.snapshot("4f held challenges: one approved (withdrawn after), one rejected")

    # --- 4g. eligibility: pair cap, block, switch-off (cooldown follows in phase two); preferences -----------------
    for k in range(3):
        create(f"P{k}", "Frank", "Hank", 1 * YAP, 1 * YAP)
    cap = frank.post(
        f"/api/v1/communities/{cid}/challenges",
        {
            "opponent_member_id": member_ids["Hank"],
            "claim": "Case cap: a fourth open challenge to one member.",
            "yes_criteria": "It arrives.",
            "source": "A note",
            "proposer_side": "YES",
            "proposer_stake": str(YAP),
            "asked_stake": str(YAP),
            "accept_deadline": _iso(w.now() + timedelta(hours=1)),
            "close_at": _iso(w.now() + timedelta(hours=2)),
            "prohibited_categories_confirmed": True,
        },
    )
    problem(cap, 403, "NOT_ELIGIBLE")
    for k in range(3):
        expected_log[f"P{k}"] = ["CHALLENGE_CREATED", "CHALLENGE_EXPIRED"]
        set_receipts(f"P{k}", ("Frank", "create/accept"), ("Frank", "released"))
    prefs0 = ok(carol.get(f"/api/v1/communities/{cid}/me/challenge-preferences"))
    assert prefs0["accepting_challenges"] is True and prefs0["blocked_member_ids"] == []
    put = ok(
        carol.request(
            "PUT",
            f"/api/v1/communities/{cid}/me/challenge-preferences",
            {"accepting_challenges": True, "blocked_member_ids": [member_ids["Bob"]]},
            key=True,
        )
    )
    assert put["blocked_member_ids"] == [member_ids["Bob"]]
    problem(
        carol.request(
            "PUT",
            f"/api/v1/communities/{cid}/me/challenge-preferences",
            {"accepting_challenges": True, "blocked_member_ids": [member_ids["Carol"]]},
            key=True,
        ),
        400,
        "VALIDATION_FAILED",
    )
    problem(
        carol.request(
            "PUT",
            f"/api/v1/communities/{cid}/me/challenge-preferences",
            {"accepting_challenges": True, "blocked_member_ids": [str(uuid.uuid4())]},
            key=True,
        ),
        400,
        "VALIDATION_FAILED",
    )
    assert ok(bob.get(f"/api/v1/communities/{cid}/me/challenge-preferences"))["blocked_member_ids"] == []  # own only
    ok(
        owner.request(
            "PUT",
            f"/api/v1/communities/{cid}/me/challenge-preferences",
            {"accepting_challenges": False, "blocked_member_ids": []},
            key=True,
        )
    )

    def attempt(proposer: Browser, opponent: str) -> Resp:
        return proposer.post(
            f"/api/v1/communities/{cid}/challenges",
            {
                "opponent_member_id": member_ids[opponent],
                "claim": "Case gate: the lift is repaired by Monday.",
                "yes_criteria": "The lift runs.",
                "source": "The facility note",
                "proposer_side": "YES",
                "proposer_stake": str(YAP),
                "asked_stake": str(YAP),
                "accept_deadline": _iso(w.now() + timedelta(hours=1)),
                "close_at": _iso(w.now() + timedelta(hours=2)),
                "prohibited_categories_confirmed": True,
            },
        )

    refusals = {"block": attempt(bob, "Carol"), "switch_off": attempt(erin, "Owner"), "pair_cap": cap}
    # the existing obligations between the blocked pair continue (D93): C1, C8, C10, C11 are checked through phase two

    # --- 4h. the daily creation limit: Hank's 10 challenges, the 11th is 429 with the RL-2 headers -----------------
    for k, opp in enumerate(("Bob", "Carol", "Dave", "Erin", "Frank") * 2):
        create(f"R{k}", "Hank", opp, 1, 1)  # a = c = 1 yip: the smallest challenge (M17-4)
        expected_log[f"R{k}"] = ["CHALLENGE_CREATED", "CHALLENGE_EXPIRED"]
        set_receipts(f"R{k}", ("Hank", "create/accept"), ("Hank", "released"))
    limited = attempt(hank, "Bob")
    problem(limited, 429, "RATE_LIMITED")
    assert int(limited.headers["retry-after"]) >= 1 and "ratelimit" in limited.headers
    assert "ratelimit-policy" in limited.headers and limited.params["retry_after_seconds"] >= 1
    ev["rate_limit"] = {"created_in_day": 10, "eleventh": {"status": 429, "code": "RATE_LIMITED"}}

    # --- 4i. authorization: outsiders, other community, staff, unknown id (byte-identical 404) ----------------------
    unknown = ivy.get(f"/api/v1/challenges/{uuid.uuid4()}")
    for name, who in (("non-member", ivy), ("staff", opb)):
        hid = who.get(f"/api/v1/challenges/{ch['C1']}")
        assert hid.status == 404 and norm(hid)[:2] == norm(unknown)[:2], (name, hid.body)
        for route in ("settlement", "quote?amount=1"):
            assert who.get(f"/api/v1/challenges/{ch['C1']}/{route}").status == 404, (name, route)
    for route, body in (
        ("acceptance", {"amount": "1", "terms": {"terms_version": 1, "matched_stake": "1"}}),
        ("decline", None),
        ("withdrawal", None),
        ("cancel-consent", None),
        ("confirmation", None),
        ("outcome-proposal", proposal_body("YES")),
        ("disagreement", {"reason": "no"}),
        ("decision", {"decision": "CONFIRM", "reason": "no"}),
    ):
        for who in (ivy, opb):
            assert who.post(f"/api/v1/challenges/{ch['C1']}/{route}", body).status == 404, (who.name, route)
    assert ivy.get(f"/api/v1/communities/{cid}/challenges").status == 404
    assert opb.get(f"/api/v1/communities/{cid}/challenges").status == 404
    other_member = ivy  # a member of another community only
    assert other_member.get(f"/api/v1/communities/{other_cid}/challenges").status == 200
    assert other_member.get("/api/v1/users/me/challenges").status == 200 and mine(other_member) == []
    # the lists: ACTIVE by next deadline, ENDED newest first, MINE; paging; community-scoped
    active = w.pages(owner, f"/api/v1/communities/{cid}/challenges", view="ACTIVE")
    assert [x["challenge_id"] for x in active][:1] and all(x["status"] not in TERMINAL for x in active)
    paged_ids = [
        x["challenge_id"] for x in ok(owner.get(f"/api/v1/communities/{cid}/challenges", view="ACTIVE", limit=2))
    ]
    assert paged_ids == [x["challenge_id"] for x in active][:2]
    assert {x["challenge_id"] for x in w.pages(bob, f"/api/v1/communities/{cid}/challenges", view="MINE")} == {
        ch[t] for t in meta if "Bob" in (meta[t]["proposer"], meta[t]["opponent"])
    }
    assert w.pages(owner, f"/api/v1/communities/{cid}/challenges", view="MINE") == []
    assert {x["challenge_id"] for x in w.pages(dave, f"/api/v1/communities/{cid}/challenges", view="MINE")} >= {
        ch[t] for t in ("C1", "C10", "C11", "C12", "C13")
    }  # the arbiter sees what they may decide (and parties)
    w.snapshot("4 phase one done: all creations and acceptances")

    # ============ 5. phase two: expiry, close (H5, H7), proposals, disagreements, decisions ========================
    w.jump(2 * HOUR + 120, "past every accept_deadline and close_at of phase one (not C7)")
    for tag in ("C4", "P0", "P1", "P2", *(f"R{k}" for k in range(10))):
        wait_status(tag, "EXPIRED", deadline_wait)
    for tag in ("C1", "C6", "C8", "C9", "C10", "C11", "C12", "C13", "C20", "C21"):
        wait_status(tag, "CLOSED", deadline_wait)
    assert status("C7") == "ACCEPTED"
    for tag in ("C4", "P0", "P1", "P2", *(f"R{k}" for k in range(10))):
        check_ledger(tag, LOCK, RELEASE)
    assert view(bob, "C1")["no_proposal_deadline"] and ts(view(bob, "C1")["no_proposal_deadline"]) == (
        meta["C1"]["close_at"] + NO_PROPOSAL_WINDOW
    )  # the scheduled close, not the time H7 was applied
    problem(
        carol.post(
            f"/api/v1/challenges/{ch['C1']}/acceptance",
            {"amount": str(1), "terms": {"terms_version": 1, "matched_stake": "1"}},
        ),
        409,
        "INVALID_STATE",
    )  # a second acceptance
    # SEC-CH4 cooldown: C2 declined and C4 expired (Frank → Erin within 7 days) → the same NOT_ELIGIBLE
    refusals["cooldown"] = attempt(frank, "Erin")
    shapes = {k: norm(r) for k, r in refusals.items()}
    for name, (st, body, _h) in shapes.items():
        assert (
            st == 403
            and body["code"] == "NOT_ELIGIBLE"
            and body["detail"] == ("This member is not accepting challenges right now.")
        ), (name, body)
        assert not body.get("params") and "errors" not in body, name
    ref = shapes["block"]
    for name, shape in shapes.items():  # byte-identical: status, body, headers (and header names)
        assert shape == ref, (name, shape, ref)
    distinct = {json.dumps(shape[1], sort_keys=True) for shape in shapes.values()}
    assert len(distinct) == 1
    ev["not_eligible_byte_identical"] = {
        "causes": sorted(shapes),
        "status": 403,
        "code": "NOT_ELIGIBLE",
        "bodies_distinct": len(distinct),
        "headers_equal": True,
    }
    # the C1 dispute: proposal, disagreement, the arbiter's CHANGE (decision refused first for non-arbiters)
    for who, want in ((dave, "NOT_PARTICIPANT"), (erin, "NOT_PARTICIPANT")):
        problem(who.post(f"/api/v1/challenges/{ch['C1']}/outcome-proposal", proposal_body("YES")), 403, want)
    problem(bob.post(f"/api/v1/challenges/{ch['C1']}/confirmation"), 409, "INVALID_STATE")  # nothing proposed yet
    problem(
        bob.post(f"/api/v1/challenges/{ch['C1']}/outcome-proposal", {"outcome": "YES", "evidence": []}),
        400,
        "VALIDATION_FAILED",
    )  # at least one evidence item
    assert view(bob, "C1")["actions"] == ["PROPOSE_OUTCOME"] and view(owner, "C1")["actions"] == []
    propose("C1", "Bob", "YES")
    assert view(carol, "C1")["actions"] == ["CONFIRM", "DISAGREE"] and view(bob, "C1")["actions"] == []
    for who, want in ((bob, "FORBIDDEN"),):
        problem(who.post(f"/api/v1/challenges/{ch['C1']}/confirmation"), 403, want)
        problem(who.post(f"/api/v1/challenges/{ch['C1']}/disagreement", {"reason": "mine"}), 403, want)
    for who in (dave, erin, owner):
        problem(who.post(f"/api/v1/challenges/{ch['C1']}/confirmation"), 403, "NOT_PARTICIPANT")
        problem(who.post(f"/api/v1/challenges/{ch['C1']}/disagreement", {"reason": "x"}), 403, "NOT_PARTICIPANT")
    d1 = disagree("C1", "Carol", decider="Dave")
    assert view(dave, "C1")["actions"] == ["DECIDE", "DECLINE_ARBITRATION"] and view(carol, "C1")["actions"] == []
    # D99: the dispute reason and evidence are for the parties and the arbiter only
    for outsider in (erin, owner, frank):
        dv = view(outsider, "C1")["dispute"]
        assert dv["reason"] == "" and dv["evidence"] == [] and dv["decider"]["member_id"] == member_ids["Dave"], dv
    assert d1["dispute"]["reason"] and view(dave, "C1")["dispute"]["reason"] == d1["dispute"]["reason"]
    # only the named, accepting arbiter decides
    for who in (bob, carol, erin, owner):
        problem(
            who.post(f"/api/v1/challenges/{ch['C1']}/decision", {"decision": "CONFIRM", "reason": "x"}),
            403,
            "NOT_PARTICIPANT",
        )
    problem(
        dave.post(
            f"/api/v1/challenges/{ch['C1']}/decision", {"decision": "CHANGE", "reason": "same", "outcome": "YES"}
        ),
        400,
        "VALIDATION_FAILED",
    )
    problem(
        dave.post(f"/api/v1/challenges/{ch['C1']}/decision", {"decision": "CHANGE", "reason": "no outcome"}),
        400,
        "VALIDATION_FAILED",
    )  # CHANGE needs an outcome different from the proposed one
    assert status("C1") == "DISPUTED" and posted("C1") == sorted([LOCK, ACCEPT_P, RELEASE])
    b_bob, b_carol = avail(bob), avail(carol)
    decision = decide("C1", "CHANGE", "NO", key=KEYS["c1-decide-key"])
    v = ok(decision)
    assert v["status"] == "SETTLED" and v["dispute"]["decision"]["decision"] == "CHANGE"
    assert v["dispute"]["decision"]["outcome"] == "NO" and v["dispute"]["decision"]["decided_by_kind"] == "ARBITER"
    assert (avail(bob), avail(carol)) == (b_bob, b_carol + 15 * YAP)  # the opponent wins the whole pot A + F
    dup = decide(
        "C1", "CHANGE", "NO", key=KEYS["c1-decide-key"]
    )  # a replay: the stored response, nothing applied twice
    assert dup.status == 200 and dup.headers.get("idempotent-replayed") == "true" and avail(carol) == b_carol + 15 * YAP
    problem(decide("C1", "CHANGE", "NO"), 409, "INVALID_STATE")  # a second decision (new key) is a wrong state
    check_ledger("C1", LOCK, ACCEPT_P, RELEASE, PAYOUT)
    settlement_check(
        "C1",
        kind="WINNER",
        outcome="NO",
        payouts=(0, 15 * YAP),
        decided_by="ARBITER",
        decision="CHANGE",
        void_cause=None,
        deciding="CHALLENGE_DISPUTED",
    )
    # C8: proposal and confirmation by the other party (YES: the proposer wins), between the blocked pair
    propose("C8", "Bob", "YES")
    problem(frank.post(f"/api/v1/challenges/{ch['C8']}/confirmation"), 403, "NOT_PARTICIPANT")
    v = ok(carol.post(f"/api/v1/challenges/{ch['C8']}/confirmation"))
    assert v["status"] == "SETTLED" and v["proposal"]["response"] == "CONFIRMED"
    check_ledger("C8", LOCK, ACCEPT_P, PAYOUT)
    settlement_check(
        "C8",
        kind="WINNER",
        outcome="YES",
        payouts=(12 * YAP, 0),
        decided_by="PARTIES",
        decision=None,
        void_cause=None,
        deciding="CHALLENGE_OUTCOME_PROPOSED",
    )
    expected_log["C8"] = [
        "CHALLENGE_CREATED",
        "CHALLENGE_ACCEPTED",
        "CHALLENGE_CLOSED",
        "CHALLENGE_OUTCOME_PROPOSED",
        "CHALLENGE_SETTLED",
    ]
    set_receipts(
        "C8",
        ("Bob", "create/accept"),
        ("Carol", "create/accept"),
        ("Bob", "propose"),
        ("Carol", "confirm"),
        ("Bob", "settled"),
        ("Carol", "settled"),
    )
    # C9: proposal by the opponent (NO), silence → confirmed at window_ends_at (phase three)
    propose("C9", "Frank", "NO")
    expected_log["C9"] = list(expected_log["C8"])
    set_receipts(
        "C9",
        ("Erin", "create/accept"),
        ("Frank", "create/accept"),
        ("Frank", "propose"),
        ("Erin", "settled"),
        ("Frank", "settled"),
    )
    # C10: arbiter named but not accepted → a disagreement has no decider: 48 h, then void (H15)
    propose("C10", "Bob", "YES")
    disagree("C10", "Frank", decider=None)
    problem(
        dave.post(f"/api/v1/challenges/{ch['C10']}/decision", {"decision": "CONFIRM", "reason": "x"}),
        403,
        "NOT_PARTICIPANT",
    )  # the arbiter who was not accepted is nobody here
    assert view(dave, "C10")["actions"] == [] and view(dave, "C10")["dispute"]["reason"] == ""
    # C11: the arbiter decides INVALID
    propose("C11", "Carol", "YES")
    disagree("C11", "Bob", decider="Dave")
    problem(
        dave.post(
            f"/api/v1/challenges/{ch['C11']}/decision",
            {"decision": "CONFIRM", "outcome": None, "reason": "x", "outcome_x": 1},
        ),
        400,
        "VALIDATION_FAILED",
    )
    inv = ok(decide("C11", "INVALID", None))
    assert inv["status"] == "SETTLED" and inv["dispute"]["decision"]["decision"] == "INVALID"
    check_ledger("C11", LOCK, ACCEPT_P, REFUND)
    settlement_check(
        "C11",
        kind="EVENT_VOID",
        outcome="INVALID",
        payouts=(5 * YAP, 5 * YAP),
        decided_by="ARBITER",
        decision="INVALID",
        void_cause=None,
        deciding="CHALLENGE_DISPUTED",
        reason="INVALID",
    )
    expected_log["C11"] = list(expected_log["C1"])
    set_receipts(
        "C11",
        ("Carol", "create/accept"),
        ("Bob", "create/accept"),
        ("Carol", "propose"),
        ("Bob", "disagree"),
        ("Dave", "decide"),
        ("Carol", "settled"),
        ("Bob", "settled"),
    )
    # C12 and C13: disputed with an accepted arbiter who stays silent for now
    propose("C12", "Erin", "YES")
    disagree("C12", "Bob", decider="Dave")
    propose("C13", "Frank", "YES")
    disagree("C13", "Bob", decider="Dave")
    # C20 and C21: no proposal at all (H9 later); C6 likewise
    expected_log["C6"] = ["CHALLENGE_CREATED", "CHALLENGE_ACCEPTED", "CHALLENGE_CLOSED", "CHALLENGE_SETTLED"]
    set_receipts("C6", ("Erin", "create/accept"), ("Carol", "create/accept"), ("Erin", "settled"), ("Carol", "settled"))
    w.snapshot("5 phase two: expiries, closes, proposals, disagreements, C1 CHANGE, C8 confirm, C11 INVALID")
    # the blocked pair continued: C1, C8, C10, C11 ran between Bob and Carol after the block (D93)
    assert ok(carol.get(f"/api/v1/communities/{cid}/me/challenge-preferences"))["blocked_member_ids"] == [
        member_ids["Bob"]
    ]

    # ============ 6. phase three: silence (H11), then settlement_frozen (due H9/H15 wait, H6 and H14 refused) ======
    c9_window = ts(view(owner, "C9")["proposal"]["window_ends_at"])
    w.advance_to(c9_window + timedelta(seconds=30), "C9: window_ends_at passed without a response (H11 silence)")
    wait_status("C9", "SETTLED", deadline_wait)
    v9 = view(erin, "C9")
    assert v9["proposal"]["response"] == "CONFIRMED_BY_SILENCE"
    check_ledger("C9", LOCK, ACCEPT_P, RELEASE, PAYOUT)
    settlement_check(
        "C9",
        kind="WINNER",
        outcome="NO",
        payouts=(0, 666_666),
        decided_by="PARTIES",
        decision=None,
        void_cause=None,
        deciding="CHALLENGE_OUTCOME_PROPOSED",
    )  # CH-E02: the opponent wins 666 666
    c10_agreement = ts(view(frank, "C10")["dispute"]["agreement_deadline"])
    c13_decider = ts(view(dave, "C13")["dispute"]["decider_deadline"])
    assert w.now() < c10_agreement - timedelta(hours=20) and w.now() < c13_decider - timedelta(hours=40)
    for tag in ("C10", "C12", "C13", "C6", "C20", "C21", "C7"):
        assert escrow(tag) != 0, tag
    freeze = w.admin(
        "raise-freeze",
        "--flag",
        "settlement_frozen",
        "--operator",
        operator_id,
        "--reason",
        "operator pause during the M1.7 acceptance",
    )
    # H6 refused, nothing recorded (D92); H14 refused before the deadline (503), nothing recorded
    refused(bob.post(f"/api/v1/challenges/{ch['C7']}/cancel-consent"), 503, "SETTLEMENT_FROZEN")
    refused(dave.post(f"/api/v1/challenges/{ch['C7']}/cancel-consent"), 503, "SETTLEMENT_FROZEN")
    assert view(bob, "C7")["cancel_consents"] == [] and "CONSENT_TO_CANCEL" not in view(bob, "C7")["actions"]
    refused(decide("C13", "CONFIRM", None), 503, "SETTLEMENT_FROZEN")
    assert view(dave, "C13")["actions"] == ["DECLINE_ARBITRATION"]
    assert status("C13") == "DISPUTED" and escrow("C13") == 6 * YAP
    frozen_amounts = {tag: escrow(tag) for tag in ("C10", "C12", "C13", "C6", "C20", "C21")}
    # jump past: H15 of C10 (48 h), C12/C13 (72 h) and H9 of C6, C20, C21 (close_at + 14 d): all due, none settles
    w.advance_to(
        meta["C6"]["close_at"] + NO_PROPOSAL_WINDOW + timedelta(hours=3), "C6/C20/C21 H9 and C10/C12/C13 H15 due"
    )
    time.sleep(8)  # several worker passes (0.5 s poll): a frozen wait must not settle
    for tag, want in (
        ("C10", "DISPUTED"),
        ("C12", "DISPUTED"),
        ("C13", "DISPUTED"),
        ("C6", "CLOSED"),
        ("C20", "CLOSED"),
        ("C21", "CLOSED"),
    ):
        assert status(tag) == want and escrow(tag) == frozen_amounts[tag] and settlement_rows(tag) == 0, tag
        assert REFUND not in posted(tag) and PAYOUT not in posted(tag), tag  # no terminal posting while frozen
    assert view(dave, "C13")["actions"] == [] and view(erin, "C6")["actions"] == []  # a visible wait: no actions left
    refused(
        decide("C13", "CONFIRM", None), 409, "DISPUTE_WINDOW_CLOSED"
    )  # the deadline passed; only the settling waits
    problem(erin.post(f"/api/v1/challenges/{ch['C6']}/outcome-proposal", proposal_body("YES")), 409, "INVALID_STATE")
    # the lift needs a reserve PASS (as M1.3); then the first worker cycle settles every due step unchanged
    pass_freeze = w.pass_now("before lifting settlement_frozen")
    lift = w.admin(
        "lift-freeze",
        "--flag",
        "settlement_frozen",
        "--operator",
        operator_id,
        "--reason",
        "pause over: reconciliation passed",
    )
    for tag in ("C10", "C12", "C13", "C6", "C20", "C21"):
        wait_status(tag, "SETTLED", deadline_wait)
    # H15 voids (CHALLENGE_NO_AGREEMENT): refunds A and F; H9 voids (RESOLVER_UNAVAILABLE): refunds A and F
    for tag, deciding in (("C10", "CHALLENGE_DISPUTED"), ("C12", "CHALLENGE_DISPUTED"), ("C13", "CHALLENGE_DISPUTED")):
        m = meta[tag]
        check_ledger(tag, LOCK, ACCEPT_P, REFUND, *([RELEASE] if m["A"] < m["a"] else []))
        settlement_check(
            tag,
            kind="EVENT_VOID",
            outcome="CANCELLED",
            payouts=(m["A"], m["f"]),
            decided_by="NONE",
            decision=None,
            void_cause="CHALLENGE_NO_AGREEMENT",
            deciding=deciding,
        )
        assert view(owner, tag)["dispute"]["decision"] is None  # no verdict row after H15
    for tag in ("C6", "C20", "C21"):
        m = meta[tag]
        check_ledger(tag, LOCK, ACCEPT_P, REFUND, *([RELEASE] if m["A"] < m["a"] else []))
        settlement_check(
            tag,
            kind="EVENT_VOID",
            outcome="CANCELLED",
            payouts=(m["A"], m["f"]),
            decided_by="NONE",
            decision=None,
            void_cause="RESOLVER_UNAVAILABLE",
            deciding="CHALLENGE_CLOSED",
        )
        expected_log[tag] = list(expected_log["C6"])
        set_receipts(
            tag,
            (m["proposer"], "create/accept"),
            (m["opponent"], "create/accept"),
            (m["proposer"], "settled"),
            (m["opponent"], "settled"),
        )
    expected_log["C10"] = list(expected_log["C1"])
    set_receipts(
        "C10",
        ("Bob", "create/accept"),
        ("Frank", "create/accept"),
        ("Bob", "propose"),
        ("Frank", "disagree"),
        ("Bob", "settled"),
        ("Frank", "settled"),
    )
    expected_log["C12"] = list(expected_log["C1"])
    set_receipts(
        "C12",
        ("Erin", "create/accept"),
        ("Bob", "create/accept"),
        ("Erin", "propose"),
        ("Bob", "disagree"),
        ("Erin", "settled"),
        ("Bob", "settled"),
    )
    expected_log["C13"] = list(expected_log["C1"])
    set_receipts(
        "C13",
        ("Frank", "create/accept"),
        ("Bob", "create/accept"),
        ("Frank", "propose"),
        ("Bob", "disagree"),
        ("Frank", "settled"),
        ("Bob", "settled"),
    )
    ev["settlement_frozen"] = {
        "raised": freeze,
        "lifted": lift,
        "reserve_pass_before_lift": pass_freeze,
        "waited_unchanged": sorted(frozen_amounts),
        "refused": [
            "H6 cancel-consent 503",
            "H14 decision 503 before the deadline",
            "H14 decision DISPUTE_WINDOW_CLOSED after it",
        ],
    }
    w.snapshot("6 silence H11, freeze: H9/H15 waited, lifted, settled unchanged")

    # the mutual cancel of C7 now: one consent, then both (the freeze is lifted); refunds A and F
    assert ok(dave.post(f"/api/v1/challenges/{ch['C7']}/cancel-consent"))["status"] == "ACCEPTED"
    assert ok(bob.post(f"/api/v1/challenges/{ch['C7']}/cancel-consent"))["status"] == "CANCELLED_MUTUAL"
    check_ledger("C7", LOCK, ACCEPT_P, REFUND)
    expected_log["C7"] = ["CHALLENGE_CREATED", "CHALLENGE_ACCEPTED", "CHALLENGE_CANCELLED"]
    set_receipts(
        "C7",
        ("Dave", "create/accept"),
        ("Bob", "create/accept"),
        ("Bob", "cancel-consent"),
        ("Dave", "settled"),
        ("Bob", "settled"),
    )

    # ============ 7. phase four: a decision racing the deadline; worker kill and restart; two workers ==============
    create("C14", "Carol", "Erin", 2 * YAP, 2 * YAP, accept_in=16 * 60, close_in=20 * 60, arbiter="Dave")
    accept("C14", 2 * YAP, arbiter_ok=True)
    w.jump(20 * 60 + 60, "C14 close_at")
    wait_status("C14", "CLOSED", deadline_wait)
    propose("C14", "Carol", "YES")
    disagree("C14", "Erin", decider="Dave")
    decider_deadline = ts(view(dave, "C14")["dispute"]["decider_deadline"])
    w.advance_to(decider_deadline - timedelta(seconds=5), "C14: five seconds before the decider deadline")
    # four decisions timed around the deadline (the worker polls every 0.5 s too): the challenge lock serialises them
    # with the time transition H15; whichever side wins, exactly one settlement results (contracts §3.4)
    start = time.monotonic()
    deadline_in = (decider_deadline - w.now()).total_seconds()
    results: list[Resp] = []

    def attacker(offset: float) -> Callable[[], Resp]:
        def fire() -> Resp:
            time.sleep(max(0.0, start + deadline_in + offset - time.monotonic()))
            r = dave.post(
                f"/api/v1/challenges/{ch['C14']}/decision",
                {"decision": "CHANGE", "outcome": "NO", "reason": "A close call; the log says no."},
            )
            results.append(r)
            return r

        return fire

    race(*(attacker(o) for o in (-0.15, -0.05, 0.05, 0.15)))
    wait_status("C14", "SETTLED", deadline_wait)
    ok_decisions = [r for r in results if r.status == 200]
    losers = {r.code for r in results if r.status != 200}
    assert len(ok_decisions) <= 1 and losers <= {"DISPUTE_WINDOW_CLOSED", "INVALID_STATE"}, [
        (r.status, r.code) for r in results
    ]
    assert len(results) == 4
    assert settlement_rows("C14") == 1  # exactly one settlement, whichever side won the race
    s14 = ok(carol.get(f"/api/v1/challenges/{ch['C14']}/settlement"))
    by_decision = s14["decided_by"] == "ARBITER"
    assert by_decision == bool(ok_decisions)
    if by_decision:  # the decision landed before the deadline: CHANGE → NO, the opponent (Erin) wins
        settlement_check(
            "C14",
            kind="WINNER",
            outcome="NO",
            payouts=(0, 4 * YAP),
            decided_by="ARBITER",
            decision="CHANGE",
            void_cause=None,
            deciding="CHALLENGE_DISPUTED",
        )
        check_ledger("C14", LOCK, ACCEPT_P, PAYOUT)
    else:  # H15 won: the void with exact refunds
        settlement_check(
            "C14",
            kind="EVENT_VOID",
            outcome="CANCELLED",
            payouts=(2 * YAP, 2 * YAP),
            decided_by="NONE",
            decision=None,
            void_cause="CHALLENGE_NO_AGREEMENT",
            deciding="CHALLENGE_DISPUTED",
        )
        check_ledger("C14", LOCK, ACCEPT_P, REFUND)
    expected_log["C14"] = list(expected_log["C1"])
    set_receipts(
        "C14",
        ("Carol", "create/accept"),
        ("Erin", "create/accept"),
        ("Carol", "propose"),
        ("Erin", "disagree"),
        *([("Dave", "decide")] if by_decision else []),
        ("Carol", "settled"),
        ("Erin", "settled"),
    )
    ev["race_at_deadline"] = {
        "attempts": len(results),
        "accepted_decisions": len(ok_decisions),
        "refusal_codes": sorted(c for c in losers if c),
        "settlements": 1,
        "winner": "arbiter decision" if by_decision else "H15 void",
    }

    # --- the worker is killed (SIGKILL) with due transitions pending, then restarted: each settles once ------------
    create("C15", "Frank", "Dave", 1 * YAP, 1 * YAP, accept_in=16 * 60, close_in=40 * 60)  # expires while it is down
    create("C16", "Erin", "Dave", 10 * YAP, 3 * YAP, accept_in=16 * 60, close_in=20 * 60)  # M17-3
    accept("C16", 1 * YAP)
    w.kill_worker()
    w.advance(NO_PROPOSAL_WINDOW.total_seconds() + 3 * HOUR, "C15 expiry due; C16 H7 + H9 due (worker down)")
    time.sleep(4)  # the sessions expired on the test clock and mail needs the worker: observe the rows (read only)
    st = {t: str(w.one("SELECT status::text FROM challenge WHERE id = %s", uuid.UUID(ch[t]))) for t in ("C15", "C16")}
    assert st == {"C15": "OPEN", "C16": "ACCEPTED"}, f"nothing moves without a worker: {st}"
    assert posted("C15") == [LOCK] and posted("C16") == sorted([LOCK, ACCEPT_P, RELEASE])
    w.start_worker()  # start-up pass: advance_due settles whatever is due
    w.live_all()
    wait_status("C15", "EXPIRED", deadline_wait)
    wait_status("C16", "SETTLED", deadline_wait)
    check_ledger("C15", LOCK, RELEASE)
    check_ledger("C16", LOCK, ACCEPT_P, RELEASE, REFUND)
    settlement_check(
        "C16",
        kind="EVENT_VOID",
        outcome="CANCELLED",
        payouts=(3_333_333, 1 * YAP),
        decided_by="NONE",
        decision=None,
        void_cause="RESOLVER_UNAVAILABLE",
        deciding="CHALLENGE_CLOSED",
    )
    expected_log["C15"] = ["CHALLENGE_CREATED", "CHALLENGE_EXPIRED"]
    set_receipts("C15", ("Frank", "create/accept"), ("Frank", "released"))
    expected_log["C16"] = list(expected_log["C6"])
    set_receipts("C16", ("Erin", "create/accept"), ("Dave", "create/accept"), ("Erin", "settled"), ("Dave", "settled"))
    ev["worker_restart"] = {
        "killed_with": "SIGKILL",
        "pending": ["C15 expiry", "C16 H7+H9"],
        "worker_runs": w.worker_runs,
        "settled_once": True,
    }

    # --- two workers at once on due expiries and an H9: one release, one settlement each ----------------------------
    second = w.spawn_worker("worker-m17-second")
    w.extra_workers = [second]  # type: ignore[attr-defined]
    create("C17", "Dave", "Erin", 1 * YAP, 1 * YAP, accept_in=16 * 60, close_in=40 * 60)
    create("C18", "Dave", "Bob", 1 * YAP, 1 * YAP, accept_in=16 * 60, close_in=40 * 60)
    create("C22", "Erin", "Frank", 4 * YAP, 4 * YAP, accept_in=16 * 60, close_in=20 * 60)
    accept("C22", 4 * YAP)
    w.jump(NO_PROPOSAL_WINDOW.total_seconds() + 3 * HOUR, "C17/C18 expiry and C22 H7 + H9 due for two workers")
    for tag, want in (("C17", "EXPIRED"), ("C18", "EXPIRED"), ("C22", "SETTLED")):
        wait_status(tag, want, deadline_wait)
    time.sleep(3)  # both workers keep running: a repeated pass is a no-op
    check_ledger("C17", LOCK, RELEASE)
    check_ledger("C18", LOCK, RELEASE)
    check_ledger("C22", LOCK, ACCEPT_P, REFUND)
    settlement_check(
        "C22",
        kind="EVENT_VOID",
        outcome="CANCELLED",
        payouts=(4 * YAP, 4 * YAP),
        decided_by="NONE",
        decision=None,
        void_cause="RESOLVER_UNAVAILABLE",
        deciding="CHALLENGE_CLOSED",
    )
    for tag in ("C17", "C18"):
        expected_log[tag] = ["CHALLENGE_CREATED", "CHALLENGE_EXPIRED"]
        set_receipts(tag, ("Dave", "create/accept"), ("Dave", "released"))
    expected_log["C22"] = list(expected_log["C6"])
    set_receipts(
        "C22", ("Erin", "create/accept"), ("Frank", "create/accept"), ("Erin", "settled"), ("Frank", "settled")
    )
    second.send_signal(signal.SIGTERM)
    second.wait(timeout=30)
    w.extra_workers = []  # type: ignore[attr-defined]
    ev["two_workers"] = {"workers": 2, "challenges": ["C17", "C18", "C22"], "duplicate_postings": 0}
    w.snapshot("7 race at the deadline, worker restart, two workers")

    # ============ 8. every challenge terminal; escrows empty; no duplicate settlement, refund or release ============
    non_terminal = w.q(
        "SELECT id::text FROM challenge WHERE status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED',"
        "'CANCELLED_MUTUAL')"
    )
    assert non_terminal == [], non_terminal
    assert int(w.one("SELECT count(*) FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND balance <> 0")) == 0
    assert (
        w.q(
            "SELECT challenge_id FROM settlement WHERE challenge_id IS NOT NULL "
            "GROUP BY challenge_id HAVING count(*) > 1"
        )
        == []
    )
    assert (
        w.q(
            "SELECT challenge_id, kind FROM posting WHERE challenge_id IS NOT NULL AND kind IN "
            "('CHALLENGE_RELEASE','REFUND','SETTLEMENT') GROUP BY challenge_id, kind HAVING count(*) > 1"
        )
        == []
    )
    assert (
        w.q(
            "SELECT challenge_id FROM posting WHERE challenge_id IS NOT NULL AND kind IN ('REFUND','SETTLEMENT') "
            "GROUP BY challenge_id HAVING count(*) > 1"
        )
        == []
    )  # at most one terminal posting
    all_ids = {r[0] for r in w.q("SELECT id::text FROM challenge")}
    assert all_ids == set(ch.values()), (len(all_ids), len(ch))
    settled_ids = {r[0] for r in w.q("SELECT id::text FROM challenge WHERE status = 'SETTLED'")}
    assert settled_ids == set(paths), settled_ids ^ set(paths)
    for tag, st in (
        ("C2", "DECLINED"),
        ("C19", "DECLINED"),
        ("C3", "WITHDRAWN"),
        ("H1", "WITHDRAWN"),
        ("C4", "EXPIRED"),
        ("C5", "CANCELLED_MUTUAL"),
        ("C7", "CANCELLED_MUTUAL"),
    ):
        assert status(tag) == st, tag
        assert settlement_rows(tag) == 0
    # the members' balances: the baseline plus the independent net of every challenge (all terminal, nothing locked)
    for name in ("Bob", "Carol", "Dave", "Erin", "Frank", "Hank"):
        assert avail(people[name]) == baseline[name] + nets[name], (
            name,
            avail(people[name]),
            baseline[name],
            nets[name],
        )
    ev["independent_nets_yip"] = dict(sorted(nets.items()))
    w.snapshot("8 all challenges terminal")

    # ============ 9. the community log, receipts, schemas, both settlement commitments (libs/canonical) ==============
    items = log_entries()
    by_challenge: dict[str, list[str]] = {}
    for e in items:
        if e["entry"]["type"].startswith("CHALLENGE_"):
            by_challenge.setdefault(e["payload"]["challenge_id"], []).append(e["entry"]["type"])
    for tag, want in expected_log.items():
        assert by_challenge.get(ch[tag]) == want, (tag, by_challenge.get(ch[tag]), want)
    assert set(by_challenge) == {ch[t] for t in expected_log}, set(by_challenge) ^ {ch[t] for t in expected_log}
    # payloads: CREATED terms, ACCEPTED amounts, SETTLED outcome and payouts (independent expectations)
    for tag, m in meta.items():
        if tag not in expected_log:
            continue
        mine_ = [e for e in items if e["payload"] and e["payload"].get("challenge_id") == ch[tag]]
        created_p = next(e["payload"] for e in mine_ if e["entry"]["type"] == "CHALLENGE_CREATED")
        assert (int(created_p["a"]), int(created_p["c"])) == (m["a"], m["c"]) and created_p["arbiter"] == (
            cmids[m["arbiter"]] if m["arbiter"] else None
        ), (tag, created_p)
        assert created_p["proposer"] == cmids[m["proposer"]] and created_p["opponent"] == cmids[m["opponent"]], tag
        for e in mine_:
            p = e["payload"]
            if e["entry"]["type"] == "CHALLENGE_ACCEPTED":
                assert (int(p["accepted"]), int(p["matched"]), int(p["released"])) == (
                    m["f"],
                    m["A"],
                    m["a"] - m["A"],
                ), tag
            if e["entry"]["type"] == "CHALLENGE_SETTLED":
                r_ = m["result"]
                assert (p["outcome"], p["decided_by"], p["decision"], p["void_cause"]) == (
                    r_["outcome"],
                    r_["decided_by"],
                    r_["decision"],
                    r_["void_cause"],
                ), (tag, p)
                assert (int(p["payout_proposer"]), int(p["payout_opponent"])) == tuple(r_["payouts"]), (tag, p)
            if e["entry"]["type"] == "CHALLENGE_CANCELLED":
                assert (int(p["refund_proposer"]), int(p["refund_opponent"])) == (m["A"], m["f"]), tag
            if e["entry"]["type"] in ("CHALLENGE_DECLINED", "CHALLENGE_WITHDRAWN", "CHALLENGE_EXPIRED"):
                assert int(p["released"]) == m["a"], tag
    assert "probability" not in json.dumps(items), "a probability reached the community log (D94)"
    for tag in expected_receipts:
        check_receipts(tag)
    # the receipts of every member, from the API (own receipts only), with the head each was issued under
    receipts: list[dict[str, Any]] = []
    for name in ("Bob", "Carol", "Dave", "Erin", "Frank", "Hank"):
        b = people[name]
        for r in w.pages(b, "/api/v1/users/me/receipts", community_id=cid):
            if r["kind"] == "CHALLENGE":
                receipts.append({"who": name, **r})
    foreign = receipts[0]
    assert (
        people["Dave" if foreign["who"] != "Dave" else "Bob"].get(f"/api/v1/receipts/{foreign['receipt_id']}").status
        == 404
    )
    assert ivy.get(f"/api/v1/receipts/{foreign['receipt_id']}").status == 404  # recipient only (PRV-T3)
    latest = ok(owner.get(f"/api/v1/communities/{cid}/log/heads/latest"))
    heads = [{k: latest[k] for k in ("record", "key_id", "signature")}]
    rec_in = []
    for r in receipts:
        got = ok(people[r["who"]].get(f"/api/v1/receipts/{r['receipt_id']}"))
        assert "text" not in json.dumps(got["record"]).lower() and "reason" not in json.dumps(got["record"]).lower()
        rec_in.append(
            {
                "envelope": {k: got[k] for k in ("record", "key_id", "signature")},
                "item_id": got["record"]["item_id"],
                "recipient": got["record"]["recipient"],
            }
        )
        heads.append({k: got["head"][k] for k in ("record", "key_id", "signature")})
    rows_ = {
        str(c): {"input_commitment": bytes(a).hex(), "output_commitment": bytes(o).hex()}
        for c, a, o in w.q(
            "SELECT challenge_id, input_commitment, output_commitment FROM settlement WHERE challenge_id IS NOT NULL"
        )
    }
    vin, vout = w.tmp / "verify-in.json", w.tmp / "verify-out.json"
    vin.write_text(
        json.dumps(
            {
                "operator_id": OPERATOR_ID,
                "community_id": cid,
                "key_set": keys,
                "items": items,
                "heads": heads,
                "receipts": rec_in,
                "rules": {},
                "settlement_rows": rows_,
                "challenge_paths": paths,
            }
        ),
        encoding="utf-8",
    )
    vr = subprocess.run(
        [str(BACKEND_BIN / "python"), "-I", str(VERIFY_SCRIPT), str(vin), str(vout)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert vr.returncode == 0, vr.stdout + vr.stderr
    verified = json.loads(vout.read_text(encoding="utf-8"))
    assert {c["challenge_id"] for c in verified["challenges"]} == settled_ids == set(paths)
    assert len(verified["receipts"]) == len(receipts) and verified["schema_validated"]["log_entries"] == len(items)
    kinds = Counter(c["deciding_entry_type"] for c in verified["challenges"])
    assert kinds == Counter(paths.values()), (kinds, Counter(paths.values()))
    assert set(kinds) == {"CHALLENGE_OUTCOME_PROPOSED", "CHALLENGE_CLOSED", "CHALLENGE_DISPUTED"}  # D90, every path
    ev["canonical_verification"] = {
        "log": verified["log"],
        "schema_validated": verified["schema_validated"],
        "receipts_verified": len(verified["receipts"]),
        "settled_challenges_verified": len(verified["challenges"]),
        "deciding_entries": dict(sorted(kinds.items())),
        "commitments": {
            aliases[c["challenge_id"]]: {
                "deciding_entry": c["deciding_entry_type"],
                "input_commitment": c["input_commitment"],
                "output_commitment": c["output_commitment"],
            }
            for c in sorted(verified["challenges"], key=lambda c: aliases[c["challenge_id"]])
        },
    }
    # the settlement view's log_index and entry hashes are the verified log's
    for tag in (t for t in meta if ch[t] in paths):
        idx = next(
            e["entry"]["index"]
            for e in items
            if e["entry"]["type"] == "CHALLENGE_SETTLED" and e["payload"]["challenge_id"] == ch[tag]
        )
        assert ok(people[meta[tag]["proposer"]].get(f"/api/v1/challenges/{ch[tag]}/settlement"))["log_index"] == int(
            idx
        )

    # ============ 10. the leak crawl: every challenge as every other member and as staff ============================
    viewers = ("Owner", "Bob", "Carol", "Dave", "Erin", "Frank", "Hank")
    crawled = 0
    secret_texts = (STAFF_NOTE, REJECT_NOTE, "matched_categories", "MEMBER_NAMED")
    for tag, chid in ch.items():
        m = meta[tag]
        party = {m["proposer"], m["opponent"]}
        for name in viewers:
            b = people[name]
            for route in ("", "/settlement", "/quote?amount=1"):
                r = b.get(f"/api/v1/challenges/{chid}{route}")
                crawled += 1
                text = r.raw.decode("utf-8", "replace")
                flat = text.replace(" ", "")
                assert r.status in (200, 403, 404, 409, 422), (tag, name, route, r.status)
                for secret in (*secret_texts, held_b_text):
                    assert secret not in text, (tag, name, route, secret)
                for marker, allowed in texts.items():  # dispute and decision texts: parties and the decider only (D99)
                    if marker in text:
                        assert texts_of[marker] == chid and route == "" and name in allowed, (tag, name, marker)
                if route == "" and r.status == 200:
                    v = json.loads(r.raw)["data"]
                    want = private_probabilities.get((tag, name))
                    if name in party:
                        assert v.get("my_probability") == want, (tag, name)
                    else:
                        assert v.get("my_probability") is None, (tag, name)
                    for other_name in party - {name}:
                        theirs = private_probabilities.get((tag, other_name))
                        if theirs is not None and theirs != want:
                            assert f'"my_probability":{theirs}' not in flat, (tag, name)
                    assert v["actions"] == [], (tag, name)  # every challenge is terminal now
                    if name not in party:
                        d = v["dispute"]
                        decider_sees = d is not None and d["decider"] and d["decider"]["member_id"] == member_ids[name]
                        assert d is None or decider_sees or (d["reason"] == "" and d["evidence"] == []), (tag, name)
        for who in (ivy, opb):  # staff and the non-member: 404 for every challenge route
            for route in ("", "/settlement"):
                assert who.get(f"/api/v1/challenges/{chid}{route}").status == 404, (who.name, tag, route)
                crawled += 1
    for name in viewers:  # community-wide surfaces: lists, activity, the log, own receipts, preferences
        b = people[name]
        for path in (
            f"/api/v1/communities/{cid}/challenges?view=ACTIVE",
            f"/api/v1/communities/{cid}/challenges?view=ENDED",
            f"/api/v1/communities/{cid}/challenges?view=MINE",
            "/api/v1/users/me/challenges",
            f"/api/v1/communities/{cid}/activity",
            f"/api/v1/communities/{cid}/log/entries",
            "/api/v1/users/me/receipts",
            f"/api/v1/communities/{cid}/me/challenge-preferences",
        ):
            r = b.get(path)
            crawled += 1
            assert r.status == 200, (name, path, r.status)
            text = r.raw.decode("utf-8", "replace")
            lists = (
                "challenges" in path and "preferences" not in path
            )  # a list carries the caller's own view of a challenge
            for secret in (*secret_texts, held_b_text):
                assert secret not in text, (name, path, secret)
            for marker, allowed in texts.items():
                assert marker not in text or (lists and name in allowed), (name, path, marker)
            if "log/entries" in path or "activity" in path:
                assert "my_probability" not in text and "party_probability" not in text, (name, path)
    ev["leak_crawl"] = {
        "challenges": len(ch),
        "member_viewers": len(viewers),
        "staff_and_non_member_viewers": 2,
        "requests": crawled,
        "private_markers": len(texts) + len(secret_texts) + 1,
        "findings": 0,
        "probabilities_own_only": True,
        "staff_and_non_member_404": True,
    }

    # ============ 11. withdrawal FINAL on chain ======================================================================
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
    w.snapshot("11 withdrawal FINAL")

    # ============ 12. invariant_check and the reserve reconciliation =============================================
    rec = w.pass_now("final")
    assert rec["chain_balance"] == rec["mirror_balance"], rec
    inv = w.admin("invariant-check")
    assert inv["ok"] is True, inv
    assert int(w.one("SELECT count(*) FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND balance <> 0")) == 0
    ev["reconciliation"] = {"gateway_run": rec, "invariant_check": {"ok": inv["ok"], "failures": inv["failures"]}}
    ev["heights"] = heights
    ev["challenges"] = {
        tag: {
            "id": ch[tag],
            "proposer": m["proposer"],
            "opponent": m["opponent"],
            "arbiter": m["arbiter"],
            "a": m["a"],
            "c": m["c"],
            **({"F": m["f"], "A": m["A"], "released_at_acceptance": m["a"] - m["A"]} if "A" in m else {}),
            "status": status(tag),
            "result": m.get("result"),
            "log": by_challenge.get(ch[tag]),
            "postings": posted(tag),
            "receipts": receipt_labels(tag),
        }
        for tag, m in sorted(meta.items())
    }
    ev["receipt_note_for_coordinator"] = (
        "asserted: the table of contracts section 14; tolerated extra: the proposer's 'released' receipt at a partial "
        "acceptance (a later H2 addition)"
    )
    ev["final"] = {
        "chain": {"hot": w.adapter.account(w.hot).balance, "height": w.adapter.network_identity().height},
        "ledger_reserve_mirror_db": -int(
            w.one("SELECT sum(balance) FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES')")
        ),
        "process_runs": {"api": w.api_runs, "worker": w.worker_runs, "worker_second": 1, "gateway": w.gateway_runs},
        "frozen_flags": w.q("SELECT name FROM system_flag WHERE active"),
        "challenges": len(ch),
        "settled": len(settled_ids),
    }
    assert ev["final"]["frozen_flags"] == []
    assert ev["final"]["chain"]["hot"] == ev["final"]["ledger_reserve_mirror_db"]
