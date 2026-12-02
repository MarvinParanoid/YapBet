-- Test-only clock (test-strategy.md §2.1; M1.3 integration contracts §10). Installed as the owner role
-- (yapbet_migrator) into migrated TEST databases only: by backend/tests/support/testdb.py and by
-- gateway/tests/pgharness.py. Production databases never contain test_clock (readiness: yapbet.db.clock).
SET search_path = yapbet;
CREATE TABLE test_clock (
  id       integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  "offset" interval NOT NULL DEFAULT interval '0'
);
INSERT INTO test_clock DEFAULT VALUES;
CREATE OR REPLACE FUNCTION yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS
  $$ SELECT clock_timestamp() + coalesce((SELECT "offset" FROM yapbet.test_clock WHERE id = 1), interval '0') $$;
REVOKE ALL ON test_clock FROM PUBLIC;
GRANT SELECT ON test_clock TO yapbet_app, yapbet_maintenance, yapbet_readonly, yapbet_gateway;
