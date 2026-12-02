-- YapBet MVP (S0) PostgreSQL schema — M0.5 specification artefact.
-- Normative description: docs/spec/database-design.md. Ledger rules: docs/spec/accounting-invariants.md.
-- Target: PostgreSQL 17 or 18. Validated by docs/spec/tools/validate_ddl.sh.
--
-- Conventions
--   * One schema `yapbet`. Object owner: role yapbet_owner (migrations). Runtime role: yapbet_app (API + worker).
--     Maintenance role (retention deletes, erasure/tombstoning; auth-and-security.md SEC-DB2): yapbet_maintenance.
--     Read-only role: yapbet_readonly. Backup and metrics-exporter roles are created by operations, not here.
--   * Enumerations are text DOMAINs with CHECK lists, named exactly as in docs/spec/README.md
--     (database-design.md §3.2 explains the choice over CREATE TYPE ... AS ENUM).
--   * Points are BIGINT whole points; no floating-point column exists in this schema.
--   * Primary keys are application-generated UUIDv7 unless stated otherwise.
--   * "Fact" tables are insert-only for yapbet_app (no UPDATE/DELETE grant) and guarded by triggers for every role.
--   * Columns carrying personal data have a COMMENT starting with 'PD:' (erasure rule, database-design.md §11).

\set ON_ERROR_STOP on
SET client_min_messages = warning;

-- ----------------------------------------------------------------------------------------------------------
-- 0. Roles (cluster-wide; created only if missing so the script is re-runnable on a fresh database)
-- ----------------------------------------------------------------------------------------------------------
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_owner')    THEN CREATE ROLE yapbet_owner    NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_app')      THEN CREATE ROLE yapbet_app      NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_maintenance')  THEN CREATE ROLE yapbet_maintenance  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_readonly') THEN CREATE ROLE yapbet_readonly NOLOGIN; END IF;
END $$;

CREATE SCHEMA yapbet AUTHORIZATION yapbet_owner;
REVOKE ALL ON SCHEMA yapbet FROM PUBLIC;
GRANT USAGE ON SCHEMA yapbet TO yapbet_app, yapbet_maintenance, yapbet_readonly;

SET ROLE yapbet_owner;
SET search_path = yapbet;

-- ----------------------------------------------------------------------------------------------------------
-- 1. Enumerations (README "Enumerations (single source of truth)") and schema-local enumerations
-- ----------------------------------------------------------------------------------------------------------
CREATE DOMAIN side               AS text CHECK (VALUE IN ('YES','NO'));
CREATE DOMAIN outcome            AS text CHECK (VALUE IN ('YES','NO','INVALID','CANCELLED'));
CREATE DOMAIN visibility         AS text CHECK (VALUE IN ('OPEN','NAMES_HIDDEN'));
CREATE DOMAIN market_status      AS text CHECK (VALUE IN ('PENDING_CONSENT','OPEN','CLOSED','PROPOSED','DISPUTED','SETTLED','REJECTED'));
CREATE DOMAIN challenge_status   AS text CHECK (VALUE IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED','SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL'));
CREATE DOMAIN settlement_kind    AS text CHECK (VALUE IN ('WINNER','ONE_SIDED_REFUND','NO_STAKES','EVENT_VOID'));
CREATE DOMAIN settlement_reason  AS text CHECK (VALUE IN ('WINNER','NO_WINNING_STAKE','NO_LOSING_STAKE','NO_STAKES','INVALID','CANCELLED'));
CREATE DOMAIN void_cause         AS text CHECK (VALUE IN ('CREATOR_CANCELLED','ADMIN_CANCELLED','MODERATION_REMOVED','RESOLVER_UNAVAILABLE','NO_ELIGIBLE_REVIEWER','CHALLENGE_NO_AGREEMENT','COMMUNITY_CLOSED'));
CREATE DOMAIN dispute_status     AS text CHECK (VALUE IN ('OPEN','VOTING','DECIDED'));
CREATE DOMAIN dispute_decision   AS text CHECK (VALUE IN ('CONFIRM','CHANGE','INVALID'));
CREATE DOMAIN community_role     AS text CHECK (VALUE IN ('OWNER','ADMIN','MEMBER'));
CREATE DOMAIN staff_role         AS text CHECK (VALUE IN ('OPERATOR','MODERATOR'));
CREATE DOMAIN membership_status  AS text CHECK (VALUE IN ('ACTIVE','LEFT','REMOVED'));
CREATE DOMAIN user_status        AS text CHECK (VALUE IN ('ACTIVE','SUSPENDED','DELETION_PENDING','DELETED'));
-- schema-local (database-design.md §3.2; proposed for addition to the README table)
CREATE DOMAIN asset              AS text CHECK (VALUE = 'POINTS');
CREATE DOMAIN account_kind       AS text CHECK (VALUE IN ('ISSUANCE','MEMBER','MARKET_ESCROW','CHALLENGE_ESCROW'));
CREATE DOMAIN posting_kind       AS text CHECK (VALUE IN ('ALLOWANCE','STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT','CHALLENGE_RELEASE','SETTLEMENT','REFUND','CORRECTION'));
CREATE DOMAIN ambiguity_rule     AS text CHECK (VALUE IN ('RESOLVER_DECIDES','INVALID'));
CREATE DOMAIN evidence_kind      AS text CHECK (VALUE IN ('LINK','NOTE','IMAGE'));
CREATE DOMAIN decider_step       AS text CHECK (VALUE IN ('NAMED_REVIEWER','ADMIN','VOTE','ARBITER','NOMINEE'));
CREATE DOMAIN points             AS bigint CHECK (VALUE >= 0);
CREATE DOMAIN sha256             AS bytea  CHECK (octet_length(VALUE) = 32);
CREATE DOMAIN probability_pct    AS smallint CHECK (VALUE BETWEEN 1 AND 99);
CREATE DOMAIN hash128            AS bytea  CHECK (octet_length(VALUE) = 16);   -- ip_hash (SEC-AL3)

-- The only clock used for deadlines (TIME-1). Test databases replace this function (test-strategy.md §2.1).
CREATE FUNCTION yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS $$ SELECT clock_timestamp() $$;

-- ----------------------------------------------------------------------------------------------------------
-- 2. Generic guard functions
-- ----------------------------------------------------------------------------------------------------------

-- Fact tables: no UPDATE, DELETE or TRUNCATE for any role, with two narrow exceptions:
--   * yapbet_maintenance may UPDATE columns to NULL (tombstoning) and set erased_at (column grants limit which);
--   * a DELETE is allowed when TG_ARGV[0] = 'retention' and the role is yapbet_maintenance, or when the owner sets
--     yapbet.purge_community to the row's community_id (end-of-retention purge, database-design.md §11).
CREATE FUNCTION forbid_fact_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  k text; o jsonb; n jsonb;
BEGIN
  IF TG_OP = 'TRUNCATE' THEN
    RAISE EXCEPTION 'append-only table %: TRUNCATE is not allowed', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF (TG_NARGS > 0 AND TG_ARGV[0] = 'retention' AND current_user = 'yapbet_maintenance')
       OR (pg_has_role(current_user, 'yapbet_owner', 'USAGE')
           AND current_setting('yapbet.purge_community', true) IS NOT NULL
           AND current_setting('yapbet.purge_community', true) = to_jsonb(OLD) ->> 'community_id') THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'append-only table %: DELETE is not allowed', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
  END IF;
  -- UPDATE
  IF current_user <> 'yapbet_maintenance' THEN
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

-- Columns listed in TG_ARGV must never change after insert (mutable state tables with immutable identity).
CREATE FUNCTION forbid_column_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  i int;
BEGIN
  FOR i IN 0 .. TG_NARGS - 1 LOOP
    IF (to_jsonb(NEW) -> TG_ARGV[i]) IS DISTINCT FROM (to_jsonb(OLD) -> TG_ARGV[i]) THEN
      RAISE EXCEPTION '%.% is immutable', TG_TABLE_NAME, TG_ARGV[i] USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END LOOP;
  RETURN NEW;
END $$;

-- ----------------------------------------------------------------------------------------------------------
-- 3. Identity
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE app_user (
  id                    uuid PRIMARY KEY,
  email                 text,                                  -- normalised (SEC-L3)
  display_name          text,
  locale                text CHECK (locale IN ('en','ru')),
  status                user_status NOT NULL DEFAULT 'ACTIVE',
  age_confirmed_at      timestamptz,                           -- SEC-S2: no date of birth stored
  age_threshold         smallint CHECK (age_threshold BETWEEN 16 AND 21),
  terms_version         text,
  terms_accepted_at     timestamptz,
  accepts_challenges    boolean NOT NULL DEFAULT true,
  webauthn_user_handle  bytea UNIQUE CHECK (octet_length(webauthn_user_handle) = 64),   -- SEC-PK3
  created_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  deletion_requested_at timestamptz,
  erased_at             timestamptz,
  CHECK (email IS NULL OR length(email) BETWEEN 3 AND 254),
  CHECK (display_name IS NULL OR length(display_name) BETWEEN 1 AND 40),
  CHECK ((status = 'DELETED') = (erased_at IS NOT NULL)),
  CHECK (status = 'DELETED' OR (email IS NOT NULL AND display_name IS NOT NULL AND locale IS NOT NULL
                                AND age_confirmed_at IS NOT NULL AND terms_accepted_at IS NOT NULL)),
  CHECK (status <> 'DELETED' OR (email IS NULL AND display_name IS NULL AND webauthn_user_handle IS NULL))
);
CREATE UNIQUE INDEX app_user_email_uq ON app_user (lower(email)) WHERE email IS NOT NULL;
COMMENT ON COLUMN app_user.email             IS 'PD: erase (NULL) at deletion (PRV-DL4)';
COMMENT ON COLUMN app_user.display_name      IS 'PD: erase (NULL, shown as "Deleted member") at deletion';
COMMENT ON COLUMN app_user.locale            IS 'PD: erase (NULL) at deletion';
COMMENT ON COLUMN app_user.age_confirmed_at  IS 'PD: NULL 12 months after deletion (privacy §5 row 3)';
COMMENT ON COLUMN app_user.terms_accepted_at IS 'PD: NULL 12 months after deletion (privacy §5 row 3)';

CREATE TABLE staff_grant (                       -- SEC-ST1/ST2: staff accounts are never community members
  user_id     uuid PRIMARY KEY REFERENCES app_user(id),
  role        staff_role NOT NULL,
  granted_at  timestamptz NOT NULL DEFAULT clock_timestamp(),
  granted_by  uuid REFERENCES app_user(id),
  revoked_at  timestamptz
);

CREATE TABLE login_request (                     -- SEC-L1..L8; deleted 24 h after expiry
  id                uuid PRIMARY KEY,
  email_hash        sha256 NOT NULL,
  user_id           uuid REFERENCES app_user(id),
  purpose           text NOT NULL CHECK (purpose IN ('LOGIN','SIGNUP','EMAIL_CHANGE','STEP_UP')),
  token_hash        sha256 NOT NULL UNIQUE,
  code_hmac         sha256 NOT NULL,
  handle_hash       sha256 NOT NULL,
  wrong_attempts    smallint NOT NULL DEFAULT 0 CHECK (wrong_attempts BETWEEN 0 AND 5),
  created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at        timestamptz NOT NULL,
  consumed_at       timestamptz,
  CHECK (expires_at > created_at)
);
CREATE INDEX login_request_email_idx ON login_request (email_hash) WHERE consumed_at IS NULL;
CREATE INDEX login_request_expires_idx ON login_request (expires_at);

CREATE TABLE user_session (                      -- SEC-SE3
  id                   uuid PRIMARY KEY,
  user_id              uuid NOT NULL REFERENCES app_user(id),
  token_hash           sha256 NOT NULL UNIQUE,
  csrf_token_hash      sha256 NOT NULL,
  auth_method          text NOT NULL CHECK (auth_method IN ('EMAIL_LINK','EMAIL_CODE','PASSKEY')),
  is_staff             boolean NOT NULL DEFAULT false,
  created_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
  last_seen_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
  authenticated_at     timestamptz NOT NULL,
  idle_expires_at      timestamptz NOT NULL,
  absolute_expires_at  timestamptz NOT NULL,
  revoked_at           timestamptz,
  revoked_reason       text,
  user_agent_summary   text CHECK (length(user_agent_summary) <= 100),
  ip_hash              hash128
);
CREATE INDEX user_session_user_idx ON user_session (user_id) WHERE revoked_at IS NULL;
COMMENT ON COLUMN user_session.user_agent_summary IS 'PD: row deleted 30 days after expiry/revocation and at deletion';
COMMENT ON COLUMN user_session.ip_hash            IS 'PD: monthly-keyed hash (SEC-AL3); row deleted as above';

CREATE TABLE passkey_credential (                -- SEC-PK4
  id              uuid PRIMARY KEY,
  user_id         uuid NOT NULL REFERENCES app_user(id),
  credential_id   bytea NOT NULL UNIQUE,
  public_key      bytea NOT NULL,
  sign_count      bigint NOT NULL DEFAULT 0 CHECK (sign_count >= 0),
  transports      text[] NOT NULL DEFAULT '{}',
  backup_eligible boolean NOT NULL DEFAULT false,
  backup_state    boolean NOT NULL DEFAULT false,
  aaguid          uuid,
  user_label      text CHECK (length(user_label) <= 40),
  created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
  last_used_at    timestamptz
);
COMMENT ON COLUMN passkey_credential.user_label IS 'PD: row deleted on removal or account deletion';

CREATE TABLE webauthn_challenge (                -- SEC-PK5: 5-minute TTL, single use
  id            uuid PRIMARY KEY,
  user_id       uuid REFERENCES app_user(id),
  challenge     bytea NOT NULL CHECK (octet_length(challenge) >= 32),
  purpose       text NOT NULL CHECK (purpose IN ('REGISTER','AUTHENTICATE','STEP_UP')),
  created_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at    timestamptz NOT NULL,
  consumed_at   timestamptz
);

CREATE TABLE challenge_block (                   -- privacy §5 row 25
  blocker_user_id  uuid NOT NULL REFERENCES app_user(id),
  blocked_user_id  uuid NOT NULL REFERENCES app_user(id),
  created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (blocker_user_id, blocked_user_id),
  CHECK (blocker_user_id <> blocked_user_id)
);

CREATE TABLE rate_counter (                      -- SEC-RL; rows deleted 48 h after their window
  key            text NOT NULL,
  window_start   timestamptz NOT NULL,
  count          integer NOT NULL CHECK (count >= 0),
  PRIMARY KEY (key, window_start)
);

CREATE TABLE ip_hash_key (                       -- SEC-AL3: monthly key, destroyed after two months
  month          date PRIMARY KEY CHECK (extract(day FROM month) = 1),
  key            bytea CHECK (octet_length(key) = 32),
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  destroyed_at   timestamptz,
  CHECK ((key IS NULL) = (destroyed_at IS NOT NULL))
);

-- ----------------------------------------------------------------------------------------------------------
-- 4. Communities
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE community (
  id                      uuid PRIMARY KEY,
  name                    text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  description             text NOT NULL DEFAULT '' CHECK (length(description) <= 2000),
  house_rules             text NOT NULL DEFAULT '' CHECK (length(house_rules) <= 10000),
  language                text NOT NULL CHECK (language IN ('en','ru')),
  created_by_user_id      uuid NOT NULL REFERENCES app_user(id),
  created_at              timestamptz NOT NULL DEFAULT clock_timestamp(),
  current_policy_version  integer NOT NULL DEFAULT 1 CHECK (current_policy_version >= 1),
  version                 integer NOT NULL DEFAULT 1 CHECK (version >= 1),   -- If-Match (state machines §9.3)
  closed_at               timestamptz
);
CREATE TRIGGER community_immutable BEFORE UPDATE ON community
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','created_by_user_id','created_at');

CREATE TABLE community_policy (                  -- fact: one row per version (REQ-C7)
  community_id            uuid NOT NULL REFERENCES community(id),
  version                 integer NOT NULL CHECK (version >= 1),
  allowance               points NOT NULL CHECK (allowance BETWEEN 100 AND 10000),
  min_stake               points NOT NULL CHECK (min_stake BETWEEN 1 AND 100),
  stake_cap               points NOT NULL CHECK (stake_cap BETWEEN 1 AND 10000),
  dispute_window_s        integer NOT NULL CHECK (dispute_window_s BETWEEN 86400 AND 259200),
  resolver_may_predict    boolean NOT NULL DEFAULT false,
  subject_may_predict     boolean NOT NULL DEFAULT false,
  default_visibility      visibility NOT NULL DEFAULT 'OPEN',
  members_may_invite      boolean NOT NULL DEFAULT false,
  challenges_enabled      boolean NOT NULL DEFAULT true,
  member_markets_allowed  boolean NOT NULL DEFAULT true,
  created_by_user_id      uuid NOT NULL REFERENCES app_user(id),
  created_at              timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (community_id, version),
  CHECK (min_stake <= stake_cap)
);

-- allowance is set at creation and fixed afterwards (mvp-requirements §10)
CREATE FUNCTION policy_allowance_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.version > 1 AND NEW.allowance IS DISTINCT FROM
     (SELECT allowance FROM community_policy WHERE community_id = NEW.community_id AND version = 1) THEN
    RAISE EXCEPTION 'community_policy.allowance cannot change after version 1' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER community_policy_allowance BEFORE INSERT ON community_policy
  FOR EACH ROW EXECUTE FUNCTION policy_allowance_fixed();

CREATE TABLE membership (
  community_id       uuid NOT NULL REFERENCES community(id),
  user_id            uuid NOT NULL REFERENCES app_user(id),
  role               community_role NOT NULL DEFAULT 'MEMBER',
  status             membership_status NOT NULL DEFAULT 'ACTIVE',
  joined_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
  left_at            timestamptz,
  ended_by_user_id   uuid REFERENCES app_user(id),
  PRIMARY KEY (community_id, user_id),
  CHECK ((status = 'ACTIVE') = (left_at IS NULL)),
  CHECK (role <> 'OWNER' OR status = 'ACTIVE')
);
CREATE UNIQUE INDEX membership_one_owner_uq ON membership (community_id) WHERE role = 'OWNER';
CREATE INDEX membership_user_idx ON membership (user_id);
CREATE TRIGGER membership_immutable BEFORE UPDATE ON membership
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('community_id','user_id','joined_at');

-- staff accounts are never members (SEC-ST2)
CREATE FUNCTION membership_not_staff() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM staff_grant WHERE user_id = NEW.user_id AND revoked_at IS NULL) THEN
    RAISE EXCEPTION 'staff accounts cannot be community members' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER membership_not_staff BEFORE INSERT ON membership
  FOR EACH ROW EXECUTE FUNCTION membership_not_staff();

CREATE TABLE membership_cmid (                   -- fact: cmid per key epoch (canonical-formats.md §3; SEC-K3)
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  key_version    smallint NOT NULL CHECK (key_version >= 1),
  cmid           text NOT NULL UNIQUE,
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (community_id, user_id, key_version),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);

CREATE TABLE invitation (
  id                   uuid PRIMARY KEY,
  community_id         uuid NOT NULL REFERENCES community(id),
  code_hash            sha256 NOT NULL UNIQUE,
  created_by_user_id   uuid NOT NULL,
  created_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at           timestamptz NOT NULL,
  max_uses             integer NOT NULL DEFAULT 1 CHECK (max_uses BETWEEN 1 AND 50),
  uses                 integer NOT NULL DEFAULT 0,
  revoked_at           timestamptz,
  FOREIGN KEY (community_id, created_by_user_id) REFERENCES membership(community_id, user_id),
  CHECK (uses BETWEEN 0 AND max_uses),
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '30 days')
);

CREATE TABLE invitation_use (                    -- fact
  invitation_id  uuid NOT NULL REFERENCES invitation(id),
  user_id        uuid NOT NULL REFERENCES app_user(id),
  used_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY (invitation_id, user_id)
);

-- ----------------------------------------------------------------------------------------------------------
-- 5. Markets and predictions
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE market (
  id                   uuid PRIMARY KEY,
  community_id         uuid NOT NULL REFERENCES community(id),
  policy_version       integer NOT NULL,
  created_by_user_id   uuid NOT NULL,
  resolver_user_id     uuid NOT NULL,
  reviewer_user_id     uuid,
  subject_user_id      uuid,
  visibility           visibility NOT NULL,
  ambiguity_rule       ambiguity_rule NOT NULL,
  status               market_status NOT NULL,
  close_at             timestamptz NOT NULL,
  resolve_by           timestamptz NOT NULL,
  consent_deadline     timestamptz,
  opened_at            timestamptz,
  ended_at             timestamptz,                      -- settled or rejected
  last_event_at        timestamptz NOT NULL,             -- TIME-2
  last_seq             bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
  next_due_at          timestamptz,                      -- earliest pending deadline (state machines §10)
  created_at           timestamptz NOT NULL,
  UNIQUE (community_id, id),
  FOREIGN KEY (community_id, policy_version)     REFERENCES community_policy(community_id, version),
  FOREIGN KEY (community_id, created_by_user_id) REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, resolver_user_id)   REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, reviewer_user_id)   REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, subject_user_id)    REFERENCES membership(community_id, user_id),
  CHECK (resolve_by >= close_at AND resolve_by <= close_at + interval '30 days'),
  CHECK (reviewer_user_id IS NULL OR reviewer_user_id <> resolver_user_id),
  CHECK (subject_user_id IS NULL OR subject_user_id NOT IN (created_by_user_id, resolver_user_id)),
  CHECK (subject_user_id IS NULL OR reviewer_user_id IS NULL OR subject_user_id <> reviewer_user_id),
  CHECK ((subject_user_id IS NULL) = (consent_deadline IS NULL)),
  CHECK (status <> 'PENDING_CONSENT' OR subject_user_id IS NOT NULL),
  CHECK ((status IN ('PENDING_CONSENT','REJECTED')) = (opened_at IS NULL)),
  CHECK ((status IN ('SETTLED','REJECTED')) = (ended_at IS NOT NULL)),
  CHECK (status NOT IN ('SETTLED','REJECTED') OR next_due_at IS NULL)
);
CREATE INDEX market_due_idx ON market (next_due_at)
  WHERE status NOT IN ('SETTLED','REJECTED') AND next_due_at IS NOT NULL;
CREATE INDEX market_community_status_idx ON market (community_id, status, close_at);

CREATE FUNCTION market_transition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status, NEW.status) IN (
       ('PENDING_CONSENT','OPEN'), ('PENDING_CONSENT','REJECTED'),
       ('OPEN','CLOSED'), ('OPEN','SETTLED'),
       ('CLOSED','PROPOSED'), ('CLOSED','SETTLED'),
       ('PROPOSED','DISPUTED'), ('PROPOSED','SETTLED'),
       ('DISPUTED','SETTLED')) THEN
    RAISE EXCEPTION 'illegal market transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.last_seq < OLD.last_seq OR NEW.last_event_at < OLD.last_event_at THEN
    RAISE EXCEPTION 'market seq and last_event_at are monotonic' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER market_transition BEFORE UPDATE ON market
  FOR EACH ROW EXECUTE FUNCTION market_transition_guard();
CREATE TRIGGER market_immutable BEFORE UPDATE ON market
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','community_id','policy_version','created_by_user_id',
    'resolver_user_id','reviewer_user_id','subject_user_id','visibility','ambiguity_rule','close_at','resolve_by',
    'consent_deadline','created_at');

CREATE TABLE market_rules (                       -- fact: v1 = rules, v>=2 = clarifications (REQ-M4)
  market_id          uuid NOT NULL REFERENCES market(id),
  version            integer NOT NULL CHECK (version >= 1),
  community_id       uuid NOT NULL,
  question           text CHECK (length(question) BETWEEN 1 AND 300),
  yes_means          text CHECK (length(yes_means) BETWEEN 1 AND 2000),
  source_text        text CHECK (length(source_text) BETWEEN 1 AND 1000),
  clarification      text CHECK (length(clarification) BETWEEN 1 AND 2000),
  author_user_id     uuid NOT NULL,
  created_at         timestamptz NOT NULL,
  commitment_hash    sha256 NOT NULL,
  PRIMARY KEY (market_id, version),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, author_user_id) REFERENCES membership(community_id, user_id),
  CHECK ((version = 1) = (question IS NOT NULL AND yes_means IS NOT NULL AND source_text IS NOT NULL)),
  CHECK ((version = 1) = (clarification IS NULL))
);

-- A member's position: insert-only; fixes the side (REQ-P1) and the participant number (pseudonym "Participant n").
CREATE TABLE market_position (
  market_id        uuid NOT NULL REFERENCES market(id),
  user_id          uuid NOT NULL,
  community_id     uuid NOT NULL,
  side             side NOT NULL,
  participant_no   integer NOT NULL CHECK (participant_no >= 1),
  first_seq        bigint NOT NULL CHECK (first_seq >= 1),
  pmid             text NOT NULL,                       -- per-market pseudonym (canonical-formats.md §3)
  created_at       timestamptz NOT NULL,
  PRIMARY KEY (market_id, user_id),
  UNIQUE (market_id, user_id, side),
  UNIQUE (market_id, participant_no),
  UNIQUE (market_id, first_seq),
  UNIQUE (market_id, pmid),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);

CREATE TABLE prediction (                         -- fact: one accepted stake increment
  id             uuid PRIMARY KEY,
  market_id      uuid NOT NULL,
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  seq            bigint NOT NULL CHECK (seq >= 1),
  t              timestamptz NOT NULL,
  side           side NOT NULL,
  stake          bigint NOT NULL CHECK (stake >= 1),
  UNIQUE (market_id, seq),
  FOREIGN KEY (market_id, user_id, side) REFERENCES market_position(market_id, user_id, side),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id)
);
CREATE INDEX prediction_member_idx ON prediction (market_id, user_id);
CREATE INDEX prediction_user_idx ON prediction (user_id, community_id);

CREATE TABLE forecast_revision (                  -- fact; probability NULL = forecast withdrawn
  id             uuid PRIMARY KEY,
  market_id      uuid NOT NULL,
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  seq            bigint NOT NULL CHECK (seq >= 1),
  t              timestamptz NOT NULL,
  probability    probability_pct,
  prediction_id  uuid UNIQUE REFERENCES prediction(id),  -- set when given together with a prediction (same seq)
  UNIQUE (market_id, seq),
  FOREIGN KEY (market_id, user_id) REFERENCES market_position(market_id, user_id),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id)
);
CREATE INDEX forecast_revision_member_idx ON forecast_revision (market_id, user_id, seq DESC);

CREATE TABLE market_comment (                     -- mutable content (REQ-M7)
  id             uuid PRIMARY KEY,
  market_id      uuid NOT NULL,
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  body           text CHECK (length(body) BETWEEN 1 AND 2000),
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  edited_at      timestamptz,
  deleted_at     timestamptz,
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id),
  CHECK (body IS NOT NULL OR deleted_at IS NOT NULL)
);
CREATE INDEX market_comment_market_idx ON market_comment (market_id, created_at);
COMMENT ON COLUMN market_comment.body IS 'PD: NULL when deleted by author or at account deletion';

CREATE TABLE market_published_aggregate (          -- names-hidden aggregates (privacy-requirements.md PRV-A3)
  market_id      uuid PRIMARY KEY REFERENCES market(id),
  computed_at    timestamptz NOT NULL,
  pool_yes       points NOT NULL,
  pool_no        points NOT NULL,
  participants_band text NOT NULL
);

-- ----------------------------------------------------------------------------------------------------------
-- 6. Challenges
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE challenge (
  id                    uuid PRIMARY KEY,
  community_id          uuid NOT NULL REFERENCES community(id),
  policy_version        integer NOT NULL,
  proposer_user_id      uuid NOT NULL,
  opponent_user_id      uuid NOT NULL,
  arbiter_user_id       uuid,
  arbiter_accepted      boolean,                     -- set at acceptance (H2)
  claim                 text NOT NULL CHECK (length(claim) BETWEEN 1 AND 300),
  yes_means             text NOT NULL CHECK (length(yes_means) BETWEEN 1 AND 2000),
  source_text           text NOT NULL CHECK (length(source_text) BETWEEN 1 AND 1000),
  proposer_side         side NOT NULL,
  a                     bigint NOT NULL CHECK (a >= 1),
  c                     bigint NOT NULL CHECK (c >= 1),
  f                     bigint,
  a_matched             bigint,                      -- A = floor(a*F/c)
  terms_version         integer NOT NULL DEFAULT 1 CHECK (terms_version >= 1),
  proposer_probability  probability_pct,
  opponent_probability  probability_pct,
  status                challenge_status NOT NULL DEFAULT 'OPEN',
  accept_deadline       timestamptz NOT NULL,
  close_at              timestamptz NOT NULL,
  accepted_at           timestamptz,
  ended_at              timestamptz,
  last_event_at         timestamptz NOT NULL,
  next_due_at           timestamptz,
  created_at            timestamptz NOT NULL,
  UNIQUE (community_id, id),
  FOREIGN KEY (community_id, policy_version)   REFERENCES community_policy(community_id, version),
  FOREIGN KEY (community_id, proposer_user_id) REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, opponent_user_id) REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, arbiter_user_id)  REFERENCES membership(community_id, user_id),
  CHECK (proposer_user_id <> opponent_user_id),
  CHECK (arbiter_user_id IS NULL OR arbiter_user_id NOT IN (proposer_user_id, opponent_user_id)),
  CHECK (arbiter_accepted IS NULL OR arbiter_user_id IS NOT NULL),
  CHECK (accept_deadline <= close_at),
  CHECK ((f IS NULL) = (a_matched IS NULL) AND (f IS NULL) = (accepted_at IS NULL)),
  CHECK (f IS NULL OR (f BETWEEN 1 AND c AND a_matched = div(a::numeric * f, c) AND a_matched >= 1)),
  CHECK (status NOT IN ('ACCEPTED','CLOSED','PROPOSED','DISPUTED','CANCELLED_MUTUAL') OR f IS NOT NULL),
  CHECK (status NOT IN ('OPEN','DECLINED','WITHDRAWN','EXPIRED') OR f IS NULL),
  CHECK ((status IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL')) = (ended_at IS NOT NULL)),
  CHECK (ended_at IS NULL OR next_due_at IS NULL)
);
CREATE INDEX challenge_due_idx ON challenge (next_due_at)
  WHERE status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL') AND next_due_at IS NOT NULL;
CREATE INDEX challenge_community_idx ON challenge (community_id, status);
CREATE INDEX challenge_proposer_idx ON challenge (proposer_user_id);
CREATE INDEX challenge_opponent_idx ON challenge (opponent_user_id);

CREATE FUNCTION challenge_transition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status, NEW.status) IN (
       ('OPEN','ACCEPTED'), ('OPEN','DECLINED'), ('OPEN','WITHDRAWN'), ('OPEN','EXPIRED'), ('OPEN','SETTLED'),
       ('ACCEPTED','CANCELLED_MUTUAL'), ('ACCEPTED','CLOSED'), ('ACCEPTED','SETTLED'),
       ('CLOSED','PROPOSED'), ('CLOSED','SETTLED'),
       ('PROPOSED','DISPUTED'), ('PROPOSED','SETTLED'),
       ('DISPUTED','SETTLED')) THEN
    RAISE EXCEPTION 'illegal challenge transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.f IS NOT NULL AND (NEW.f IS DISTINCT FROM OLD.f OR NEW.a_matched IS DISTINCT FROM OLD.a_matched) THEN
    RAISE EXCEPTION 'challenge F and A are immutable once set' USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.last_event_at < OLD.last_event_at THEN
    RAISE EXCEPTION 'challenge last_event_at is monotonic' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER challenge_transition BEFORE UPDATE ON challenge
  FOR EACH ROW EXECUTE FUNCTION challenge_transition_guard();
CREATE TRIGGER challenge_immutable BEFORE UPDATE ON challenge
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','community_id','policy_version','proposer_user_id',
    'opponent_user_id','arbiter_user_id','claim','yes_means','source_text','proposer_side','a','c',
    'terms_version','accept_deadline','close_at','created_at');

CREATE TABLE challenge_cancel_consent (            -- fact (H6)
  challenge_id   uuid NOT NULL REFERENCES challenge(id),
  user_id        uuid NOT NULL REFERENCES app_user(id),
  community_id   uuid NOT NULL,
  t              timestamptz NOT NULL,
  PRIMARY KEY (challenge_id, user_id),
  FOREIGN KEY (community_id, challenge_id) REFERENCES challenge(community_id, id)
);

-- ----------------------------------------------------------------------------------------------------------
-- 7. Resolution, evidence, disputes
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE resolution (                          -- fact: the single outcome proposal of an item (M9, H8)
  id                 uuid PRIMARY KEY,
  community_id       uuid NOT NULL REFERENCES community(id),
  market_id          uuid UNIQUE REFERENCES market(id),
  challenge_id       uuid UNIQUE REFERENCES challenge(id),
  proposer_user_id   uuid NOT NULL,
  outcome            outcome NOT NULL CHECK (outcome IN ('YES','NO','INVALID')),
  event_time         timestamptz,
  t                  timestamptz NOT NULL,
  window_ends_at     timestamptz NOT NULL,
  FOREIGN KEY (community_id, proposer_user_id) REFERENCES membership(community_id, user_id),
  CHECK ((market_id IS NULL) <> (challenge_id IS NULL)),
  CHECK (event_time IS NULL OR (market_id IS NOT NULL AND outcome <> 'INVALID')),
  CHECK (window_ends_at > t)
);

CREATE TABLE dispute (                             -- mutable workflow state (§6.2, H12–H15)
  id                   uuid PRIMARY KEY,
  community_id         uuid NOT NULL REFERENCES community(id),
  resolution_id        uuid NOT NULL UNIQUE REFERENCES resolution(id),
  market_id            uuid UNIQUE REFERENCES market(id),
  challenge_id         uuid UNIQUE REFERENCES challenge(id),
  status               dispute_status NOT NULL DEFAULT 'OPEN',
  opened_at            timestamptz NOT NULL,
  decider_step         decider_step,
  decider_user_id      uuid,
  decider_deadline     timestamptz,
  admin_round          smallint NOT NULL DEFAULT 0 CHECK (admin_round BETWEEN 0 AND 2),
  vote_ends_at         timestamptz,
  agreement_deadline   timestamptz,
  decided_at           timestamptz,
  FOREIGN KEY (community_id, decider_user_id) REFERENCES membership(community_id, user_id),
  CHECK ((market_id IS NULL) <> (challenge_id IS NULL)),
  CHECK ((status = 'DECIDED') = (decided_at IS NOT NULL)),
  CHECK ((status = 'VOTING') = (vote_ends_at IS NOT NULL AND decider_step = 'VOTE')),
  CHECK (decider_user_id IS NULL OR decider_deadline IS NOT NULL)
);

CREATE FUNCTION dispute_transition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status, NEW.status) IN
     (('OPEN','VOTING'), ('OPEN','DECIDED'), ('VOTING','DECIDED')) THEN
    RAISE EXCEPTION 'illegal dispute transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.status = 'DECIDED' THEN
    RAISE EXCEPTION 'a decided dispute is immutable' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER dispute_transition BEFORE UPDATE ON dispute
  FOR EACH ROW EXECUTE FUNCTION dispute_transition_guard();
CREATE TRIGGER dispute_immutable BEFORE UPDATE ON dispute
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','community_id','resolution_id','market_id','challenge_id','opened_at');

CREATE TABLE dispute_claim (                       -- fact (M11, M13, H12)
  id             uuid PRIMARY KEY,
  dispute_id     uuid NOT NULL REFERENCES dispute(id),
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  criterion      text NOT NULL CHECK (length(criterion) BETWEEN 1 AND 200),
  reason         text CHECK (length(reason) <= 2000),
  t              timestamptz NOT NULL,
  erased_at      timestamptz,
  UNIQUE (dispute_id, user_id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);
COMMENT ON COLUMN dispute_claim.reason IS 'PD: free text; NULL at account deletion (hash stays in the log)';

CREATE TABLE dispute_reviewer_claim (              -- fact: an admin claims the review (§6.2 step 2)
  id             uuid PRIMARY KEY,
  dispute_id     uuid NOT NULL REFERENCES dispute(id),
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  t              timestamptz NOT NULL,
  lapses_at      timestamptz NOT NULL,
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);
CREATE INDEX dispute_reviewer_claim_idx ON dispute_reviewer_claim (dispute_id, t);

CREATE TABLE challenge_decider_nomination (        -- fact (H13)
  id                 uuid PRIMARY KEY,
  dispute_id         uuid NOT NULL REFERENCES dispute(id),
  community_id       uuid NOT NULL,
  by_user_id         uuid NOT NULL,
  nominee_user_id    uuid NOT NULL,
  t                  timestamptz NOT NULL,
  FOREIGN KEY (community_id, by_user_id) REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, nominee_user_id) REFERENCES membership(community_id, user_id),
  CHECK (by_user_id <> nominee_user_id)
);

CREATE TABLE dispute_vote (                        -- fact (§6.2 step 3)
  dispute_id     uuid NOT NULL REFERENCES dispute(id),
  community_id   uuid NOT NULL,
  user_id        uuid NOT NULL,
  vote           outcome NOT NULL CHECK (vote IN ('YES','NO','INVALID')),
  t              timestamptz NOT NULL,
  PRIMARY KEY (dispute_id, user_id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);

CREATE TABLE dispute_verdict (                    -- fact (M14–M15, H14); M16/H15 voids have no decision row
  dispute_id           uuid PRIMARY KEY REFERENCES dispute(id),
  community_id         uuid NOT NULL,
  decided_by_user_id   uuid,                         -- NULL when decided by a vote
  decision             dispute_decision NOT NULL,
  outcome              outcome NOT NULL CHECK (outcome IN ('YES','NO','INVALID')),
  event_time           timestamptz,
  reason               text CHECK (length(reason) <= 2000),
  t                    timestamptz NOT NULL,
  erased_at            timestamptz,
  FOREIGN KEY (community_id, decided_by_user_id) REFERENCES membership(community_id, user_id),
  CHECK ((decision = 'INVALID') = (outcome = 'INVALID')),
  CHECK (event_time IS NULL OR outcome <> 'INVALID')
);
COMMENT ON COLUMN dispute_verdict.reason IS 'PD: free text; NULL at account deletion of the decider';

CREATE TABLE evidence_item (                       -- fact with erasable content (REQ-R7)
  id                 uuid PRIMARY KEY,
  community_id       uuid NOT NULL REFERENCES community(id),
  resolution_id      uuid REFERENCES resolution(id),
  dispute_claim_id   uuid REFERENCES dispute_claim(id),
  added_by_user_id   uuid NOT NULL,
  kind               evidence_kind NOT NULL,
  url                text CHECK (length(url) <= 2000 AND url ~* '^https?://'),
  note               text CHECK (length(note) <= 2000),
  blob_key           text,
  mime_type          text CHECK (mime_type IN ('image/jpeg','image/png','image/webp')),
  byte_size          integer CHECK (byte_size BETWEEN 1 AND 5242880),
  pixel_width        integer CHECK (pixel_width BETWEEN 1 AND 4096),
  pixel_height       integer CHECK (pixel_height BETWEEN 1 AND 4096),
  content_hash       sha256 NOT NULL,
  created_at         timestamptz NOT NULL,
  erased_at          timestamptz,
  FOREIGN KEY (community_id, added_by_user_id) REFERENCES membership(community_id, user_id),
  CHECK ((resolution_id IS NULL) <> (dispute_claim_id IS NULL)),
  CHECK ((kind = 'LINK'  AND (url IS NOT NULL OR erased_at IS NOT NULL)) OR
         (kind = 'NOTE'  AND (note IS NOT NULL OR erased_at IS NOT NULL)) OR
         (kind = 'IMAGE' AND mime_type IS NOT NULL AND byte_size IS NOT NULL AND (blob_key IS NOT NULL OR erased_at IS NOT NULL)))
);
CREATE INDEX evidence_resolution_idx ON evidence_item (resolution_id);
CREATE INDEX evidence_claim_idx ON evidence_item (dispute_claim_id);
COMMENT ON COLUMN evidence_item.url      IS 'PD: kept for the life of the community record (SEC-EV13); hidden by moderation via hidden_content';
COMMENT ON COLUMN evidence_item.note     IS 'PD: kept for the life of the community record (SEC-EV13); hidden by moderation via hidden_content';
COMMENT ON COLUMN evidence_item.blob_key IS 'PD: file deleted and key NULL 180 days after settlement, 30 days after moderation (SEC-EV13)';

-- ----------------------------------------------------------------------------------------------------------
-- 8. Ledger and settlement (accounting-invariants.md)
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE ledger_account (
  id             uuid PRIMARY KEY,
  community_id   uuid NOT NULL REFERENCES community(id),
  kind           account_kind NOT NULL,
  asset          asset NOT NULL DEFAULT 'POINTS',
  user_id        uuid,
  market_id      uuid REFERENCES market(id),
  challenge_id   uuid REFERENCES challenge(id),
  balance        bigint NOT NULL DEFAULT 0,          -- cache maintained only by entry_apply(); ACC-9
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id),
  CHECK (kind = 'ISSUANCE' OR balance >= 0),                                   -- ACC-4
  CHECK ((kind = 'MEMBER')           = (user_id IS NOT NULL)),
  CHECK ((kind = 'MARKET_ESCROW')    = (market_id IS NOT NULL)),
  CHECK ((kind = 'CHALLENGE_ESCROW') = (challenge_id IS NOT NULL))
);
CREATE UNIQUE INDEX ledger_account_issuance_uq ON ledger_account (community_id) WHERE kind = 'ISSUANCE';
CREATE UNIQUE INDEX ledger_account_member_uq   ON ledger_account (community_id, user_id) WHERE kind = 'MEMBER';
CREATE UNIQUE INDEX ledger_account_market_uq   ON ledger_account (market_id) WHERE kind = 'MARKET_ESCROW';
CREATE UNIQUE INDEX ledger_account_challenge_uq ON ledger_account (challenge_id) WHERE kind = 'CHALLENGE_ESCROW';

CREATE FUNCTION ledger_account_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.balance <> 0 THEN
      RAISE EXCEPTION 'ledger accounts start at balance 0' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF pg_has_role(current_user, 'yapbet_owner', 'USAGE')
       AND current_setting('yapbet.purge_community', true) = OLD.community_id::text THEN
      RETURN OLD;
    END IF;
    RAISE EXCEPTION 'ledger accounts are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF pg_trigger_depth() < 2 THEN       -- only entry_apply() (a trigger) may change a balance
    RAISE EXCEPTION 'ledger_account is changed only by ledger entries' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (to_jsonb(NEW) - 'balance') IS DISTINCT FROM (to_jsonb(OLD) - 'balance') THEN
    RAISE EXCEPTION 'only ledger_account.balance may change' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER ledger_account_guard BEFORE INSERT OR UPDATE OR DELETE ON ledger_account
  FOR EACH ROW EXECUTE FUNCTION ledger_account_guard();

-- Lock accounts FOR UPDATE in ascending id order (state machines §8.1 step 4). yapbet_app has no UPDATE
-- privilege on ledger_account, so it cannot use SELECT ... FOR UPDATE directly; this function does it.
CREATE FUNCTION ledger_lock_accounts(p_ids uuid[]) RETURNS SETOF ledger_account
LANGUAGE sql SECURITY DEFINER SET search_path = yapbet AS $$
  SELECT * FROM ledger_account WHERE id = ANY (p_ids) ORDER BY id FOR UPDATE;
$$;

CREATE TABLE correction (                          -- fact: operator correction (accounting-invariants §8)
  id                   uuid PRIMARY KEY,
  community_id         uuid NOT NULL REFERENCES community(id),
  user_id              uuid NOT NULL,
  amount               bigint NOT NULL CHECK (amount >= 1),
  reason               text NOT NULL CHECK (length(reason) BETWEEN 20 AND 4000),
  incident_ref         text NOT NULL CHECK (length(incident_ref) BETWEEN 1 AND 200),
  market_id            uuid REFERENCES market(id),
  challenge_id         uuid REFERENCES challenge(id),
  created_by_user_id   uuid NOT NULL REFERENCES app_user(id),   -- staff OPERATOR
  approved_by_user_id  uuid REFERENCES app_user(id),            -- second operator (D-decision, optional)
  t                    timestamptz NOT NULL,
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id),
  CHECK (approved_by_user_id IS NULL OR approved_by_user_id <> created_by_user_id)
);

CREATE TABLE posting (                             -- fact
  id               uuid PRIMARY KEY,
  community_id     uuid NOT NULL REFERENCES community(id),
  kind             posting_kind NOT NULL,
  idempotency_key  text NOT NULL UNIQUE,            -- state machines §9.2
  asset            asset NOT NULL DEFAULT 'POINTS',
  t                timestamptz NOT NULL,
  market_id        uuid REFERENCES market(id),
  challenge_id     uuid REFERENCES challenge(id),
  prediction_id    uuid UNIQUE REFERENCES prediction(id),
  correction_id    uuid UNIQUE REFERENCES correction(id),
  user_id          uuid,                             -- member concerned (ALLOWANCE, CORRECTION, STAKE, CHALLENGE_*)
  created_txid     xid8 NOT NULL DEFAULT pg_current_xact_id(),
  UNIQUE (community_id, id),
  CHECK (kind <> 'ALLOWANCE'  OR (market_id IS NULL AND challenge_id IS NULL AND prediction_id IS NULL AND correction_id IS NULL AND user_id IS NOT NULL)),
  CHECK (kind <> 'CORRECTION' OR (correction_id IS NOT NULL AND prediction_id IS NULL AND user_id IS NOT NULL)),
  CHECK (kind <> 'STAKE'      OR (market_id IS NOT NULL AND prediction_id IS NOT NULL AND challenge_id IS NULL AND user_id IS NOT NULL)),
  CHECK (kind NOT IN ('CHALLENGE_LOCK','CHALLENGE_ACCEPT','CHALLENGE_RELEASE')
         OR (challenge_id IS NOT NULL AND market_id IS NULL AND prediction_id IS NULL AND user_id IS NOT NULL)),
  CHECK (kind NOT IN ('SETTLEMENT','REFUND') OR ((market_id IS NULL) <> (challenge_id IS NULL) AND prediction_id IS NULL)),
  CHECK ((correction_id IS NOT NULL) = (kind = 'CORRECTION')),
  CHECK ((prediction_id IS NOT NULL) = (kind = 'STAKE'))
);
CREATE INDEX posting_market_idx ON posting (market_id) WHERE market_id IS NOT NULL;
CREATE INDEX posting_challenge_idx ON posting (challenge_id) WHERE challenge_id IS NOT NULL;
CREATE INDEX posting_community_t_idx ON posting (community_id, t);

CREATE TABLE entry (                               -- fact
  posting_id     uuid NOT NULL,
  account_id     uuid NOT NULL,
  community_id   uuid NOT NULL,
  amount         bigint NOT NULL CHECK (amount <> 0),
  PRIMARY KEY (posting_id, account_id),
  FOREIGN KEY (community_id, posting_id) REFERENCES posting(community_id, id),
  FOREIGN KEY (community_id, account_id) REFERENCES ledger_account(community_id, id)
);
CREATE INDEX entry_account_idx ON entry (account_id);

-- Entries may be added only by the transaction that inserted the posting (closes a posting at commit).
CREATE FUNCTION entry_same_transaction() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT created_txid FROM posting WHERE id = NEW.posting_id) IS DISTINCT FROM pg_current_xact_id() THEN
    RAISE EXCEPTION 'entries must be inserted in the transaction that created posting %', NEW.posting_id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER entry_same_tx BEFORE INSERT ON entry
  FOR EACH ROW EXECUTE FUNCTION entry_same_transaction();

-- Apply an entry to the cached balance. Runs as owner; the CHECK on ledger_account rejects negatives (ACC-4).
CREATE FUNCTION entry_apply() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
BEGIN
  UPDATE ledger_account SET balance = balance + NEW.amount WHERE id = NEW.account_id;
  RETURN NULL;
END $$;
CREATE TRIGGER entry_apply AFTER INSERT ON entry
  FOR EACH ROW EXECUTE FUNCTION entry_apply();

-- Deferred check at commit: the posting balances to zero and has the shape its kind requires (ACC-1, ACC-2).
CREATE FUNCTION posting_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  p posting%ROWTYPE;
  n int; s numeric;
  iss_neg int; iss_pos int; mem_neg int; mem_pos int; mkt_neg int; mkt_pos int; ch_neg int; ch_pos int;
  foreign_escrow int; foreign_member int; shape_ok boolean;
BEGIN
  SELECT * INTO p FROM posting WHERE id = NEW.id;
  SELECT count(*), coalesce(sum(e.amount::numeric), 0),
         count(*) FILTER (WHERE a.kind = 'ISSUANCE' AND e.amount < 0),
         count(*) FILTER (WHERE a.kind = 'ISSUANCE' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'MEMBER' AND e.amount < 0),
         count(*) FILTER (WHERE a.kind = 'MEMBER' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'MARKET_ESCROW' AND e.amount < 0),
         count(*) FILTER (WHERE a.kind = 'MARKET_ESCROW' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'CHALLENGE_ESCROW' AND e.amount < 0),
         count(*) FILTER (WHERE a.kind = 'CHALLENGE_ESCROW' AND e.amount > 0),
         count(*) FILTER (WHERE (a.kind = 'MARKET_ESCROW' AND a.market_id IS DISTINCT FROM p.market_id)
                             OR (a.kind = 'CHALLENGE_ESCROW' AND a.challenge_id IS DISTINCT FROM p.challenge_id)),
         count(*) FILTER (WHERE a.kind = 'MEMBER' AND p.user_id IS NOT NULL AND p.kind <> 'SETTLEMENT'
                                AND p.kind <> 'REFUND' AND a.user_id <> p.user_id)
    INTO n, s, iss_neg, iss_pos, mem_neg, mem_pos, mkt_neg, mkt_pos, ch_neg, ch_pos, foreign_escrow, foreign_member
    FROM entry e JOIN ledger_account a ON a.id = e.account_id
   WHERE e.posting_id = p.id;

  IF n < 2 THEN
    RAISE EXCEPTION 'posting % (%) has % entries; at least 2 required', p.id, p.kind, n USING ERRCODE = 'check_violation';
  END IF;
  IF s <> 0 THEN
    RAISE EXCEPTION 'posting % (%) does not balance: sum = %', p.id, p.kind, s USING ERRCODE = 'check_violation';
  END IF;
  IF foreign_escrow > 0 OR foreign_member > 0 THEN
    RAISE EXCEPTION 'posting % (%) touches an account of another item or member', p.id, p.kind USING ERRCODE = 'check_violation';
  END IF;
  shape_ok := CASE p.kind
      WHEN 'ALLOWANCE'         THEN n = 2 AND iss_neg = 1 AND mem_pos = 1
      WHEN 'CORRECTION'        THEN n = 2 AND iss_neg = 1 AND mem_pos = 1
      WHEN 'STAKE'             THEN n = 2 AND mem_neg = 1 AND mkt_pos = 1
      WHEN 'CHALLENGE_LOCK'    THEN n = 2 AND mem_neg = 1 AND ch_pos = 1
      WHEN 'CHALLENGE_ACCEPT'  THEN n = 2 AND mem_neg = 1 AND ch_pos = 1
      WHEN 'CHALLENGE_RELEASE' THEN n = 2 AND ch_neg = 1 AND mem_pos = 1
      WHEN 'SETTLEMENT'        THEN mkt_neg + ch_neg = 1 AND mem_pos = n - 1
      WHEN 'REFUND'            THEN mkt_neg + ch_neg = 1 AND mem_pos = n - 1
      ELSE false END;
  IF NOT shape_ok THEN
    RAISE EXCEPTION 'posting % has an invalid shape for kind %', p.id, p.kind USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER posting_balanced AFTER INSERT ON posting
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION posting_check();

CREATE TABLE settlement (                          -- fact: one per market or challenge (ACC-7)
  id                  uuid PRIMARY KEY,
  community_id        uuid NOT NULL REFERENCES community(id),
  market_id           uuid UNIQUE REFERENCES market(id),
  challenge_id        uuid UNIQUE REFERENCES challenge(id),
  settlement_kind     settlement_kind NOT NULL,
  settlement_reason   settlement_reason NOT NULL,
  outcome             outcome NOT NULL,
  void_cause          void_cause,
  event_time          timestamptz,
  resolution_id       uuid REFERENCES resolution(id),
  dispute_id          uuid REFERENCES dispute(id),
  scored              boolean NOT NULL,
  total               points NOT NULL,              -- escrow balance before settlement
  eligible_total      points NOT NULL,
  late_refund_total   points NOT NULL,
  winning_pool        points,
  losing_pool         points,
  residual            points NOT NULL,
  posting_id          uuid UNIQUE REFERENCES posting(id),
  input_commitment    sha256 NOT NULL,
  output_commitment   sha256 NOT NULL,
  t                   timestamptz NOT NULL,
  CHECK ((market_id IS NULL) <> (challenge_id IS NULL)),
  CHECK (CASE settlement_kind
           WHEN 'WINNER'           THEN settlement_reason = 'WINNER' AND outcome IN ('YES','NO')
           WHEN 'ONE_SIDED_REFUND' THEN settlement_reason IN ('NO_WINNING_STAKE','NO_LOSING_STAKE') AND outcome IN ('YES','NO')
           WHEN 'NO_STAKES'        THEN settlement_reason = 'NO_STAKES' AND outcome IN ('YES','NO')
           WHEN 'EVENT_VOID'       THEN settlement_reason::text = outcome::text AND outcome IN ('INVALID','CANCELLED')
         END),
  CHECK ((outcome = 'CANCELLED') = (void_cause IS NOT NULL)),
  CHECK (scored = (settlement_kind <> 'EVENT_VOID' AND market_id IS NOT NULL)),
  CHECK (event_time IS NULL OR (market_id IS NOT NULL AND settlement_kind <> 'EVENT_VOID')),
  CHECK (total = eligible_total + late_refund_total),
  CHECK (late_refund_total = 0 OR event_time IS NOT NULL),
  CHECK ((settlement_kind = 'EVENT_VOID') = (winning_pool IS NULL AND losing_pool IS NULL)),
  CHECK (settlement_kind = 'EVENT_VOID' OR winning_pool + losing_pool = eligible_total),
  CHECK (settlement_kind = 'WINNER' OR residual = 0),
  CHECK (settlement_kind <> 'WINNER' OR (winning_pool > 0 AND losing_pool > 0)),
  CHECK (settlement_kind <> 'NO_STAKES' OR eligible_total = 0),
  CHECK ((posting_id IS NULL) = (total = 0)),
  CHECK (dispute_id IS NULL OR resolution_id IS NOT NULL)
);

CREATE TABLE settlement_line (                     -- fact: one per member with a stake in the item
  settlement_id    uuid NOT NULL REFERENCES settlement(id),
  user_id          uuid NOT NULL REFERENCES app_user(id),
  side             side,                            -- pool side, or the side the party backed (challenge)
  stake_total      points NOT NULL,                 -- market: all predictions; challenge: matched stake (A or F) or a
  eligible_stake   points NOT NULL,
  payout           points NOT NULL,                 -- includes own eligible stake back; includes residual share
  residual_share   smallint NOT NULL DEFAULT 0 CHECK (residual_share IN (0, 1)),
  late_refund      points NOT NULL DEFAULT 0,
  amount           points NOT NULL,                 -- credited to the member account
  PRIMARY KEY (settlement_id, user_id),
  CHECK (amount = payout + late_refund),
  CHECK (stake_total = eligible_stake + late_refund),
  CHECK (residual_share <= payout)
);

-- At commit: an item that reached a terminal state holds no points, and SETTLED has its settlement row (ACC-6).
CREATE FUNCTION item_terminal_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  bal bigint; has_settlement boolean;
BEGIN
  IF TG_TABLE_NAME = 'market' THEN
    IF NEW.status NOT IN ('SETTLED','REJECTED') THEN RETURN NULL; END IF;
    SELECT balance INTO bal FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = NEW.id;
    SELECT EXISTS (SELECT 1 FROM settlement WHERE market_id = NEW.id) INTO has_settlement;
  ELSE
    IF NEW.status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL') THEN RETURN NULL; END IF;
    SELECT balance INTO bal FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = NEW.id;
    SELECT EXISTS (SELECT 1 FROM settlement WHERE challenge_id = NEW.id) INTO has_settlement;
  END IF;
  IF coalesce(bal, 0) <> 0 THEN
    RAISE EXCEPTION '% % is % but its escrow holds % points', TG_TABLE_NAME, NEW.id, NEW.status, bal
      USING ERRCODE = 'check_violation';
  END IF;
  IF (NEW.status = 'SETTLED') <> has_settlement THEN
    RAISE EXCEPTION '% %: status % and settlement row disagree', TG_TABLE_NAME, NEW.id, NEW.status
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER market_terminal_check AFTER INSERT OR UPDATE OF status ON market
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION item_terminal_check();
CREATE CONSTRAINT TRIGGER challenge_terminal_check AFTER INSERT OR UPDATE OF status ON challenge
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION item_terminal_check();

-- At commit: escrow accounts of terminal items stay at zero (a later STAKE into a settled market fails).
CREATE FUNCTION escrow_terminal_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  a ledger_account%ROWTYPE; st text;
BEGIN
  SELECT * INTO a FROM ledger_account WHERE id = NEW.account_id;
  IF a.kind = 'MARKET_ESCROW' THEN
    SELECT status INTO st FROM market WHERE id = a.market_id;
    IF st IN ('SETTLED','REJECTED') AND a.balance <> 0 THEN
      RAISE EXCEPTION 'escrow of terminal market % is %', a.market_id, a.balance USING ERRCODE = 'check_violation';
    END IF;
  ELSIF a.kind = 'CHALLENGE_ESCROW' THEN
    SELECT status INTO st FROM challenge WHERE id = a.challenge_id;
    IF st IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL') AND a.balance <> 0 THEN
      RAISE EXCEPTION 'escrow of terminal challenge % is %', a.challenge_id, a.balance USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER entry_escrow_terminal AFTER INSERT ON entry
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION escrow_terminal_check();

-- ----------------------------------------------------------------------------------------------------------
-- 9. Reputation (semantics: reputation.md)
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE forecast_score (                      -- fact: written by the settlement transaction (reputation.md §8.1)
  market_id             uuid NOT NULL REFERENCES market(id),
  community_id          uuid NOT NULL REFERENCES community(id),
  user_id               uuid NOT NULL REFERENCES app_user(id),
  settlement_id         uuid NOT NULL REFERENCES settlement(id),
  forecast_revision_id  uuid NOT NULL UNIQUE REFERENCES forecast_revision(id),
  probability           probability_pct NOT NULL,
  outcome_yes           boolean NOT NULL,
  brier_e4              smallint NOT NULL CHECK (brier_e4 BETWEEN 0 AND 10000),
  names_hidden          boolean NOT NULL,
  settled_at            timestamptz NOT NULL,
  season                text NOT NULL,
  PRIMARY KEY (market_id, user_id),
  CHECK (brier_e4 = (probability - CASE WHEN outcome_yes THEN 100 ELSE 0 END)
                  * (probability - CASE WHEN outcome_yes THEN 100 ELSE 0 END)),
  CHECK (season = to_char(settled_at AT TIME ZONE 'UTC', 'YYYY"-Q"Q'))
);
CREATE INDEX forecast_score_board_idx ON forecast_score (community_id, season, user_id);

-- ----------------------------------------------------------------------------------------------------------
-- 10. Evidence log, private leaves, signed heads, receipts (formats: canonical-formats.md)
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE signing_key (                         -- public part of the signing-key record (canonical formats §3.4)
  key_id            text PRIMARY KEY CHECK (key_id ~ '^[0-9a-f]{64}$'),
  purpose           text NOT NULL CHECK (purpose = 'LOG_SIGNING'),
  algorithm         text NOT NULL CHECK (algorithm = 'ED25519'),
  public_key        bytea NOT NULL UNIQUE CHECK (octet_length(public_key) = 32),
  activated_at      timestamptz NOT NULL,
  retired_at        timestamptz CHECK (retired_at > activated_at),
  compromised_since timestamptz CHECK (compromised_since >= activated_at),
  introduced_by     sha256,                         -- hash of the rotation statement; NULL for the root key
  created_at        timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE log_head (                            -- mutable: the per-community append lock (§8.1 step 5)
  community_id   uuid PRIMARY KEY REFERENCES community(id),
  next_idx       bigint NOT NULL DEFAULT 0 CHECK (next_idx >= 0),
  head_hash      sha256,
  last_logged_at timestamptz,                      -- logged_at of entry next_idx - 1; the next entry gets
                                                   -- greatest(clock_timestamp(), last_logged_at) (canonical formats §6.1)
  updated_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK ((next_idx = 0) = (head_hash IS NULL)),
  CHECK ((next_idx = 0) = (last_logged_at IS NULL))
);

CREATE TABLE log_entry (                           -- fact: hash-chained, gap-free per community
  community_id   uuid NOT NULL REFERENCES community(id),
  idx            bigint NOT NULL CHECK (idx >= 0),
  prev_idx       bigint GENERATED ALWAYS AS (CASE WHEN idx = 0 THEN NULL ELSE idx - 1 END) STORED,
  entry_type     text NOT NULL CHECK (entry_type ~ '^[A-Z][A-Z_]{2,63}$'),
  source_id      uuid NOT NULL,
  prev_hash      sha256 NOT NULL,                  -- genesis: canonical-formats.md defines the idx 0 value
  payload        bytea NOT NULL,                   -- JCS bytes of the payload object (canonical formats §6.1, §6.2);
                                                   -- payload_hash = H("YAPBET/v1/log-payload", payload)
  entry_hash     sha256 NOT NULL,                  -- H("YAPBET/v1/log-entry", JCS(header))
  logged_at      timestamptz NOT NULL,             -- header logged_at: non-decreasing along the log (log_head.last_logged_at)
  PRIMARY KEY (community_id, idx),
  UNIQUE (community_id, idx, entry_hash),
  UNIQUE (community_id, entry_type, source_id),     -- state machines §9.2 (source_type = entry_type)
  FOREIGN KEY (community_id, prev_idx, prev_hash) REFERENCES log_entry(community_id, idx, entry_hash)
);

CREATE TABLE private_leaf (                        -- fact: names-hidden predictions/revisions (§8.4)
  market_id      uuid NOT NULL REFERENCES market(id),
  seq            bigint NOT NULL CHECK (seq >= 1),
  leaf_kind      text NOT NULL CHECK (leaf_kind IN ('PREDICTION','FORECAST_REVISION')),
  source_id      uuid NOT NULL UNIQUE,
  community_id   uuid NOT NULL,
  leaf_hash      sha256 NOT NULL,
  t              timestamptz NOT NULL,
  PRIMARY KEY (market_id, seq, leaf_kind),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id)
);

CREATE TABLE signed_head (                         -- fact
  community_id   uuid NOT NULL,
  idx            bigint NOT NULL,
  entry_hash     sha256 NOT NULL,
  key_id         text NOT NULL REFERENCES signing_key(key_id),
  signature      bytea NOT NULL CHECK (octet_length(signature) = 64),
  signed_at      timestamptz NOT NULL,
  -- one head per (community, index) and key: the same entry may be re-signed with a new key after a key
  -- compromise (canonical formats §3.6 step 7); the FK pins entry_hash, so a second hash for an index is impossible
  PRIMARY KEY (community_id, idx, key_id),
  FOREIGN KEY (community_id, idx, entry_hash) REFERENCES log_entry(community_id, idx, entry_hash)
);

CREATE TABLE receipt (                             -- fact: server copy of a member's signed receipt
  id             uuid PRIMARY KEY,
  community_id   uuid NOT NULL REFERENCES community(id),
  user_id        uuid NOT NULL REFERENCES app_user(id),
  receipt_type   text NOT NULL CHECK (receipt_type ~ '^[A-Z][A-Z_]{2,63}$'),
  source_id      uuid NOT NULL,
  body           bytea NOT NULL,
  key_id         text NOT NULL REFERENCES signing_key(key_id),
  signature      bytea NOT NULL,
  created_at     timestamptz NOT NULL,
  UNIQUE (user_id, receipt_type, source_id)
);
CREATE INDEX receipt_user_idx ON receipt (user_id, community_id, created_at);

-- ----------------------------------------------------------------------------------------------------------
-- 11. Moderation and audit
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE report (                              -- mutable workflow
  id                  uuid PRIMARY KEY,
  community_id        uuid NOT NULL REFERENCES community(id),
  reporter_user_id    uuid NOT NULL REFERENCES app_user(id),
  target_type         text NOT NULL CHECK (target_type IN ('MARKET','CHALLENGE','COMMENT','EVIDENCE')),
  target_id           uuid NOT NULL,
  category            text NOT NULL CHECK (length(category) BETWEEN 1 AND 64),
  details             text CHECK (length(details) <= 2000),
  status              text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','DISMISSED','ACTIONED')),
  created_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
  handled_by_user_id  uuid REFERENCES app_user(id),
  handled_at          timestamptz,
  CHECK ((status = 'OPEN') = (handled_at IS NULL))
);
CREATE INDEX report_open_idx ON report (community_id, created_at) WHERE status = 'OPEN';
COMMENT ON COLUMN report.details IS 'PD: NULL at deletion of the reporter or by retention';

CREATE TABLE moderation_action (                   -- fact
  id               uuid PRIMARY KEY,
  community_id     uuid NOT NULL REFERENCES community(id),
  actor_user_id    uuid NOT NULL REFERENCES app_user(id),
  action           text NOT NULL CHECK (action ~ '^[A-Z][A-Z_]{2,63}$'),
  target_type      text NOT NULL CHECK (target_type IN ('MARKET','CHALLENGE','COMMENT','EVIDENCE','MEMBER')),
  target_id        uuid NOT NULL,
  report_id        uuid REFERENCES report(id),
  reason           text NOT NULL CHECK (length(reason) BETWEEN 1 AND 2000),
  t                timestamptz NOT NULL
);

CREATE TABLE hidden_content (                     -- fact: moderation hides content without editing it (REQ-S3, SEC-EV11)
  target_type            text NOT NULL CHECK (target_type IN ('MARKET','CHALLENGE','COMMENT','EVIDENCE')),
  target_id              uuid NOT NULL,
  community_id           uuid NOT NULL REFERENCES community(id),
  moderation_action_id   uuid NOT NULL REFERENCES moderation_action(id),
  hidden_at              timestamptz NOT NULL,
  PRIMARY KEY (target_type, target_id)
);

CREATE TABLE review_request (                     -- SEC-MO6: held submission, not a market/challenge row
  id                    uuid PRIMARY KEY,
  community_id          uuid NOT NULL REFERENCES community(id),
  submitter_user_id     uuid NOT NULL REFERENCES app_user(id),
  item_type             text NOT NULL CHECK (item_type IN ('MARKET','CHALLENGE')),
  payload               jsonb NOT NULL,
  matched_categories    text[] NOT NULL,
  status                text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED')),
  created_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at            timestamptz NOT NULL,
  decided_at            timestamptz,
  decided_by_user_id    uuid REFERENCES app_user(id),
  CHECK ((status = 'PENDING') = (decided_at IS NULL))
);
COMMENT ON COLUMN review_request.payload IS 'PD: submitted text; row deleted 30 days after decision or expiry';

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

CREATE TABLE audit_checkpoint (                    -- SEC-AL5: what a pruned prefix ended with
  pruned_until_seq    bigint PRIMARY KEY,
  entry_hash          sha256 NOT NULL,
  pruned_at           timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE csp_report (                          -- privacy §5 row 26; 14 days
  id             uuid PRIMARY KEY,
  received_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
  directive      text NOT NULL,
  blocked_uri    text
);

-- ----------------------------------------------------------------------------------------------------------
-- 12. Notifications and outbox
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE outbox_message (
  id               uuid PRIMARY KEY,
  dedupe_key       text NOT NULL UNIQUE,
  channel          text NOT NULL CHECK (channel IN ('EMAIL','IN_APP')),
  user_id          uuid NOT NULL REFERENCES app_user(id),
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

CREATE TABLE notification (                        -- in-app inbox
  id             uuid PRIMARY KEY,
  user_id        uuid NOT NULL REFERENCES app_user(id),
  community_id   uuid REFERENCES community(id),
  kind           text NOT NULL,
  payload        jsonb NOT NULL,
  dedupe_key     text NOT NULL UNIQUE,
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  read_at        timestamptz
);
CREATE INDEX notification_user_idx ON notification (user_id, created_at DESC);

-- ----------------------------------------------------------------------------------------------------------
-- 13. Idempotency, jobs, operations
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE idempotency_record (                  -- state machines §9.1; api.md §5
  user_id         uuid NOT NULL REFERENCES app_user(id),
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

CREATE TABLE system_flag (                         -- e.g. settlement_frozen (accounting-invariants §7)
  name        text PRIMARY KEY CHECK (name IN ('settlement_frozen')),
  active      boolean NOT NULL,
  reason      text NOT NULL,
  set_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
  set_by      text NOT NULL
);

CREATE TABLE worker_heartbeat (                    -- deployment-and-operations.md: readiness of the worker
  worker_id      text PRIMARY KEY,
  started_at     timestamptz NOT NULL,
  beat_at        timestamptz NOT NULL
);

CREATE TABLE invariant_check_run (                 -- fact
  id            uuid PRIMARY KEY,
  started_at    timestamptz NOT NULL,
  finished_at   timestamptz NOT NULL,
  ok            boolean NOT NULL,
  failures      jsonb NOT NULL DEFAULT '[]'::jsonb
);

-- ----------------------------------------------------------------------------------------------------------
-- 14. Export and deletion (privacy-requirements.md)
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE data_export (
  id             uuid PRIMARY KEY,
  user_id        uuid NOT NULL REFERENCES app_user(id),
  community_id   uuid REFERENCES community(id),
  status         text NOT NULL DEFAULT 'REQUESTED' CHECK (status IN ('REQUESTED','READY','EXPIRED','FAILED')),
  requested_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  ready_at       timestamptz,
  expires_at     timestamptz,
  blob_key       text,
  bundle_sha256  sha256,
  CHECK ((status = 'READY') = (blob_key IS NOT NULL AND ready_at IS NOT NULL))
);
COMMENT ON COLUMN data_export.blob_key IS 'PD: bundle deleted by retention at expires_at';

CREATE TABLE deletion_journal (                    -- privacy §5 row 28: re-apply erasures after a restore (SEC-B4)
  id             uuid PRIMARY KEY,
  kind           text NOT NULL CHECK (kind IN ('ACCOUNT','COMMENT_TEXT','EVIDENCE_FILE','COMMUNITY','EXPORT_BUNDLE')),
  subject_id     uuid NOT NULL,
  executed_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX deletion_journal_at_idx ON deletion_journal (executed_at);

CREATE TABLE community_closure_record (            -- PRV-CC3: kept after the community's records are deleted
  community_id      uuid PRIMARY KEY,                -- no FK: outlives the community row
  closed_at         timestamptz NOT NULL,
  deleted_at        timestamptz,
  final_head_idx    bigint,
  final_head_hash   sha256
);

CREATE TABLE deletion_request (
  user_id        uuid PRIMARY KEY REFERENCES app_user(id),
  requested_at   timestamptz NOT NULL,
  effective_at   timestamptz NOT NULL,              -- requested_at + 7 days (REQ-V3)
  cancelled_at   timestamptz,
  executed_at    timestamptz,
  CHECK (effective_at >= requested_at + interval '7 days'),
  CHECK (cancelled_at IS NULL OR executed_at IS NULL)
);

-- ----------------------------------------------------------------------------------------------------------
-- 15. Append-only guards on fact tables
-- ----------------------------------------------------------------------------------------------------------
DO $$
DECLARE
  t text;
  facts text[] := ARRAY['community_policy','market_rules','market_position','prediction',
    'forecast_revision','challenge_cancel_consent','resolution','dispute_claim','dispute_reviewer_claim',
    'challenge_decider_nomination','dispute_vote','dispute_verdict','evidence_item','correction','posting',
    'entry','settlement','settlement_line','forecast_score','log_entry','private_leaf','signed_head','receipt',
    'moderation_action','invariant_check_run','membership_cmid','hidden_content','audit_checkpoint'];
BEGIN
  FOREACH t IN ARRAY facts LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation()',
                   t || '_append_only', t);
    EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation()',
                   t || '_no_truncate', t);
  END LOOP;
END $$;
-- audit_event, invitation_use: append-only, but rows are deleted by retention (maintenance role only)
CREATE TRIGGER audit_event_append_only BEFORE UPDATE OR DELETE ON audit_event
  FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation('retention');
CREATE TRIGGER audit_event_no_truncate BEFORE TRUNCATE ON audit_event
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();
CREATE TRIGGER invitation_use_append_only BEFORE UPDATE OR DELETE ON invitation_use
  FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation('retention');
CREATE TRIGGER invitation_use_no_truncate BEFORE TRUNCATE ON invitation_use
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();

-- ----------------------------------------------------------------------------------------------------------
-- 16. Privileges (database-design.md §5)
-- ----------------------------------------------------------------------------------------------------------
RESET ROLE;
REVOKE ALL ON ALL TABLES IN SCHEMA yapbet FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA yapbet FROM PUBLIC;
GRANT SELECT ON ALL TABLES IN SCHEMA yapbet TO yapbet_readonly, yapbet_app, yapbet_maintenance;

-- (a) facts: INSERT only
GRANT INSERT ON community_policy, invitation_use, market_rules, market_position, prediction, forecast_revision,
  challenge_cancel_consent, resolution, dispute_claim, dispute_reviewer_claim, challenge_decider_nomination,
  dispute_vote, dispute_verdict, evidence_item, correction, entry, settlement, settlement_line, forecast_score,
  log_entry, private_leaf, signed_head, receipt, moderation_action, invariant_check_run, audit_event
  TO yapbet_app;
GRANT INSERT (id, community_id, kind, idempotency_key, asset, t, market_id, challenge_id, prediction_id,
  correction_id, user_id) ON posting TO yapbet_app;                       -- not created_txid
GRANT INSERT (id, community_id, kind, asset, user_id, market_id, challenge_id, created_at)
  ON ledger_account TO yapbet_app;                                          -- not balance; no UPDATE at all

-- (b) mutable state: INSERT, UPDATE (guarded by transition / immutability triggers)
GRANT INSERT, UPDATE ON app_user, staff_grant, community, membership, invitation, market, challenge, dispute,
  market_comment, market_published_aggregate, log_head, report, review_request, outbox_message, notification,
  job_item_failure, system_flag, data_export, deletion_request, passkey_credential, user_session, login_request,
  webauthn_challenge, rate_counter, ip_hash_key, worker_heartbeat, community_closure_record
  TO yapbet_app;
GRANT INSERT ON membership_cmid, hidden_content, audit_checkpoint, csp_report, deletion_journal TO yapbet_app;

-- (c) ephemeral: DELETE allowed
GRANT INSERT, UPDATE, DELETE ON idempotency_record TO yapbet_app;
GRANT DELETE ON job_item_failure, market_published_aggregate, challenge_block, webauthn_challenge, passkey_credential
  TO yapbet_app;
GRANT INSERT ON challenge_block TO yapbet_app;

-- (d) maintenance role: tombstoning columns and retention deletes only
GRANT UPDATE (email, display_name, locale, status, erased_at, age_confirmed_at, terms_accepted_at,
  webauthn_user_handle) ON app_user TO yapbet_maintenance;
GRANT UPDATE (key, destroyed_at) ON ip_hash_key TO yapbet_maintenance;
GRANT UPDATE (body, deleted_at) ON market_comment TO yapbet_maintenance;
GRANT UPDATE (reason, erased_at) ON dispute_claim TO yapbet_maintenance;
GRANT UPDATE (reason, erased_at) ON dispute_verdict TO yapbet_maintenance;
GRANT UPDATE (url, note, blob_key, erased_at) ON evidence_item TO yapbet_maintenance;
GRANT UPDATE (details) ON report TO yapbet_maintenance;
GRANT UPDATE (blob_key, status) ON data_export TO yapbet_maintenance;
GRANT DELETE ON audit_event, outbox_message, notification, user_session, login_request, passkey_credential,
  webauthn_challenge, idempotency_record, data_export, rate_counter, review_request, report, invitation_use,
  invitation, challenge_block, csp_report, deletion_journal TO yapbet_maintenance;
GRANT INSERT ON audit_checkpoint, deletion_journal TO yapbet_maintenance;

GRANT EXECUTE ON FUNCTION ledger_lock_accounts(uuid[]) TO yapbet_app;

ALTER ROLE yapbet_app      SET search_path = yapbet;
ALTER ROLE yapbet_maintenance  SET search_path = yapbet;
ALTER ROLE yapbet_readonly SET search_path = yapbet;
ALTER ROLE yapbet_app SET default_transaction_isolation = 'read committed';
REVOKE ALL ON FUNCTION yb_now() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION yb_now() TO yapbet_app, yapbet_maintenance, yapbet_readonly;
