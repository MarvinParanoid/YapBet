"""Process crashes (SIGKILL at failpoints) and restore from a pg_dump with the journal ahead (M1.2, Agent B).

The gateway runs as a separate process (``tests/service/child.py``) against a fake chain hosted by this test, so a
``SIGKILL`` loses exactly what a power cut loses: the process memory, an open database transaction and an unsynced
file — never the chain, the committed database or the fsynced journal. Case ids: concurrency-cases.md T-CRASH-12…16,
T-CHAIN-01…03.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Iterator
from urllib.parse import urlsplit

import pytest

from tests.service.conftest import FakeWorld
from tests.service.harness import (
    YAP,
    BackendKilled,
    JournalCheckingChain,
    balance,
    ledger_invariants,
    q,
    run_child,
    serve_chain,
)
from yapbet_gateway.journal import Journal
from yapbet_gateway.service.engine import JournalAhead
from yapbet_gateway.service.records import journaled_attempts

pytestmark = pytest.mark.db


@pytest.fixture
def hosted(fw: FakeWorld) -> Iterator[tuple[tuple[str, int], bytes, JournalCheckingChain]]:
    front = JournalCheckingChain(fw.chain, fw.tmp / "journal.jsonl")
    with serve_chain(front) as (addr, key):
        yield addr, key, front


def child(fw: FakeWorld, hosted: tuple[tuple[str, int], bytes, JournalCheckingChain], failpoint: str = "",
          ticks: int = 1) -> subprocess.CompletedProcess[str]:  # fmt: skip
    return run_child(fw.db, hosted[0], hosted[1], genesis_hash=fw.chain.genesis_hash, journal=fw.tmp / "journal.jsonl",
                     workdir=fw.tmp / "signing-tmp", ticks=ticks,
                     failpoints=f"gateway.{failpoint}=kill" if failpoint else "")  # fmt: skip


def db_attempts(fw: FakeWorld) -> int:
    return int(q(fw.seeded, "SELECT count(*) FROM chain_intent_attempt")[0][0])


def journal_attempts(fw: FakeWorld) -> int:
    p = fw.tmp / "journal.jsonl"
    return len(journaled_attempts(Journal(p, cut_torn_tail=True))) if p.exists() else 0


def finish(fw: FakeWorld, wid: str) -> None:
    """The chain executes, the watcher records it, the worker finalises: exactly one execution and one payout."""
    fw.chain.produce_block()
    fw.watcher.run()
    fw.backend.run_once()
    assert fw.backend.get(wid)["status"] == "FINAL"
    assert fw.chain.account(fw.hot).nonce == 1  # one execution by the hot address
    assert db_attempts(fw) == 1 and journal_attempts(fw) == 1
    kinds = [r[0] for r in q(fw.seeded, "SELECT kind FROM posting WHERE withdrawal_id = %s", uuid.UUID(wid))]
    assert sorted(kinds) == ["WITHDRAWAL_FINAL", "WITHDRAWAL_REQUEST"]
    ledger_invariants(fw.seeded)


@pytest.mark.parametrize(
    "point",
    ["after_nonce_allocation", "after_signing", "after_commit", "after_journal", "after_broadcast"],
)
def test_b20_gateway_sigkill_matrix(fw: FakeWorld, hosted: tuple[tuple[str, int], bytes, JournalCheckingChain],
                                    point: str) -> None:  # fmt: skip
    """T-CHAIN-01/T-CRASH-12 (inside G1–G3: after allocation, after signing), T-CRASH-13 (after commit, before the
    journal), T-CHAIN-02/T-CRASH-14 (after the journal, before broadcast), T-CHAIN-03/T-CRASH-15 (after broadcast,
    before recording): restart recovers with no nonce hole, no second signature, journal-before-broadcast, one
    execution."""
    wid = fw.withdrawal()
    r = child(fw, hosted, point)
    assert r.returncode == -9, r.stderr[-2000:]
    front = hosted[2]
    nonce_after_crash = int(q(fw.seeded, "SELECT next_nonce FROM reserve_address WHERE role = 'HOT'")[0][0])
    if point in ("after_nonce_allocation", "after_signing"):
        assert db_attempts(fw) == 0 and nonce_after_crash == 0 and q(fw.seeded, "SELECT * FROM chain_intent") == []
        assert journal_attempts(fw) == 0
        leftovers = list((fw.tmp / "signing-tmp").iterdir())
        assert len(leftovers) == (1 if point == "after_signing" else 0)  # only a temporary file survives
    elif point == "after_commit":
        assert db_attempts(fw) == 1 and journal_attempts(fw) == 0 and front.submits == []
    elif point == "after_journal":
        assert db_attempts(fw) == 1 and journal_attempts(fw) == 1 and front.submits == []
    else:
        assert q(fw.seeded, "SELECT status FROM chain_intent") == [("SIGNED",)]  # the send was not recorded
        assert len(fw.chain.mempool()) == 1
    r2 = child(fw, hosted)
    assert r2.returncode == 0, r2.stderr[-3000:]
    assert list((fw.tmp / "signing-tmp").iterdir()) == []
    assert front.submits and all(journaled for _, journaled in front.submits)  # G4 before every G5
    assert len({txid for txid, _ in front.submits}) == 1  # identical bytes only
    finish(fw, wid)


Hosted = tuple[tuple[str, int], bytes, JournalCheckingChain]


def test_b21_crash_after_journal_then_cancel_while_down(fw: FakeWorld, hosted: Hosted) -> None:
    """T-CRASH-14: killed after the journal append; a member cancel arrives while the gateway is down: at start no
    broadcast (CANCEL_REQUESTED), the attempt stays potentially executable, release only after the proof."""
    wid = fw.withdrawal()
    assert child(fw, hosted, "after_journal").returncode == -9
    r = fw.backend.cancel(wid, fw.member)
    assert r["withdrawal"]["status"] == "CANCEL_PENDING_PROOF"
    assert child(fw, hosted).returncode == 0
    assert hosted[2].submits == [] and fw.backend.run_once()["released"] == 0
    exp = int(q(fw.seeded, "SELECT expires_at_ms FROM chain_intent_attempt")[0][0])
    fw.chain.produce_block(exp + 1)
    assert child(fw, hosted).returncode == 0
    assert fw.backend.run_once()["released"] == 1
    assert fw.backend.get(wid)["status"] == "REJECTED" and balance(fw.seeded, "MEMBER", fw.member) == 100 * YAP
    ledger_invariants(fw.seeded)


def test_b22_crash_after_execution_before_finalisation(fw: FakeWorld, hosted: Hosted) -> None:
    """The worker (application process) is SIGKILLed after the execution is recorded and before WITHDRAWAL_FINAL is
    committed: the next round finalises exactly once."""
    wid = fw.withdrawal()
    assert child(fw, hosted).returncode == 0
    fw.chain.produce_block()
    fw.watcher.run()
    with pytest.raises(BackendKilled):
        fw.backend.run({"op": "run_once"}, failpoints="withdrawal.finalize.before_posting=kill")
    assert fw.backend.get(wid)["status"] in ("APPROVED", "SENT")
    assert q(fw.seeded, "SELECT count(*) FROM posting WHERE kind = 'WITHDRAWAL_FINAL'") == [(0,)]
    finish(fw, wid)
    assert fw.backend.run_once()["finalized"] == 0


# --- restore from backup ------------------------------------------------------------------------------------------


def _pg(db_url: str) -> tuple[list[str], dict[str, str]]:
    u = urlsplit(db_url)
    env = {**os.environ, "PGPASSWORD": u.password or ""}
    return ["-h", u.hostname or "127.0.0.1", "-p", str(u.port or 5432), "-U", u.username or "postgres"], env


def pg_dump(fw: FakeWorld) -> bytes:
    conn, env = _pg(fw.db.cluster.admin_url)
    r = subprocess.run(["docker", "run", "--rm", "--network", "host", "-e", "PGPASSWORD", "postgres:18.1", "pg_dump",
                        "-Fc", *conn, "-d", fw.db.name],
                       env=env, capture_output=True, timeout=120, check=True)  # fmt: skip
    return r.stdout


def pg_restore(fw: FakeWorld, dump: bytes) -> None:
    fw.db.cluster.drop_database(fw.db.name)
    fw.db.cluster.create_database(fw.db.name)
    conn, env = _pg(fw.db.cluster.admin_url)
    subprocess.run(["docker", "run", "--rm", "-i", "--network", "host", "-e", "PGPASSWORD", "postgres:18.1",
                    "pg_restore", "--exit-on-error", *conn, "-d", fw.db.name], input=dump, env=env,
                   capture_output=True, timeout=120, check=True)  # fmt: skip


@pytest.fixture
def docker_pg() -> None:
    if subprocess.run(["docker", "image", "inspect", "postgres:18.1"], capture_output=True, check=False).returncode:
        pytest.skip("pg_dump/pg_restore run in the postgres:18.1 image, which is not available")


@pytest.mark.parametrize("backup_at", ["after_approval", "before_request"])
def test_b23_restore_with_journal_ahead_executes_exactly_once(fw: FakeWorld, docker_pg: None, backup_at: str) -> None:
    """T-CRASH-16 / accounting §9.6: a pg_dump taken before the attempt (after the approval, or even before the
    request) is restored; the journal holds the signed, broadcast attempt. The gateway refuses to start without the
    re-import; with it (export -> ``yapbet-admin restore-obligations`` in the backend -> gateway re-import) the attempt
    comes back potentially executable (UNKNOWN) — with its withdrawal and request posting, re-created by the
    application's code, when the backup predates them — next_nonce is raised past it, nothing new is signed for it,
    and the chain executes it exactly once (FINAL, one WITHDRAWAL_FINAL)."""
    dump = pg_dump(fw) if backup_at == "before_request" else b""
    wid = fw.withdrawal()
    if backup_at == "after_approval":
        dump = pg_dump(fw)
    svc = fw.service()
    svc.tick()  # signed, journaled, broadcast (in the mempool, not executed yet)
    txid = q(fw.seeded, "SELECT encode(yap_tx_id, 'hex') FROM chain_intent_attempt")[0][0]
    svc.conn.close()
    fw.services.clear()
    pg_restore(fw, dump)
    assert q(fw.seeded, "SELECT count(*) FROM chain_intent_attempt") == [(0,)]
    with pytest.raises(JournalAhead):
        fw.service(with_reimporter=False).startup()
    svc2 = fw.service()
    svc2.startup()
    assert q(fw.seeded, "SELECT nonce, status FROM chain_intent") == [(0, "UNKNOWN")]
    assert q(fw.seeded, "SELECT next_nonce FROM reserve_address WHERE role = 'HOT'") == [(1,)]
    fw.backend.run_once()  # the application's worker: APPROVED -> SENT once the attempt is back (no gateway write)
    w = fw.backend.get(wid)
    assert w["status"] == "SENT" and balance(fw.seeded, "PENDING_WITHDRAWAL", wid) == 10 * YAP
    assert fw.backend.cancel(wid, fw.member)["released"] is False  # re-imported: never released without a proof
    rep = svc2.tick()
    assert rep.signed == [] and rep.resigned == []
    fw.chain.produce_block()
    fw.watcher.run()
    fw.backend.run_once()
    assert fw.backend.get(wid)["status"] == "FINAL"
    assert fw.chain.executed(fw.hot, 0).yap_tx_id == txid and fw.chain.account(fw.hot).nonce == 1
    assert q(fw.seeded, "SELECT count(*) FROM chain_intent_attempt") == [(1,)]
    assert balance(fw.seeded, "MEMBER", fw.member) == 90 * YAP
    ledger_invariants(fw.seeded)
