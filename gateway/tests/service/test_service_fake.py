"""Gateway service × withdrawal lifecycle on the fake chain (C1) and a real PostgreSQL (M1.2, Agent B).

The application side is the real backend code (subprocess driver); the gateway side is the real service in this
process. Test ids ``B-…`` are this stream's; the concurrency/crash/chain ids of
``docs/spec/vectors/economics/concurrency-cases.md`` are named in each docstring.
"""

from __future__ import annotations

import secrets
import subprocess
import time
import uuid
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from tests.service.conftest import FakeWorld
from tests.service.harness import APP, YAP, Backend, BackendError, balance, ledger_invariants, q, wait_until
from yapbet_gateway import db as gwdb
from yapbet_gateway.errors import ObligationRejected, SignedTxMismatch
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.journal import Journal
from yapbet_gateway.model import AccountState, SubmitKind, SubmitOutcome
from yapbet_gateway.service import failpoints
from yapbet_gateway.service.engine import TickReport
from yapbet_gateway.service.records import journaled_attempts, journaled_halts
from yapbet_gateway.signing import AdapterBroadcaster, SignRequest
from yapbet_gateway.testing.fake_signer import FakeSigner

pytestmark = pytest.mark.db


def intents(fw: FakeWorld) -> list[tuple[Any, ...]]:
    return q(fw.seeded, "SELECT obligation_id, nonce, status FROM chain_intent ORDER BY nonce")


def attempts(fw: FakeWorld) -> list[tuple[Any, ...]]:
    return q(
        fw.seeded,
        """SELECT a.attempt_no, a.tx_nonce, encode(a.yap_tx_id, 'hex'), a.proof_height IS NOT NULL
                           FROM chain_intent_attempt a ORDER BY a.signed_at""",
    )


def next_nonce(fw: FakeWorld) -> int:
    return int(q(fw.seeded, "SELECT next_nonce FROM reserve_address WHERE role = 'HOT'")[0][0])


def postings(fw: FakeWorld, wid: str) -> list[str]:
    return [r[0] for r in q(fw.seeded, "SELECT kind FROM posting WHERE withdrawal_id = %s ORDER BY t", uuid.UUID(wid))]


def executions(fw: FakeWorld) -> int:
    """Executed transactions of the hot address on the fake chain (its nonce counts them)."""
    return fw.chain.account(fw.hot).nonce


def test_b00_happy_path_executes_once_and_finalises(fw: FakeWorld) -> None:
    """Request → approval → G1–G5 → execution → watcher FINAL → WITHDRAWAL_FINAL (WD-1, WD-3; ACC-17)."""
    before = fw.chain.account(fw.address).balance
    wid = fw.withdrawal(10 * YAP)
    assert balance(fw.seeded, "MEMBER", fw.member) == 90 * YAP
    assert balance(fw.seeded, "PENDING_WITHDRAWAL", wid) == 10 * YAP
    svc = fw.service()
    rep = svc.tick()
    assert len(rep.signed) == 1 and list(rep.broadcasts.values()) == ["accepted OK"]
    assert intents(fw)[0][2] == "BROADCAST"
    fw.chain.produce_block()
    assert fw.watcher.run() == 1
    assert fw.backend.run_once()["finalized"] == 1
    w = fw.backend.get(wid)
    assert w["status"] == "FINAL"
    assert fw.chain.account(fw.address).balance == before + w["net"]
    assert postings(fw, wid) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL"]
    assert balance(fw.seeded, "NETWORK_FEES") == 1000
    assert balance(fw.seeded, "PENDING_WITHDRAWAL", wid) == 0
    j = journaled_attempts(Journal(fw.tmp / "journal.jsonl"))
    assert [x.yap_tx_id for x in j] == [attempts(fw)[0][2]]
    ledger_invariants(fw.seeded)


# --- helpers ------------------------------------------------------------------------------------------------------


class Blackhole:
    """A broadcaster whose request never reaches a node and whose answer is lost (UNKNOWN, never "failed")."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, tx_bytes: bytes) -> SubmitOutcome:
        self.sent.append(tx_bytes)
        return SubmitOutcome(SubmitKind.UNKNOWN, detail="answer lost (test)")


class StaleAccounts:
    """The own node answers account state from an older height than its latest block (a lagging read)."""

    def __init__(self, inner: FakeChain) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def account(self, address: str) -> AccountState:
        a = self.inner.account(address)
        return replace(a, height=a.height - 1)


def app_waiting_on_lock(fw: FakeWorld) -> bool:
    with fw.db.admin() as a:
        row = a.execute(
            """SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()
                 AND application_name = 'yapbet-app' AND wait_event_type = 'Lock'"""
        ).fetchone()
    return bool(row and row[0])


def app_idle_in_transaction(fw: FakeWorld) -> bool:
    with fw.db.admin() as a:
        row = a.execute(
            """SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()
                 AND application_name = 'yapbet-app' AND state = 'idle in transaction'"""
        ).fetchone()
    return bool(row and row[0])


def past_expiry(fw: FakeWorld) -> None:
    """A final block whose consensus time is after every attempt's expiry (the only clock that proves)."""
    exp = max(int(r[0]) for r in q(fw.seeded, "SELECT expires_at_ms FROM chain_intent_attempt"))
    fw.chain.produce_block(exp + 1)


def obligation_state(fw: FakeWorld, wid: str) -> tuple[str, str]:
    r = q(fw.seeded, "SELECT cancel_state, obligation_exec_state_of(id) FROM chain_obligation WHERE withdrawal_id = %s",
          uuid.UUID(wid))  # fmt: skip
    return str(r[0][0]), str(r[0][1])


# --- cancellation ---------------------------------------------------------------------------------------------------


def test_b01_cancel_unsigned_obligation_leaves_no_nonce_gap(fw: FakeWorld) -> None:
    """T-CONC-28 (cancel first, sequential), T-CHAIN-01: a cancelled NEVER_SIGNED obligation is released at once and
    consumes no nonce; the next obligation gets nonce 0 and executes (no hole on chain)."""
    w1 = fw.withdrawal()
    r = fw.backend.cancel(w1, fw.member)
    assert r["released"] is True and r["withdrawal"]["status"] == "REJECTED"
    assert obligation_state(fw, w1) == ("CANCELLED", "NEVER_SIGNED")
    assert postings(fw, w1) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_REJECT"]
    svc = fw.service()
    assert svc.tick().signed == []
    assert intents(fw) == [] and next_nonce(fw) == 0
    w2 = fw.withdrawal()
    svc.tick()
    assert [i[1] for i in intents(fw)] == [0]
    fw.chain.produce_block()
    fw.watcher.run()
    fw.backend.run_once()
    assert fw.backend.get(w2)["status"] == "FINAL" and executions(fw) == 1
    assert balance(fw.seeded, "MEMBER", fw.member) == 90 * YAP
    ledger_invariants(fw.seeded)


def test_b02_cancel_vs_signing_gateway_first(fw: FakeWorld) -> None:
    """T-CONC-28/29 (gateway first; failpoint between nonce allocation and signing): the cancel blocks on the
    obligation lock until G1–G3 commit, then finds SIGNED → CANCEL_PENDING_PROOF; nothing is released; the attempt is
    journaled (G4 is not gated) and not broadcast; the proof later releases once and the nonce is re-bound."""
    w1 = fw.withdrawal()
    svc = fw.service()
    started: list[subprocess.Popen[str]] = []

    def cancel_now() -> None:
        started.append(fw.backend.start({"op": "cancel", "withdrawal_id": w1, "reason": "MEMBER_CANCELLED",
                                         "actor_user_id": str(fw.member)}))  # fmt: skip
        wait_until(lambda: app_waiting_on_lock(fw))  # B (cancel) blocks on the obligation row held by G1

    failpoints.set_hook("gateway.after_nonce_allocation", cancel_now)
    rep = svc.tick()
    failpoints.clear()
    assert len(rep.signed) == 1
    res = Backend.result(started[0])[0]
    assert res["released"] is False and res["withdrawal"]["status"] == "CANCEL_PENDING_PROOF"
    assert obligation_state(fw, w1) == ("CANCEL_REQUESTED", "SIGNED")
    assert [a[1] for a in attempts(fw)] == [0] and next_nonce(fw) == 1
    assert [j.yap_tx_id for j in journaled_attempts(Journal(fw.tmp / "journal.jsonl"))] == [attempts(fw)[0][2]]
    assert fw.chain.submissions == 0  # G5 saw CANCEL_REQUESTED: never broadcast
    assert svc.tick().broadcasts == {attempts(fw)[0][2]: "cancel_state CANCEL_REQUESTED: not sent"}
    assert fw.backend.run_once()["released"] == 0  # SIGNED: not releasable (WD-4)
    assert balance(fw.seeded, "PENDING_WITHDRAWAL", w1) == 10 * YAP
    past_expiry(fw)
    svc.tick()
    assert obligation_state(fw, w1) == ("CANCEL_REQUESTED", "PROVEN_NOT_EXECUTED")
    assert fw.backend.run_once()["released"] == 1
    assert fw.backend.get(w1)["status"] == "REJECTED" and postings(fw, w1)[-1] == "WITHDRAWAL_REJECT"
    assert svc.tick().cancelled_intents == 1
    w2 = fw.withdrawal()  # T-CHAIN-24: the cancelled nonce 0 is re-bound to the next obligation
    svc.tick()
    assert q(fw.seeded, "SELECT nonce, status FROM chain_intent WHERE status <> 'CANCELLED'") == [(0, "BROADCAST")]
    assert next_nonce(fw) == 1
    fw.chain.produce_block()
    fw.watcher.run()
    fw.backend.run_once()
    assert fw.backend.get(w2)["status"] == "FINAL" and executions(fw) == 1
    ledger_invariants(fw.seeded)


def test_b03_cancel_vs_signing_cancel_first(fw: FakeWorld) -> None:
    """T-CONC-28 (cancel first, failpoint holding the obligation lock): G1 blocks on gateway_lock_obligation, then
    sees CANCELLED and allocates nothing; next_nonce is unchanged; the funds were released by the cancel."""
    w1 = fw.withdrawal()
    svc = fw.service()
    svc.startup()
    p = fw.backend.start({"op": "cancel", "withdrawal_id": w1, "reason": "MEMBER_CANCELLED",
                          "actor_user_id": str(fw.member)},
                         failpoints="withdrawal.cancel.after_obligation_lock=sleep:2")  # fmt: skip
    wait_until(lambda: app_idle_in_transaction(fw))  # the cancel holds the withdrawal and the obligation rows
    rep = TickReport()
    t0 = time.monotonic()
    assert svc.sign_ready(rep) == []
    assert time.monotonic() - t0 > 0.5  # it waited for the cancel's commit
    assert list(rep.skipped.values()) == ["cancel_state CANCELLED: no nonce"]
    assert Backend.result(p)[0]["released"] is True
    assert intents(fw) == [] and next_nonce(fw) == 0
    assert fw.backend.get(w1)["status"] == "REJECTED"
    ledger_invariants(fw.seeded)


def test_b04_verification_mismatch_rolls_back_and_cancel_then_releases(fw: FakeWorld) -> None:
    """T-CONC-29 variant, T-CHAIN-18: the signer signs another amount; the decoder catches it, G1–G3 roll back, the
    bytes are destroyed (nothing in the database, journal or node), the sender halts; a cancel then finds
    NEVER_SIGNED and releases at once."""
    w1 = fw.withdrawal()
    tampered = FakeSigner(
        fw.pin.address_hrp, ["hot", "cold", "mallory"], tamper=lambda r: replace(r, amount=r.amount + 1)
    )
    svc = fw.service(signer=tampered)
    rep = svc.tick()
    assert rep.signed == [] and "verification mismatch" in svc.halted[fw.hot]
    assert intents(fw) == [] and attempts(fw) == [] and next_nonce(fw) == 0
    assert list((fw.tmp / "signing-tmp").iterdir()) == [] and fw.chain.submissions == 0
    j = Journal(fw.tmp / "journal.jsonl")
    assert journaled_attempts(j) == [] and [e.kind for e in j.entries()] == ["halt"]
    assert fw.backend.cancel(w1, fw.member)["released"] is True
    assert obligation_state(fw, w1) == ("CANCELLED", "NEVER_SIGNED")
    svc2 = fw.service()  # the halt is durable (journal): a restarted gateway still refuses this sender
    assert svc2.tick().signed == [] and fw.hot in svc2.halted


def test_b04b_halt_cleared_only_after_the_cause_is_resolved_and_audited(fw: FakeWorld) -> None:
    """Runbook "Gateway HALT": a verification-mismatch halt (journal) is cleared by ``clear-halt`` only when a fresh
    verification probe passes; the clearance is an ``unhalt`` journal line naming the operator, the reason and the
    cleared halt; the probe's bytes expire before the latest block, are never stored, journaled or sent. A HALTED
    intent (foreign transaction on our nonce) is never cleared this way."""
    w1 = fw.withdrawal()
    tampered = FakeSigner(
        fw.pin.address_hrp, ["hot", "cold", "mallory"], tamper=lambda r: replace(r, amount=r.amount + 1)
    )
    bad = fw.service(signer=tampered)
    bad.tick()
    assert fw.hot in bad.halted
    with pytest.raises(SignedTxMismatch):  # the cause (the signer) is not resolved: the probe still disagrees
        bad.clear_halt(fw.hot, operator="ops-on-call", reason="signer replaced after the verification mismatch")
    with pytest.raises(ObligationRejected):  # a reason is required
        fw.service().clear_halt(fw.hot, operator="ops-on-call", reason="short")
    fixed = fw.service()
    entry = fixed.clear_halt(fw.hot, operator="ops-on-call", reason="signer replaced after the verification mismatch")
    assert entry["cleared"].startswith("verification mismatch") and entry["operator"] == "ops-on-call"
    j = Journal(fw.tmp / "journal.jsonl")
    assert [e.kind for e in j.entries()] == ["halt", "unhalt"] and journaled_halts(j) == {}
    assert fw.chain.submissions == 0 and attempts(fw) == [] and list((fw.tmp / "signing-tmp").iterdir()) == []
    svc = fw.service()  # a restarted gateway signs again for this sender
    rep = svc.tick()
    assert len(rep.signed) == 1 and fw.hot not in svc.halted
    assert fw.backend.get(w1)["status"] in ("APPROVED", "SENT")
    with pytest.raises(ObligationRejected):  # nothing left to clear
        svc.clear_halt(fw.hot, operator="ops-on-call", reason="signer replaced after the verification mismatch")


def test_b05_cancellation_never_suppresses_the_journal_write(fw: FakeWorld) -> None:
    """State machines §11.3 G4: a cancel committed between G3 and G4 does not stop the journal append (bytes that
    exist are potentially executable); it only stops the broadcast (G5)."""
    w1 = fw.withdrawal()
    svc = fw.service()

    def cancel_now() -> None:
        r = fw.backend.cancel(w1, fw.member)
        assert r["withdrawal"]["status"] == "CANCEL_PENDING_PROOF"

    failpoints.set_hook("gateway.after_commit", cancel_now)
    svc.tick()
    failpoints.clear()
    j = journaled_attempts(Journal(fw.tmp / "journal.jsonl"))
    assert [x.yap_tx_id for x in j] == [attempts(fw)[0][2]]
    assert j[0].withdrawal is not None and j[0].withdrawal["gross"] == 10 * YAP  # restore context journaled too
    assert fw.chain.submissions == 0
    assert obligation_state(fw, w1) == ("CANCEL_REQUESTED", "SIGNED")


# --- ambiguity is never a release -----------------------------------------------------------------------------------


def test_b07_no_release_while_an_attempt_may_execute_db_refuses(fw: FakeWorld) -> None:
    """ACC-23, WD-4: with an UNKNOWN attempt the database refuses obligation CANCELLED and WITHDRAWAL_REJECT even when
    the application tries it directly; the service path gives CANCEL_PENDING_PROOF and the worker releases nothing."""
    w1 = fw.withdrawal()
    fw.chain.faults.drop_responses = 1
    svc = fw.service()
    svc.tick()
    fw.chain.restart(lose_mempool=True)  # it may or may not have arrived: here it is gone, but nobody knows
    assert intents(fw)[0][2] == "UNKNOWN"
    fw.backend.run_once()  # APPROVED -> SENT
    with fw.db.connect(APP) as app:
        with pytest.raises(psycopg.errors.CheckViolation, match="ACC-23"):
            app.execute("""UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancel_reason = 'MEMBER_CANCELLED',
                                  cancel_requested_at = now(), cancelled_at = now() WHERE withdrawal_id = %s""",
                        (uuid.UUID(w1),))  # fmt: skip
        with pytest.raises(psycopg.errors.CheckViolation, match="needs its obligation CANCELLED"):
            app.execute("""UPDATE withdrawal SET status = 'REJECTED', reject_reason = 'STAFF_REJECTED',
                                  rejected_at = now() WHERE id = %s""", (uuid.UUID(w1),))  # fmt: skip
    r = fw.backend.cancel(w1, fw.staff, "STAFF_REJECTED")
    assert r["released"] is False and r["withdrawal"]["status"] == "CANCEL_PENDING_PROOF"
    for _ in range(3):
        svc.tick()
        assert fw.backend.run_once()["released"] == 0
    assert balance(fw.seeded, "PENDING_WITHDRAWAL", w1) == 10 * YAP
    assert postings(fw, w1) == ["WITHDRAWAL_REQUEST"]


def test_b08_lost_broadcast_response_does_not_release_funds(fw: FakeWorld) -> None:
    """T-CHAIN-04, T-CONC-33: the answer to the broadcast is lost (UNKNOWN, never "failed"); a staff rejection only
    requests the cancel; the transaction executes anyway → FINAL despite the request, paid once, never released."""
    w1 = fw.withdrawal()
    fw.chain.faults.drop_responses = 1
    svc = fw.service()
    rep = svc.tick()
    assert list(rep.broadcasts.values()) == ["unknown"] and intents(fw)[0][2] == "UNKNOWN"
    r = fw.backend.cancel(w1, fw.staff, "STAFF_REJECTED")
    assert r["withdrawal"]["status"] == "CANCEL_PENDING_PROOF"
    assert fw.backend.run_once()["released"] == 0
    fw.chain.produce_block()  # the request had arrived: it executes
    assert svc.tick().confirmed == {str(q(fw.seeded, "SELECT id FROM chain_intent")[0][0]): "executed"}
    fw.watcher.run()
    rep2 = fw.backend.run_once()
    assert rep2["finalized"] == 1 and rep2["released"] == 0
    w = fw.backend.get(w1)
    assert w["status"] == "FINAL" and w["cancel_reason"] == "STAFF_REJECTED" and w["cancel_requested_at"]
    assert postings(fw, w1) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL"] and executions(fw) == 1
    ledger_invariants(fw.seeded)


def test_b09_checktx_err_expired_is_not_a_proof(fw: FakeWorld) -> None:
    """T-CHAIN-15, R-4: the node's CheckTx clock runs ahead and rejects with ERR_EXPIRED before any final block passes
    the expiry: the intent stays UNKNOWN, no proof, no re-sign, no release; only a final block with T > expires_at_ms
    and nonce ≤ n proves."""
    w1 = fw.withdrawal()
    svc = fw.service()
    fw.chain.faults.checktx_clock_ahead_ms = svc.ttl_ms + 1
    rep = svc.tick()
    assert list(rep.broadcasts.values()) == ["rejected ERR_EXPIRED"]
    assert intents(fw)[0][2] == "UNKNOWN"
    fw.chain.produce_block()  # a block, but before the expiry
    rep = svc.tick()
    assert list(rep.confirmed.values()) == ["pending"] and rep.resigned == []
    assert [a[3] for a in attempts(fw)] == [False]
    fw.backend.cancel(w1, fw.member)
    assert fw.backend.run_once()["released"] == 0
    fw.chain.faults.checktx_clock_ahead_ms = 0
    past_expiry(fw)
    assert list(svc.tick().confirmed.values()) == ["NOT_EXECUTED"]
    assert fw.backend.run_once()["released"] == 1
    assert fw.backend.get(w1)["status"] == "REJECTED" and balance(fw.seeded, "MEMBER", fw.member) == 100 * YAP


def test_b10_expiry_alone_is_not_a_proof(fw: FakeWorld) -> None:
    """F3: wall-clock expiry, a block before the expiry, or an account read at a lower height than the block are not
    proofs; the database refuses a proof with nonce(sender) > n or a block time ≤ the expiry."""
    fw.withdrawal()
    hole = Blackhole()
    svc = fw.service(broadcaster=hole)
    svc.tick()
    exp = int(attempts_full(fw)[0]["expires_at_ms"])
    assert exp < time.time() * 1000  # the wall clock is past the expiry already (fake genesis is in the past)
    fw.chain.produce_block(exp)  # consensus time == expiry: still admissible
    assert list(svc.tick().confirmed.values()) == ["pending"]
    fw.chain.produce_block(exp + 1)
    stale = fw.service(adapter=StaleAccounts(fw.chain), broadcaster=hole)
    assert list(stale.tick().confirmed.values()) == ["pending"]  # nonce read below the block height: no proof
    aid = q(fw.seeded, "SELECT id FROM chain_intent_attempt")[0][0]
    with gwdb.connect(fw.db.gateway_config()) as c:
        for bad in ((5, exp + 1, 1), (5, exp, 0)):  # nonce(sender) > n; block time not after the expiry
            with pytest.raises(psycopg.errors.CheckViolation), gwdb.transaction(c):
                c.execute("""UPDATE chain_intent_attempt SET proof_height = %s, proof_block_time_ms = %s,
                                    proof_nonce = %s, proven_at = now() WHERE id = %s""", (*bad, aid))  # fmt: skip
    assert list(svc.tick().confirmed.values()) == ["NOT_EXECUTED"]


def attempts_full(fw: FakeWorld) -> list[dict[str, Any]]:
    rows = q(fw.seeded, "SELECT attempt_no, tx_nonce, expires_at_ms, fee FROM chain_intent_attempt ORDER BY signed_at")
    return [{"attempt_no": r[0], "nonce": r[1], "expires_at_ms": r[2], "fee": r[3]} for r in rows]


def test_b11_replacement_only_after_proof_and_with_the_same_nonce(fw: FakeWorld) -> None:
    """T-CHAIN-05: attempt 1 never reaches the chain; before the proof no second signature (service and database);
    after the proof attempt 2 has the SAME nonce and a fresh window and executes; the ledger moves only at FINAL."""
    w1 = fw.withdrawal()
    hole = Blackhole()
    svc = fw.service(broadcaster=hole)
    svc.tick()
    assert svc.tick().resigned == []
    iid = q(fw.seeded, "SELECT id FROM chain_intent")[0][0]
    tx = bytes(64) + secrets.token_bytes(64)
    ids = TxIdentifiers.of(tx)
    raises = pytest.raises(psycopg.errors.CheckViolation, match="proven")
    with gwdb.connect(fw.db.gateway_config()) as c, raises, gwdb.transaction(c):
        c.execute("""INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                             signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient,
                             tx_amount, tx_memo, verified_at)
                         SELECT gen_random_uuid(), %s, 2, %s, %s, %s, chain_id, fee, expires_at_ms + 1, tx_sender,
                                tx_nonce, tx_op, tx_recipient, tx_amount, tx_memo, now()
                         FROM chain_intent_attempt WHERE intent_id = %s""",
                      (iid, bytes.fromhex(ids.yap_tx_id), bytes.fromhex(ids.cometbft_tx_hash), tx, iid))  # fmt: skip
    past_expiry(fw)
    svc.broadcaster = AdapterBroadcaster(fw.chain)
    rep = svc.tick()
    assert len(rep.resigned) == 1
    a = attempts_full(fw)
    assert [x["attempt_no"] for x in a] == [1, 2] and a[0]["nonce"] == a[1]["nonce"] == 0
    assert a[1]["expires_at_ms"] > a[0]["expires_at_ms"]
    assert balance(fw.seeded, "PENDING_WITHDRAWAL", w1) == 10 * YAP  # the ledger has not moved
    fw.chain.produce_block()
    fw.watcher.run()
    fw.backend.run_once()
    assert fw.backend.get(w1)["status"] == "FINAL" and executions(fw) == 1
    final = q(fw.seeded, "SELECT encode(final_yap_tx_id, 'hex') FROM chain_intent")[0][0]
    assert final == attempts(fw)[1][2]
    ledger_invariants(fw.seeded)


def test_b12_no_new_nonce_for_an_unresolved_obligation(fw: FakeWorld) -> None:
    """ACC-21: an obligation with an attempt that may still execute never gets another intent (service: it has one;
    database: one intent per obligation) and the allocator does not move."""
    fw.withdrawal()
    svc = fw.service(broadcaster=Blackhole())
    svc.tick()
    for _ in range(3):
        fw.chain.produce_block()
        assert svc.tick().signed == []
    assert next_nonce(fw) == 1 and len(intents(fw)) == 1
    ob, sender = q(fw.seeded, "SELECT obligation_id, sender FROM chain_intent")[0]
    raises = pytest.raises(psycopg.errors.IntegrityError)
    with gwdb.connect(fw.db.gateway_config()) as c, raises, gwdb.transaction(c):
        c.execute("INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES (gen_random_uuid(), %s, %s, 1)",
                  (ob, sender))  # fmt: skip


def test_b13_execution_and_finalisation_are_idempotent(fw: FakeWorld) -> None:
    """T-CHAIN-03, ACC-17: a second confirmation (watcher, worker, finalisation call, identical-byte resubmission
    after execution) writes nothing: one execution, one WITHDRAWAL_FINAL."""
    w1 = fw.withdrawal()
    svc = fw.service()
    svc.tick()
    fw.chain.produce_block()
    assert fw.watcher.run() == 1 and fw.watcher.run() == 0
    assert fw.backend.run_once()["finalized"] == 1
    assert fw.backend.run_once()["finalized"] == 0
    assert fw.backend.one("finalize", withdrawal_id=w1) == {"created": False}
    tx = bytes(q(fw.seeded, "SELECT signed_bytes FROM chain_intent_attempt")[0][0])
    assert fw.chain.submit(tx).kind is SubmitKind.ALREADY_KNOWN
    fw.chain.produce_block()
    assert executions(fw) == 1
    assert postings(fw, w1) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL"]
    assert svc.tick().confirmed == {}  # nothing open any more
    ledger_invariants(fw.seeded)


def test_b14_foreign_transaction_on_our_nonce_halts(fw: FakeWorld) -> None:
    """T-CHAIN-06: a transaction signed outside the gateway with the hot key executes at our nonce: intent HALTED,
    withdrawals_frozen raised (RESERVE_SHORTFALL), all signing by that sender stops, the withdrawal stays owed in
    pending (a cancel only requests; nothing is released)."""
    w1 = fw.withdrawal()
    w2 = fw.withdrawal(5 * YAP)
    svc = fw.service(broadcaster=Blackhole())
    svc.tick()  # both signed (nonces 0 and 1), never sent
    assert sorted(i[1] for i in intents(fw)) == [0, 1]
    oob = SignRequest(key_name="hot", sender=fw.hot, recipient=fw.address, amount=3 * YAP,
                      fee=1000, nonce=0, expires_at_ms=fw.chain.last_block_time_ms + 60_000, memo=b"out of band",
                      chain_id=fw.chain.chain_id)  # fmt: skip
    assert fw.chain.inject_foreign(fw.signer.encode_signed(oob)).kind is SubmitKind.ACCEPTED
    fw.chain.produce_block()
    rep = svc.tick()
    assert "HALTED" in rep.confirmed.values()
    assert q(fw.seeded, "SELECT status FROM chain_intent WHERE nonce = 0") == [("HALTED",)]
    assert q(fw.seeded, "SELECT active, cause FROM system_flag WHERE name = 'withdrawals_frozen'") == [
        (True, "RESERVE_SHORTFALL")
    ]
    assert fw.hot in svc.halted
    assert svc.broadcast_pending() == {attempts(fw)[1][2]: "sender halted"}
    with pytest.raises(BackendError, match="paused"):
        fw.withdrawal(1 * YAP)
    r = fw.backend.cancel(w1, fw.member)
    assert r["withdrawal"]["status"] == "CANCEL_PENDING_PROOF"
    assert fw.backend.run_once()["released"] == 0
    assert balance(fw.seeded, "PENDING_WITHDRAWAL", w1) == 10 * YAP
    assert fw.backend.get(w2)["status"] in ("APPROVED", "SENT")


# --- fees -------------------------------------------------------------------------------------------------------------


def test_b15_fee_accounting_with_and_without_the_account_creation_surcharge(fw: FakeWorld) -> None:
    """WD-2/WD-3, P12, P12a, T-CHAIN-12 (LED-07, LED-08): a never-funded address pays min_fee + creation (fee_reserved
    1 001 000, posted in full); an address that appears between the request and the signing is signed with
    min_fee only and the unused 1 000 000 yip go back to the member."""
    addr1, aid1 = fw.new_address(on_chain=False)
    addr2, aid2 = fw.new_address(on_chain=False)
    w1 = fw.backend.request(fw.member, aid1, 5 * YAP, exists=False)
    w2 = fw.backend.request(fw.member, aid2, 5 * YAP, exists=False)
    assert w1["fee_reserved"] == w2["fee_reserved"] == 1_001_000 and w1["net"] == 3_999_000
    with fw.seeded.owner() as o:  # unverified addresses: end the cooling-off (SEC-W4) for the test
        o.execute("UPDATE withdrawal SET cooling_off_until = now() - interval '1 second' WHERE id = ANY(%s)",
                  ([uuid.UUID(w1["id"]), uuid.UUID(w2["id"])],))  # fmt: skip
    fw.backend.approve(w1["id"])
    fw.backend.approve(w2["id"])
    fw.chain.fund(addr2, 1)  # addr2 appears before signing
    svc = fw.service()
    svc.tick()
    fees = {r[0]: r[1] for r in q(fw.seeded, "SELECT tx_recipient, fee FROM chain_intent_attempt")}
    assert fees == {addr1: 1_001_000, addr2: 1_000}
    fw.chain.produce_block()
    fw.watcher.run()
    assert fw.backend.run_once()["finalized"] == 2
    assert fw.chain.account(addr1).balance == 3_999_000 and fw.chain.account(addr2).balance == 1 + 3_999_000
    assert balance(fw.seeded, "NETWORK_FEES") == 1_002_000
    assert balance(fw.seeded, "MEMBER", fw.member) == 100 * YAP - 10 * YAP + 1_000_000
    ledger_invariants(fw.seeded)
