"""TEST-ONLY seeder for the restore-drill test (never run in production): gives the disposable stack real rows.

STANDALONE has no deposits and no chain, so the ledger content comes from the real STANDALONE path (seed() in
lib-test-stack.sh runs `yapbet-admin create-staff` and `yapbet-admin issue-internal-currency`: ISSUANCE_FUNDING postings
into the grant budget); this script adds N member rows (sign-up produces the same rows through the API).  Idea taken
from tools/benchmark/stack/seed.py of the unmerged branch experiment/standalone-benchmark.
"""

from __future__ import annotations

import os
from uuid import uuid4

from yapbet.config import load_settings
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction

N = int(os.environ.get("SEED_USERS", "8"))
settings = load_settings()
assert settings.app_db
pool = open_pool(settings.app_db, max_size=2, wait=True)
for i in range(N):
    with transaction(pool, strict_lock_order=False) as tx:
        tx.execute(
            """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                     terms_version, terms_accepted_at)
               VALUES (%s, %s, %s, 'en', 'ACTIVE', now(), 18, 'alpha-1', now())""",
            (uuid4(), f"drill-{i:03d}@drill.invalid", f"Drill {i:03d}"),
        )
pool.close()
print(f"seeded {N} members")
