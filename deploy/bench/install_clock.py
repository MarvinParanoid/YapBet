"""Benchmark init only (development environment, never production): install the test clock (``yb_now()`` = clock_timestamp +
offset) as the owner role, so deadlines and dispute windows can be accelerated. The SQL is backend/tests/support/test_clock.sql
without the gateway grant (STANDALONE has no gateway role). Run inside the ``migrate`` container."""

import re
import sys

import psycopg

from yapbet.config import load_settings

sql = open(sys.argv[1]).read()
sql = re.sub(r",\s*yapbet_gateway", "", sql)
settings = load_settings()
with psycopg.connect(settings.migrate_db.conninfo(), autocommit=True) as conn:
    conn.execute(sql)
print("test clock installed")
