-- Revision 0001: foundation tables of M1.1, copied from docs/spec/schema/ddl.sql.
-- Every statement below is the DDL's text for the object (sections 0, 1, 2, 14, 15, 16, 18, 19), restricted to the
-- foundation tables. Differences from ddl.sql (checked by tests/test_migrations.py, T-MIG-01):
--   * idempotency_record.user_id and outbox_message.user_id have no FOREIGN KEY to app_user yet: app_user is an
--     identity table (M1.3/M1.5). The revision that creates app_user adds both foreign keys.
-- Runs as yapbet_owner (migrations/env.py: SET ROLE yapbet_owner); schema yapbet exists (yapbet-migrate bootstrap).
SET lock_timeout = '5s';
SET search_path = yapbet;

-- 0. Roles (cluster-wide). Created by `yapbet-migrate bootstrap`; this block is the DDL's idempotent guard and is a
--    no-op when they exist (creating them needs CREATEROLE, which the owner does not have).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_owner')    THEN CREATE ROLE yapbet_owner    NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_app')      THEN CREATE ROLE yapbet_app      NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_gateway')  THEN CREATE ROLE yapbet_gateway  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_maintenance')  THEN CREATE ROLE yapbet_maintenance  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_readonly') THEN CREATE ROLE yapbet_readonly NOLOGIN; END IF;
END $$;

-- 1. The only clock used for deadlines (TIME-1). Test databases replace this function (test-strategy.md §2.1).
CREATE FUNCTION yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS $$ SELECT clock_timestamp() $$;

-- Domains used by the foundation tables (ddl.sql §1).
CREATE DOMAIN sha256             AS bytea  CHECK (octet_length(VALUE) = 32);
CREATE DOMAIN hash128            AS bytea  CHECK (octet_length(VALUE) = 16);   -- ip_hash (SEC-AL3)

-- 2. Generic guard functions
-- Fact tables: no UPDATE, DELETE or TRUNCATE for any role, with narrow exceptions:
--   * yapbet_maintenance may UPDATE columns to NULL (tombstoning) and set erased_at (column grants limit which);
--   * a DELETE is allowed when TG_ARGV[0] = 'retention' and the role is yapbet_maintenance, or when the owner sets
--     yapbet.purge_community to the row's community_id (end-of-retention purge, database-design.md §11);
--   * TG_ARGV[0] = 'ledger' (ledger, wallet and chain facts): never deleted, not even by a community purge — they are
--     the financial record of global YAP balances and the chain reconciliation (accounting-invariants.md §9).
CREATE FUNCTION forbid_fact_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  k text; o jsonb; n jsonb;
BEGIN
  IF TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'append-only table %: TRUNCATE is not allowed', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF TG_NARGS > 0 AND TG_ARGV[0] = 'ledger' THEN
      RAISE EXCEPTION 'ledger table %: rows are never deleted', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (TG_NARGS > 0 AND TG_ARGV[0] = 'retention' AND current_user = 'yapbet_maintenance')
       OR (pg_has_role(current_user, 'yapbet_owner', 'USAGE')
           AND current_setting('yapbet.purge_community', true) IS NOT NULL
           AND current_setting('yapbet.purge_community', true) = to_jsonb(OLD) ->> 'community_id') THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'append-only table %: DELETE is not allowed', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
  END IF;
  -- UPDATE
  IF current_user <> 'yapbet_maintenance' OR (TG_NARGS > 0 AND TG_ARGV[0] = 'ledger') THEN
    RAISE EXCEPTION 'append-only table %: UPDATE is not allowed', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
  END IF;
  o := to_jsonb(OLD); n := to_jsonb(NEW);
  FOR k IN SELECT jsonb_object_keys(n) LOOP
    IF (n -> k) IS DISTINCT FROM (o -> k) AND NOT ((n -> k) = 'null'::jsonb OR k = 'erased_at') THEN
      RAISE EXCEPTION 'append-only table %: erasure may only set columns to NULL (column %)', TG_TABLE_NAME, k
        USING ERRCODE = 'insufficient_privilege';
    END IF;
  END LOOP;
  RETURN NEW;
END $$;

-- 14. Audit
CREATE TABLE audit_event (                         -- SEC-AL1: append-only, hash-chained, prefix-pruned (SEC-AL5)
  seq                 bigint PRIMARY KEY CHECK (seq >= 1),
  at                  timestamptz NOT NULL DEFAULT clock_timestamp(),
  actor_kind          text NOT NULL CHECK (actor_kind IN ('USER','STAFF','SYSTEM')),
  actor_id            uuid,
  action              text NOT NULL CHECK (action ~ '^[A-Z][A-Z0-9_]{2,63}$'),
  target_type         text,
  target_id           uuid,
  community_id        uuid,
  request_id          uuid,
  ip_hash             hash128,
  user_agent_summary  text CHECK (length(user_agent_summary) <= 100),
  reason              text CHECK (length(reason) <= 2000),
  case_id             text,
  details             jsonb NOT NULL DEFAULT '{}'::jsonb,
  prev_hash           sha256 NOT NULL,
  entry_hash          sha256 NOT NULL UNIQUE,
  CHECK ((actor_kind = 'SYSTEM') = (actor_id IS NULL))
);
CREATE INDEX audit_event_at_idx ON audit_event (at);
CREATE INDEX audit_event_actor_idx ON audit_event (actor_id, at);
COMMENT ON COLUMN audit_event.ip_hash IS 'PD: monthly-keyed hash; unlinkable after key destruction; prefix-pruned (SEC-AL5)';

-- 15. Outbox
CREATE TABLE outbox_message (
  id               uuid PRIMARY KEY,
  dedupe_key       text NOT NULL UNIQUE,
  channel          text NOT NULL CHECK (channel IN ('EMAIL','IN_APP')),
  user_id          uuid NOT NULL,                    -- ddl.sql: REFERENCES app_user(id) (added with app_user)
  template         text NOT NULL,
  payload          jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
  available_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  attempts         integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  last_error       text,
  sent_at          timestamptz,
  dead_at          timestamptz,
  CHECK (sent_at IS NULL OR dead_at IS NULL)
);
CREATE INDEX outbox_pending_idx ON outbox_message (available_at) WHERE sent_at IS NULL AND dead_at IS NULL;
COMMENT ON COLUMN outbox_message.payload IS 'PD: may contain names/email; row deleted by retention after send';

-- 16. Idempotency, jobs, operations
CREATE TABLE idempotency_record (                  -- state machines §9.1; api.md §5
  user_id         uuid NOT NULL,                   -- ddl.sql: REFERENCES app_user(id) (added with app_user)
  key             uuid NOT NULL,
  method          text NOT NULL CHECK (method IN ('POST','PUT','PATCH','DELETE')),
  route           text NOT NULL,
  fingerprint     sha256 NOT NULL,
  response_status smallint NOT NULL CHECK (response_status BETWEEN 200 AND 599),
  response_body   jsonb NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at      timestamptz NOT NULL,
  PRIMARY KEY (user_id, key),
  CHECK (expires_at > created_at)
);
CREATE INDEX idempotency_expires_idx ON idempotency_record (expires_at);

CREATE TABLE job_item_failure (                    -- worker bookkeeping for poison items (database-design.md §8)
  item_type        text NOT NULL CHECK (item_type IN ('MARKET','CHALLENGE','OUTBOX')),
  item_id          uuid NOT NULL,
  attempts         integer NOT NULL CHECK (attempts >= 1),
  first_failed_at  timestamptz NOT NULL,
  last_failed_at   timestamptz NOT NULL,
  last_error       text NOT NULL,
  next_attempt_at  timestamptz NOT NULL,
  quarantined_at   timestamptz,
  PRIMARY KEY (item_type, item_id)
);

CREATE TABLE worker_heartbeat (                    -- deployment-and-operations.md: readiness of the worker and gateway
  worker_id      text PRIMARY KEY,
  started_at     timestamptz NOT NULL,
  beat_at        timestamptz NOT NULL
);

-- 18. Append-only guards: audit_event is append-only, but rows are deleted by retention (maintenance role only)
CREATE TRIGGER audit_event_append_only BEFORE UPDATE OR DELETE ON audit_event
  FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation('retention');
CREATE TRIGGER audit_event_no_truncate BEFORE TRUNCATE ON audit_event
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();

-- 19. Privileges (database-design.md §5), restricted to the foundation tables
REVOKE ALL ON audit_event, outbox_message, idempotency_record, job_item_failure, worker_heartbeat FROM PUBLIC;
REVOKE ALL ON FUNCTION yb_now(), forbid_fact_mutation() FROM PUBLIC;
GRANT SELECT ON audit_event, outbox_message, idempotency_record, job_item_failure, worker_heartbeat
  TO yapbet_readonly, yapbet_app, yapbet_maintenance;
-- readiness reads the schema version as the application role
GRANT SELECT ON alembic_version TO yapbet_readonly, yapbet_app, yapbet_maintenance;

-- (a) facts: INSERT only
GRANT INSERT ON audit_event TO yapbet_app;
-- (b) mutable state: INSERT, UPDATE
GRANT INSERT, UPDATE ON outbox_message, job_item_failure, worker_heartbeat TO yapbet_app;
-- (c) ephemeral: DELETE allowed
GRANT INSERT, UPDATE, DELETE ON idempotency_record TO yapbet_app;
GRANT DELETE ON job_item_failure TO yapbet_app;
-- (d) maintenance role: retention deletes only
GRANT DELETE ON audit_event, outbox_message, idempotency_record TO yapbet_maintenance;
-- (e) chain gateway: its own heartbeat only; no access to idempotency, outbox, audit or job bookkeeping
GRANT INSERT ON worker_heartbeat TO yapbet_gateway;
GRANT SELECT, UPDATE (beat_at) ON worker_heartbeat TO yapbet_gateway;

REVOKE ALL ON FUNCTION yb_now() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION yb_now() TO yapbet_app, yapbet_maintenance, yapbet_readonly, yapbet_gateway;
