"""M1.5 acceptance over HTTP on the REAL pinned localnet (M1.5 integration contracts §12 item 4, T-ACC-M15; the
M1.3 scenario ``test_m13_api_e2e.py`` stays the T-E2E-YAP regression next to it).

Real processes, as deployed: PostgreSQL 18, ``yapbet-migrate`` (the template), ``yapbet-api`` (uvicorn),
``yapbet-worker`` (chain ingest through the sealed deposit-code lookup, withdrawals, account receipts, retention, the
signed-heads job, outbox with the development **file** mail sink), ``yapbet-gateway serve`` (watcher, second node,
signing through the CLI bridge, reconciliation) against the pinned 4-validator + full-node YapChain localnet. Every
member and staff action goes through the public HTTP API (session cookie, ``X-CSRF-Token``, ``Origin``,
``Idempotency-Key``); operator steps through ``yapbet-admin``; chain steps through the YapChain CLI (``yap``, signing
offline in the localnet dev wallet) and the node RPC.

The flow: sign-up by email code, login by email **link**; a member passkey (software authenticator, test-only)
registered and used for step-up; a community with a policy; an invitation; a join with the welcome grant and its
signed receipt; ``yapbet-admin seal-deposit-codes``; a deposit on chain with the member's **sealed** code; a code
rotation and a deposit with the **old** code within its 30-day grace; a withdrawal to the member's verified address,
``FINAL`` on chain with its receipt; an email change and the SEC-W8 hold enforced on the next withdrawal; a staff
passkey enrolled with the operator's one-time code (DEC-4) and used for the staff reconciliation view; the community
log and its signed heads, every account receipt (against the chain transfer for deposits and the final withdrawal)
verified with ``libs/canonical``; ``invariant_check`` (ledger, audit chain, community logs) and the gateway's
reconciliation PASS.

FAKE here (stated in the evidence): email delivery (``outbox.jsonl``), the test clock (owner-role offset of
``yb_now()``, never a timestamp ``UPDATE``), test-generated keys and secrets (application keys, ``k_deposit``, the
passkeys), fictional users, the genesis-funded localnet key ``alice`` as the faucet stand-in. No fake chain, no SQL
write to a domain table, no ``e2e_driver``; database reads only observe and are labelled.

Evidence: ``$YAPBET_M15_EVIDENCE`` (default: the test's tmp dir), sanitized — no codes, tokens, e-mail addresses,
deposit codes, cookies or secrets; real-chain identifiers and heights only.
"""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_m12_e2e import BACKEND_BIN, FEE_FLOAT_MEMO, GRANT_MEMO, YAP, wait
from tests.integration.test_m13_api_e2e import (
    DAY,
    M13,
    OPERATOR_ID,
    ORIGIN,
    VERIFY_SCRIPT,
    Browser,
    ok,
    problem,
    scenario_world,
)
from tests.pgharness import REPO, GatewayTestDb
from yapbet_gateway.pin import YapChainPin

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]

SUPPORT = REPO / "backend" / "tests" / "support"
WEBAUTHN_CLI = SUPPORT / "webauthn_cli.py"
RECEIPTS_SCRIPT = SUPPORT / "account_receipts_verify.py"
PK = "/api/v1/auth/passkeys"
W = "/api/v1/users/me/wallet"
RP_ID = "yapbet.test"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _ts_ms(ms: int) -> str:
    return (_EPOCH + timedelta(milliseconds=int(ms))).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class M15(M13):
    """The M1.3 scenario world plus the M1.5 pieces: passkeys (software authenticator through the backend's
    interpreter), receipts verification and a sanitized evidence."""

    authenticators: dict[str, Path] = field(default_factory=dict)

    def passkey(self, b: Browser, command: str, challenge: str, *args: str) -> dict[str, Any]:
        state = self.authenticators.setdefault(b.name, self.tmp / f"passkey-{b.name.lower()}.json")
        r = subprocess.run(
            [str(BACKEND_BIN / "python"), "-I", str(WEBAUTHN_CLI), str(state), command, RP_ID, ORIGIN, challenge,
             *args],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        assert r.returncode == 0, r.stdout + r.stderr
        out: dict[str, Any] = json.loads(r.stdout)
        return out

    def register_passkey(self, b: Browser, name: str, **headers: str) -> dict[str, Any]:
        options = ok(b.request("POST", f"{PK}/registration/begin", extra_headers=headers))
        pk = options["public_key"]
        cred = self.passkey(b, "register", pk["challenge"], pk["user"]["id"])
        done = ok(b.post(f"{PK}/registration/finish", {"ceremony_id": options["ceremony_id"], "credential": cred,
                                                       "name": name}), 201)  # fmt: skip
        b.csrf = ok(b.get("/api/v1/auth/session"))["csrf_token"]  # the session rotated (SEC-SE5)
        return {"user_verification": pk["authenticatorSelection"]["userVerification"], "passkey": done}

    def passkey_step_up(self, b: Browser) -> None:
        options = ok(b.post(f"{PK}/authentication/begin", {"purpose": "STEP_UP"}, key=None))
        assertion = self.passkey(b, "assert", options["public_key"]["challenge"])
        ok(b.post(f"{PK}/authentication/finish", {"ceremony_id": options["ceremony_id"], "credential": assertion},
                  key=None))  # fmt: skip
        b.csrf = ok(b.get("/api/v1/auth/session"))["csrf_token"]

    def link_login(self, b: Browser) -> None:
        """Login by the emailed link (SEC-L9: the token travels in the URL fragment; the SPA posts it)."""
        ok(b.post("/api/v1/auth/login-requests", {"email": b.email}, key=None), 202)
        mail = wait(lambda: [m for m in self.mails(b.email)[self.mail_seen.get(b.email, 0):] if "link" in m], 60,
                    "a login link")  # fmt: skip
        self.mail_seen[b.email] = len(self.mails(b.email))
        token = str(mail[-1]["link"]).split("#t=", 1)[1]
        preview = ok(b.post("/api/v1/auth/login-links/preview", {"token": token}, key=None, csrf=False))
        assert "@" in str(preview.get("email_hint", preview)), preview
        v = ok(b.post("/api/v1/auth/login-links/consume", {"token": token}, key=None, csrf=False))
        b.csrf, b.user_id = v["session"]["csrf_token"], v["session"]["user"]["user_id"]

    def chain_tx(self, txid: str) -> dict[str, Any]:
        """The YapChain transfer as observed on the own node (recorded by the gateway's watcher; height re-checked on
        the node RPC), in the verifier's ``chain_tx`` form."""
        row = self.one(
            """SELECT height, block_time_ms, sender, recipient, amount, fee, encode(memo, 'hex')
                 FROM chain_tx WHERE yap_tx_id = %s""",
            bytes.fromhex(txid),
        )
        inc = self.adapter.tx_inclusions(txid)
        assert inc.executed and row[0] in [i.height for i in inc.inclusions if i.code == 0]
        return {"chain_id": self.cfg["chain_id"], "tx_id": txid, "height": str(row[0]), "block_time": _ts_ms(row[1]),
                "code": "0", "type": "TRANSFER", "sender": row[2], "to": row[3], "amount": str(row[4]),
                "fee": str(row[5]), "memo": row[6] or ""}  # fmt: skip


_CODE_PATH = re.compile(r"/(invitations)/[A-Za-z0-9_-]{8,}")


def _sanitize(w: M15) -> None:
    """No invitation codes in request paths; nothing else secret is ever put into the evidence."""
    for r in w.requests:
        r["path"] = _CODE_PATH.sub(r"/\1/<code>", str(r["path"]))
    text = json.dumps(w.evidence, default=str)
    for b in w.browsers.values():
        assert not b.email or b.email not in text, "an e-mail address reached the evidence"
    assert "#t=" not in text and "csrf" not in text.lower()


@pytest.fixture
def m15(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[M15]:
    with scenario_world(M15, gateway_db, pin, tmp_path, evidence_var="YAPBET_M15_EVIDENCE",
                        evidence_name="m15-evidence.json", finish=_sanitize) as w:  # fmt: skip
        yield w


def _bootstrap(w: M15) -> dict[str, Any]:
    ident = w.adapter.network_identity()
    p = w.pin.params
    key = w.admin("generate-log-key", "--out", str(w.secrets_dir / "log-signing.key"))
    boot: dict[str, Any] = {
        "ledger": w.admin("bootstrap-ledger"),
        "network": w.admin(
            "register-network",
            "--chain-id",
            ident.chain_id,
            "--genesis-hash",
            ident.genesis_hash,
            "--min-fee",
            str(p.min_fee),
            "--account-creation-fee",
            str(p.account_creation_fee),
            "--max-memo-bytes",
            str(p.max_memo_bytes),
            "--max-tx-ttl-ms",
            str(p.max_tx_ttl_ms),
            "--second-node-threshold",
            str(100_000 * YAP),
            "--start-height",
            str(ident.height),
        ),
        "reserve": [
            w.admin("register-reserve", "--address", a, "--role", r)
            for a, r in ((w.hot, "HOT"), (w.cold, "COLD"), (w.anchor, "ANCHOR"))
        ],
        "log_key": {"key_id": key["key_id"], **w.admin("register-log-key")},
        "start_height": ident.height,
        "chain_id": ident.chain_id,
        "genesis_hash": ident.genesis_hash,
    }
    return boot


def test_m15_acceptance_over_http_on_the_real_localnet(m15: M15) -> None:
    w = m15
    ev = w.evidence
    ev["real_chain"] = True
    ev["pin"] = {"repository": w.pin.repository, "commit": w.pin.commit,
                 "images": sorted(i.image for i in w.pin.images.values())}  # fmt: skip
    ev["fake_vs_real"] = {
        "real": ["YapChain localnet at the pin (4 validators + own full node)", "gateway signing via the CLI bridge",
                 "PostgreSQL 18", "yapbet-api (uvicorn) over HTTP", "yapbet-worker", "yapbet-gateway serve",
                 "yapbet-admin (CLI)"],
        "fake": ["email delivery: development file sink outbox.jsonl", "test clock (owner-role offset of yb_now())",
                 "test-generated keys and secrets (application keys, k_deposit, passkeys)",
                 "software WebAuthn authenticator (test-only)", "fictional users",
                 "localnet genesis key 'alice' as the faucet"],
        "observed_from_db_not_written": ["chain_tx rows recorded by the gateway watcher (re-checked on the node RPC)",
                                         "security_hold_until", "deposit states"],
    }  # fmt: skip
    heights: dict[str, int] = {}

    # ============ 0. deployment bootstrap (CLI); the SEC-DC2 migration command before any code is used =========
    boot = _bootstrap(w)
    operator_email = f"operator.{uuid.uuid4().hex[:6]}@example.test"
    op = w.admin("create-staff", "--email", operator_email, "--display-name", "Operator", "--role", "OPERATOR")
    operator_id = op["user_id"]
    boot["operator"] = {"user_id": operator_id, "role": op["role"]}
    boot["grant_policy_v1"] = w.admin("publish-grant-policy", "--operator", operator_id)
    boot["seal_deposit_codes"] = w.admin("seal-deposit-codes")  # nothing plaintext exists: counts only
    assert boot["seal_deposit_codes"]["plaintext_remaining"] == 0
    ev["bootstrap"] = boot
    w.start_worker()
    w.start_gateway()
    w.start_api()
    keys = ok(w.browser("Public").get("/api/v1/verification/keys"))
    assert keys["record"]["keys"][0]["key_id"] == boot["log_key"]["key_id"]

    # ============ 1. fund the reserve (grant budget, fee float) ==================================================
    grant_fund = w.send("alice", w.hot, 500 * YAP, memo=GRANT_MEMO)
    fee_fund = w.send("carol", w.hot, 20 * YAP, memo=FEE_FLOAT_MEMO)
    heights["grant_budget_funding"] = w.executed(grant_fund)
    heights["operator_fee_float"] = w.executed(fee_fund)

    def deposit(txid: str) -> Any:
        rows = w.q("SELECT status::text, purpose::text, user_id::text FROM deposit WHERE yap_tx_id = %s",
                   bytes.fromhex(txid))  # fmt: skip
        return rows[0] if rows else None

    wait(lambda: deposit(grant_fund) is not None and deposit(fee_fund) is not None and deposit(grant_fund)[0]
         == "CREDITED" and deposit(fee_fund)[0] == "CREDITED", 120, "funding credited")  # fmt: skip
    w.snapshot("1 funding")

    # ============ 2. sign-up (code), login (link), community with a policy ========================================
    owner = w.sign_up("Owner")
    w.link_login(owner)  # a second session of the same account, signed in by the e-mailed link
    community = ok(owner.post("/api/v1/communities", {
        "name": "Tram stop bets", "locale": "en", "description": "Friends only.",
        "policy": {"min_stake": str(1 * YAP), "stake_cap": str(500 * YAP), "dispute_window": "PT24H",
                   "challenges_enabled": True, "members_may_invite": False},
    }), 201)  # fmt: skip
    cid = community["community_id"]
    assert community["policy"]["members_may_invite"] is False
    w.advance(7 * DAY + 1, "SEC-GR3: community older than 24 h, inviter account older than 7 days")
    w.log_in(owner)  # sessions idle out over the advanced week

    # ============ 3. invitation, join: welcome grant credited with its signed receipt =============================
    invite = ok(owner.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 5, "expires_in": "P30D"}), 201)
    hrv = ok(w.browser("Anon").get(f"/api/v1/invitations/{invite['code']}")).get("house_rules_version", 1)
    bob = w.sign_up("Bob")
    joined = ok(bob.post(f"/api/v1/invitations/{invite['code']}/join", {"house_rules_version": hrv}), 201)
    assert joined["welcome_grant"]["status"] == "CREDITED", joined
    grant_receipts = ok(bob.get(f"{W}/receipts", type="GRANT"))
    assert len(grant_receipts) == 1
    wait(lambda: [m for m in w.mails(bob.email) if m["template"] == "grant_credited"], 60, "the grant notice")
    ev["grant"] = {"welcome_grant": joined["welcome_grant"], "receipt_id": grant_receipts[0]["receipt_id"]}
    w.snapshot("3 join with welcome grant")

    # ============ 4. passkey registration and step-up (member), withdrawal address ================================
    reg = w.register_passkey(bob, "Laptop")
    assert reg["passkey"]["name"] == "Laptop"
    w.passkey_step_up(bob)
    bob_addr = w.addr["bob"]
    aid = ok(bob.post(f"{W}/addresses", {"address": bob_addr, "label": "own CLI wallet"}), 201)["address_id"]
    ev["passkeys"] = {"member": {"user_verification": reg["user_verification"], "step_up": "PASSKEY"}}
    w.advance(2 * DAY, "the address is older than 24 h before a deposit verifies it")

    # ============ 5. deposit with the sealed code (real chain), rotation, deposit with the old code ==============
    instr = ok(bob.get(f"{W}/deposit-instructions"))
    assert instr["reserve_address"] == w.hot
    sealed = w.one("SELECT count(*) FROM deposit_code WHERE user_id = %s AND code IS NULL AND code_hmac IS NOT NULL",
                   uuid.UUID(bob.user_id))  # fmt: skip
    plaintext = w.one("SELECT count(*) FROM deposit_code WHERE code IS NOT NULL")
    assert sealed == 1 and plaintext == 0
    dep1 = w.send("bob", w.hot, 25 * YAP, memo=instr["deposit_code"])
    heights["deposit_sealed_code"] = w.executed(dep1)
    wait(lambda: deposit(dep1) == ("CREDITED", "MEMBER", bob.user_id), 120, "the deposit credited")
    old_code = instr["deposit_code"]
    rotated = ok(bob.post(f"{W}/deposit-code/rotation"), 201)
    assert rotated["deposit_code"] != old_code
    dep2 = w.send("bob", w.hot, 5 * YAP, memo=old_code)  # within the 30-day grace (DEP-5)
    heights["deposit_rotated_old_code"] = w.executed(dep2)
    wait(lambda: deposit(dep2) == ("CREDITED", "MEMBER", bob.user_id), 120, "the old-code deposit credited")
    addresses = ok(bob.get(f"{W}/addresses"))
    assert [a["status"] for a in addresses if a["address_id"] == aid] == ["VERIFIED"]
    assert int(ok(bob.get(W))["balance"]["available"]) == 130 * YAP
    ev["deposits"] = {
        "sealed_code": {"yap_tx_id": dep1, "height": heights["deposit_sealed_code"], "amount": 25 * YAP},
        "rotated_old_code_within_grace": {"yap_tx_id": dep2, "height": heights["deposit_rotated_old_code"],
                                          "amount": 5 * YAP},
        "sealed_rows_of_member_observed": int(w.one(
            "SELECT count(*) FROM deposit_code WHERE user_id = %s AND code IS NULL", uuid.UUID(bob.user_id))),
        "address_verified_by_deposit": True,
    }  # fmt: skip
    w.snapshot("5 deposits (sealed code; rotated code within grace)")

    # ============ 6. withdrawal to the verified address: step-up by passkey, FINAL on chain ======================
    w.advance(7 * DAY, "the account is older than 7 days (SEC-W7 first-withdrawal review does not apply)")
    w.log_in(bob)
    w.passkey_step_up(bob)
    gross = 20 * YAP
    quote = ok(bob.get(f"{W}/withdrawal-quote", address_id=aid, amount=str(gross)))
    wd = ok(bob.post(f"{W}/withdrawals", {"address_id": aid, "amount": str(gross), "fee": quote["fees"]["fee"]}), 201)
    assert (wd["status"], wd["review_required"]) in (("REQUESTED", False), ("APPROVED", False)), wd
    wid = wd["withdrawal_id"]
    wait(lambda: bob.get(f"{W}/withdrawals/{wid}").data["status"] == "FINAL", 240, "the withdrawal FINAL")
    final = ok(bob.get(f"{W}/withdrawals/{wid}"))
    heights["withdrawal_final"] = int(w.one("SELECT height FROM chain_tx WHERE yap_tx_id = %s",
                                            bytes.fromhex(final["yap_tx_id"])))  # fmt: skip
    ev["withdrawal"] = {"request": {k: wd[k] for k in ("withdrawal_id", "status", "review_required")},
                        "final": {k: final.get(k) for k in ("status", "yap_tx_id", "cometbft_tx_hash", "net_amount",
                                                            "fee_charged")},
                        "height": heights["withdrawal_final"]}  # fmt: skip
    w.snapshot("6 withdrawal FINAL")

    # ============ 7. email change (passkey step-up: both addresses), the SEC-W8 hold on the next withdrawal ======
    w.passkey_step_up(bob)
    new_email = f"bob.new.{uuid.uuid4().hex[:6]}@example.test"
    change = ok(bob.post("/api/v1/users/me/email-change", {"new_email": new_email}), 202)
    assert change["old_address_code_required"] is True  # SEC-E3 after a passkey step-up
    new_code = w.code(new_email, "email_change_code")
    old_code_mail = w.code(bob.email, "email_change_old_code")
    done = ok(bob.post("/api/v1/users/me/email-change/confirm", {"new_address_code": new_code,
                                                                 "old_address_code": old_code_mail}))  # fmt: skip
    assert done["status"] == "COMPLETED"
    bob.csrf = ok(bob.get("/api/v1/auth/session"))["csrf_token"]
    bob.email = new_email
    hold = w.one("SELECT security_hold_until FROM app_user WHERE id = %s", uuid.UUID(bob.user_id))
    w.passkey_step_up(bob)
    held = ok(
        bob.post(f"{W}/withdrawals", {"address_id": aid, "amount": str(2 * YAP), "fee": quote["fees"]["fee"]}), 201
    )
    assert (held["status"], held["cooling_off_reason"]) == ("COOLING_OFF", "SECURITY_HOLD"), held
    assert datetime.fromisoformat(held["cooling_off_until"]) == hold.astimezone(UTC)
    cancelled = ok(bob.post(f"{W}/withdrawals/{held['withdrawal_id']}/cancellation"))
    assert cancelled["status"] == "REJECTED"
    ev["email_change"] = {"status": done["status"], "old_address_code_required": True,
                          "hold_enforced": {"status": held["status"], "reason": held["cooling_off_reason"]},
                          "held_withdrawal_cancelled": cancelled["status"]}  # fmt: skip
    w.snapshot("7 email change, security hold, cancellation")

    # ============ 8. staff passkey (DEC-4 operator code, UV) and the staff reconciliation view ===================
    opb = w.browser("Operator")
    opb.email = operator_email
    w.log_in(opb)
    enrol = w.admin("staff-passkey-enrolment", "--operator", operator_id, "--staff-user", operator_id)
    problem(opb.request("POST", f"{PK}/registration/begin"), 403, "STAFF_ENROLMENT_CODE_INVALID")
    staff_reg = w.register_passkey(opb, "Staff key", **{enrol["header"]: enrol["enrolment_code"]})
    assert staff_reg["user_verification"] == "required"
    w.advance(6 * 60, "the staff step-up window (5 minutes) passed")
    problem(opb.get("/api/v1/staff/wallet/reconciliation"), 403, "STEP_UP_REQUIRED")
    w.passkey_step_up(opb)
    budget = ok(opb.get("/api/v1/staff/wallet/grant-budget"))
    ev["passkeys"]["staff"] = {"enrolment": "OPERATOR_CODE", "user_verification": staff_reg["user_verification"],
                               "step_up": "PASSKEY"}  # fmt: skip

    # ============ 9. community log and signed heads, account receipts (libs/canonical) ===========================
    items: list[dict[str, Any]] = []
    while True:
        page = ok(owner.get(f"/api/v1/communities/{cid}/log/entries", from_index=len(items), limit=100))
        items.extend(e["record"] for e in page)
        if len(page) < 100:
            break
    heads = [{k: h[k] for k in ("record", "key_id", "signature")}
             for h in ok(owner.get(f"/api/v1/communities/{cid}/log/heads", limit=100))]  # fmt: skip
    assert len(heads) == len(items)  # one signed head per entry (CF-8), the J4 job found no gap
    vin, vout = w.tmp / "verify-in.json", w.tmp / "verify-out.json"
    verify_in = {"operator_id": OPERATOR_ID, "community_id": cid, "key_set": keys, "items": items, "heads": heads,
                 "receipts": [], "rules": {}, "settlement_rows": {}}  # fmt: skip
    vin.write_text(json.dumps(verify_in), encoding="utf-8")
    vr = subprocess.run([str(BACKEND_BIN / "python"), "-I", str(VERIFY_SCRIPT), str(vin), str(vout)],
                        capture_output=True, text=True, timeout=120, check=False)  # fmt: skip
    assert vr.returncode == 0, vr.stdout + vr.stderr
    log_verified = json.loads(vout.read_text(encoding="utf-8"))["log"]
    receipts = ok(bob.get(f"{W}/receipts", limit=50))
    rin = []
    for r in receipts:
        entry: dict[str, Any] = {"type": r["type"], "user_id": bob.user_id,
                                 "envelope": {k: r[k] for k in ("record", "key_id", "signature")}}  # fmt: skip
        rec = r["record"]
        if r["type"] == "DEPOSIT" or (r["type"] == "WITHDRAWAL" and rec.get("stage") == "FINAL"):
            entry["chain_tx"] = w.chain_tx(rec["tx_id"])
        rin.append(entry)
    rv_in, rv_out = w.tmp / "receipts-in.json", w.tmp / "receipts-out.json"
    rv_in.write_text(json.dumps({"operator_id": OPERATOR_ID, "chain_id": w.cfg["chain_id"], "key_set": keys,
                                 "k_member": (w.secrets_dir / "k_member.hex").read_text().strip(),
                                 "receipts": rin}), encoding="utf-8")  # fmt: skip
    rr = subprocess.run([str(BACKEND_BIN / "python"), "-I", str(RECEIPTS_SCRIPT), str(rv_in), str(rv_out)],
                        capture_output=True, text=True, timeout=120, check=False)  # fmt: skip
    assert rr.returncode == 0, rr.stdout + rr.stderr
    verified = json.loads(rv_out.read_text(encoding="utf-8"))
    kinds = sorted((v["type"], v["stage"] or "", v["on_chain"]) for v in verified)
    assert kinds == [("DEPOSIT", "", True), ("DEPOSIT", "", True), ("GRANT", "", False),
                     ("WITHDRAWAL", "FINAL", True), ("WITHDRAWAL", "REJECTED", False),
                     ("WITHDRAWAL", "REQUESTED", False), ("WITHDRAWAL", "REQUESTED", False)], kinds  # fmt: skip
    ev["canonical_verification"] = {"community_log": log_verified, "signed_heads_checked": len(heads),
                                    "account_receipts": verified}  # fmt: skip

    # ============ 10. invariant_check (ledger, audit chain, community logs) and the reserve reconciliation =======
    rec = w.pass_now("final")
    assert rec["chain_balance"] == rec["mirror_balance"], rec
    inv = w.admin("invariant-check")
    assert inv["ok"] is True, inv
    w.log_in(opb)
    w.passkey_step_up(opb)
    staff_rec = ok(opb.get("/api/v1/staff/wallet/reconciliation"))
    audited = w.one("SELECT count(*) FROM audit_event WHERE request_id IS NOT NULL AND ip_hash IS NOT NULL")
    ev["reconciliation"] = {
        "gateway_run": rec,
        "invariant_check": {"ok": inv["ok"], "failures": inv["failures"]},
        "staff_view_fields": sorted(staff_rec),
        "grant_budget_view_fields": sorted(budget),
    }
    ev["audit"] = {"events_with_request_context_observed": int(audited)}
    assert audited > 0
    w.snapshot("final")
    ev["heights"] = heights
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
