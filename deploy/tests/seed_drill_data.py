"""TEST-ONLY seeder for the restore-drill test (never run in production): gives the disposable stack real ledger rows.

Uses the backend's own test factories (mounted read-only from backend/tests into the migrate container): a chain
network + reserve rows, N members with credited deposits (DEPOSIT_CREDIT postings), one operator.  Idea taken from
tools/benchmark/stack/seed.py of the unmerged branch experiment/standalone-benchmark (test-funded balances).
In STANDALONE the funding path will differ (Stream B); this only supplies postings so that the invariant check and
the parity probe have something to verify.
"""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg

from tests.support import factories as f
from yapbet.config import load_settings
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction

N = int(os.environ.get("SEED_USERS", "8"))
settings = load_settings()
assert settings.migrate_db and settings.app_db
owner = psycopg.connect(settings.migrate_db.conninfo(), autocommit=True)
owner.execute("SET search_path = yapbet")
reserve = f.setup_chain(owner)
pool = open_pool(settings.app_db, max_size=2, wait=True)
for i in range(N):
    with transaction(pool, strict_lock_order=False) as tx:
        uid = uuid4()
        tx.execute(
            """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                     terms_version, terms_accepted_at)
               VALUES (%s, %s, %s, 'en', 'ACTIVE', now(), 18, 'alpha-1', now())""",
            (uid, f"drill-{i:03d}@drill.invalid", f"Drill {i:03d}"),
        )
        f.credit_member_deposit(tx, owner, reserve, uid, (i + 1) * 1_000_000)
pool.close()
print(f"seeded {N} members with deposits")
