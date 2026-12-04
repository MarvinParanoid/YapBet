"""DR-01 CLI wiring: export-member, erase-member (with the maintenance sweep), the deletion-journal round trip."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from psycopg_pool import ConnectionPool

from tests.support import factories as f
from tests.support import procs
from tests.support.testdb import TestDatabase
from yapbet.db.tx import transaction

pytestmark = pytest.mark.db


def test_cli_export_erase_and_journal_round_trip(db: TestDatabase, app_pool: ConnectionPool, tmp_path: Path) -> None:
    with transaction(app_pool, strict_lock_order=True) as tx:
        op = f.create_staff(tx, role="OPERATOR")
        member = f.create_user(tx)
        tx.execute(
            "INSERT INTO notification (id, user_id, kind, payload, dedupe_key) VALUES (gen_random_uuid(), %s, 'X', "
            "'{}'::jsonb, 'k1')",
            (member,),
        )
    env = db.env()
    out = tmp_path / "export"
    done = procs.run("yapbet-admin", env, "export-member", "--user", str(member), "--out", str(out),
                     "--operator", str(op), "--reason", "Access request by the member.")  # fmt: skip
    assert done.returncode == 0, done.stderr
    path = Path(json.loads(done.stdout)["file"])
    assert "profile.json" in zipfile.ZipFile(path).namelist()
    bad = procs.run("yapbet-admin", env, "export-member", "--user", str(member), "--out", str(out),
                    "--operator", str(member), "--reason", "Access request by the member.")  # fmt: skip
    assert bad.returncode == 3  # not an OPERATOR
    dry = procs.run("yapbet-admin", env, "erase-member", "--user", str(member), "--operator", str(op),
                    "--reason", "Member asked in writing.", "--dry-run")  # fmt: skip
    assert dry.returncode == 0 and json.loads(dry.stdout)["dry_run"] is True
    erased = procs.run("yapbet-admin", env, "erase-member", "--user", str(member), "--operator", str(op),
                       "--reason", "Member asked in writing.")  # fmt: skip
    assert erased.returncode == 0, erased.stderr
    body = json.loads(erased.stdout)
    assert body["sweep"]["notifications"] == 1
    journal = tmp_path / "journal.json"
    exported = procs.run("yapbet-admin", env, "export-deletion-journal", "--out", str(journal))
    assert exported.returncode == 0 and json.loads(exported.stdout)["entries"] >= 1
    again = procs.run("yapbet-admin", env, "reapply-deletions", "--journal", str(journal))
    assert again.returncode == 0 and json.loads(again.stdout)["already"] == 1
    with app_pool.connection() as conn:
        assert conn.execute("SELECT status, email FROM app_user WHERE id = %s", (member,)).fetchone() == (
            "DELETED",
            None,
        )
