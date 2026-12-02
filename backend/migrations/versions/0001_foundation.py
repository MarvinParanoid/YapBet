"""M1.1 foundation tables from ddl.sql: yb_now(), idempotency, outbox, job failures, heartbeat, audit.

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlfile import run_sql_file

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0001_foundation.up.sql")


def downgrade() -> None:
    raise RuntimeError("the baseline revision has no downgrade (database-design.md §10: only the latest revision)")
