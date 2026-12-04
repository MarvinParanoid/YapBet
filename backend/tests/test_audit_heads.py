"""M1.9 A3: the signed audit-log head — production, targets, alerts, verification, export (SEC-AL4)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg_pool import ConnectionPool

from tests.support import procs
from tests.support.testdb import TestDatabase
from yapbet.audit import events
from yapbet.db.tx import transaction
from yapbet.evidence import audit_heads
from yapbet.evidence.log_signing import LogSigner

pytestmark = pytest.mark.db

OP = "yapbet-test"
DAY = timedelta(days=1)


def _events(pool: ConnectionPool, n: int) -> None:
    with transaction(pool, strict_lock_order=True) as tx:
        for _ in range(n):
            events.append(tx, actor_kind="USER", actor_id=uuid4(), action="LOGIN_SUCCEEDED")


def test_head_is_a_valid_signed_audit_head_record(db: TestDatabase, app_pool: ConnectionPool) -> None:
    signer = db.cluster.log_signer()
    with app_pool.connection() as conn:
        assert audit_heads.produce(conn, signer, OP) is None  # an empty chain has nothing to attest
    _events(app_pool, 3)
    with app_pool.connection() as conn:
        head = audit_heads.produce(conn, signer, OP)
        assert head is not None
        last = conn.execute("SELECT entry_hash FROM audit_event WHERE seq = 3").fetchone()
        assert last is not None and head["record"]["entry_hash"] == bytes(last[0]).hex()
        assert head["record"]["seq"] == "3" and head["record"]["schema"] == "yapbet.audit-head/1"
        assert head["key_id"] == signer.key_id
        assert audit_heads.verify_envelope(head, signer.public_key) is None
        assert audit_heads.check_against_chain(conn, head) is None


def test_verification_rejects_forgery_wrong_key_and_malformed(db: TestDatabase, app_pool: ConnectionPool) -> None:
    signer = db.cluster.log_signer()
    _events(app_pool, 2)
    with app_pool.connection() as conn:
        head = audit_heads.produce(conn, signer, OP)
    assert head is not None
    forged = json.loads(json.dumps(head))
    forged["record"]["seq"] = "1"
    assert audit_heads.verify_envelope(forged, signer.public_key) == "the signature does not verify"
    other = LogSigner.from_seed(bytes(range(32)))
    assert "not the key" in str(audit_heads.verify_envelope(head, other.public_key))
    assert "malformed" in str(audit_heads.verify_envelope({"record": {}}, signer.public_key))
    extra = json.loads(json.dumps(head))
    extra["record"]["note"] = "x"
    assert "not a yapbet.audit-head/1" in str(audit_heads.verify_envelope(extra, signer.public_key))


def test_a_preserved_head_detects_rewrite_truncation_and_rollback(db: TestDatabase, app_pool: ConnectionPool) -> None:
    signer = db.cluster.log_signer()
    _events(app_pool, 4)
    with app_pool.connection() as conn:
        head = audit_heads.produce(conn, signer, OP)
    assert head is not None
    _events(app_pool, 2)  # growth is fine
    with app_pool.connection() as conn:
        assert audit_heads.check_against_chain(conn, head) is None
    with db.admin() as conn:  # an operator with superuser rights rewrites history (outside the app's threat model)
        conn.execute("ALTER TABLE yapbet.audit_event DISABLE TRIGGER audit_event_append_only")
        conn.execute("ALTER TABLE yapbet.audit_event DISABLE TRIGGER audit_event_no_truncate")
        conn.execute("UPDATE yapbet.audit_event SET reason = 'edited' WHERE seq = 4")
        conn.execute("ALTER TABLE yapbet.audit_event ENABLE TRIGGER audit_event_append_only")
    with app_pool.connection() as conn:  # the edit changes nothing the head covers directly: entry_hash is stored...
        assert audit_heads.check_against_chain(conn, head) is None
        assert events.verify(conn) == 4  # ...but the chain verification catches the recomputed-hash mismatch
    with db.admin() as conn:  # a rewritten tail with consistent hashes would carry other hashes: simulate it
        conn.execute("ALTER TABLE yapbet.audit_event DISABLE TRIGGER audit_event_append_only")
        conn.execute("UPDATE yapbet.audit_event SET entry_hash = decode(repeat('ab', 32), 'hex') WHERE seq = 4")
        conn.execute("ALTER TABLE yapbet.audit_event ENABLE TRIGGER audit_event_append_only")
    with app_pool.connection() as conn:
        assert "different entry" in str(audit_heads.check_against_chain(conn, head))
    with db.admin() as conn:  # truncation / roll-back below the head
        conn.execute("ALTER TABLE yapbet.audit_event DISABLE TRIGGER audit_event_append_only")
        conn.execute("DELETE FROM yapbet.audit_event WHERE seq >= 3")
        conn.execute("ALTER TABLE yapbet.audit_event ENABLE TRIGGER audit_event_append_only")
    with app_pool.connection() as conn:
        assert "shorter" in str(audit_heads.check_against_chain(conn, head))


def test_run_writes_atomically_once_per_interval_and_alerts_when_missing(
    db: TestDatabase, app_pool: ConnectionPool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    signer = db.cluster.log_signer()
    _events(app_pool, 2)
    primary, mirror = audit_heads.PathTarget(tmp_path / "heads"), audit_heads.PathTarget(tmp_path / "offhost")
    t0 = datetime.now(UTC).replace(microsecond=0)
    with app_pool.connection() as conn:
        first = audit_heads.run(conn, signer, OP, [primary, mirror], interval=DAY, now=t0)
        assert first.produced and first.seq == 2 and len(first.written) == 2 and not first.missing_alert
        # a restart within the interval does not add heads
        again = audit_heads.run(conn, signer, OP, [primary, mirror], interval=DAY, now=t0 + timedelta(hours=3))
        assert again.skipped_fresh and not again.produced
        assert len(primary.heads()) == len(mirror.heads()) == 1
        assert [p.name for p in tmp_path.glob("heads/*")] == [primary.heads()[0][2].name]  # no temp files left
        # the worker was down for three days: alert, then produce
        caplog.set_level(logging.ERROR)
        late = audit_heads.run(conn, signer, OP, [primary, mirror], interval=DAY, now=datetime.now(UTC) + 3 * DAY)
        assert late.missing_alert and late.produced
        assert any(getattr(r, "event", "") == "audit_head.missing" for r in caplog.records)
        # a failing target is reported, the others still receive the head
        blocked = tmp_path / "blocked"
        blocked.write_text("a file where a directory should be")
        broken = audit_heads.PathTarget(blocked)
        later = audit_heads.run(conn, signer, OP, [primary, broken], interval=DAY, now=datetime.now(UTC) + 5 * DAY)
        assert later.failed == [str(blocked)] and len(later.written) == 1


def test_target_never_overwrites_and_is_idempotent(tmp_path: Path) -> None:
    target = audit_heads.PathTarget(tmp_path)
    assert target.write("audit-head-000000000001-20261204T000000000000Z.json", {"a": 1}) is True
    assert target.write("audit-head-000000000001-20261204T000000000000Z.json", {"a": 1}) is False
    with pytest.raises(FileExistsError):
        target.write("audit-head-000000000001-20261204T000000000000Z.json", {"a": 2})


def test_export_and_verify_commands(db: TestDatabase, app_pool: ConnectionPool, tmp_path: Path) -> None:
    _events(app_pool, 3)
    out = tmp_path / "export"
    env = db.env()
    done = procs.run("yapbet-admin", env, "audit-head-export", "--out", str(out))
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["seq"] == 3 and len(report["written"]) == 1
    files = sorted(out.glob("audit-head-*.json"))
    assert len(files) == 1
    key = db.cluster.log_signer()
    ok = procs.run("yapbet-admin", env, "audit-head-verify", "--path", str(out), "--chain")
    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["verified"] == 1
    # offline form: no database role is needed with an explicit public key
    offline = procs.run("yapbet-admin", {k: v for k, v in env.items() if "DATABASE" not in k}, "audit-head-verify",
                        "--path", str(files[0]), "--public-key", key.public_key.hex())  # fmt: skip
    assert offline.returncode == 0, offline.stderr
    # tamper with the preserved copy
    doc = json.loads(files[0].read_text())
    doc["record"]["seq"] = "99"
    files[0].write_text(json.dumps(doc))
    bad = procs.run("yapbet-admin", env, "audit-head-verify", "--path", str(out))
    assert bad.returncode == 3 and json.loads(bad.stdout)["failed"] == 1


def test_standalone_script_verifies_and_detects_rollback(db: TestDatabase, app_pool: ConnectionPool,
                                                         tmp_path: Path) -> None:  # fmt: skip
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    signer = db.cluster.log_signer()
    _events(app_pool, 3)
    target = audit_heads.PathTarget(tmp_path)
    with app_pool.connection() as conn:
        h1 = audit_heads.produce(conn, signer, OP)
        _events(app_pool, 1)
        h2 = audit_heads.produce(conn, signer, OP)
    assert h1 is not None and h2 is not None
    target.write(audit_heads.file_name(h1), h1)
    target.write(audit_heads.file_name(h2), h2)
    script = Path(__file__).resolve().parents[2] / "tools" / "verify_audit_head.py"

    def run(*paths: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), "--public-key", signer.public_key.hex(), *map(str, paths)],
            capture_output=True, text=True, check=False,
        )  # fmt: skip

    assert run(tmp_path).returncode == 0
    # the later-signed head claims a lower seq: a roll-back between two preserved copies
    h3 = json.loads(json.dumps(h1))
    h3["record"]["signed_at"] = "2099-01-01T00:00:00.000000Z"
    h3 = signer.envelope(h3["record"])
    target.write("audit-head-000000000003-20990101T000000000000Z.json", h3)
    bad = run(tmp_path)
    assert bad.returncode == 1 and "roll-back" in bad.stdout
