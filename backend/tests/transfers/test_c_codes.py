"""Stream C (M1.5): sealed deposit codes (SEC-DC2, decision DEC-3, defect D-3) on PostgreSQL — issue, rotate, resolve
and the deposit instructions on sealed rows only, the migration of pre-0008 plaintext rows (lazy and batched, without
losing a deposit in between), a ``k_deposit`` version change, rotation racing the ingestion (T-CONC-43), and no code in
a log line, an e-mail, an audit event, a receipt or an error (T-PRV-25 for C's flows); plus the static part of
T-SEC-48 (one production caller of ``request_tx``; the test drivers refuse to run outside ``test``)."""

from __future__ import annotations

import logging
import re
import secrets
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid7

import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, World, problem
from tests.support import factories as f
from tests.transfers import c_support as c
from tests.transfers.c_support import YAP, W
from yapbet.db.tx import transaction
from yapbet.transfers.deposits import codes, ingest, sealing
from yapbet.transfers.deposits.attribution import FundingConfig

SRC = Path(__file__).resolve().parents[2] / "src" / "yapbet"


def _plaintext_row(world: World, user_id: object) -> str:
    """A deposit code as written before revision 0008 (plaintext column only)."""
    code = codes.generate_code()
    with transaction(world.pool, strict_lock_order=True) as tx:
        tx.execute("INSERT INTO deposit_code (id, user_id, code) VALUES (%s, %s, %s)", (uuid7(), user_id, code))
    return code


def _leaks(text: str, secrets_: list[str]) -> list[str]:
    return [s for s in secrets_ if s in text or s.lower() in text or s.encode().hex() in text]


@pytest.mark.db
def test_d3_issue_rotate_resolve_and_instructions_never_write_or_leak_a_plaintext_code(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    m = world.sign_up("Sealed")
    first = c.code_of(m)
    assert c.code_of(m) == first  # stable while active
    r = m.post(f"{W}/deposit-code/rotation")
    assert r.status_code == 201, r.text
    second = r.json()["data"]["deposit_code"]
    assert second != first and r.json()["data"]["previous_code_valid_until"]
    assert re.fullmatch(r"[A-Z2-7]{16}", second)
    sender = f.tyap_address()
    c.deposit(world, m, 2 * YAP, sender=sender, memo=f" {first[:4]}-{first[4:8]} {first[8:].lower()}\n".encode())
    c.deposit(world, m, 3 * YAP, memo=second.encode())
    assert world.balance(m.user_id) == 5 * YAP  # SEC-DC5 normalisation; DEP-5 grace of the rotated code
    problem(m.post(f"{W}/withdrawals/{uuid7()}/cancellation"), 404, "NOT_FOUND")
    world.clock.advance(31 * DAY)  # the old code expires: suspense
    c.deposit(world, m, 4 * YAP, memo=first.encode())
    assert world.balance(m.user_id) == 5 * YAP
    with world.pool.connection() as conn:
        rows = conn.execute("SELECT id, code, code_hmac, code_ciphertext, key_version FROM deposit_code").fetchall()
        dump = "\n".join(
            str(conn.execute(q).fetchall())
            for q in (
                "SELECT payload FROM outbox_message",
                "SELECT details, reason FROM audit_event",
                "SELECT convert_from(body, 'UTF8') FROM account_receipt",
                "SELECT failures FROM invariant_check_run",
            )
        )
    s = c.sealer(world)
    assert len(rows) == 2 and all(code is None and version == 1 for _, code, _, _, version in rows)
    plain = {cid: s.unseal(cid, bytes(ct), v) for cid, _, _, ct, v in rows}
    assert set(plain.values()) == {first, second}
    assert all(plain[cid].encode() not in bytes(ct) and bytes(mac) == s.lookup_hmac(plain[cid], 1)
               for cid, _, mac, ct, _ in rows)  # fmt: skip
    logged = "\n".join(rec.getMessage() + " " + str(rec.__dict__) for rec in caplog.records)
    assert _leaks(logged, [first, second]) == [] and _leaks(dump, [first, second]) == []
    assert "DEPOSIT_CODE" in dump  # the receipts are there, the code is not
    with world.pool.connection() as conn:
        active = codes.active_code(conn, m.user_id)
    assert active is not None and active.code is None and second not in repr(active)


@pytest.mark.db
def test_existing_plaintext_codes_keep_working_and_are_sealed_lazily_and_in_batches(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """The 0008 migration path through C's code: a pre-0008 code still attributes deposits before it is sealed (no
    loss in the migration window), its owner's instructions seal it in place and show the same code, and
    ``seal_plaintext_codes`` (the admin command I wires) seals the rest; afterwards everything resolves by HMAC."""
    caplog.set_level(logging.DEBUG)
    alice, bob = world.sign_up("Alice"), world.sign_up("Bob")
    a_code, b_code = _plaintext_row(world, alice.user_id), _plaintext_row(world, bob.user_id)
    c.deposit(world, None, 1 * YAP, memo=b_code.encode())  # before any sealing: attributed by the plaintext
    assert world.balance(bob.user_id) == YAP
    assert c.code_of(alice) == a_code  # lazy: sealed in place on first read by the owner
    assert world.scalar("SELECT count(*) FROM deposit_code WHERE code IS NOT NULL") == 1
    with transaction(world.pool, strict_lock_order=True) as tx:
        assert sealing.seal_plaintext_codes(tx, c.sealer(world)) == 1
        assert sealing.seal_plaintext_codes(tx, c.sealer(world)) == 0
    assert world.scalar("SELECT count(*) FROM deposit_code WHERE code IS NOT NULL OR code_hmac IS NULL") == 0
    c.deposit(world, None, 2 * YAP, memo=a_code.encode())
    c.deposit(world, None, 3 * YAP, memo=b_code.encode())
    assert (world.balance(alice.user_id), world.balance(bob.user_id)) == (2 * YAP, 4 * YAP)
    assert c.code_of(bob) == b_code
    logged = "\n".join(rec.getMessage() + " " + str(rec.__dict__) for rec in caplog.records)
    assert _leaks(logged, [a_code, b_code]) == []


@pytest.mark.db
def test_a_new_k_deposit_version_keeps_older_codes_attributable(world: World, tmp_path: Path) -> None:
    m = world.sign_up("Keys")
    old = c.code_of(m)
    keyfile = tmp_path / "k_deposit.keys"
    keyfile.write_text(world.db.cluster.deposit_code_key_file.read_text() + f"v2:{secrets.token_hex(32)}\n")
    keyfile.chmod(0o600)
    app = c.app_with(world, YAPBET_DEPOSIT_CODE_KEY_FILE=str(keyfile))
    new_sealer = app.state.deposit_code_sealer
    assert new_sealer.current_version == 2
    twin = c.client_as(app, m)
    assert c.code_of(twin) == old  # the v1 row still decrypts
    rotated = twin.post(f"{W}/deposit-code/rotation").json()["data"]["deposit_code"]
    assert world.scalar("SELECT max(key_version) FROM deposit_code") == 2
    for memo, amount in ((old, YAP), (rotated, 2 * YAP)):
        f.record_chain_tx(world.owner, sender=f.tyap_address(), recipient=world.reserve.hot, amount=amount,
                          memo=memo.encode())  # fmt: skip
    ingest.run_once(world.pool, FundingConfig(), strict_lock_order=True, sealer=new_sealer, receipts=c.issuer(world))
    assert world.balance(m.user_id) == 3 * YAP


@pytest.mark.db
def test_t_conc_43_rotation_racing_the_ingestion_of_the_old_code_credits_once(world: World) -> None:
    m = world.sign_up("Race")
    for i in range(5):
        old = c.code_of(m)
        tid = f.record_chain_tx(world.owner, sender=f.tyap_address(), recipient=world.reserve.hot, amount=YAP,
                                memo=old.encode())  # fmt: skip
        barrier = threading.Barrier(3)
        statuses: list[int] = []

        def rotate(barrier: threading.Barrier = barrier, statuses: list[int] = statuses) -> None:
            barrier.wait()
            statuses.append(m.post(f"{W}/deposit-code/rotation").status_code)

        def ingest_pass(barrier: threading.Barrier = barrier) -> None:
            barrier.wait()
            c.ingest_all(world)

        threads = [threading.Thread(target=rotate), threading.Thread(target=ingest_pass),
                   threading.Thread(target=ingest_pass)]  # fmt: skip
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert statuses in ([201], [429])  # 3 rotations a day
        assert world.scalar("SELECT status FROM deposit WHERE yap_tx_id = %s", (tid,)) == "CREDITED"
        assert world.scalar("SELECT user_id FROM deposit WHERE yap_tx_id = %s", (tid,)) == m.user_id
        assert world.balance(m.user_id) == (i + 1) * YAP
        if statuses == [429]:
            world.clock.advance(DAY)
    assert world.scalar("SELECT count(*) FROM account_receipt WHERE user_id = %s", (m.user_id,)) == 5


def test_memo_normalisation_reads_whole_codes_only() -> None:
    code = codes.generate_code()
    grouped = f"{code[:4]} {code[4:8]}-{code[8:12]} {code[12:]}"
    assert codes.memo_code(grouped.encode()) == code and codes.memo_code(f"\t{grouped.lower()}\r\n".encode()) == code
    assert codes.memo_code(f"pay {code}".encode()) is None  # nothing else in a memo is interpreted
    assert codes.memo_code(code.encode() + b"\xc3\xa9") is None and codes.memo_code(b"") is None
    assert "code=" not in repr(codes.DepositCode(uuid7(), uuid7(), None, None, code))  # type: ignore[arg-type]
    with pytest.raises(Exception, match="k_deposit is not configured") as exc:
        codes._require(None)
    assert code not in str(exc.value)


# --- T-SEC-48 (static) --------------------------------------------------------------------------------------------------


def test_t_sec_48_request_tx_has_one_production_caller_and_the_drivers_are_test_only() -> None:
    callers = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if re.search(r"\brequest_tx\(", p.read_text(encoding="utf-8"))
    }
    assert callers == {"api/routes/yap.py", "transfers/withdrawals/service.py"}  # the definition + the API
    pool_callers = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if re.search(r"\b(service|withdrawals)\.request\(", p.read_text(encoding="utf-8"))
    }
    assert pool_callers == {"transfers/withdrawals/testing.py"}  # the out-of-process test driver only
    for module in ("yapbet.transfers.withdrawals.testing", "yapbet.cli.e2e_driver"):
        r = subprocess.run([sys.executable, "-m", module, "[]"], env={"YAPBET_ENVIRONMENT": "development",
                                                                      "PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True, timeout=60, check=False)  # fmt: skip
        assert r.returncode == 2, (module, r.stdout, r.stderr)
