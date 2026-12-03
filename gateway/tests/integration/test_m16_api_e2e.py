"""M1.6 acceptance over HTTP on the REAL pinned localnet (T-ACC-M16; M1.6 integration contracts §10 "I", §12 item 5;
the M1.3 scenario and the M1.5 acceptance stay the regressions next to it).

Real processes, as deployed: PostgreSQL 18, ``yapbet-migrate`` (the template), ``yapbet-api`` (uvicorn),
``yapbet-worker`` (chain ingest, withdrawals, ``advance_due`` with the M1.6 wiring: consent and review-request expiry
and the names-hidden ``hidden_aggregates`` batch at every ``:00``/``:30`` boundary, retention, outbox with the
development file mail sink), ``yapbet-gateway serve`` against the pinned 4-validator + full-node YapChain localnet.
Every member and staff action goes through the public HTTP API; operator steps through ``yapbet-admin``; chain steps
through the YapChain CLI and the node RPC.

The flow: deposits on chain (sealed codes) and welcome grants; an **Open** market whose creator declares (D76) with
participants declaring ``YES``/``NO``/``UNSURE``, a zero-stake forecaster with revisions; a **names-hidden** market
about a subject (draft → the subject's consent → open); a submission **held** by screening and approved by staff
(audit-only, D79); staked predictions in both visibilities with quotes (``CURRENT_POOL`` / ``PUBLISHED_BATCH``); the
batch published by the worker at a boundary (test clock); close with C3 commitments; settlement of the Open and the
names-hidden market and one creator-cancel void; receipts, the community log, the Open C3/C5 recomputation and the
names-hidden members' own inclusion proofs verified with ``libs/canonical``; forecast scores written (D73); a
withdrawal ``FINAL`` on chain; ``invariant_check`` and the gateway reconciliation PASS; a leak crawl of the names-hidden
market as every other member (no foreign identity, pseudonym mapping, stake or declaration).

FAKE here (stated in the evidence): email delivery (``outbox.jsonl``), the test clock (owner-role offset of
``yb_now()``), test-generated keys and secrets, fictional users, the genesis-funded localnet key ``alice`` as the
faucet stand-in. No fake chain, no SQL write to a domain table; database reads only observe and are labelled.

Evidence: ``$YAPBET_M16_EVIDENCE`` (default: the test's tmp dir), sanitized — no codes, tokens, e-mail addresses,
deposit codes, cookies or secrets; real-chain identifiers and heights only.
"""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_m12_e2e import BACKEND_BIN, FEE_FLOAT_MEMO, GRANT_MEMO, YAP, new_key, wait
from tests.integration.test_m13_api_e2e import DAY, OPERATOR_ID, VERIFY_SCRIPT, Browser, ok, problem, scenario_world
from tests.integration.test_m15_api_e2e import M15, _bootstrap
from tests.pgharness import GatewayTestDb
from yapbet_gateway.pin import YapChainPin

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]

W = "/api/v1/users/me/wallet"
_CODE_PATH = re.compile(r"/(invitations)/[A-Za-z0-9_-]{8,}")


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class M16(M15):
    """The M1.5 scenario world (passkeys unused here) with the M1.6 helpers."""

    def pages(self, b: Browser, path: str, **query: Any) -> list[Any]:
        out: list[Any] = []
        cursor: str | None = None
        while True:
            r = b.get(path, **query, **({"cursor": cursor} if cursor else {}))
            assert r.status == 200, f"{path}: {r.status} {r.body}"
            body = json.loads(r.raw)
            out += body["data"]
            cursor = body.get("next_cursor")
            if not cursor:
                return out

    def member_id(self, viewer: Browser, cid: str, name: str) -> str:
        rows = self.pages(viewer, f"/api/v1/communities/{cid}/members")
        return str(next(r["member"]["member_id"] for r in rows if r["member"]["display_name"] == name))

    def market_status(self, mid: str) -> str:
        return str(self.one("SELECT status::text FROM market WHERE id = %s", uuid.UUID(mid)))


def _sanitize(w: M16) -> None:
    for r in w.requests:
        r["path"] = _CODE_PATH.sub(r"/\1/<code>", str(r["path"]))
    text = json.dumps(w.evidence, default=str)
    for b in w.browsers.values():
        assert not b.email or b.email not in text, "an e-mail address reached the evidence"
    assert "@" not in text, "an address-like value reached the evidence"
    assert "#t=" not in text and "csrf" not in text.lower() and "cookie" not in text.lower()
    for secret_key in ('"signup_ticket":', '"deposit_code":', '"token":', '"handle":', '"csrf_token":'):
        assert secret_key not in text.replace(" ", ""), secret_key
    w.evidence["sanitized_checks"] = [
        "no e-mail address (no at-sign anywhere)", "no login link token", "no session or request-forgery token",
        "no sign-up ticket", "no deposit code", "no secret or key file content",
    ]  # fmt: skip


@pytest.fixture
def m16(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[M16]:
    with scenario_world(M16, gateway_db, pin, tmp_path, evidence_var="YAPBET_M16_EVIDENCE",
                        evidence_name="m16-evidence.json", finish=_sanitize) as w:  # fmt: skip
        yield w


def _market_body(w: M16, question: str, *, close_in: timedelta, **extra: Any) -> dict[str, Any]:
    close = w.now() + close_in
    return {
        "question": question,
        "yes_criteria": "The team announces it in the weekly notes.",
        "source": "The weekly notes",
        "close_at": _iso(close),
        "resolve_by": _iso(close + timedelta(days=3)),
        "ambiguity_rule": "INVALID",
        "prohibited_categories_confirmed": True,
        "influence_declaration": "NO",
        **extra,
    }


def test_m16_acceptance_over_http_on_the_real_localnet(m16: M16) -> None:
    w = m16
    ev = w.evidence
    ev["real_chain"] = True
    ev["pin"] = {"repository": w.pin.repository, "commit": w.pin.commit,
                 "images": sorted(i.image for i in w.pin.images.values())}  # fmt: skip
    ev["fake_vs_real"] = {
        "real": ["YapChain localnet at the pin (4 validators + own full node)", "gateway signing via the CLI bridge",
                 "PostgreSQL 18", "yapbet-api (uvicorn) over HTTP", "yapbet-worker (advance_due with the M1.6 "
                 "wiring: hidden_aggregates, consent and review-request expiry)", "yapbet-gateway serve",
                 "yapbet-admin (CLI)"],
        "fake": ["email delivery: development file sink outbox.jsonl", "test clock (owner-role offset of yb_now())",
                 "test-generated keys and secrets", "fictional users", "localnet genesis key 'alice' as the faucet"],
        "observed_from_db_not_written": ["chain_tx rows", "market status", "forecast_score rows",
                                         "pseudonym labels and cmids (as leak markers only)", "settlement commitments",
                                         "stored rules salt"],
    }  # fmt: skip
    heights: dict[str, int] = {}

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

    # ============ 1. reserve funding (grant budget, fee float) ======================================================
    grant_fund = w.send("alice", w.hot, 600 * YAP, memo=GRANT_MEMO)  # five 100 YAP grants and a margin
    fee_fund = w.send("carol", w.hot, 20 * YAP, memo=FEE_FLOAT_MEMO)
    heights["grant_budget_funding"] = w.executed(grant_fund)
    heights["operator_fee_float"] = w.executed(fee_fund)

    def deposit(txid: str) -> Any:
        rows = w.q("SELECT status::text, purpose::text, user_id::text FROM deposit WHERE yap_tx_id = %s",
                   bytes.fromhex(txid))  # fmt: skip
        return rows[0] if rows else None

    wait(lambda: deposit(grant_fund) is not None and deposit(fee_fund) is not None
         and deposit(grant_fund)[0] == deposit(fee_fund)[0] == "CREDITED", 120, "funding credited")  # fmt: skip
    w.snapshot("1 funding")

    # ============ 2. people, community (≥ 4 active members for names hidden), grants ==============================
    owner = w.sign_up("Owner")
    community = ok(owner.post("/api/v1/communities", {
        "name": "Office forecasts", "locale": "en", "description": "Weekly questions.",
        "policy": {"min_stake": str(1 * YAP), "stake_cap": str(200 * YAP), "dispute_window": "PT24H",
                   "challenges_enabled": True, "members_may_invite": False},
    }), 201)  # fmt: skip
    cid = community["community_id"]
    w.advance(7 * DAY + 1, "SEC-GR3: community older than 24 h, inviter account older than 7 days")
    w.log_in(owner)
    invite = ok(owner.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 10, "expires_in": "P30D"}), 201)
    hrv = ok(w.browser("Anon").get(f"/api/v1/invitations/{invite['code']}")).get("house_rules_version", 1)
    people: dict[str, Browser] = {}
    grants: dict[str, str] = {}
    for name in ("Bob", "Carol", "Dave", "Erin", "Frank"):
        b = w.sign_up(name)
        joined = ok(b.post(f"/api/v1/invitations/{invite['code']}/join", {"house_rules_version": hrv}), 201)
        grants[name] = joined["welcome_grant"]["status"]
        people[name] = b
    bob, carol, dave, erin, frank = (people[n] for n in ("Bob", "Carol", "Dave", "Erin", "Frank"))
    ev["community"] = {"community_id": cid, "members": 6, "welcome_grants": grants}
    w.snapshot("2 community, joins, grants")

    # ============ 3. deposits on chain (sealed codes), Bob's withdrawal address ==================================
    # the members' own wallet: a new key of the localnet's dev wallet funded by the faucet stand-in (a plain chain
    # transfer, not a deposit); the genesis keys bob/carol hold little and are shared by the other localnet tests
    payer = f"m16members{uuid.uuid4().hex[:6]}"
    w.cfg["addresses"][payer] = new_key(w.cfg, w.pin.yapchain_image.image, payer)
    heights["member_wallet_funded"] = w.executed(w.send("alice", w.addr[payer], 200 * YAP))
    w.step_up(bob)
    aid = ok(bob.post(f"{W}/addresses", {"address": w.addr["bob"], "label": "own CLI wallet"}), 201)["address_id"]
    w.advance(2 * DAY, "the address is older than 24 h before a deposit verifies it")
    deposits: dict[str, dict[str, Any]] = {}
    for b, amount in ((bob, 20 * YAP), (carol, 40 * YAP), (dave, 30 * YAP)):
        w.log_in(b)
        code = ok(b.get(f"{W}/deposit-instructions"))["deposit_code"]
        sender = "bob" if b is bob else payer  # Bob's deposit comes from his registered address (verifies it)
        txid = w.send(sender, w.hot, amount, memo=code)  # attribution by the member's sealed code (memo)
        h = w.executed(txid)
        wait(lambda txid=txid, b=b: deposit(txid) == ("CREDITED", "MEMBER", b.user_id), 120, f"{b.name} credited")
        deposits[b.name] = {"yap_tx_id": txid, "height": h, "amount": amount}
        heights[f"deposit_{b.name.lower()}"] = h
    for b in (erin, frank, owner):
        w.log_in(b)
    ev["deposits"] = deposits
    w.snapshot("3 deposits on chain")

    # ============ 4. an Open market with declarations; a zero-stake forecaster with revisions ======================
    m_open = ok(owner.post(f"/api/v1/communities/{cid}/markets",
                           _market_body(w, "Will the release ship before Friday?", close_in=timedelta(hours=5))),
                201)  # fmt: skip
    mo = m_open["market_id"]
    assert m_open["creator_influence_declaration"] == "NO" and m_open["visibility"] == "OPEN"
    problem(bob.post(f"/api/v1/markets/{mo}/predictions", {"side": "YES", "stake": str(10 * YAP)}), 422,
            "INFLUENCE_DECLARATION_REQUIRED")  # D76: no silent default  # fmt: skip
    receipts: list[dict[str, str]] = []

    def predict(b: Browser, mid: str, side: str, stake: int, **extra: Any) -> dict[str, Any]:
        data = ok(b.post(f"/api/v1/markets/{mid}/predictions", {"side": side, "stake": str(stake), **extra}), 201)
        receipts.append({"who": b.name, "market_id": mid, "receipt_id": data["receipt"]["receipt_id"]})
        return dict(data)

    def forecast(b: Browser, mid: str, p: int | None, **extra: Any) -> dict[str, Any]:
        data = ok(b.post(f"/api/v1/markets/{mid}/forecast-revisions", {"probability": p, **extra}), 201)
        receipts.append({"who": b.name, "market_id": mid, "receipt_id": data["receipt"]["receipt_id"]})
        return dict(data)

    empty_quote = ok(carol.get(f"/api/v1/markets/{mo}/quote", side="NO", stake=str(5 * YAP)))
    assert empty_quote["basis"] == "NONE"  # nothing staked yet: no estimate
    predict(bob, mo, "YES", 20 * YAP, probability=70, influence_declaration="YES")
    predict(carol, mo, "NO", 10 * YAP, probability=35, influence_declaration="NO")
    forecast(dave, mo, 55, influence_declaration="UNSURE")  # zero-stake (D47/D64)
    forecast(dave, mo, 60)
    forecast(dave, mo, 62)
    rows = ok(owner.get(f"/api/v1/markets/{mo}/predictions"))
    assert sorted((r["member"]["display_name"], r["influence_declaration"]) for r in rows) == [
        ("Bob", "YES"),
        ("Carol", "NO"),
    ]
    pool = ok(owner.get(f"/api/v1/markets/{mo}"))["pool"]
    assert pool["total"] == str(30 * YAP) and pool["forecast_count"] == 3  # zero-stake counts only here
    quote_open = ok(carol.get(f"/api/v1/markets/{mo}/quote", side="NO", stake=str(5 * YAP)))
    assert quote_open["basis"] == "CURRENT_POOL"
    w.snapshot("4 open market, predictions, zero-stake forecasts")

    # ============ 5. names-hidden market about a subject: draft → consent → open ================================
    erin_member = w.member_id(owner, cid, "Erin")
    m_nh = ok(owner.post(f"/api/v1/communities/{cid}/markets", _market_body(
        w, "Will Erin's team adopt the new build tool this quarter?", close_in=timedelta(hours=5),
        visibility="NAMES_HIDDEN", subject_member_id=erin_member)), 201)  # fmt: skip
    mh = m_nh["market_id"]
    assert m_nh["status"] == "PENDING_CONSENT"
    problem(bob.get(f"/api/v1/markets/{mh}"), 404, "NOT_FOUND")  # nobody but creator and subject (D69)
    draft = ok(erin.get(f"/api/v1/markets/{mh}"))["consent_draft"]
    opened = ok(erin.post(f"/api/v1/markets/{mh}/consent", {"draft_hash": draft["draft_hash"]}))
    assert opened["status"] == "OPEN" and opened["visibility"] == "NAMES_HIDDEN"
    problem(erin.post(f"/api/v1/markets/{mh}/predictions", {"side": "NO", "stake": str(YAP),
                                                           "influence_declaration": "YES"}),
            403, "SUBJECT_CANNOT_PREDICT")  # fmt: skip
    predict(bob, mh, "YES", 15 * YAP, probability=65, influence_declaration="NO")
    predict(carol, mh, "NO", 8 * YAP, influence_declaration="UNSURE")
    predict(dave, mh, "YES", 5 * YAP, probability=60, influence_declaration="NO")
    forecast(frank, mh, 40, influence_declaration="NO")  # zero-stake in names hidden
    forecast(bob, mh, 70)  # a revision
    assert ok(frank.get(f"/api/v1/markets/{mh}/quote", side="YES", stake=str(2 * YAP)))["basis"] == "NONE"  # no batch
    assert ok(owner.get(f"/api/v1/markets/{mh}/predictions")) == []  # the fixed empty page
    w.snapshot("5 names-hidden market, consent, hidden predictions")

    # ============ 6. a held submission approved by staff (audit-only, D79), then cancelled by its creator ========
    held = carol.post(
        f"/api/v1/communities/{cid}/markets",
        _market_body(w, "Will Ivan be arrested for speeding this year?", close_in=timedelta(hours=5)),
    )
    assert held.status == 202, held.body
    rr = held.data["review_request_id"]
    log_before = len(w.pages(owner, f"/api/v1/communities/{cid}/log/entries"))
    opb = w.browser("Operator")
    opb.email = operator_email
    w.log_in(opb)
    queue = ok(opb.get("/api/v1/staff/review-requests"))
    assert [q["review_request"]["review_request_id"] for q in queue] == [rr]
    decided = ok(
        opb.post(
            f"/api/v1/staff/review-requests/{rr}/decision",
            {"decision": "APPROVE", "staff_note": "A traffic fine of a public figure is fine here."},
        )
    )
    assert decided["status"] == "APPROVED"
    m_held = decided["created_item"]["id"]
    audit = ok(opb.get("/api/v1/staff/audit-events", limit=50))
    approved = [e for e in audit if e["action"] == "STAFF_REVIEW_REQUEST_APPROVED"]
    assert len(approved) == 1 and approved[0]["target"] == {"type": "REVIEW_REQUEST", "id": rr}
    entries = w.pages(owner, f"/api/v1/communities/{cid}/log/entries")[log_before:]
    assert [e["record"]["entry"]["type"] for e in entries] == ["MARKET_OPENED"]  # publication only (D79)
    cancelled = ok(carol.post(f"/api/v1/markets/{m_held}/cancellation", {"reason": "Wrong question after all."}))
    assert cancelled["status"] == "SETTLED"
    ev["review"] = {
        "held_status": 202,
        "decision": decided["status"],
        "log_after_approval": ["MARKET_OPENED"],
        "audit_actions": ["STAFF_REVIEW_REQUEST_APPROVED"],
        "creator_cancel": cancelled["status"],
    }
    w.snapshot("6 held submission approved, creator-cancel void")

    # ============ 7. the boundary batch published by the worker (test clock) =====================================
    now = w.now()
    boundary = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0) + timedelta(minutes=30)
    w.advance((boundary - now).total_seconds() + 2, "past the next :00/:30 boundary (hidden_aggregates)")
    # the API shows a withheld placeholder as of the latest boundary until the worker stored the batch: observe the
    # stored row (read only) to know the worker ran, then read the batch through the API
    stored = "SELECT as_of FROM market_published_aggregate WHERE market_id = %s"
    wait(lambda: w.q(stored, uuid.UUID(mh)) == [(boundary,)], 90, "the worker's boundary batch")
    agg = ok(frank.get(f"/api/v1/markets/{mh}"))["aggregates"]
    assert agg["shown"] is True and agg["predictors"] == "RANGE_3_4" and agg["final"] is False
    quote_hidden = ok(frank.get(f"/api/v1/markets/{mh}/quote", side="YES", stake=str(2 * YAP)))
    assert quote_hidden["basis"] == "PUBLISHED_BATCH"  # the quote reads the stored batch (D31, PRV-A4)
    ev["quotes"] = {"open": {k: quote_open[k] for k in ("basis", "estimated_multiplier")},
                    "names_hidden": {k: quote_hidden.get(k) for k in ("basis", "estimated_multiplier")}}  # fmt: skip
    ev["aggregates_at_boundary"] = {
        k: agg[k]
        for k in (
            "as_of",
            "shown",
            "predictors",
            "yes_share_pct",
            "pool_total_rounded",
            "community_probability_pct",
            "final",
        )
    }

    # ============ 8. close (C3), propose, settle ====================================================================
    w.advance(5 * 3600, "both markets are past close_at")
    wait(lambda: w.market_status(mo) == "CLOSED" and w.market_status(mh) == "CLOSED", 90, "both markets closed")
    ok(owner.post(f"/api/v1/markets/{mo}/resolution",
                  {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "Shipped on Thursday."}]}), 201)  # fmt: skip
    ok(owner.post(f"/api/v1/markets/{mh}/resolution",
                  {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "Not adopted."}]}), 201)  # fmt: skip
    w.advance(DAY + 60, "the dispute windows passed")
    wait(lambda: w.market_status(mo) == "SETTLED" and w.market_status(mh) == "SETTLED", 90, "both settled")
    s_open = ok(owner.get(f"/api/v1/markets/{mo}/settlement"))
    s_hidden_carol = ok(carol.get(f"/api/v1/markets/{mh}/settlement"))
    assert s_hidden_carol["my_line"]["outcome"] == "WON"
    assert ok(frank.get(f"/api/v1/markets/{mh}/settlement"))["my_line"] is None  # zero-stake: no line
    scores = {
        str(u): int(b)
        for u, b in w.q("SELECT user_id, brier_e4 FROM forecast_score WHERE market_id = ANY(%s)",
                        [uuid.UUID(mo), uuid.UUID(mh)])
    }  # fmt: skip
    assert dave.user_id in scores and frank.user_id in scores  # zero-stake forecasters scored (D64/D73)
    ev["settlement"] = {"open": {"summary": s_open.get("summary"), "lines": len(s_open.get("lines", []))},
                        "names_hidden_own_line_carol": s_hidden_carol["my_line"]["outcome"],
                        "forecast_scores_observed": len(scores)}  # fmt: skip
    w.snapshot("8 settled (open, names hidden)")

    # ============ 9. verification with libs/canonical: log, heads, receipts, Open C3/C5, own NH proofs ============
    items = [e["record"] for e in w.pages(owner, f"/api/v1/communities/{cid}/log/entries")]
    latest = ok(owner.get(f"/api/v1/communities/{cid}/log/heads/latest"))
    heads = [{k: latest[k] for k in ("record", "key_id", "signature")}]
    rec_in = []
    for r in receipts:
        got = ok(w.browsers[r["who"]].get(f"/api/v1/receipts/{r['receipt_id']}"))
        rec_in.append({"envelope": {k: got[k] for k in ("record", "key_id", "signature")}, "item_id": r["market_id"],
                       "recipient": got["record"]["recipient"]})  # fmt: skip
        heads.append({k: got["head"][k] for k in ("record", "key_id", "signature")})
    proofs = []
    for b in (bob, carol, dave, frank):
        for p in w.pages(b, f"/api/v1/markets/{mh}/inclusion-proofs"):
            leaf = ok(b.get(f"/api/v1/receipts/{p['receipt_id']}"))["record"]["leaf"]
            proofs.append({"market_id": mh, "record": p["record"], "leaf": leaf})
    assert len(proofs) == 5  # Bob 2 (prediction, revision), Carol 1, Dave 1, Frank 1
    rows_ = {
        str(i or c): {"input_commitment": bytes(a).hex(), "output_commitment": bytes(o).hex()}
        for i, c, a, o in w.q("SELECT market_id, challenge_id, input_commitment, output_commitment FROM settlement")
    }
    vin, vout = w.tmp / "verify-in.json", w.tmp / "verify-out.json"
    vin.write_text(json.dumps({"operator_id": OPERATOR_ID, "community_id": cid, "key_set": keys, "items": items,
                               "heads": heads, "receipts": rec_in,
                               "rules": {m: w.rules_fields(cid, m) for m in (mo, m_held)},
                               "settlement_rows": rows_, "proofs": proofs}), encoding="utf-8")  # fmt: skip
    vr = subprocess.run([str(BACKEND_BIN / "python"), "-I", str(VERIFY_SCRIPT), str(vin), str(vout)],
                        capture_output=True, text=True, timeout=180, check=False)  # fmt: skip
    assert vr.returncode == 0, vr.stdout + vr.stderr
    verified = json.loads(vout.read_text(encoding="utf-8"))
    assert {m["market_id"] for m in verified["markets"]} == {mo, m_held}
    open_c3 = next(m for m in verified["markets"] if m["market_id"] == mo)
    assert open_c3["leaves"] == 5  # 2 predictions + 3 zero-stake revisions, all in the Open C3 (CR-B1)
    assert len(verified["names_hidden_proofs"]) == 5
    ev["canonical_verification"] = {
        "log": verified["log"],
        "receipts": {"total": len(verified["receipts"]),
                     "names_hidden": sum(1 for r in verified["receipts"] if r.get("names_hidden"))},
        "open_markets": [{k: m[k] for k in ("market_id", "leaves", "inclusion_proofs_verified", "kind", "outcome")}
                         for m in verified["markets"]],
        "names_hidden_own_proofs": verified["names_hidden_proofs"],
    }  # fmt: skip

    # ============ 10. leak crawl of the names-hidden market as every other member ================================
    bob_markers = {
        "user_id": bob.user_id,
        "member_id": w.member_id(owner, cid, "Bob"),
        "cmid": str(w.one("SELECT cmid FROM membership_cmid WHERE community_id = %s AND user_id = %s",
                          uuid.UUID(cid), uuid.UUID(bob.user_id))),
        "pmid": str(w.one("SELECT pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s",
                          uuid.UUID(mh), uuid.UUID(bob.user_id))),
        "display_name": '"Bob"',  # as a JSON string value (a bare "Bob" could occur inside an opaque cursor)
    }  # fmt: skip
    label = int(w.one("SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", uuid.UUID(mh),
                      uuid.UUID(bob.user_id)))  # fmt: skip
    paths = [f"/api/v1/markets/{mh}", f"/api/v1/markets/{mh}/predictions", f"/api/v1/markets/{mh}/comments",
             f"/api/v1/markets/{mh}/settlement", f"/api/v1/markets/{mh}/inclusion-proofs",
             f"/api/v1/markets/{mh}/quote?side=YES&stake=1000000", f"/api/v1/markets/{mh}/dispute",
             f"/api/v1/markets/{mh}/my-influence-declaration", f"/api/v1/communities/{cid}/markets",
             "/api/v1/users/me/predictions", "/api/v1/users/me/receipts"]  # fmt: skip
    opened_idx = next(i for i, e in enumerate(items) if e["entry"]["type"] == "MARKET_OPENED"
                      and e["payload"].get("market_id") == mh)  # fmt: skip
    crawled = 0
    for viewer in (owner, carol, dave, erin, frank):
        for path in paths:
            r = viewer.request("GET", path)
            crawled += 1
            text = r.raw.decode("utf-8", "replace") + json.dumps(r.headers)
            leaked = [k for k, v in bob_markers.items() if v and v in text]
            assert not leaked, (viewer.name, path, leaked)
            assert f'"pseudonym":{label}' not in text.replace(" ", ""), (viewer.name, path)
            own_data = path.endswith("declaration") or path.startswith("/api/v1/users/me/")  # the viewer's own
            assert own_data or '"influence_declaration":' not in text.replace(" ", ""), (viewer.name, path)
    # the community log after the names-hidden market opened: no entry about it names Bob (the Open market's entries
    # legitimately do); and no entry at all carries Bob's pmid of the names-hidden market
    about_mh = [e for e in items[opened_idx + 1 :] if mh in json.dumps(e)]
    assert [e["entry"]["type"] for e in about_mh] == ["MARKET_CLOSED", "RESOLUTION_PROPOSED", "MARKET_SETTLED"], [
        e["entry"]["type"] for e in about_mh
    ]
    assert bob_markers["cmid"] not in json.dumps(about_mh)
    assert bob_markers["pmid"] not in json.dumps(items)
    ev["leak_crawl"] = {"viewers": 5, "routes_per_viewer": len(paths), "requests": crawled,
                        "markers": [*sorted(bob_markers), "pseudonym label"], "findings": 0,
                        "names_hidden_log_entries_scanned": len(about_mh)}  # fmt: skip

    # ============ 11. withdrawal FINAL on chain ======================================================================
    w.advance(7 * DAY, "the account is older than 7 days (SEC-W7 first-withdrawal review does not apply)")
    w.log_in(bob)
    w.step_up(bob)
    gross = 20 * YAP
    quote = ok(bob.get(f"{W}/withdrawal-quote", address_id=aid, amount=str(gross)))
    wd = ok(bob.post(f"{W}/withdrawals", {"address_id": aid, "amount": str(gross), "fee": quote["fees"]["fee"]}), 201)
    assert (wd["status"], wd["review_required"]) in (("REQUESTED", False), ("APPROVED", False)), wd
    wid = wd["withdrawal_id"]
    wait(lambda: bob.get(f"{W}/withdrawals/{wid}").data["status"] == "FINAL", 240, "the withdrawal FINAL")
    final = ok(bob.get(f"{W}/withdrawals/{wid}"))
    heights["withdrawal_final"] = int(w.one("SELECT height FROM chain_tx WHERE yap_tx_id = %s",
                                            bytes.fromhex(final["yap_tx_id"])))  # fmt: skip
    ev["withdrawal"] = {"status": final["status"], "yap_tx_id": final["yap_tx_id"],
                        "height": heights["withdrawal_final"], "net_amount": final.get("net_amount")}  # fmt: skip
    w.snapshot("11 withdrawal FINAL")

    # ============ 12. invariant_check and the reserve reconciliation =============================================
    rec = w.pass_now("final")
    assert rec["chain_balance"] == rec["mirror_balance"], rec
    inv = w.admin("invariant-check")
    assert inv["ok"] is True, inv
    ev["reconciliation"] = {"gateway_run": rec, "invariant_check": {"ok": inv["ok"], "failures": inv["failures"]}}
    ev["heights"] = heights
    ev["markets"] = {"open": mo, "names_hidden": mh, "held_then_cancelled": m_held}
    ev["final"] = {
        "chain": {"hot": w.adapter.account(w.hot).balance, "height": w.adapter.network_identity().height},
        "ledger_reserve_mirror_db": -int(
            w.one("SELECT sum(balance) FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES')")
        ),
        "process_runs": {"api": w.api_runs, "worker": w.worker_runs, "gateway": w.gateway_runs},
        "frozen_flags": w.q("SELECT name FROM system_flag WHERE active"),
    }
    assert ev["final"]["frozen_flags"] == []
    assert ev["final"]["chain"]["hot"] == ev["final"]["ledger_reserve_mirror_db"]
