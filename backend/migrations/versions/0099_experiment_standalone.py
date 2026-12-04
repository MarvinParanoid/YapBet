"""EXPERIMENTAL (standalone migration PoC, never merged): stand-in for the Standalone mode and the migration seam.

Revision ID: 0099
Revises: 0011
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlfile import run_sql_file

revision = "0099"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql_file("0099_experiment_standalone.up.sql")


def downgrade() -> None:
    raise NotImplementedError("experimental revision")
