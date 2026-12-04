#!/usr/bin/env python3
"""Verify the operator audit log's hash chain (SEC-AL1) as the application role.  Prints one JSON line; exit 0 = intact.
Runs inside the application image (restore drill, monitor): needs the YAPBET_APP_DATABASE_* variables."""

from __future__ import annotations

import json
import sys

import psycopg

from yapbet.audit.events import verify
from yapbet.config import load_settings

settings = load_settings()
assert settings.app_db is not None
with psycopg.connect(settings.app_db.conninfo(connect_timeout="5")) as conn:
    first_break = verify(conn)
sys.stdout.write(json.dumps({"audit_chain_ok": first_break is None, "first_break_seq": first_break}) + "\n")
sys.exit(0 if first_break is None else 1)
