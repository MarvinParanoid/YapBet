-- Revision 0002: generic job queue (M1.1; also in docs/spec/schema/ddl.sql and database-design.md §8.1).
--
-- ddl.sql has no generic job table: due work is found through `next_due_at` on the domain tables (market,
-- challenge), which do not exist yet. M1.1 needs a due-item queue to prove the worker mechanics (lease with
-- FOR UPDATE SKIP LOCKED, retry with backoff, poison items, crash recovery) and to schedule technical jobs.
-- The table is minimal; domain items keep using `next_due_at` (database-design.md §8.2) when they arrive.
-- Retries and quarantine use the DDL's job_item_failure, which needs the item type 'JOB'.
SET lock_timeout = '5s';
SET search_path = yapbet;

ALTER TABLE job_item_failure DROP CONSTRAINT job_item_failure_item_type_check;
ALTER TABLE job_item_failure ADD CONSTRAINT job_item_failure_item_type_check
  CHECK (item_type IN ('MARKET','CHALLENGE','OUTBOX','JOB'));

CREATE TABLE job (                                 -- E: due items for the worker (no personal data in payload)
  id             uuid PRIMARY KEY,
  kind           text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_]{2,63}$'),
  dedupe_key     text NOT NULL UNIQUE CHECK (length(dedupe_key) BETWEEN 1 AND 200),
  payload        jsonb NOT NULL DEFAULT '{}'::jsonb,
  due_at         timestamptz NOT NULL,
  lease_owner    text,
  leased_until   timestamptz,
  attempts       integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  done_at        timestamptz,
  CHECK ((lease_owner IS NULL) = (leased_until IS NULL))
);
CREATE INDEX job_due_idx ON job (due_at) WHERE done_at IS NULL;
COMMENT ON TABLE job IS 'M1.1: generic due-item queue; leases via FOR UPDATE SKIP LOCKED; failures in job_item_failure';

REVOKE ALL ON job FROM PUBLIC;
GRANT SELECT ON job TO yapbet_readonly, yapbet_app, yapbet_maintenance;
GRANT INSERT, UPDATE ON job TO yapbet_app;
GRANT DELETE ON job TO yapbet_maintenance;
