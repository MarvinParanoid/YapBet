"""The test-mode driver of the real-chain acceptance (``python -m yapbet.cli.e2e_driver``): it runs only in the test
environment and its escrow demonstration leaves the invariants intact (market stake locked, challenge released)."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.db.tx import transaction

pytestmark = pytest.mark.db


def _drive(db: TestDatabase, ops: list[dict[str, Any]], **env: str) -> tuple[int, dict[str, Any]]:
    r = subprocess.run([sys.executable, "-m", "yapbet.cli.e2e_driver", json.dumps(ops)], env=db.env(**env),
                       capture_output=True, text=True, timeout=60, check=False)  # fmt: skip
    lines = r.stdout.strip().splitlines()
    assert lines, r.stderr[-3000:]
    return r.returncode, json.loads(lines[-1])


def test_driver_escrow_lock_and_release_keeps_the_invariants(db: TestDatabase, app_pool: ConnectionPool) -> None:
    rc, out = _drive(db, [{"op": "people"}])
    assert rc == 0, out
    p = out["results"][0]
    assert len(p["code"]) == 16
    with db.owner() as owner, transaction(app_pool, strict_lock_order=True) as tx:
        reserve = f.setup_chain(owner)
        f.credit_member_deposit(tx, owner, reserve, UUID(p["member"]), 10_000_000)
    ops = [{"op": "escrow_demo", "member": p["member"], "opponent": p["opponent"], "stake": 1_000_000, "lock": 2_000_000},
           {"op": "invariant_check"}]  # fmt: skip
    rc, out = _drive(db, ops)
    assert rc == 0, out
    demo, check = out["results"]
    assert demo["before"]["available"] == 10_000_000
    assert demo["during"] == {"available": 7_000_000, "locked": 3_000_000, "withdrawals_in_progress": 0,
                              "holdings": 10_000_000}  # fmt: skip
    assert demo["after"]["available"] == 9_000_000 and demo["after"]["locked"] == 1_000_000
    assert demo["escrows_after"] == {"market_escrow": 1_000_000, "challenge_escrow": 0}
    assert check["ok"] is True, check
    rc, out = _drive(
        db, [{"op": "escrow_demo", "member": p["member"], "opponent": p["opponent"], "stake": 0, "lock": 1}]
    )
    assert rc == 3 and out["error"]["class"] == "CheckViolation"  # a zero stake is refused (prediction CHECK)
    rc, out = _drive(db, [{"op": "people"}], YAPBET_ENVIRONMENT="development")
    assert rc == 2 and out["error"]["detail"] == "test environment only"
