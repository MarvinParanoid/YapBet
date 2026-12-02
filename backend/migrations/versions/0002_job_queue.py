"""M1.1 generic job queue (not in ddl.sql) and the item type JOB for job_item_failure.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlfile import run_sql_file

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0002_job_queue.up.sql")


def downgrade() -> None:
    run_sql_file("0002_job_queue.down.sql")
