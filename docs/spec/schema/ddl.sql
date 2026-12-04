-- YapBet MVP PostgreSQL schema — M0.5 specification artefact, realigned for native YapChain YAP in M0.5.1.
-- Normative description: docs/spec/database-design.md. Ledger rules: docs/spec/accounting-invariants.md.
-- Chain gateway and YAP flows: docs/architecture/yapchain-first.md §5, docs/spec/domain-state-machines.md §11.
-- Target: PostgreSQL 17 or 18. Validated by docs/spec/tools/validate_ddl.sh.
--
-- Conventions
--   * One schema `yapbet`. Object owner: role yapbet_owner (migrations). Runtime role: yapbet_app (API + worker).
--     Chain gateway role (the only writer of chain observations, intents and attempts): yapbet_gateway.
--     Maintenance role (retention deletes, erasure/tombstoning; auth-and-security.md SEC-DB2): yapbet_maintenance.
--     Read-only role: yapbet_readonly. Backup and metrics-exporter roles are created by operations, not here.
--   * Enumerations are text DOMAINs with CHECK lists, named exactly as in docs/spec/README.md
--     (database-design.md §3.2 explains the choice over CREATE TYPE ... AS ENUM).
--   * YAP amounts are BIGINT yip (1 YAP = 1 000 000 yip); no floating-point or numeric column exists in this schema.
--     The ledger has one asset ('YAP') and one balance per user (D24 revised); there is no issuance account in a
--     YAPCHAIN_BACKED deployment. A STANDALONE deployment (revision 0012, docs/spec/standalone-contract.md) has the
--     single ISSUANCE contra account, bounded by the cap of its immutable mode record.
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
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_gateway')  THEN CREATE ROLE yapbet_gateway  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_maintenance')  THEN CREATE ROLE yapbet_maintenance  NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yapbet_readonly') THEN CREATE ROLE yapbet_readonly NOLOGIN; END IF;
END $$;

CREATE SCHEMA yapbet AUTHORIZATION yapbet_owner;
REVOKE ALL ON SCHEMA yapbet FROM PUBLIC;
GRANT USAGE ON SCHEMA yapbet TO yapbet_app, yapbet_gateway, yapbet_maintenance, yapbet_readonly;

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
CREATE DOMAIN deposit_status     AS text CHECK (VALUE IN ('SEEN','CREDITED','SUSPENSE','RETURNED'));
CREATE DOMAIN withdrawal_status  AS text CHECK (VALUE IN ('REQUESTED','COOLING_OFF','APPROVED','SENT','CANCEL_PENDING_PROOF','FINAL','REJECTED'));
CREATE DOMAIN intent_status      AS text CHECK (VALUE IN ('PLANNED','SIGNED','BROADCAST','UNKNOWN','FINAL','NOT_EXECUTED','HALTED','CANCELLED'));
CREATE DOMAIN obligation_cancel_state AS text CHECK (VALUE IN ('NONE','CANCEL_REQUESTED','CANCELLED'));
-- derived, never stored: what the chain may still do with an obligation (obligation_exec_state_of(), state machines §11.3)
CREATE DOMAIN obligation_exec_state   AS text CHECK (VALUE IN ('NEVER_SIGNED','SIGNED','PROVEN_NOT_EXECUTED','EXECUTED','HALTED'));
CREATE DOMAIN reconcile_result   AS text CHECK (VALUE IN ('PASS','INCONCLUSIVE','SHORTFALL','SURPLUS'));
CREATE DOMAIN address_status     AS text CHECK (VALUE IN ('UNVERIFIED','VERIFIED','REVOKED'));
CREATE DOMAIN grant_status       AS text CHECK (VALUE IN ('CREDITED','REFUSED'));
-- schema-local (database-design.md §3.2; listed in accounting-invariants.md §2 and §4.2)
CREATE DOMAIN asset              AS text CHECK (VALUE = 'YAP');
CREATE DOMAIN account_kind       AS text CHECK (VALUE IN ('MEMBER','MARKET_ESCROW','CHALLENGE_ESCROW','PENDING_WITHDRAWAL',
  'SUSPENSE_DEPOSIT','OPERATOR_EQUITY','GRANT_BUDGET','UNCLAIMED','OPERATOR_FEES','NETWORK_FEES','CHAIN_RESERVE','ISSUANCE'));
CREATE DOMAIN posting_kind       AS text CHECK (VALUE IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','DEPOSIT_RETURN','GRANT',
  'GRANT_BUDGET_FUNDING','OPERATOR_FUNDING','OPERATOR_TRANSFER','STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT',
  'CHALLENGE_RELEASE','SETTLEMENT','REFUND','WITHDRAWAL_REQUEST','WITHDRAWAL_FINAL','WITHDRAWAL_REJECT','ANCHOR_FEE',
  'RESERVE_TRANSFER_FEE','RESERVE_LOSS','CORRECTION','UNCLAIMED_SWEEP','UNCLAIMED_CLAIM','FEE_WAIVER','ISSUANCE_FUNDING'));
CREATE DOMAIN ambiguity_rule     AS text CHECK (VALUE IN ('RESOLVER_DECIDES','INVALID'));
CREATE DOMAIN evidence_kind      AS text CHECK (VALUE IN ('LINK','NOTE','IMAGE'));
CREATE DOMAIN decider_step       AS text CHECK (VALUE IN ('NAMED_REVIEWER','ADMIN','VOTE','ARBITER','NOMINEE'));
CREATE DOMAIN yip                AS bigint CHECK (VALUE >= 0);           -- YAP amount in yip, never negative
CREATE DOMAIN sha256             AS bytea  CHECK (octet_length(VALUE) = 32);
CREATE DOMAIN probability_pct    AS smallint CHECK (VALUE BETWEEN 1 AND 99);
CREATE DOMAIN hash128            AS bytea  CHECK (octet_length(VALUE) = 16);   -- ip_hash (SEC-AL3)
-- YapChain testnet address: Bech32m, HRP "tyap", version 0, 32-byte account id = 64 characters (YapChain protocol §5.3).
-- The checksum is verified by the application (and the gateway) before insert; the pattern only fixes the shape.
CREATE DOMAIN tyap_address       AS text CHECK (VALUE ~ '^tyap1q[02-9ac-hj-np-z]{58}$');

-- The only clock used for deadlines (TIME-1). Test databases replace this function (test-strategy.md §2.1).
CREATE FUNCTION yb_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS $$ SELECT clock_timestamp() $$;

-- ----------------------------------------------------------------------------------------------------------
-- 2. Generic guard functions
-- ----------------------------------------------------------------------------------------------------------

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
  -- revision 0008 (M1.5): SEC-W8 security hold after an email change or operator reassignment (withdrawals enter
  -- COOLING_OFF until then); suspension end (staffSuspendUser.until; automatic reinstatement); SEC-W7 anomaly flag
  security_hold_until   timestamptz,
  suspended_until       timestamptz,
  anomaly_flagged_at    timestamptz,
  CHECK (email IS NULL OR length(email) BETWEEN 3 AND 254),
  CHECK (display_name IS NULL OR length(display_name) BETWEEN 1 AND 40),
  CHECK ((status = 'DELETED') = (erased_at IS NOT NULL)),
  CHECK (status = 'DELETED' OR (email IS NOT NULL AND display_name IS NOT NULL AND locale IS NOT NULL
                                AND age_confirmed_at IS NOT NULL AND terms_accepted_at IS NOT NULL)),
  CHECK (status <> 'DELETED' OR (email IS NULL AND display_name IS NULL AND webauthn_user_handle IS NULL)),
  CONSTRAINT app_user_suspended_until_check CHECK (suspended_until IS NULL OR status = 'SUSPENDED')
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
  purpose           text NOT NULL CHECK (purpose IN ('LOGIN','SIGNUP','EMAIL_CHANGE','STEP_UP','STAFF_PASSKEY_ENROL')),
  token_hash        sha256 NOT NULL UNIQUE,
  code_hmac         sha256 NOT NULL,
  handle_hash       sha256 NOT NULL,
  wrong_attempts    smallint NOT NULL DEFAULT 0 CHECK (wrong_attempts BETWEEN 0 AND 5),
  created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at        timestamptz NOT NULL,
  consumed_at       timestamptz,
  -- revision 0006 (M1.3): a SIGNUP request keeps the address it was sent to (only the hash identifies other
  -- requests) and, once its link or code is verified, the hash of the single-use signup ticket (SEC-S1)
  signup_email              text CHECK (length(signup_email) BETWEEN 3 AND 254),
  signup_ticket_hash        sha256 UNIQUE,
  signup_ticket_expires_at  timestamptz,
  signup_completed_at       timestamptz,
  -- revision 0008 (M1.5): the target address of an EMAIL_CHANGE (SEC-E1..E5) and, for an operator-assisted
  -- reassignment (SEC-R3), the ticket reference, the in-app confirmation and the earliest application time (72 h)
  email_change_to           text CHECK (length(email_change_to) BETWEEN 3 AND 254),
  reassignment_ref          text CHECK (length(reassignment_ref) BETWEEN 1 AND 64),
  reassignment_confirmed_at timestamptz,
  reassignment_effective_at timestamptz,
  CHECK (expires_at > created_at),
  CONSTRAINT login_request_email_change_check CHECK ((purpose = 'EMAIL_CHANGE') = (email_change_to IS NOT NULL)
    AND (purpose NOT IN ('EMAIL_CHANGE','STAFF_PASSKEY_ENROL') OR user_id IS NOT NULL)),
  CONSTRAINT login_request_reassignment_check CHECK ((reassignment_ref IS NULL OR purpose = 'EMAIL_CHANGE')
    AND (reassignment_ref IS NOT NULL OR (reassignment_confirmed_at IS NULL AND reassignment_effective_at IS NULL))
    AND (reassignment_confirmed_at IS NULL OR reassignment_effective_at IS NOT NULL)),
  CONSTRAINT login_request_signup_purpose_check CHECK ((purpose = 'SIGNUP') = (signup_email IS NOT NULL)),
  CONSTRAINT login_request_signup_ticket_check CHECK ((signup_ticket_hash IS NULL) = (signup_ticket_expires_at IS NULL)
    AND (signup_ticket_hash IS NULL OR (purpose = 'SIGNUP' AND consumed_at IS NOT NULL))
    AND (signup_completed_at IS NULL OR signup_ticket_hash IS NOT NULL))
);
COMMENT ON COLUMN login_request.signup_email IS 'PD: row deleted 24 h after expiry (SEC-L6)';
COMMENT ON COLUMN login_request.email_change_to IS 'PD: row deleted 24 h after expiry (SEC-L6)';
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
  ip_hash              hash128,
  link_other_device    boolean NOT NULL DEFAULT false   -- 0008: SEC-L10 "signed in by email link on another device"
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
  consumed_at   timestamptz,
  -- revision 0008 (M1.5): REGISTER and STEP_UP challenges are bound to the session that began them (SEC-PK3/PK5)
  session_id    uuid REFERENCES user_session(id) ON DELETE CASCADE,
  CONSTRAINT webauthn_challenge_session_check CHECK (purpose = 'AUTHENTICATE' OR session_id IS NOT NULL),
  CONSTRAINT webauthn_challenge_challenge_key UNIQUE (challenge)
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
  closed_at               timestamptz,
  house_rules_version     integer NOT NULL DEFAULT 1 CHECK (house_rules_version >= 1)   -- 0008: TERMS_CHANGED echo
);
CREATE TRIGGER community_immutable BEFORE UPDATE ON community
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','created_by_user_id','created_at');

CREATE TABLE community_policy (                  -- fact: one row per version (REQ-C7); amounts in yip (mvp-requirements §10)
  community_id            uuid NOT NULL REFERENCES community(id),
  version                 integer NOT NULL CHECK (version >= 1),
  min_stake               yip NOT NULL CHECK (min_stake BETWEEN 10000 AND 10000000),        -- 0.01–10 YAP
  stake_cap               yip NOT NULL CHECK (stake_cap BETWEEN 10000 AND 10000000000),     -- 0.01–10 000 YAP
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
-- No allowance column: joining a community never creates or moves YAP (REQ-C4).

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
  -- 0009 e: version of the screening configuration (term lists, SEC-MO1) and of the category confirmation (SEC-MO2)
  -- the market was screened and confirmed against; NULL only for markets created before 0009
  screening_version    text CHECK (screening_version ~ '^[a-z0-9][a-z0-9.-]{0,31}$'),
  -- (D76: the creator's outcome-influence declaration lives in market_influence_declaration, not on the market row)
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
  CHECK (status NOT IN ('SETTLED','REJECTED') OR next_due_at IS NULL),
  -- 0011 a (D114): no stranded escrow — every non-terminal market has a time exit (PENDING_CONSENT consent_deadline,
  -- OPEN close_at, CLOSED resolve_by + 144 h (M10), PROPOSED window_ends_at, DISPUTED decider/vote deadline); together
  -- with the check above: next_due_at IS NULL exactly when the market ended
  CONSTRAINT market_next_due_check CHECK (status IN ('SETTLED','REJECTED') OR next_due_at IS NOT NULL),
  -- 0009 g (D69): consent deadline = min(creation + 72 h, close - 15 min), strictly after creation (an impossible
  -- deadline is refused instead of being shortened to nothing)
  CONSTRAINT market_consent_deadline_check CHECK (consent_deadline IS NULL OR (consent_deadline > created_at
    AND consent_deadline = least(created_at + interval '72 hours', close_at - interval '15 minutes')))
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
    'consent_deadline','created_at','screening_version');

-- 0009 g (D69): PENDING_CONSENT -> OPEN only before the consent deadline and only with the subject's CONSENTED decision
-- on the latest draft version (no opening after expiry; a later draft change invalidates an earlier consent).
CREATE FUNCTION market_consent_open_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.opened_at IS NULL OR NEW.opened_at >= OLD.consent_deadline OR NOT EXISTS (
       SELECT 1 FROM market_consent c
        WHERE c.market_id = NEW.id AND c.decision = 'CONSENTED'
          AND c.draft_version = (SELECT max(version) FROM market_draft d WHERE d.market_id = NEW.id)) THEN
    RAISE EXCEPTION 'market %: opening needs the subject''s consent on the latest draft before %', NEW.id,
      OLD.consent_deadline USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER market_consent_open BEFORE UPDATE ON market
  FOR EACH ROW WHEN (OLD.status = 'PENDING_CONSENT' AND NEW.status = 'OPEN')
  EXECUTE FUNCTION market_consent_open_guard();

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
  salt               bytea CHECK (octet_length(salt) = 32),   -- 0007: the record's salt (canonical-formats.md §8.1; members only, never logged)
  PRIMARY KEY (market_id, version),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, author_user_id) REFERENCES membership(community_id, user_id),
  CHECK ((version = 1) = (question IS NOT NULL AND yes_means IS NOT NULL AND source_text IS NOT NULL)),
  CHECK ((version = 1) = (clarification IS NULL))
);

-- 0009 g (D69, REQ-M3, state machines M2-M4): the content of a market awaiting its subject's consent. A PENDING_CONSENT
-- market has no rules record and accepts no prediction or stake; rules v1 is written once, atomically with the
-- opening (M3), from the consented draft. Every material change is a new version with its own hash; a consent is
-- bound to one version and its hash (market_consent), so a change invalidates an earlier consent. Deleted by
-- retention (maintenance role) 30 days after the market opened or was rejected (privacy §5).
CREATE TABLE market_draft (                        -- fact (retention deletes)
  market_id        uuid NOT NULL REFERENCES market(id),
  version          integer NOT NULL CHECK (version >= 1),
  community_id     uuid NOT NULL,
  question         text NOT NULL CHECK (length(question) BETWEEN 1 AND 300),
  yes_means        text NOT NULL CHECK (length(yes_means) BETWEEN 1 AND 2000),
  source_text      text NOT NULL CHECK (length(source_text) BETWEEN 1 AND 1000),
  draft_hash       sha256 NOT NULL,                     -- markets.drafts.draft_hash(): this version's text and terms
  author_user_id   uuid NOT NULL,
  created_at       timestamptz NOT NULL,
  PRIMARY KEY (market_id, version),
  UNIQUE (market_id, version, draft_hash),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, author_user_id) REFERENCES membership(community_id, user_id)
);
COMMENT ON COLUMN market_draft.question IS 'PD: draft text; row deleted 30 days after the market opened or was rejected';
COMMENT ON COLUMN market_draft.yes_means IS 'PD: draft text; row deleted 30 days after the market opened or was rejected';
COMMENT ON COLUMN market_draft.source_text IS 'PD: draft text; row deleted 30 days after the market opened or was rejected';

-- 0009 g: the subject's decision on one exact draft version (D69). CONSENTED opens the market in the same transaction
-- (market_consent_open_guard); DECLINED rejects it. At most one decision per version.
CREATE TABLE market_consent (                      -- fact (retention deletes, with the draft)
  market_id        uuid NOT NULL,
  draft_version    integer NOT NULL,
  draft_hash       sha256 NOT NULL,
  community_id     uuid NOT NULL,
  subject_user_id  uuid NOT NULL,
  decision         text NOT NULL CHECK (decision IN ('CONSENTED','DECLINED')),
  t                timestamptz NOT NULL,
  PRIMARY KEY (market_id, draft_version),
  FOREIGN KEY (market_id, draft_version, draft_hash) REFERENCES market_draft(market_id, version, draft_hash),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, subject_user_id) REFERENCES membership(community_id, user_id)
);

-- Draft versions are written only while the market awaits consent, contiguously, and never after a consent.
CREATE FUNCTION market_draft_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  st text; latest integer;
BEGIN
  SELECT status INTO st FROM market WHERE id = NEW.market_id;
  SELECT max(version) INTO latest FROM market_draft WHERE market_id = NEW.market_id;
  IF st IS DISTINCT FROM 'PENDING_CONSENT' OR NEW.version <> coalesce(latest, 0) + 1
     OR EXISTS (SELECT 1 FROM market_consent c WHERE c.market_id = NEW.market_id) THEN
    RAISE EXCEPTION 'market %: draft version % not allowed (status %, latest %)', NEW.market_id, NEW.version, st, latest
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER market_draft_guard BEFORE INSERT ON market_draft
  FOR EACH ROW EXECUTE FUNCTION market_draft_guard();

-- A decision comes from the market's subject, on the latest draft version, before the consent deadline.
CREATE FUNCTION market_consent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  m record;
BEGIN
  SELECT status, subject_user_id, consent_deadline INTO m FROM market WHERE id = NEW.market_id;
  IF m.status IS DISTINCT FROM 'PENDING_CONSENT' OR m.subject_user_id IS DISTINCT FROM NEW.subject_user_id
     OR NEW.t >= m.consent_deadline
     OR NEW.draft_version <> (SELECT max(version) FROM market_draft WHERE market_id = NEW.market_id) THEN
    RAISE EXCEPTION 'market %: consent decision not allowed (status %, deadline %)', NEW.market_id, m.status,
      m.consent_deadline USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER market_consent_guard BEFORE INSERT ON market_consent
  FOR EACH ROW EXECUTE FUNCTION market_consent_guard();

-- 0009 a (D70, PRV-C2, PRV-ZF6): a member's pseudonym in one market — the label n of "Participant n" and the pmid —
-- assigned at the member's first prediction, zero-stake forecast or comment, whichever comes first. The label is drawn
-- uniformly at random (CSPRNG) from a 900 000-value space, never derived from the user id, never sequential, unique
-- in the market and independent across markets; rows are never deleted while the market exists (a label is never
-- reused, also after the member leaves). Assigned outside the market row lock (INSERT ... ON CONFLICT), so a comment
-- never waits behind a hidden prediction. Read access to the user_id mapping is the operator's only (PRV-G1).
CREATE TABLE market_pseudonym (                    -- fact
  market_id        uuid NOT NULL REFERENCES market(id),
  user_id          uuid NOT NULL,
  community_id     uuid NOT NULL,
  label            integer NOT NULL CHECK (label BETWEEN 100000 AND 999999),
  pmid             text NOT NULL,                       -- per-market pseudonym id (canonical-formats.md §3.2)
  created_at       timestamptz NOT NULL,
  PRIMARY KEY (market_id, user_id),
  UNIQUE (market_id, label),
  UNIQUE (market_id, pmid),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);

-- 0009 i (D76, SEC-MA2/MA3): outcome-influence declarations — whether the creator (before publication) or a
-- participant (before their first prediction or forecast, zero-stake included) can directly influence the outcome:
-- YES, NO or UNSURE, never a default. A transparency signal only (no restriction, scoring or financial effect); not
-- part of the canonical rules hash. Append-only: a correction while the market is not terminal is a new row with the
-- next seq, so every earlier value and its time stay in the (restricted) history; the current value is the row with
-- the greatest seq. role = CREATOR exactly for the market's creator. Markets and positions created before 0009 have
-- no row (none is fabricated). Names-hidden markets never expose a participant's row to other members (PRV, D76).
CREATE TABLE market_influence_declaration (        -- fact
  market_id        uuid NOT NULL REFERENCES market(id),
  user_id          uuid NOT NULL,
  seq              integer NOT NULL CHECK (seq >= 1),
  community_id     uuid NOT NULL,
  role             text NOT NULL CHECK (role IN ('CREATOR','PARTICIPANT')),
  value            text NOT NULL CHECK (value IN ('YES','NO','UNSURE')),
  declared_at      timestamptz NOT NULL,
  PRIMARY KEY (market_id, user_id, seq),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);

-- Declarations are contiguous per member, only while the market is not terminal, with the creator's role exact.
CREATE FUNCTION market_influence_declaration_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  st text; creator uuid; latest integer;
BEGIN
  SELECT status, created_by_user_id INTO st, creator FROM market WHERE id = NEW.market_id;
  SELECT max(seq) INTO latest FROM market_influence_declaration
   WHERE market_id = NEW.market_id AND user_id = NEW.user_id;
  IF st IS NULL OR st IN ('SETTLED','REJECTED') OR NEW.seq <> coalesce(latest, 0) + 1
     OR (NEW.role = 'CREATOR') IS DISTINCT FROM (NEW.user_id = creator) THEN
    RAISE EXCEPTION 'market %: influence declaration % not allowed (status %, latest %)', NEW.market_id, NEW.seq, st,
      latest USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER market_influence_declaration_guard BEFORE INSERT ON market_influence_declaration
  FOR EACH ROW EXECUTE FUNCTION market_influence_declaration_guard();

-- A member's position: insert-only; fixes the side (REQ-P1). Its pseudonym lives in market_pseudonym (0009 a).
CREATE TABLE market_position (
  market_id        uuid NOT NULL REFERENCES market(id),
  user_id          uuid NOT NULL,
  community_id     uuid NOT NULL,
  side             side NOT NULL,
  first_seq        bigint NOT NULL CHECK (first_seq >= 1),
  created_at       timestamptz NOT NULL,
  PRIMARY KEY (market_id, user_id),
  UNIQUE (market_id, user_id, side),
  UNIQUE (market_id, first_seq),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id),
  FOREIGN KEY (market_id, user_id) REFERENCES market_pseudonym(market_id, user_id)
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
  id               uuid PRIMARY KEY,
  market_id        uuid NOT NULL,
  community_id     uuid NOT NULL,
  user_id          uuid NOT NULL,
  seq              bigint NOT NULL CHECK (seq >= 1),
  t                timestamptz NOT NULL,
  probability      probability_pct,
  prediction_id    uuid UNIQUE REFERENCES prediction(id),  -- set when given together with a prediction (same seq)
  stake_free       boolean NOT NULL DEFAULT false,       -- zero-stake forecast (P3, REQ-W9, D47): no position, no posting
  -- the member's position is required unless the revision is stake-free (MATCH SIMPLE skips the FK when NULL)
  position_user_id uuid GENERATED ALWAYS AS (CASE WHEN stake_free THEN NULL ELSE user_id END) STORED,
  UNIQUE (market_id, seq),
  FOREIGN KEY (market_id, position_user_id) REFERENCES market_position(market_id, user_id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  CHECK (NOT (stake_free AND prediction_id IS NOT NULL))
);
CREATE INDEX forecast_revision_member_idx ON forecast_revision (market_id, user_id, seq DESC);

-- 0013 (PF-01/PF-02; docs/spec/m1.9-integration-contracts.md §2): members the creator excluded from taking part in a
-- market. Written once, in the creating transaction, before any position or forecast can exist; never changed. An
-- excluded member cannot hold a position or a forecast (the application refuses first with EXCLUDED_BY_CREATOR; the
-- triggers below are the backstop) and is not an eligible dispute voter. Never exposed to anyone but the creator and
-- the excluded member (API); the creator, resolver and reviewer cannot be excluded.
CREATE TABLE market_exclusion (                    -- fact
  market_id        uuid NOT NULL REFERENCES market(id),
  user_id          uuid NOT NULL,
  community_id     uuid NOT NULL,
  created_at       timestamptz NOT NULL,
  PRIMARY KEY (market_id, user_id),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, user_id) REFERENCES membership(community_id, user_id)
);
CREATE INDEX market_exclusion_user_idx ON market_exclusion (user_id, market_id);

CREATE FUNCTION market_exclusion_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  m record;
BEGIN
  SELECT created_by_user_id, resolver_user_id, reviewer_user_id INTO m FROM market WHERE id = NEW.market_id;
  IF m.created_by_user_id IS NULL OR NEW.user_id IN (m.created_by_user_id, m.resolver_user_id)
     OR NEW.user_id IS NOT DISTINCT FROM m.reviewer_user_id
     OR EXISTS (SELECT 1 FROM prediction p WHERE p.market_id = NEW.market_id)
     OR EXISTS (SELECT 1 FROM forecast_revision r WHERE r.market_id = NEW.market_id) THEN
    RAISE EXCEPTION 'market %: member exclusion not allowed', NEW.market_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER market_exclusion_guard BEFORE INSERT ON market_exclusion
  FOR EACH ROW EXECUTE FUNCTION market_exclusion_guard();

CREATE FUNCTION market_exclusion_participation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM market_exclusion x WHERE x.market_id = NEW.market_id AND x.user_id = NEW.user_id) THEN
    RAISE EXCEPTION 'market %: the member is excluded from taking part', NEW.market_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER prediction_exclusion_guard BEFORE INSERT ON prediction
  FOR EACH ROW EXECUTE FUNCTION market_exclusion_participation_guard();
CREATE TRIGGER forecast_revision_exclusion_guard BEFORE INSERT ON forecast_revision
  FOR EACH ROW EXECUTE FUNCTION market_exclusion_participation_guard();

-- A stake-free revision is allowed only while the member has no position in the market (state machines P3).
CREATE FUNCTION forecast_stake_free_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.stake_free AND EXISTS (SELECT 1 FROM market_position WHERE market_id = NEW.market_id AND user_id = NEW.user_id) THEN
    RAISE EXCEPTION 'member % has a position in market %: revision cannot be stake-free', NEW.user_id, NEW.market_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER forecast_revision_stake_free BEFORE INSERT ON forecast_revision
  FOR EACH ROW EXECUTE FUNCTION forecast_stake_free_guard();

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

-- 0009 d: the names-hidden batch (privacy PRV-A2...A7, PRV-ZF2/ZF3, PRV-API3; D64), replaced by key at each :00/:30
-- UTC boundary and at close (final from close through settlement, PRV-A6). It holds ONLY values that may be shown,
-- already rounded (PRV-A4): never exact totals, counts or per-person data; views read it and never compute on read
-- (PE-6). shown = at least 3 distinct staking predictors (zero-stake forecasters never count for the pool figures).
CREATE TABLE market_published_aggregate (          -- ephemeral (replace by key)
  market_id                  uuid PRIMARY KEY REFERENCES market(id),
  as_of                      timestamptz NOT NULL,   -- the batch boundary: facts with t < as_of only
  final                      boolean NOT NULL DEFAULT false,
  shown                      boolean NOT NULL,
  predictors                 text CHECK (predictors IN ('RANGE_3_4','RANGE_5_9','RANGE_10_PLUS')),
  yes_share_pct              smallint CHECK (yes_share_pct BETWEEN 0 AND 100 AND yes_share_pct % 5 = 0),
  -- 5 YAP steps below 100 YAP, 10 YAP steps from 100 YAP (half up on integer yip)
  pool_total_rounded         yip CHECK (pool_total_rounded % 5000000 = 0
                                        AND (pool_total_rounded < 100000000 OR pool_total_rounded % 10000000 = 0)),
  community_probability_pct  smallint CHECK (community_probability_pct BETWEEN 0 AND 100
                                             AND community_probability_pct % 5 = 0),
  resolver_has_position      boolean,
  subject_has_position       boolean,
  computed_at                timestamptz NOT NULL,
  CONSTRAINT market_published_aggregate_shown_check CHECK (
    shown = (predictors IS NOT NULL AND yes_share_pct IS NOT NULL AND pool_total_rounded IS NOT NULL)),
  CONSTRAINT market_published_aggregate_probability_check CHECK (shown OR community_probability_pct IS NULL)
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
  terms_salt            bytea CHECK (octet_length(terms_salt) = 32),  -- 0007: salt of yapbet.challenge-terms/1 (§8.1)
  -- 0010 a (D96, SEC-MO2): version of the screening configuration (term lists, SEC-MO1) and of the category
  -- confirmation the challenge was screened and confirmed against; NULL only for challenges created before 0010
  screening_version     text CHECK (screening_version ~ '^[a-z0-9][a-z0-9.-]{0,31}$'),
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
  CHECK (ended_at IS NULL OR next_due_at IS NULL),
  -- 0010 c (D89): no stranded escrow — every non-terminal challenge has a time exit (OPEN accept_deadline, ACCEPTED
  -- close_at, CLOSED close_at + 14 d (H9), PROPOSED window_ends_at, DISPUTED agreement/decider deadline); together
  -- with the check above: next_due_at IS NULL exactly when the challenge ended
  CONSTRAINT challenge_next_due_check CHECK (ended_at IS NOT NULL OR next_due_at IS NOT NULL)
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
    'terms_version','accept_deadline','close_at','created_at','terms_salt','screening_version');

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
  claim_salt     bytea CHECK (octet_length(claim_salt) = 32),  -- 0007: salt of the CLAIM yapbet.evidence/1 (§8.1)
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
  salt           bytea NOT NULL CHECK (octet_length(salt) = 32),  -- 0011 b: salt of the yapbet.vote/1 record (CF §5.9, §8.1)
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
  descriptor_salt    bytea CHECK (octet_length(descriptor_salt) = 32),  -- 0007: salt of yapbet.evidence/1 (§8.1); kept after erasure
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
-- 8. YapChain: network identity, reserve addresses, observed transactions (written by yapbet_gateway only)
--    yapchain-first.md §5; accounting-invariants.md §9
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE chain_network (                      -- singleton: expected network identity + chain_watcher cursor
  id                    smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  chain_id              text NOT NULL CHECK (length(chain_id) BETWEEN 1 AND 64),   -- e.g. 'yapchain-testnet-2'
  genesis_hash          sha256 NOT NULL,
  protocol_version      integer NOT NULL CHECK (protocol_version >= 1),
  address_hrp           text NOT NULL CHECK (address_hrp = 'tyap'),
  min_fee               yip NOT NULL CHECK (min_fee >= 1),                      -- 1 000 yip (protocol v2)
  account_creation_fee  yip NOT NULL,                                          -- 1 000 000 yip, burned, paid by sender
  max_memo_bytes        integer NOT NULL CHECK (max_memo_bytes BETWEEN 16 AND 128),
  max_tx_ttl_ms         bigint NOT NULL CHECK (max_tx_ttl_ms > 0),               -- 3 600 000
  second_node_threshold yip NOT NULL,                                          -- DEP-4: deposits ≥ this need a second node
  gateway_fee_ceiling   yip NOT NULL DEFAULT 1001000,                          -- R-3: no attempt above this fee (min_fee + creation)
  cursor_height         bigint NOT NULL CHECK (cursor_height >= 0),            -- last block fully recorded by chain_watcher
  cursor_block_hash     sha256,
  cursor_updated_at     timestamptz
);
CREATE TRIGGER chain_network_immutable BEFORE UPDATE ON chain_network
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','chain_id','genesis_hash','address_hrp');
CREATE FUNCTION chain_cursor_monotonic() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.cursor_height < OLD.cursor_height THEN
    RAISE EXCEPTION 'chain cursor is monotonic (% -> %)', OLD.cursor_height, NEW.cursor_height USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_network_cursor BEFORE UPDATE ON chain_network
  FOR EACH ROW EXECUTE FUNCTION chain_cursor_monotonic();

CREATE TABLE reserve_address (                    -- YapBet-controlled addresses: the reserve set R (yapchain-first §5.3)
  address          tyap_address PRIMARY KEY,
  role             text NOT NULL CHECK (role IN ('HOT','COLD','ANCHOR')),
  nonce_baseline   bigint NOT NULL DEFAULT 0 CHECK (nonce_baseline >= 0),   -- on-chain nonce when YapBet took control
  next_nonce       bigint NOT NULL,                                         -- allocator row, locked by the gateway
  balance_cap      yip,                                                     -- HOT: cap (A11); NULL = none
  active_from      timestamptz NOT NULL DEFAULT clock_timestamp(),
  retired_at       timestamptz,
  CHECK (next_nonce >= nonce_baseline)
);
CREATE UNIQUE INDEX reserve_address_role_uq ON reserve_address (role) WHERE retired_at IS NULL;
CREATE FUNCTION reserve_address_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.next_nonce < OLD.next_nonce THEN
    RAISE EXCEPTION 'nonce allocation is monotonic for %', OLD.address USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER reserve_address_nonce BEFORE UPDATE ON reserve_address
  FOR EACH ROW EXECUTE FUNCTION reserve_address_guard();
CREATE TRIGGER reserve_address_immutable BEFORE UPDATE ON reserve_address
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('address','role','nonce_baseline','active_from');

-- Executed transactions (result code 0, committed block, YapBet's own full node) that touch a reserve address.
-- A transaction that appears in a block with a non-zero code is not recorded here (it moved nothing and its bytes
-- may still execute later while the window is open); the gateway keeps such sightings in its logs only.
CREATE TABLE chain_tx (
  -- the two identifiers of one transaction (pinned interface R-1): never interchangeable, never compared with each other.
  -- Stored as 32 bytes (the sha256 domain fixes the length; hex renderings are lower-case via encode(..., 'hex'), and
  -- CometBFT's upper-case hex is decoded case-insensitively before lookup or insert).
  yap_tx_id                sha256 PRIMARY KEY,               -- YapChain id: H_tag("YAP/txid/v1", tx_bytes); ABCI /tx, /executed
  cometbft_tx_hash         sha256 NOT NULL UNIQUE,           -- SHA-256(tx_bytes); CometBFT /tx, `yap network tx|wait`
  height                   bigint NOT NULL CHECK (height >= 1),
  tx_index                 integer NOT NULL CHECK (tx_index >= 0),
  block_time_ms            bigint NOT NULL CHECK (block_time_ms > 0),   -- consensus time; never compared with deadlines
  op                       text NOT NULL CHECK (op IN ('TRANSFER','BURN')),
  sender                   tyap_address NOT NULL,
  recipient                tyap_address,
  amount                   yip NOT NULL CHECK (amount >= 1),
  fee                      yip NOT NULL,                      -- includes the account-creation surcharge if any
  nonce                    bigint NOT NULL CHECK (nonce >= 0),
  memo                     bytea NOT NULL DEFAULT '\x'::bytea CHECK (octet_length(memo) <= 128),
  observed_at              timestamptz NOT NULL DEFAULT yb_now(),   -- 0007: database clock, compared with deposit_code times
  second_node_confirmed_at timestamptz,                       -- DEP-4; set once by the gateway
  UNIQUE (sender, nonce),                                     -- protocol: one executed tx per (sender, nonce)
  UNIQUE (height, tx_index),
  CHECK ((op = 'BURN') = (recipient IS NULL)),
  CHECK (recipient IS NULL OR recipient <> sender)
);
CREATE INDEX chain_tx_height_idx ON chain_tx (height);
CREATE FUNCTION chain_tx_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NOT EXISTS (SELECT 1 FROM reserve_address WHERE address IN (NEW.sender, NEW.recipient)) THEN
      RAISE EXCEPTION 'chain_tx % touches no reserve address', encode(NEW.yap_tx_id, 'hex') USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'chain_tx rows are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF (to_jsonb(NEW) - 'second_node_confirmed_at') IS DISTINCT FROM (to_jsonb(OLD) - 'second_node_confirmed_at')
     OR OLD.second_node_confirmed_at IS NOT NULL THEN
    RAISE EXCEPTION 'chain_tx is immutable (only second_node_confirmed_at may be set once)' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_tx_guard BEFORE INSERT OR UPDATE OR DELETE ON chain_tx
  FOR EACH ROW EXECUTE FUNCTION chain_tx_guard();

-- ----------------------------------------------------------------------------------------------------------
-- 9. YAP wallet: deposit codes, withdrawal addresses, deposits, withdrawals, welcome grants (state machines §11)
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE deposit_code (                       -- random, rotatable; never derived from identity (yapchain-first §4.3)
  id           uuid PRIMARY KEY,
  user_id      uuid NOT NULL REFERENCES app_user(id),
  code         text UNIQUE CHECK (code ~ '^[A-Z2-7]{16}$'),   -- 10 random bytes, base32; the memo carries it.
                                                              -- 0008: plaintext only until sealed (SEC-DC2), then NULL
  created_at   timestamptz NOT NULL DEFAULT yb_now(),               -- 0007: database clock (TIME-1), was clock_timestamp()
  revoked_at   timestamptz,                                          -- still attributed for 30 days (DEP-5); set to yb_now()
  -- revision 0008 (M1.5, SEC-DC2): HMAC-SHA-256(k_deposit, "yapbet/v1/deposit-code" ‖ code) for the memo lookup and
  -- the AES-256-GCM copy (key derived from k_deposit, associated data = the code id) shown only to the owner;
  -- key_version = the k_deposit version both were made with (SEC-K2). Set once, never changed afterwards.
  code_hmac       sha256 UNIQUE,
  code_ciphertext bytea CHECK (octet_length(code_ciphertext) BETWEEN 28 AND 64),
  key_version     smallint CHECK (key_version >= 1),
  UNIQUE (id, user_id),
  CONSTRAINT deposit_code_sealed_check CHECK ((code_hmac IS NULL) = (code_ciphertext IS NULL)
    AND (code_hmac IS NULL) = (key_version IS NULL)),
  CONSTRAINT deposit_code_stored_check CHECK (code IS NOT NULL OR code_hmac IS NOT NULL)
);
CREATE UNIQUE INDEX deposit_code_active_uq ON deposit_code (user_id) WHERE revoked_at IS NULL;
CREATE TRIGGER deposit_code_immutable BEFORE UPDATE ON deposit_code
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','user_id','created_at');
-- 0008: sealing is set-once; the plaintext may only be cleared (never set or changed) and only once sealed
CREATE FUNCTION deposit_code_seal_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.code IS DISTINCT FROM OLD.code AND NOT (NEW.code IS NULL AND NEW.code_hmac IS NOT NULL) THEN
    RAISE EXCEPTION 'deposit_code.code may only be cleared after sealing' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.code_hmac IS NOT NULL AND (NEW.code_hmac IS DISTINCT FROM OLD.code_hmac
       OR NEW.code_ciphertext IS DISTINCT FROM OLD.code_ciphertext OR NEW.key_version IS DISTINCT FROM OLD.key_version) THEN
    RAISE EXCEPTION 'a sealed deposit code is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER deposit_code_seal_guard BEFORE UPDATE ON deposit_code
  FOR EACH ROW EXECUTE FUNCTION deposit_code_seal_guard();

CREATE TABLE withdrawal_address (                 -- REQ-W3
  id                       uuid PRIMARY KEY,
  user_id                  uuid NOT NULL REFERENCES app_user(id),
  address                  tyap_address NOT NULL,
  label                    text CHECK (length(label) <= 40),
  status                   address_status NOT NULL DEFAULT 'UNVERIFIED',
  created_at               timestamptz NOT NULL DEFAULT clock_timestamp(),
  verified_at              timestamptz,
  verified_by_yap_tx_id        sha256 REFERENCES chain_tx(yap_tx_id),      -- the deposit from this address that verified it
  revoked_at               timestamptz,
  UNIQUE (user_id, address),
  UNIQUE (id, user_id, address),
  CHECK ((status = 'VERIFIED') = (verified_at IS NOT NULL AND verified_by_yap_tx_id IS NOT NULL) OR status = 'REVOKED'),
  CHECK ((status = 'REVOKED') = (revoked_at IS NOT NULL))
);
-- an address can be VERIFIED for one user only, otherwise suspense attribution by sender would be ambiguous
CREATE UNIQUE INDEX withdrawal_address_verified_uq ON withdrawal_address (address) WHERE status = 'VERIFIED';
CREATE TRIGGER withdrawal_address_immutable BEFORE UPDATE ON withdrawal_address
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','user_id','address','created_at');
COMMENT ON COLUMN withdrawal_address.label IS 'PD: NULL at account deletion; the address itself is a financial record (public on chain)';

CREATE TABLE deposit (                            -- one row per executed inbound transfer to a reserve address (DEP-1, DEP-2)
  id                     uuid PRIMARY KEY,
  yap_tx_id                  sha256 NOT NULL UNIQUE REFERENCES chain_tx(yap_tx_id),
  purpose                text NOT NULL CHECK (purpose IN ('MEMBER','GRANT_BUDGET','OPERATOR_FEES','OPERATOR_EQUITY')),
  status                 deposit_status NOT NULL,
  user_id                uuid REFERENCES app_user(id),
  deposit_code_id        uuid,
  attributed_by_user_id  uuid REFERENCES app_user(id),      -- staff attribution from suspense (SUSPENSE -> CREDITED)
  created_at             timestamptz NOT NULL DEFAULT clock_timestamp(),
  updated_at             timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (deposit_code_id, user_id) REFERENCES deposit_code(id, user_id),
  -- funding (grant budget, operator fees/equity) is never a member credit; it may wait SEEN for the second node (DEP-4)
  -- like a member deposit (revision 0005), and is otherwise CREDITED with its funding posting
  CHECK (purpose = 'MEMBER' OR (status IN ('SEEN','CREDITED') AND user_id IS NULL AND deposit_code_id IS NULL)),
  CHECK (purpose <> 'MEMBER' OR (status = 'CREDITED') = (user_id IS NOT NULL)),
  CHECK (attributed_by_user_id IS NULL OR status = 'CREDITED')
);
CREATE INDEX deposit_user_idx ON deposit (user_id) WHERE user_id IS NOT NULL;
CREATE FUNCTION deposit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  tx chain_tx%ROWTYPE;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO tx FROM chain_tx WHERE yap_tx_id = NEW.yap_tx_id;
    IF tx.op <> 'TRANSFER' OR NOT EXISTS (SELECT 1 FROM reserve_address WHERE address = tx.recipient)
       OR EXISTS (SELECT 1 FROM reserve_address WHERE address = tx.sender) THEN
      RAISE EXCEPTION 'deposit %: not an inbound transfer from outside the reserve', NEW.id USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.status NOT IN ('SEEN','CREDITED','SUSPENSE') THEN
      RAISE EXCEPTION 'deposit % cannot be inserted as %', NEW.id, NEW.status USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status, NEW.status) IN (
       ('SEEN','CREDITED'), ('SEEN','SUSPENSE'), ('SUSPENSE','CREDITED'), ('SUSPENSE','RETURNED')) THEN
    RAISE EXCEPTION 'illegal deposit transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.status IN ('CREDITED','RETURNED') AND to_jsonb(NEW) - 'updated_at' IS DISTINCT FROM to_jsonb(OLD) - 'updated_at' THEN
    RAISE EXCEPTION 'deposit % is final (%)', OLD.id, OLD.status USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER deposit_guard BEFORE INSERT OR UPDATE ON deposit FOR EACH ROW EXECUTE FUNCTION deposit_guard();
CREATE TRIGGER deposit_immutable BEFORE UPDATE ON deposit
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','yap_tx_id','purpose','created_at');

CREATE TABLE withdrawal (                         -- REQ-W4, WD-1…WD-5
  id                 uuid PRIMARY KEY,
  user_id            uuid NOT NULL REFERENCES app_user(id),
  address_id         uuid NOT NULL,
  address            tyap_address NOT NULL,
  gross              yip NOT NULL,                 -- debited from the member at REQUESTED
  fee_reserved       yip NOT NULL CHECK (fee_reserved >= 1),   -- min_fee (+ account_creation_fee if the address did not exist)
  net                yip NOT NULL CHECK (net >= 1),            -- sent to the address; ≥ 1 yip (WD-2)
  -- fee-free final withdrawal of a CLOSING account (WD-6, SEC-W14): the operator reserves fee_reserved from
  -- operator_fees (FEE_WAIVER posting at the request) and net = gross; unused reserve returns to operator_fees
  fee_waived         boolean NOT NULL DEFAULT false,
  status             withdrawal_status NOT NULL DEFAULT 'REQUESTED',
  requested_at       timestamptz NOT NULL,
  cooling_off_until  timestamptz,
  approved_at        timestamptz,
  sent_at            timestamptz,
  final_at           timestamptz,
  rejected_at        timestamptz,
  reject_reason      text CHECK (reject_reason IN ('MEMBER_CANCELLED','STAFF_REJECTED','ADDRESS_REVOKED','FEE_INCREASED')),
  -- a cancellation requested after an attempt was signed (CANCEL_PENDING_PROOF): set once, kept if the attempt executes
  cancel_requested_at timestamptz,
  cancel_reason      text CHECK (cancel_reason IN ('MEMBER_CANCELLED','STAFF_REJECTED','ADDRESS_REVOKED','FEE_INCREASED')),
  -- staff review (SEC-W7, SEC-GR5; API `review_required`; M1.2 revision 0004): required at the request (or added before
  -- approval), decided once by an active staff member other than the member; approval needs APPROVED, and a review
  -- rejection ends the withdrawal REJECTED / STAFF_REJECTED in the same statement
  review_required    boolean NOT NULL DEFAULT false,
  review_decision    text CHECK (review_decision IN ('APPROVED','REJECTED')),
  reviewed_by_user_id uuid REFERENCES app_user(id),
  reviewed_at        timestamptz,
  FOREIGN KEY (address_id, user_id, address) REFERENCES withdrawal_address(id, user_id, address),
  CHECK (gross = net + CASE WHEN fee_waived THEN 0 ELSE fee_reserved END),
  CHECK ((status = 'REJECTED') = (rejected_at IS NOT NULL AND reject_reason IS NOT NULL)),
  CHECK ((cancel_requested_at IS NULL) = (cancel_reason IS NULL)),
  CHECK (status <> 'CANCEL_PENDING_PROOF' OR cancel_requested_at IS NOT NULL),
  CHECK (cancel_reason IS NULL OR reject_reason IS NULL OR reject_reason = cancel_reason),
  CHECK (status <> 'COOLING_OFF' OR cooling_off_until IS NOT NULL),
  CHECK (status NOT IN ('APPROVED','SENT','CANCEL_PENDING_PROOF','FINAL') OR approved_at IS NOT NULL),
  CHECK (status NOT IN ('SENT','FINAL') OR sent_at IS NOT NULL),
  CHECK ((status = 'FINAL') = (final_at IS NOT NULL)),
  CONSTRAINT withdrawal_review_recorded_check CHECK ((review_decision IS NULL) = (reviewed_by_user_id IS NULL)
                                                     AND (review_decision IS NULL) = (reviewed_at IS NULL)
                                                     AND (review_decision IS NULL OR review_required)),
  CONSTRAINT withdrawal_review_approval_check CHECK (NOT review_required OR review_decision IS NOT DISTINCT FROM 'APPROVED'
                                                     OR status NOT IN ('APPROVED','SENT','CANCEL_PENDING_PROOF','FINAL')),
  CONSTRAINT withdrawal_review_rejection_check CHECK (review_decision IS DISTINCT FROM 'REJECTED'
                                                      OR (status = 'REJECTED' AND reject_reason = 'STAFF_REJECTED'))
);
CREATE INDEX withdrawal_user_idx ON withdrawal (user_id, requested_at);
CREATE INDEX withdrawal_open_idx ON withdrawal (status) WHERE status NOT IN ('FINAL','REJECTED');   -- incl. CANCEL_PENDING_PROOF
-- Transitions of state machines §11.2. Once an obligation exists (APPROVED onwards), a cancellation is decided by the
-- obligation's cancel state, which only chain_obligation_cancel_guard() can set (ACC-23: no release from an
-- ambiguous obligation): REJECTED needs the obligation CANCELLED; CANCEL_PENDING_PROOF needs CANCEL_REQUESTED.
-- Staff review (SEC-W7): a review is required or decided only before approval, never dropped, decided once, and only
-- by an active staff member who is not the member (the CHECKs tie approval and rejection to the decision).
CREATE FUNCTION withdrawal_transition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  cs text;
BEGIN
  -- revision 0005: a decision is never inserted with the row; it is recorded later by the review UPDATE (rules below)
  IF TG_OP = 'INSERT' THEN
    IF NEW.review_decision IS NOT NULL OR NEW.reviewed_by_user_id IS NOT NULL OR NEW.reviewed_at IS NOT NULL THEN
      RAISE EXCEPTION 'withdrawal %: a review decision cannot be inserted, only recorded by a staff review', NEW.id
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.review_required AND NOT NEW.review_required THEN
    RAISE EXCEPTION 'withdrawal %: a required review cannot be dropped', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.review_required AND NOT OLD.review_required AND OLD.status NOT IN ('REQUESTED','COOLING_OFF') THEN
    RAISE EXCEPTION 'withdrawal %: a review can be required only before approval', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.review_decision IS NOT NULL AND (NEW.review_decision IS DISTINCT FROM OLD.review_decision
       OR NEW.reviewed_by_user_id IS DISTINCT FROM OLD.reviewed_by_user_id OR NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at) THEN
    RAISE EXCEPTION 'withdrawal %: the review decision is recorded once', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.review_decision IS NULL AND NEW.review_decision IS NOT NULL THEN
    IF OLD.status NOT IN ('REQUESTED','COOLING_OFF') THEN
      RAISE EXCEPTION 'withdrawal %: reviewed only before approval (status %)', OLD.id, OLD.status USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.reviewed_by_user_id = OLD.user_id
       OR NOT EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = NEW.reviewed_by_user_id AND g.revoked_at IS NULL) THEN
      RAISE EXCEPTION 'withdrawal %: reviewed by an active staff member other than the member', OLD.id
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status, NEW.status) IN (
       ('REQUESTED','COOLING_OFF'), ('REQUESTED','APPROVED'), ('REQUESTED','REJECTED'),
       ('COOLING_OFF','APPROVED'), ('COOLING_OFF','REJECTED'), ('APPROVED','SENT'), ('SENT','FINAL'),
       ('APPROVED','REJECTED'), ('SENT','REJECTED'), ('APPROVED','CANCEL_PENDING_PROOF'), ('SENT','CANCEL_PENDING_PROOF'),
       ('CANCEL_PENDING_PROOF','REJECTED'), ('CANCEL_PENDING_PROOF','FINAL')) THEN
    RAISE EXCEPTION 'illegal withdrawal transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.cancel_requested_at IS NOT NULL AND (NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at
                                              OR NEW.cancel_reason IS DISTINCT FROM OLD.cancel_reason) THEN
    RAISE EXCEPTION 'withdrawal %: a cancellation request is recorded once', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NEW.status IN ('REJECTED','CANCEL_PENDING_PROOF')
     AND OLD.status IN ('APPROVED','SENT','CANCEL_PENDING_PROOF') THEN
    SELECT cancel_state INTO cs FROM chain_obligation WHERE withdrawal_id = OLD.id;
    IF (NEW.status = 'REJECTED' AND cs IS DISTINCT FROM 'CANCELLED')
       OR (NEW.status = 'CANCEL_PENDING_PROOF' AND cs IS DISTINCT FROM 'CANCEL_REQUESTED') THEN
      RAISE EXCEPTION 'withdrawal %: % needs its obligation % (found %)', OLD.id, NEW.status,
        CASE NEW.status WHEN 'REJECTED' THEN 'CANCELLED' ELSE 'CANCEL_REQUESTED' END, coalesce(cs, 'none')
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER withdrawal_transition BEFORE INSERT OR UPDATE ON withdrawal
  FOR EACH ROW EXECUTE FUNCTION withdrawal_transition_guard();
CREATE TRIGGER withdrawal_immutable BEFORE UPDATE ON withdrawal
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','user_id','address_id','address','gross','fee_reserved','net','requested_at',
    'fee_waived');

CREATE TABLE grant_policy (                       -- fact: versioned welcome-grant parameters (REQ-W5, D35)
  version             integer PRIMARY KEY CHECK (version >= 1),
  grant_amount        yip NOT NULL CHECK (grant_amount >= 1),         -- default 100 YAP = 100 000 000 yip
  per_inviter_cap     integer NOT NULL CHECK (per_inviter_cap BETWEEN 0 AND 1000),   -- default 20 grants per inviter
  daily_cap           integer NOT NULL CHECK (daily_cap BETWEEN 0 AND 100000),       -- default 20 grants per UTC day
  paused              boolean NOT NULL DEFAULT false,
  created_by_user_id  uuid NOT NULL REFERENCES app_user(id),
  created_at          timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE welcome_grant (                      -- one row per invited user (state machines §11.4)
  id                 uuid PRIMARY KEY,
  user_id            uuid NOT NULL UNIQUE REFERENCES app_user(id),
  invitation_id      uuid NOT NULL,                      -- no FK: invitations are deleted by retention (privacy §5)
  inviter_user_id    uuid NOT NULL REFERENCES app_user(id),
  policy_version     integer NOT NULL REFERENCES grant_policy(version),
  amount             yip NOT NULL CHECK (amount >= 1),
  status             grant_status NOT NULL,
  refusal_reason     text CHECK (refusal_reason IN ('BUDGET_EXHAUSTED','INVITER_CAP','DAILY_CAP','PAUSED')),
  t                  timestamptz NOT NULL,
  credited_at        timestamptz,
  CHECK (inviter_user_id <> user_id),
  CHECK ((status = 'REFUSED') = (refusal_reason IS NOT NULL)),
  CHECK ((status = 'CREDITED') = (credited_at IS NOT NULL))
);
CREATE INDEX welcome_grant_inviter_idx ON welcome_grant (inviter_user_id) WHERE status = 'CREDITED';
CREATE INDEX welcome_grant_day_idx ON welcome_grant (credited_at) WHERE status = 'CREDITED';
CREATE FUNCTION welcome_grant_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status = 'REFUSED' AND NEW.status = 'CREDITED') THEN
    RAISE EXCEPTION 'illegal grant transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.status = 'CREDITED' THEN
    RAISE EXCEPTION 'a credited grant is immutable' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER welcome_grant_guard BEFORE UPDATE ON welcome_grant FOR EACH ROW EXECUTE FUNCTION welcome_grant_guard();
-- Caps (state machines §11.4, accounting §4.6): a grant becomes CREDITED only under the GRANT_BUDGET account lock
-- (taken here, so every crediting transaction is serialised even if the service forgot to lock), with the current
-- policy, not paused, below the daily cap (UTC day of credited_at) and the per-inviter cap. The budget itself can
-- never be overdrawn: the GRANT posting fails on the balance CHECK.
CREATE FUNCTION welcome_grant_caps() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
DECLARE
  pol grant_policy%ROWTYPE; day_n int; inviter_n int;
BEGIN
  IF NEW.status <> 'CREDITED' OR (TG_OP = 'UPDATE' AND OLD.status = 'CREDITED') THEN
    RETURN NEW;
  END IF;
  PERFORM 1 FROM ledger_account WHERE kind = 'GRANT_BUDGET' FOR UPDATE;
  SELECT * INTO pol FROM grant_policy WHERE version = NEW.policy_version;
  IF pol.version IS DISTINCT FROM (SELECT max(version) FROM grant_policy) OR pol.paused OR NEW.amount <> pol.grant_amount THEN
    RAISE EXCEPTION 'grant for %: not the current, unpaused grant policy', NEW.user_id USING ERRCODE = 'check_violation';
  END IF;
  SELECT count(*) INTO day_n FROM welcome_grant g
   WHERE g.status = 'CREDITED' AND g.id <> NEW.id
     AND (g.credited_at AT TIME ZONE 'UTC')::date = (NEW.credited_at AT TIME ZONE 'UTC')::date;
  SELECT count(*) INTO inviter_n FROM welcome_grant g
   WHERE g.status = 'CREDITED' AND g.id <> NEW.id AND g.inviter_user_id = NEW.inviter_user_id;
  IF day_n >= pol.daily_cap OR inviter_n >= pol.per_inviter_cap THEN
    RAISE EXCEPTION 'grant for %: daily cap (% of %) or inviter cap (% of %) reached', NEW.user_id,
      day_n, pol.daily_cap, inviter_n, pol.per_inviter_cap USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER welcome_grant_caps BEFORE INSERT OR UPDATE ON welcome_grant FOR EACH ROW EXECUTE FUNCTION welcome_grant_caps();
CREATE TRIGGER welcome_grant_immutable BEFORE UPDATE ON welcome_grant
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','user_id','invitation_id','inviter_user_id');

-- SEC-GR1 / D75: the GRANTED exclusion identifiers — addresses ever used by an account whose welcome grant was credited.
-- The primary key is the database uniqueness of a GRANTED identifier: the first successful issuance wins, a competing
-- credit that would make an already GRANTED address its own fails (and with it the whole crediting transaction).
-- Rows are written in the crediting transaction (the account's PROVISIONAL identifiers and its current address) and
-- at an email change of a credited account; keyed hashes only, never an address.
CREATE TABLE grant_email_exclusion (              -- 0008, SEC-GR1: addresses ever used by a granted account (fact)
  email_hash   sha256 PRIMARY KEY,                -- HMAC-SHA-256(k_member, "yapbet/v1/grant-email" ‖ normalised address)
  user_id      uuid NOT NULL REFERENCES app_user(id),
  created_at   timestamptz NOT NULL DEFAULT yb_now()
);

-- 0009 f (D75): PROVISIONAL exclusion identifiers — an address an account used before its welcome grant was credited
-- (written at an email change or operator reassignment of an account without a credited grant). They never exclude
-- another account (a temporary refusal is never an issuance) and never block their own account; at the account's
-- credit they are re-checked against grant_email_exclusion and promoted (inserted there) in the crediting
-- transaction, under advisory locks taken in ascending hash order (evidence.grant_email.lock). Many accounts may
-- hold the same provisional hash. Retention: deleted with the account's grant record (maintenance role); a final
-- refusal leaves them inert.
CREATE TABLE grant_email_provisional (            -- fact (retention deletes)
  email_hash   sha256 NOT NULL,                   -- same keyed hash as grant_email_exclusion.email_hash
  user_id      uuid NOT NULL REFERENCES app_user(id),
  created_at   timestamptz NOT NULL DEFAULT yb_now(),
  PRIMARY KEY (user_id, email_hash)
);
CREATE INDEX grant_email_provisional_hash_idx ON grant_email_provisional (email_hash);

CREATE TABLE log_anchor (                         -- fact: daily anchor of all community heads (yapchain-first §6)
  id          uuid PRIMARY KEY,
  period      date NOT NULL UNIQUE,
  root        sha256 NOT NULL,
  heads       jsonb NOT NULL,                       -- [{community_id, idx, entry_hash}] committed by root (canonical-formats.md)
  memo        bytea NOT NULL CHECK (octet_length(memo) BETWEEN 1 AND 128),
  created_at  timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- ----------------------------------------------------------------------------------------------------------
-- 10. Chain obligations (app) and intents/attempts (gateway): obligation-level exactly-once (state machines §11.3)
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE chain_obligation (                   -- one economic obligation to move YAP on chain: immutable terms + cancel state
  id                  uuid PRIMARY KEY,
  key                 text NOT NULL UNIQUE CHECK (key ~ '^obligation:(WITHDRAWAL|DEPOSIT_RETURN|ANCHOR|RESERVE_TRANSFER):'),
  kind                text NOT NULL CHECK (kind IN ('WITHDRAWAL','DEPOSIT_RETURN','ANCHOR','RESERVE_TRANSFER')),
  sender              tyap_address NOT NULL REFERENCES reserve_address(address),
  op                  text NOT NULL CHECK (op IN ('TRANSFER','BURN')),
  recipient           tyap_address,
  amount              yip NOT NULL CHECK (amount >= 1),      -- transfer amount (net) or burn amount
  max_fee             yip NOT NULL CHECK (max_fee >= 1),     -- the gateway never signs a higher fee
  -- the transaction memo: EMPTY for every YapBet-signed transfer (canonical formats §5.11: no reference, no PD on chain;
  -- obligations are matched by their stored attempt identifiers, never by memo); ≤ 128 bytes (revision 0005)
  memo                bytea NOT NULL CHECK (octet_length(memo) <= 128),
  withdrawal_id       uuid UNIQUE REFERENCES withdrawal(id),     -- a withdrawal has one obligation, ever
  deposit_id          uuid REFERENCES deposit(id),               -- one open return per deposit (partial unique below)
  anchor_id           uuid REFERENCES log_anchor(id),            -- one open anchor per period (partial unique below)
  -- RESERVE_TRANSFER only: why YAP moves between two reserve addresses (yapchain-first §5.3)
  transfer_purpose    text CHECK (transfer_purpose IN ('SWEEP_TO_COLD','TOP_UP_HOT','TOP_UP_ANCHOR','KEY_MIGRATION')),
  signed_offline      boolean NOT NULL DEFAULT false,         -- cold key: bytes signed offline, imported by the gateway
  created_by_user_id  uuid REFERENCES app_user(id),          -- staff, for returns and reserve transfers
  created_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
  -- cancellation (state machines §11.3): set by yapbet_app under this row's lock; the gateway checks it under the
  -- same lock before allocating a nonce and before signing (obligation_signing_guard) and before each broadcast
  cancel_state        obligation_cancel_state NOT NULL DEFAULT 'NONE',
  cancel_reason       text CHECK (cancel_reason IN ('MEMBER_CANCELLED','STAFF_REJECTED','ADDRESS_REVOKED','FEE_INCREASED',
                                                    'STAFF_CANCELLED')),
  cancel_requested_at timestamptz,
  cancelled_at        timestamptz,
  cancel_actor_user_id uuid REFERENCES app_user(id),         -- the member (own withdrawal) or the staff member
  UNIQUE (id, sender),
  CHECK ((cancel_state = 'NONE') = (cancel_requested_at IS NULL AND cancel_reason IS NULL)),
  CHECK ((cancel_state = 'CANCELLED') = (cancelled_at IS NOT NULL)),
  CHECK ((kind = 'RESERVE_TRANSFER') = (transfer_purpose IS NOT NULL)),
  CHECK ((op = 'BURN') = (recipient IS NULL)),
  CHECK ((op = 'BURN') = (kind = 'ANCHOR')),
  CHECK ((kind = 'WITHDRAWAL') = (withdrawal_id IS NOT NULL)),
  CHECK ((kind = 'DEPOSIT_RETURN') = (deposit_id IS NOT NULL)),
  CHECK ((kind = 'ANCHOR') = (anchor_id IS NOT NULL)),
  CHECK (kind NOT IN ('DEPOSIT_RETURN','RESERVE_TRANSFER') OR created_by_user_id IS NOT NULL)
);
CREATE FUNCTION chain_obligation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  w withdrawal%ROWTYPE; d deposit%ROWTYPE; tx chain_tx%ROWTYPE; to_reserve boolean;
  s_role text; r_role text; s_retired boolean; roles_ok boolean;
BEGIN
  to_reserve := EXISTS (SELECT 1 FROM reserve_address WHERE address = NEW.recipient);
  IF (NEW.kind = 'RESERVE_TRANSFER') <> to_reserve THEN
    RAISE EXCEPTION 'obligation %: only RESERVE_TRANSFER may pay a reserve address', NEW.key USING ERRCODE = 'check_violation';
  END IF;
  SELECT role, retired_at IS NOT NULL INTO s_role, s_retired FROM reserve_address WHERE address = NEW.sender;
  SELECT role INTO r_role FROM reserve_address WHERE address = NEW.recipient;
  IF NEW.signed_offline <> (s_role = 'COLD') THEN
    RAISE EXCEPTION 'obligation %: cold-sender transfers, and only they, are signed offline', NEW.key USING ERRCODE = 'check_violation';
  END IF;
  roles_ok := CASE NEW.transfer_purpose
       WHEN 'SWEEP_TO_COLD' THEN s_role = 'HOT' AND r_role = 'COLD'
       WHEN 'TOP_UP_HOT'    THEN s_role = 'COLD' AND r_role = 'HOT'
       WHEN 'TOP_UP_ANCHOR' THEN s_role = 'HOT' AND r_role = 'ANCHOR'
       WHEN 'KEY_MIGRATION' THEN s_retired AND s_role = r_role
       ELSE (NEW.kind = 'ANCHOR' AND s_role = 'ANCHOR') OR (NEW.kind IN ('WITHDRAWAL','DEPOSIT_RETURN') AND s_role = 'HOT') END;
  IF roles_ok IS NOT TRUE THEN
    RAISE EXCEPTION 'obligation %: sender/recipient roles do not fit %', NEW.key, coalesce(NEW.transfer_purpose, NEW.kind)
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.kind = 'WITHDRAWAL' THEN
    SELECT * INTO w FROM withdrawal WHERE id = NEW.withdrawal_id;
    IF w.status <> 'APPROVED' OR NEW.amount <> w.net OR NEW.recipient <> w.address OR NEW.max_fee <> w.fee_reserved THEN
      RAISE EXCEPTION 'obligation % does not match approved withdrawal %', NEW.key, w.id USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NEW.kind = 'DEPOSIT_RETURN' THEN
    SELECT * INTO d FROM deposit WHERE id = NEW.deposit_id;
    SELECT * INTO tx FROM chain_tx WHERE yap_tx_id = d.yap_tx_id;
    IF d.status <> 'SUSPENSE' OR NEW.recipient <> tx.sender OR NEW.amount + NEW.max_fee <> tx.amount THEN
      RAISE EXCEPTION 'obligation % does not match suspense deposit %', NEW.key, d.id USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_obligation_guard BEFORE INSERT ON chain_obligation
  FOR EACH ROW EXECUTE FUNCTION chain_obligation_guard();
CREATE UNIQUE INDEX chain_obligation_return_open_uq ON chain_obligation (deposit_id)
  WHERE deposit_id IS NOT NULL AND cancel_state <> 'CANCELLED';
CREATE UNIQUE INDEX chain_obligation_anchor_open_uq ON chain_obligation (anchor_id)
  WHERE anchor_id IS NOT NULL AND cancel_state <> 'CANCELLED';
CREATE TRIGGER chain_obligation_immutable BEFORE UPDATE ON chain_obligation
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','key','kind','sender','op','recipient','amount','max_fee','memo',
    'withdrawal_id','deposit_id','anchor_id','transfer_purpose','signed_offline','created_by_user_id','created_at');

CREATE TABLE chain_intent (                       -- one per obligation; (sender, nonce) bound once (A7, M0.3 §6.3)
  id              uuid PRIMARY KEY,
  obligation_id   uuid NOT NULL UNIQUE,
  sender          tyap_address NOT NULL,
  nonce           bigint NOT NULL CHECK (nonce >= 0),
  status          intent_status NOT NULL DEFAULT 'PLANNED',
  final_yap_tx_id     sha256 UNIQUE REFERENCES chain_tx(yap_tx_id),
  halted_reason   text CHECK (length(halted_reason) BETWEEN 1 AND 2000),
  created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
  updated_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (obligation_id, sender) REFERENCES chain_obligation(id, sender),
  CHECK ((status = 'FINAL') = (final_yap_tx_id IS NOT NULL)),
  CHECK ((status = 'HALTED') = (halted_reason IS NOT NULL))
);
CREATE INDEX chain_intent_open_idx ON chain_intent (sender, nonce) WHERE status NOT IN ('FINAL','HALTED','CANCELLED');
-- one live intent per (sender, nonce); the nonce of a CANCELLED intent (obligation cancelled after every attempt was
-- proven not executed, so it can never be consumed by those bytes) is re-bound to the next obligation of the sender
CREATE UNIQUE INDEX chain_intent_nonce_uq ON chain_intent (sender, nonce) WHERE status <> 'CANCELLED';

-- What the chain may still do with an obligation (derived; README obligation_exec_state). NEVER_SIGNED: no signed
-- bytes exist; SIGNED: at least one attempt may still execute; PROVEN_NOT_EXECUTED: every attempt carries a
-- non-execution proof (intent NOT_EXECUTED); EXECUTED: intent FINAL; HALTED: a foreign transaction used the nonce.
CREATE FUNCTION obligation_exec_state_of(p_obligation uuid) RETURNS obligation_exec_state
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = yapbet AS $$
BEGIN
  RETURN (SELECT CASE WHEN i.id IS NULL OR NOT EXISTS (SELECT 1 FROM chain_intent_attempt x WHERE x.intent_id = i.id) THEN 'NEVER_SIGNED'
              WHEN i.status = 'FINAL'        THEN 'EXECUTED'
              WHEN i.status = 'HALTED'       THEN 'HALTED'
              WHEN i.status IN ('NOT_EXECUTED','CANCELLED') THEN 'PROVEN_NOT_EXECUTED'
              ELSE 'SIGNED' END::obligation_exec_state
    FROM (SELECT p_obligation AS oid) o LEFT JOIN chain_intent i ON i.obligation_id = o.oid);
END $$;

-- The gateway's lock of record on an obligation (it has no UPDATE right on chain_obligation, so it cannot use
-- SELECT ... FOR UPDATE directly). Held while allocating the nonce and signing, and while checking before a broadcast.
CREATE FUNCTION gateway_lock_obligation(p_obligation uuid) RETURNS SETOF chain_obligation
LANGUAGE sql SECURITY DEFINER SET search_path = yapbet AS $$
  SELECT * FROM chain_obligation WHERE id = p_obligation FOR UPDATE;
$$;

-- Called by the intent and attempt insert triggers: takes the obligation lock and refuses new signed bytes for a
-- cancelled (or cancel-requested) obligation, and anything but protective reserve transfers while withdrawals are
-- frozen. Restore tooling re-importing journal entries (bytes that already exist) bypasses both checks with
-- SET yapbet.journal_reimport = 'on' as the owner (accounting §9.6).
CREATE FUNCTION obligation_signing_guard(p_obligation uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
DECLARE
  ob chain_obligation%ROWTYPE;
BEGIN
  SELECT * INTO ob FROM chain_obligation WHERE id = p_obligation FOR UPDATE;
  IF current_setting('yapbet.journal_reimport', true) = 'on' AND pg_has_role(session_user, 'yapbet_owner', 'MEMBER') THEN
    RETURN;
  END IF;
  IF ob.cancel_state <> 'NONE' THEN
    RAISE EXCEPTION 'obligation % is %: no nonce, no signature', ob.key, ob.cancel_state USING ERRCODE = 'check_violation';
  END IF;
  IF EXISTS (SELECT 1 FROM system_flag WHERE name = 'withdrawals_frozen' AND active)
     AND NOT (ob.kind = 'RESERVE_TRANSFER' AND ob.transfer_purpose IN ('SWEEP_TO_COLD','KEY_MIGRATION')) THEN
    RAISE EXCEPTION 'obligation %: signing is frozen (withdrawals_frozen)', ob.key USING ERRCODE = 'check_violation';
  END IF;
END $$;

-- Cancellation of an obligation (state machines §11.3, ACC-23). CANCELLED (funds or the suspense deposit released)
-- only when no signed transaction capable of execution exists: NEVER_SIGNED or PROVEN_NOT_EXECUTED. With a signed,
-- unproven attempt only CANCEL_REQUESTED is possible (stop broadcasting, wait for the proof or the execution).
-- An executed obligation cannot be cancelled. The row lock taken by this UPDATE is the lock the gateway's
-- obligation_signing_guard() takes, so a cancel and a new signature are serialised.
CREATE FUNCTION chain_obligation_cancel_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  es text;
BEGIN
  IF NEW.cancel_state IS NOT DISTINCT FROM OLD.cancel_state THEN
    IF NEW.cancel_reason IS DISTINCT FROM OLD.cancel_reason OR NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at
       OR NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at OR NEW.cancel_actor_user_id IS DISTINCT FROM OLD.cancel_actor_user_id THEN
      RAISE EXCEPTION 'obligation %: cancellation fields change only with the cancel state', OLD.key USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NOT (OLD.cancel_state, NEW.cancel_state) IN (('NONE','CANCEL_REQUESTED'), ('NONE','CANCELLED'), ('CANCEL_REQUESTED','CANCELLED')) THEN
    RAISE EXCEPTION 'illegal obligation cancel transition % -> %', OLD.cancel_state, NEW.cancel_state USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.cancel_state = 'CANCEL_REQUESTED' AND (NEW.cancel_reason IS DISTINCT FROM OLD.cancel_reason
       OR NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at) THEN
    RAISE EXCEPTION 'obligation %: the cancellation request is recorded once', OLD.key USING ERRCODE = 'check_violation';
  END IF;
  es := obligation_exec_state_of(OLD.id);
  IF NEW.cancel_state = 'CANCELLED' AND es NOT IN ('NEVER_SIGNED','PROVEN_NOT_EXECUTED') THEN
    RAISE EXCEPTION 'obligation % is %: no release from an ambiguous obligation (ACC-23)', OLD.key, es
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.cancel_state = 'CANCEL_REQUESTED' AND es NOT IN ('SIGNED','HALTED') THEN
    RAISE EXCEPTION 'obligation % is %: cancel directly (nothing to prove) or not at all (executed)', OLD.key, es
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_obligation_cancel BEFORE UPDATE ON chain_obligation
  FOR EACH ROW EXECUTE FUNCTION chain_obligation_cancel_guard();

CREATE TABLE chain_intent_attempt (               -- fact (+ set-once proof): one signature of the intent, same nonce
  id                   uuid PRIMARY KEY,
  intent_id            uuid NOT NULL REFERENCES chain_intent(id),
  attempt_no           smallint NOT NULL CHECK (attempt_no >= 1),
  -- both identifiers, derived by YapBet from the stored bytes (R-1, R-2) and checked here against the bytes
  yap_tx_id            sha256 NOT NULL UNIQUE,              -- H_tag("YAP/txid/v1", signed_bytes)
  cometbft_tx_hash     sha256 NOT NULL UNIQUE,              -- SHA-256(signed_bytes)
  signed_bytes         bytea NOT NULL CHECK (octet_length(signed_bytes) BETWEEN 64 AND 4096),  -- persisted BEFORE broadcast
  chain_id             text NOT NULL,
  fee                  yip NOT NULL CHECK (fee >= 1),
  expires_at_ms        bigint NOT NULL CHECK (expires_at_ms > 0),
  signed_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  -- fields decoded from signed_bytes by the read-only verification decoder (R-3, R-5) BEFORE the row is written; the
  -- insert trigger compares them with the obligation and the intent. A mismatch means the attempt is never written,
  -- journaled or broadcast (the signing transaction rolls back, the bytes are destroyed, the sender's signing halts).
  tx_sender            tyap_address NOT NULL,
  tx_nonce             bigint NOT NULL CHECK (tx_nonce >= 0),
  tx_op                text NOT NULL CHECK (tx_op IN ('TRANSFER','BURN')),
  tx_recipient         tyap_address,
  tx_amount            yip NOT NULL,
  tx_memo              bytea NOT NULL,
  verified_at          timestamptz NOT NULL,                -- verification of the decoded bytes, before any broadcast
  -- non-execution proof (protocol rule): final block with time > expires_at_ms and trusted nonce(sender) <= intent.nonce
  proof_height         bigint CHECK (proof_height >= 1),
  proof_block_time_ms  bigint,
  proof_nonce          bigint CHECK (proof_nonce >= 0),
  proven_at            timestamptz,
  UNIQUE (intent_id, attempt_no),
  CHECK ((proof_height IS NULL) = (proof_block_time_ms IS NULL) AND (proof_height IS NULL) = (proof_nonce IS NULL)
         AND (proof_height IS NULL) = (proven_at IS NULL)),
  CHECK (proof_block_time_ms IS NULL OR proof_block_time_ms > expires_at_ms),
  CHECK (cometbft_tx_hash = pg_catalog.sha256(signed_bytes)),
  CHECK (yap_tx_id = pg_catalog.sha256('\x0b'::bytea || convert_to('YAP/txid/v1', 'UTF8') || signed_bytes))
);
COMMENT ON COLUMN chain_intent_attempt.signed_bytes IS 'Not readable by yapbet_app or yapbet_readonly (column grants; database-design.md §5)';

CREATE FUNCTION chain_attempt_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  it chain_intent%ROWTYPE; ob chain_obligation%ROWTYPE; last_no int; unproven int;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'attempts are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT * INTO it FROM chain_intent WHERE id = NEW.intent_id;
  IF TG_OP = 'INSERT' THEN
    PERFORM obligation_signing_guard(it.obligation_id);     -- obligation lock; not cancelled; not frozen
    SELECT * INTO ob FROM chain_obligation WHERE id = it.obligation_id;
    SELECT coalesce(max(attempt_no), 0), count(*) FILTER (WHERE proof_height IS NULL)
      INTO last_no, unproven FROM chain_intent_attempt WHERE intent_id = NEW.intent_id;
    IF it.status NOT IN ('PLANNED','NOT_EXECUTED') OR unproven > 0 OR NEW.attempt_no <> last_no + 1 THEN
      RAISE EXCEPTION 'intent %: a new signature requires every earlier attempt proven not executed', it.id
        USING ERRCODE = 'check_violation';
    END IF;
    -- gateway fee limits (R-3): exactly min_fee, or min_fee + account_creation_fee for a transfer that may create
    -- its recipient; never above the obligation's max_fee or the configured ceiling
    IF NEW.fee > ob.max_fee OR NEW.chain_id <> (SELECT chain_id FROM chain_network)
       OR NEW.fee > (SELECT gateway_fee_ceiling FROM chain_network)
       OR NOT (NEW.fee = (SELECT min_fee FROM chain_network)
               OR (ob.op = 'TRANSFER' AND NEW.fee = (SELECT min_fee + account_creation_fee FROM chain_network))) THEN
      RAISE EXCEPTION 'attempt %: fee % outside the gateway limits or another network', NEW.id, NEW.fee USING ERRCODE = 'check_violation';
    END IF;
    -- the decoded signed transaction must be exactly the obligation (R-3)
    IF NEW.tx_sender <> it.sender OR NEW.tx_nonce <> it.nonce OR NEW.tx_op <> ob.op
       OR NEW.tx_recipient IS DISTINCT FROM ob.recipient OR NEW.tx_amount <> ob.amount OR NEW.tx_memo <> ob.memo THEN
      RAISE EXCEPTION 'attempt %: decoded transaction differs from obligation %', NEW.id, ob.key USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  -- UPDATE: only the proof, once
  IF OLD.proof_height IS NOT NULL
     OR (to_jsonb(NEW) - ARRAY['proof_height','proof_block_time_ms','proof_nonce','proven_at'])
        IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['proof_height','proof_block_time_ms','proof_nonce','proven_at']) THEN
    RAISE EXCEPTION 'attempt %: only the non-execution proof may be recorded, once', OLD.id USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.proof_nonce > it.nonce THEN
    RAISE EXCEPTION 'attempt %: nonce(sender) = % > % proves nothing (foreign or own execution)', OLD.id, NEW.proof_nonce, it.nonce
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_attempt_guard BEFORE INSERT OR UPDATE OR DELETE ON chain_intent_attempt
  FOR EACH ROW EXECUTE FUNCTION chain_attempt_guard();
CREATE TRIGGER chain_intent_attempt_no_truncate BEFORE TRUNCATE ON chain_intent_attempt
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();

CREATE FUNCTION chain_intent_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  tx chain_tx%ROWTYPE; unproven int; attempts int;
BEGIN
  IF TG_OP = 'INSERT' THEN
    PERFORM obligation_signing_guard(NEW.obligation_id);    -- nonce allocation under the obligation lock
    IF NEW.status <> 'PLANNED' THEN
      RAISE EXCEPTION 'intents start PLANNED' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.nonce < (SELECT nonce_baseline FROM reserve_address WHERE address = NEW.sender) THEN
      RAISE EXCEPTION 'nonce % below the baseline of %', NEW.nonce, NEW.sender USING ERRCODE = 'check_violation';
    END IF;
    -- no gaps: either the allocator's next nonce, or the nonce of a CANCELLED intent being re-bound
    IF NEW.nonce > (SELECT next_nonce FROM reserve_address WHERE address = NEW.sender)
       OR (NEW.nonce < (SELECT next_nonce FROM reserve_address WHERE address = NEW.sender)
           AND NOT EXISTS (SELECT 1 FROM chain_intent c WHERE c.sender = NEW.sender AND c.nonce = NEW.nonce AND c.status = 'CANCELLED')) THEN
      RAISE EXCEPTION 'nonce % of % is neither the next nonce nor the nonce of a cancelled intent', NEW.nonce, NEW.sender
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'intents are never deleted' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.obligation_id <> OLD.obligation_id OR NEW.sender <> OLD.sender OR NEW.nonce <> OLD.nonce
     OR NEW.created_at <> OLD.created_at THEN
    RAISE EXCEPTION 'intent %: obligation, sender and nonce are bound once', OLD.id USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status IN ('FINAL','HALTED','CANCELLED') AND to_jsonb(NEW) - 'updated_at' IS DISTINCT FROM to_jsonb(OLD) - 'updated_at' THEN
    RAISE EXCEPTION 'intent % is terminal (%)', OLD.id, OLD.status USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT ((OLD.status, NEW.status) IN (
       ('PLANNED','SIGNED'), ('SIGNED','BROADCAST'), ('SIGNED','FINAL'), ('BROADCAST','FINAL'), ('BROADCAST','UNKNOWN'),
       ('UNKNOWN','BROADCAST'), ('UNKNOWN','FINAL'), ('SIGNED','NOT_EXECUTED'), ('BROADCAST','NOT_EXECUTED'),
       ('UNKNOWN','NOT_EXECUTED'),
       ('NOT_EXECUTED','SIGNED'), ('NOT_EXECUTED','CANCELLED'))
       OR NEW.status = 'HALTED') THEN
    RAISE EXCEPTION 'illegal intent transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status = 'CANCELLED' AND OLD.status <> 'CANCELLED'
     AND (SELECT cancel_state FROM chain_obligation WHERE id = OLD.obligation_id) <> 'CANCELLED' THEN
    RAISE EXCEPTION 'intent %: CANCELLED only after its obligation is CANCELLED', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  SELECT count(*), count(*) FILTER (WHERE proof_height IS NULL) INTO attempts, unproven
    FROM chain_intent_attempt WHERE intent_id = OLD.id;
  IF NEW.status = 'SIGNED' AND NEW.status IS DISTINCT FROM OLD.status AND unproven <> 1 THEN
    RAISE EXCEPTION 'intent %: SIGNED needs exactly one unproven attempt', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status = 'NOT_EXECUTED' AND NEW.status IS DISTINCT FROM OLD.status AND (unproven <> 0 OR attempts = 0) THEN
    RAISE EXCEPTION 'intent %: NOT_EXECUTED needs a proof for every attempt', OLD.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.status = 'FINAL' AND OLD.status <> 'FINAL' THEN
    SELECT * INTO tx FROM chain_tx WHERE yap_tx_id = NEW.final_yap_tx_id;
    IF tx.sender <> NEW.sender OR tx.nonce <> NEW.nonce
       OR NOT EXISTS (SELECT 1 FROM chain_intent_attempt WHERE intent_id = OLD.id AND yap_tx_id = NEW.final_yap_tx_id) THEN
      RAISE EXCEPTION 'intent %: final tx is not one of its own attempts at (sender, nonce)', OLD.id USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_intent_guard BEFORE INSERT OR UPDATE OR DELETE ON chain_intent
  FOR EACH ROW EXECUTE FUNCTION chain_intent_guard();
-- No nonce hole: an intent (a bound nonce) is committed only together with its first signed attempt, so a
-- cancellation can never leave an allocated but unsigned nonce that would block every later transaction of the
-- sender (state machines §11.3, gateway order).
CREATE FUNCTION chain_intent_has_attempt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM chain_intent_attempt WHERE intent_id = NEW.id) THEN
    RAISE EXCEPTION 'intent % (nonce %) committed without a signed attempt (nonce hole)', NEW.id, NEW.nonce
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER chain_intent_has_attempt AFTER INSERT ON chain_intent
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION chain_intent_has_attempt();

-- ----------------------------------------------------------------------------------------------------------
-- 11. Ledger and settlement (accounting-invariants.md). One asset (YAP), global member balances.
-- ----------------------------------------------------------------------------------------------------------
-- 0012: the deployment mode (docs/spec/standalone-contract.md §1, decisions D120, D121). One persistent record, written
-- once by the owner (yapbet-admin init-mode or the revision 0012 backfill) and never changed; configuration only asserts it.
-- The seal (posting_check, the chain-identity guards) reads the transaction-visible latest row and fails closed without one.
CREATE TABLE deployment_mode_event (               -- fact (ledger: never updated, never deleted)
  seq                smallint PRIMARY KEY CHECK (seq = 1),      -- 0012 allows exactly one INIT row (migration seam: relaxed later)
  kind               text NOT NULL CHECK (kind = 'INIT'),
  mode               text NOT NULL CHECK (mode IN ('STANDALONE','YAPCHAIN_BACKED')),
  operator_id        text NOT NULL CHECK (length(operator_id) BETWEEN 1 AND 200),
  economy_id         uuid NOT NULL,
  issuance_cap       yip,                                        -- STANDALONE: lifetime cap in yip (> 0); BACKED: NULL
  provenance         text NOT NULL CHECK (provenance IN ('ADMIN_INIT','REVISION_0012_BACKFILL')),
  provenance_detail  jsonb NOT NULL,
  created_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK ((mode = 'STANDALONE') = (issuance_cap IS NOT NULL AND issuance_cap > 0)),
  CHECK (provenance <> 'REVISION_0012_BACKFILL' OR mode = 'YAPCHAIN_BACKED')
);
CREATE FUNCTION deployment_mode() RETURNS text LANGUAGE sql STABLE AS $$
  SELECT mode FROM deployment_mode_event ORDER BY seq DESC LIMIT 1
$$;
-- A mode can be stamped (ADMIN_INIT) only on a zero ledger: no posting, no entry, every balance 0, no chain rows. A
-- STANDALONE mode also needs a database without any chain-kind account (even at balance 0: a pre-0012 bootstrap-ledger
-- leaves CHAIN_RESERVE, NETWORK_FEES and SUSPENSE_DEPOSIT behind, and SA-1 would then freeze the deployment for good).
CREATE FUNCTION deployment_mode_event_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.provenance = 'ADMIN_INIT' AND (
       EXISTS (SELECT 1 FROM posting) OR EXISTS (SELECT 1 FROM entry)
       OR EXISTS (SELECT 1 FROM ledger_account WHERE balance <> 0)
       OR EXISTS (SELECT 1 FROM chain_network) OR EXISTS (SELECT 1 FROM reserve_address)
       OR EXISTS (SELECT 1 FROM chain_tx) OR EXISTS (SELECT 1 FROM deposit) OR EXISTS (SELECT 1 FROM withdrawal)
       OR EXISTS (SELECT 1 FROM chain_obligation) OR EXISTS (SELECT 1 FROM chain_intent)
       OR EXISTS (SELECT 1 FROM chain_intent_attempt)) THEN
    RAISE EXCEPTION 'a deployment mode can be initialised only on a zero ledger without chain rows'
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.provenance = 'ADMIN_INIT' AND NEW.mode = 'STANDALONE'
     AND EXISTS (SELECT 1 FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES','SUSPENSE_DEPOSIT')) THEN
    RAISE EXCEPTION 'a STANDALONE deployment cannot be initialised on a database that has chain-kind accounts'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER deployment_mode_event_zero_ledger BEFORE INSERT ON deployment_mode_event
  FOR EACH ROW EXECUTE FUNCTION deployment_mode_event_guard();
-- The chain identity (network and reserve addresses) can be registered only in a YAPCHAIN_BACKED deployment.
CREATE FUNCTION chain_identity_mode_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF deployment_mode() IS DISTINCT FROM 'YAPCHAIN_BACKED' THEN
    RAISE EXCEPTION 'the chain identity (%) can be registered only in a YAPCHAIN_BACKED deployment', TG_TABLE_NAME
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER chain_network_mode_seal BEFORE INSERT ON chain_network
  FOR EACH ROW EXECUTE FUNCTION chain_identity_mode_guard();
CREATE TRIGGER reserve_address_mode_seal BEFORE INSERT ON reserve_address
  FOR EACH ROW EXECUTE FUNCTION chain_identity_mode_guard();

CREATE TABLE ledger_account (
  id             uuid PRIMARY KEY,
  kind           account_kind NOT NULL,
  asset          asset NOT NULL DEFAULT 'YAP',
  user_id        uuid REFERENCES app_user(id),            -- MEMBER: one per user, across all communities (REQ-C4)
  community_id   uuid REFERENCES community(id),           -- escrow accounts: community attribution
  market_id      uuid,
  challenge_id   uuid,
  withdrawal_id  uuid REFERENCES withdrawal(id),          -- PENDING_WITHDRAWAL: one per withdrawal
  balance        bigint NOT NULL DEFAULT 0,               -- cache maintained only by entry_apply(); ACC-9
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, challenge_id) REFERENCES challenge(community_id, id),
  CHECK (kind IN ('CHAIN_RESERVE','ISSUANCE') OR balance >= 0),                      -- ACC-4 (0012: ISSUANCE is the Standalone contra account)
  CHECK (kind NOT IN ('CHAIN_RESERVE','ISSUANCE') OR balance <= 0),
  CHECK ((kind = 'MEMBER')             = (user_id IS NOT NULL)),
  CHECK ((kind = 'MARKET_ESCROW')      = (market_id IS NOT NULL)),
  CHECK ((kind = 'CHALLENGE_ESCROW')   = (challenge_id IS NOT NULL)),
  CHECK ((kind = 'PENDING_WITHDRAWAL') = (withdrawal_id IS NOT NULL)),
  CHECK ((kind IN ('MARKET_ESCROW','CHALLENGE_ESCROW')) = (community_id IS NOT NULL))
);
CREATE UNIQUE INDEX ledger_account_member_uq     ON ledger_account (user_id) WHERE kind = 'MEMBER';
CREATE UNIQUE INDEX ledger_account_market_uq     ON ledger_account (market_id) WHERE kind = 'MARKET_ESCROW';
CREATE UNIQUE INDEX ledger_account_challenge_uq  ON ledger_account (challenge_id) WHERE kind = 'CHALLENGE_ESCROW';
CREATE UNIQUE INDEX ledger_account_withdrawal_uq ON ledger_account (withdrawal_id) WHERE kind = 'PENDING_WITHDRAWAL';
CREATE UNIQUE INDEX ledger_account_singleton_uq  ON ledger_account (kind)
  WHERE kind IN ('SUSPENSE_DEPOSIT','OPERATOR_EQUITY','GRANT_BUDGET','UNCLAIMED','OPERATOR_FEES','NETWORK_FEES','CHAIN_RESERVE','ISSUANCE');

CREATE FUNCTION ledger_account_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.balance <> 0 THEN
      RAISE EXCEPTION 'ledger accounts start at balance 0' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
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

CREATE TABLE correction (                          -- fact: operator correction (accounting-invariants §8); credit only
  id                   uuid PRIMARY KEY,
  user_id              uuid NOT NULL REFERENCES app_user(id),
  amount               yip NOT NULL CHECK (amount >= 1),
  reason               text NOT NULL CHECK (length(reason) BETWEEN 20 AND 4000),
  incident_ref         text NOT NULL CHECK (length(incident_ref) BETWEEN 1 AND 200),
  community_id         uuid REFERENCES community(id),         -- the item concerned, if any (attribution only)
  market_id            uuid REFERENCES market(id),
  challenge_id         uuid REFERENCES challenge(id),
  created_by_user_id   uuid NOT NULL REFERENCES app_user(id),   -- staff OPERATOR
  approved_by_user_id  uuid REFERENCES app_user(id),            -- second operator (decision, optional)
  t                    timestamptz NOT NULL,
  CHECK (approved_by_user_id IS NULL OR approved_by_user_id <> created_by_user_id),
  CHECK ((market_id IS NULL AND challenge_id IS NULL) OR community_id IS NOT NULL)
);

-- 0007: a correction and its CORRECTION posting need an active OPERATOR staff grant of the creator and of the
-- approving operator (accounting-invariants.md §8, SEC-ST5) in the database, not only in ledger/corrections.py
CREATE FUNCTION correction_operator_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  creator  uuid;
  approver uuid;
BEGIN
  IF TG_TABLE_NAME = 'correction' THEN
    creator := NEW.created_by_user_id;
    approver := NEW.approved_by_user_id;
  ELSE
    SELECT c.created_by_user_id, c.approved_by_user_id INTO creator, approver
      FROM yapbet.correction c WHERE c.id = NEW.correction_id;
  END IF;
  IF creator IS NULL
     OR NOT EXISTS (SELECT 1 FROM yapbet.staff_grant g
                     WHERE g.user_id = creator AND g.role = 'OPERATOR' AND g.revoked_at IS NULL)
     OR (approver IS NOT NULL AND NOT EXISTS (SELECT 1 FROM yapbet.staff_grant g
                     WHERE g.user_id = approver AND g.role = 'OPERATOR' AND g.revoked_at IS NULL)) THEN
    RAISE EXCEPTION 'a correction needs an active OPERATOR staff grant of its creator and approver'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER correction_operator_only BEFORE INSERT ON correction
  FOR EACH ROW EXECUTE FUNCTION correction_operator_check();

CREATE TABLE posting (                             -- fact
  id               uuid PRIMARY KEY,
  kind             posting_kind NOT NULL,
  idempotency_key  text NOT NULL UNIQUE,             -- state machines §9.2, accounting §4.3
  asset            asset NOT NULL DEFAULT 'YAP',
  t                timestamptz NOT NULL,
  community_id     uuid REFERENCES community(id),    -- community attribution of escrow postings (accounting §3.4)
  market_id        uuid,
  challenge_id     uuid,
  prediction_id    uuid UNIQUE REFERENCES prediction(id),
  correction_id    uuid UNIQUE REFERENCES correction(id),
  user_id          uuid REFERENCES app_user(id),      -- the member concerned (all single-member kinds)
  deposit_id       uuid REFERENCES deposit(id),
  withdrawal_id    uuid REFERENCES withdrawal(id),
  grant_id         uuid UNIQUE REFERENCES welcome_grant(id),
  obligation_id    uuid UNIQUE REFERENCES chain_obligation(id),   -- one fulfilment per obligation
  yap_tx_id      sha256 UNIQUE REFERENCES chain_tx(yap_tx_id),      -- one posting per executed reserve transaction
  actor_user_id    uuid REFERENCES app_user(id),      -- staff, for OPERATOR_TRANSFER, RESERVE_LOSS and ISSUANCE_FUNDING
  reason           text CHECK (length(reason) BETWEEN 20 AND 2000),
  created_txid     xid8 NOT NULL DEFAULT pg_current_xact_id(),
  FOREIGN KEY (community_id, market_id) REFERENCES market(community_id, id),
  FOREIGN KEY (community_id, challenge_id) REFERENCES challenge(community_id, id),
  CHECK ((community_id IS NOT NULL) = (market_id IS NOT NULL OR challenge_id IS NOT NULL)),
  CHECK (market_id IS NULL OR challenge_id IS NULL),
  CHECK ((correction_id IS NOT NULL) = (kind = 'CORRECTION')),
  CHECK ((prediction_id IS NOT NULL) = (kind = 'STAKE')),
  CHECK ((grant_id IS NOT NULL) = (kind = 'GRANT')),
  CHECK ((kind IN ('STAKE')) <= (market_id IS NOT NULL)),
  CHECK ((kind IN ('CHALLENGE_LOCK','CHALLENGE_ACCEPT','CHALLENGE_RELEASE')) <= (challenge_id IS NOT NULL)),
  CHECK ((kind IN ('STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT','CHALLENGE_RELEASE','SETTLEMENT','REFUND')) = (community_id IS NOT NULL)),
  CHECK ((kind IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','DEPOSIT_RETURN','GRANT_BUDGET_FUNDING','OPERATOR_FUNDING')) = (deposit_id IS NOT NULL)),
  CHECK ((kind IN ('WITHDRAWAL_REQUEST','WITHDRAWAL_FINAL','WITHDRAWAL_REJECT','FEE_WAIVER')) = (withdrawal_id IS NOT NULL)),
  CHECK ((kind IN ('DEPOSIT_RETURN','WITHDRAWAL_FINAL','ANCHOR_FEE','RESERVE_TRANSFER_FEE')) = (obligation_id IS NOT NULL)),
  -- every posting that moves YAP across the reserve boundary names the executed chain transaction (ACC-15)
  CHECK ((kind IN ('DEPOSIT_SUSPENSE','DEPOSIT_RETURN','GRANT_BUDGET_FUNDING','OPERATOR_FUNDING','WITHDRAWAL_FINAL',
                   'ANCHOR_FEE','RESERVE_TRANSFER_FEE','RESERVE_LOSS')) <= (yap_tx_id IS NOT NULL)),
  CHECK (yap_tx_id IS NULL OR kind IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','DEPOSIT_RETURN','GRANT_BUDGET_FUNDING',
                   'OPERATOR_FUNDING','WITHDRAWAL_FINAL','ANCHOR_FEE','RESERVE_TRANSFER_FEE','RESERVE_LOSS')),
  CHECK ((kind IN ('DEPOSIT_CREDIT','GRANT','STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT','CHALLENGE_RELEASE',
                   'WITHDRAWAL_REQUEST','WITHDRAWAL_FINAL','WITHDRAWAL_REJECT','FEE_WAIVER','CORRECTION','UNCLAIMED_SWEEP',
                   'UNCLAIMED_CLAIM')) = (user_id IS NOT NULL)),
  CHECK ((kind IN ('OPERATOR_TRANSFER','RESERVE_LOSS','UNCLAIMED_CLAIM','ISSUANCE_FUNDING')) = (actor_user_id IS NOT NULL AND reason IS NOT NULL))
);
CREATE TRIGGER posting_correction_operator_only BEFORE INSERT ON posting   -- 0007 (see correction_operator_check)
  FOR EACH ROW WHEN (NEW.kind = 'CORRECTION') EXECUTE FUNCTION correction_operator_check();
CREATE INDEX posting_market_idx ON posting (market_id) WHERE market_id IS NOT NULL;
CREATE INDEX posting_challenge_idx ON posting (challenge_id) WHERE challenge_id IS NOT NULL;
CREATE INDEX posting_user_idx ON posting (user_id, t) WHERE user_id IS NOT NULL;
-- at most one credit, one suspense arrival and one return per deposit; one request and one terminal per withdrawal
CREATE UNIQUE INDEX posting_deposit_credit_uq   ON posting (deposit_id) WHERE kind = 'DEPOSIT_CREDIT';
CREATE UNIQUE INDEX posting_deposit_suspense_uq ON posting (deposit_id) WHERE kind = 'DEPOSIT_SUSPENSE';
CREATE UNIQUE INDEX posting_deposit_return_uq   ON posting (deposit_id) WHERE kind = 'DEPOSIT_RETURN';
CREATE UNIQUE INDEX posting_deposit_funding_uq  ON posting (deposit_id) WHERE kind IN ('GRANT_BUDGET_FUNDING','OPERATOR_FUNDING');
CREATE UNIQUE INDEX posting_withdrawal_req_uq   ON posting (withdrawal_id) WHERE kind = 'WITHDRAWAL_REQUEST';
CREATE UNIQUE INDEX posting_withdrawal_end_uq   ON posting (withdrawal_id) WHERE kind IN ('WITHDRAWAL_FINAL','WITHDRAWAL_REJECT');
CREATE UNIQUE INDEX posting_withdrawal_waiver_uq ON posting (withdrawal_id) WHERE kind = 'FEE_WAIVER';
-- at most one terminal posting (SETTLEMENT or REFUND) per market and per challenge (ACC-7; revision 0005)
CREATE UNIQUE INDEX posting_market_settle_uq    ON posting (market_id) WHERE kind IN ('SETTLEMENT','REFUND');
CREATE UNIQUE INDEX posting_challenge_settle_uq ON posting (challenge_id) WHERE kind IN ('SETTLEMENT','REFUND');

CREATE TABLE entry (                               -- fact
  posting_id     uuid NOT NULL REFERENCES posting(id),
  account_id     uuid NOT NULL REFERENCES ledger_account(id),
  amount         bigint NOT NULL CHECK (amount <> 0),
  PRIMARY KEY (posting_id, account_id)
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

-- Apply an entry to the cached balance. Runs as owner; the CHECKs on ledger_account reject negatives (ACC-4).
CREATE FUNCTION entry_apply() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
BEGIN
  UPDATE ledger_account SET balance = balance + NEW.amount WHERE id = NEW.account_id;
  RETURN NULL;
END $$;
CREATE TRIGGER entry_apply AFTER INSERT ON entry
  FOR EACH ROW EXECUTE FUNCTION entry_apply();

-- Deferred check at commit (ACC-2, ACC-3, ACC-15…ACC-18): the posting balances, has the shape its kind requires,
-- touches only its own item/member/withdrawal, and every amount that crosses the reserve boundary equals the
-- executed chain transaction (written by yapbet_gateway, which yapbet_app cannot forge).
CREATE FUNCTION posting_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  p posting%ROWTYPE;
  n int; s numeric; foreign_n int; shape_ok boolean;
  mem_neg int; mem_pos int; mkt_neg int; mkt_pos int; ch_neg int; ch_pos int; pw_neg int; pw_pos int;
  sus_neg int; sus_pos int; oe_neg int; oe_pos int; gb_neg int; gb_pos int; of_neg int; of_pos int;
  nf_neg int; nf_pos int; cr_neg int; cr_pos int; un_neg int; un_pos int;
  a_mem bigint; a_pw bigint; a_sus bigint; a_cr bigint; a_nf bigint; a_op bigint;
  tx chain_tx%ROWTYPE; dtx chain_tx%ROWTYPE; d deposit%ROWTYPE; w withdrawal%ROWTYPE;
  ob chain_obligation%ROWTYPE; it chain_intent%ROWTYPE; g welcome_grant%ROWTYPE; cor correction%ROWTYPE;
  ok boolean := true; why text := '';
  dep_mode text; iss_total numeric; iss_cap bigint;
BEGIN
  SELECT * INTO p FROM posting WHERE id = NEW.id;
  -- 0012: the deployment mode seal (docs/spec/standalone-contract.md §1). No recorded mode, no posting (fail closed).
  dep_mode := deployment_mode();
  IF dep_mode IS NULL THEN
    RAISE EXCEPTION 'posting % (%) refused: no deployment mode is recorded', p.id, p.kind USING ERRCODE = 'check_violation';
  END IF;
  IF dep_mode = 'STANDALONE' AND (p.kind IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','DEPOSIT_RETURN','GRANT_BUDGET_FUNDING',
        'OPERATOR_FUNDING','WITHDRAWAL_REQUEST','WITHDRAWAL_FINAL','WITHDRAWAL_REJECT','FEE_WAIVER','ANCHOR_FEE',
        'RESERVE_TRANSFER_FEE','RESERVE_LOSS')
      OR p.yap_tx_id IS NOT NULL OR p.deposit_id IS NOT NULL OR p.withdrawal_id IS NOT NULL OR p.obligation_id IS NOT NULL) THEN
    RAISE EXCEPTION 'posting % (%) refused: chain postings do not exist in a STANDALONE deployment', p.id, p.kind
      USING ERRCODE = 'check_violation';
  END IF;
  IF dep_mode = 'YAPCHAIN_BACKED' AND p.kind = 'ISSUANCE_FUNDING' THEN
    RAISE EXCEPTION 'posting % (%) refused: no issuance in a YAPCHAIN_BACKED deployment', p.id, p.kind
      USING ERRCODE = 'check_violation';
  END IF;
  SELECT count(*), coalesce(sum(e.amount::numeric), 0),
         count(*) FILTER (WHERE a.kind = 'MEMBER' AND e.amount < 0),             count(*) FILTER (WHERE a.kind = 'MEMBER' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'MARKET_ESCROW' AND e.amount < 0),      count(*) FILTER (WHERE a.kind = 'MARKET_ESCROW' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'CHALLENGE_ESCROW' AND e.amount < 0),   count(*) FILTER (WHERE a.kind = 'CHALLENGE_ESCROW' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'PENDING_WITHDRAWAL' AND e.amount < 0), count(*) FILTER (WHERE a.kind = 'PENDING_WITHDRAWAL' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'SUSPENSE_DEPOSIT' AND e.amount < 0),   count(*) FILTER (WHERE a.kind = 'SUSPENSE_DEPOSIT' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'OPERATOR_EQUITY' AND e.amount < 0),    count(*) FILTER (WHERE a.kind = 'OPERATOR_EQUITY' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'GRANT_BUDGET' AND e.amount < 0),       count(*) FILTER (WHERE a.kind = 'GRANT_BUDGET' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'OPERATOR_FEES' AND e.amount < 0),      count(*) FILTER (WHERE a.kind = 'OPERATOR_FEES' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'NETWORK_FEES' AND e.amount < 0),       count(*) FILTER (WHERE a.kind = 'NETWORK_FEES' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'CHAIN_RESERVE' AND e.amount < 0),      count(*) FILTER (WHERE a.kind = 'CHAIN_RESERVE' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'UNCLAIMED' AND e.amount < 0),          count(*) FILTER (WHERE a.kind = 'UNCLAIMED' AND e.amount > 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind = 'MEMBER'), 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind = 'PENDING_WITHDRAWAL'), 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind = 'SUSPENSE_DEPOSIT'), 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind = 'CHAIN_RESERVE'), 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind = 'NETWORK_FEES'), 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind IN ('OPERATOR_EQUITY','GRANT_BUDGET','OPERATOR_FEES')), 0),
         count(*) FILTER (WHERE (a.kind = 'MARKET_ESCROW' AND a.market_id IS DISTINCT FROM p.market_id)
                             OR (a.kind = 'CHALLENGE_ESCROW' AND a.challenge_id IS DISTINCT FROM p.challenge_id)
                             OR (a.kind = 'PENDING_WITHDRAWAL' AND a.withdrawal_id IS DISTINCT FROM p.withdrawal_id)
                             OR (a.kind = 'MEMBER' AND p.kind NOT IN ('SETTLEMENT','REFUND') AND a.user_id IS DISTINCT FROM p.user_id))
    INTO n, s, mem_neg, mem_pos, mkt_neg, mkt_pos, ch_neg, ch_pos, pw_neg, pw_pos, sus_neg, sus_pos, oe_neg, oe_pos,
         gb_neg, gb_pos, of_neg, of_pos, nf_neg, nf_pos, cr_neg, cr_pos, un_neg, un_pos, a_mem, a_pw, a_sus, a_cr, a_nf, a_op, foreign_n
    FROM entry e JOIN ledger_account a ON a.id = e.account_id
   WHERE e.posting_id = p.id;

  IF n < 2 THEN
    RAISE EXCEPTION 'posting % (%) has % entries; at least 2 required', p.id, p.kind, n USING ERRCODE = 'check_violation';
  END IF;
  IF s <> 0 THEN
    RAISE EXCEPTION 'posting % (%) does not balance: sum = %', p.id, p.kind, s USING ERRCODE = 'check_violation';
  END IF;
  IF foreign_n > 0 THEN
    RAISE EXCEPTION 'posting % (%) touches an account of another item, member or withdrawal', p.id, p.kind USING ERRCODE = 'check_violation';
  END IF;
  shape_ok := CASE p.kind
      WHEN 'DEPOSIT_CREDIT'       THEN n = 2 AND mem_pos = 1 AND ((cr_neg = 1 AND p.yap_tx_id IS NOT NULL) OR (sus_neg = 1 AND p.yap_tx_id IS NULL))
      WHEN 'DEPOSIT_SUSPENSE'     THEN n = 2 AND cr_neg = 1 AND sus_pos = 1
      WHEN 'DEPOSIT_RETURN'       THEN n = 3 AND sus_neg = 1 AND cr_pos = 1 AND nf_pos = 1
      WHEN 'GRANT'                THEN n = 2 AND gb_neg = 1 AND mem_pos = 1
      WHEN 'GRANT_BUDGET_FUNDING' THEN n = 2 AND cr_neg = 1 AND gb_pos = 1
      WHEN 'OPERATOR_FUNDING'     THEN n = 2 AND cr_neg = 1 AND (of_pos + oe_pos) = 1
      WHEN 'OPERATOR_TRANSFER'    THEN n = 2 AND (oe_neg + gb_neg + of_neg) = 1 AND (oe_pos + gb_pos + of_pos) = 1
      WHEN 'STAKE'                THEN n = 2 AND mem_neg = 1 AND mkt_pos = 1
      WHEN 'CHALLENGE_LOCK'       THEN n = 2 AND mem_neg = 1 AND ch_pos = 1
      WHEN 'CHALLENGE_ACCEPT'     THEN n = 2 AND mem_neg = 1 AND ch_pos = 1
      WHEN 'CHALLENGE_RELEASE'    THEN n = 2 AND ch_neg = 1 AND mem_pos = 1
      WHEN 'SETTLEMENT'           THEN mkt_neg + ch_neg = 1 AND mem_pos = n - 1
      WHEN 'REFUND'               THEN mkt_neg + ch_neg = 1 AND mem_pos = n - 1
      WHEN 'WITHDRAWAL_REQUEST'   THEN n = 2 AND mem_neg = 1 AND pw_pos = 1
      WHEN 'WITHDRAWAL_FINAL'     THEN pw_neg = 1 AND cr_pos = 1 AND nf_pos = 1 AND mem_neg = 0 AND mem_pos + of_pos <= 1
                                       AND n = 3 + mem_pos + of_pos
      WHEN 'WITHDRAWAL_REJECT'    THEN pw_neg = 1 AND mem_pos = 1 AND of_pos <= 1 AND n = 2 + of_pos
      WHEN 'FEE_WAIVER'           THEN n = 2 AND of_neg = 1 AND pw_pos = 1
      WHEN 'ANCHOR_FEE'           THEN n = 2 AND of_neg = 1 AND nf_pos = 1
      WHEN 'RESERVE_TRANSFER_FEE' THEN n = 2 AND of_neg = 1 AND nf_pos = 1
      WHEN 'RESERVE_LOSS'         THEN (oe_neg + gb_neg + of_neg) = 1 AND cr_pos + nf_pos BETWEEN 1 AND 2 AND n = 1 + cr_pos + nf_pos
      WHEN 'CORRECTION'           THEN n = 2 AND oe_neg = 1 AND mem_pos = 1
      WHEN 'UNCLAIMED_SWEEP'      THEN n = 2 AND mem_neg = 1 AND un_pos = 1
      WHEN 'UNCLAIMED_CLAIM'      THEN n = 2 AND un_neg = 1 AND mem_pos = 1
      WHEN 'ISSUANCE_FUNDING'     THEN n = 2 AND gb_pos = 1
                                       AND (SELECT count(*) FROM entry e JOIN ledger_account a ON a.id = e.account_id
                                             WHERE e.posting_id = p.id AND a.kind = 'ISSUANCE' AND e.amount < 0) = 1
      ELSE false END;
  IF NOT shape_ok THEN
    RAISE EXCEPTION 'posting % has an invalid shape for kind %', p.id, p.kind USING ERRCODE = 'check_violation';
  END IF;

  -- facts behind the amounts
  IF p.yap_tx_id IS NOT NULL THEN SELECT * INTO tx FROM chain_tx WHERE yap_tx_id = p.yap_tx_id; END IF;
  IF p.deposit_id IS NOT NULL THEN
    SELECT * INTO d FROM deposit WHERE id = p.deposit_id;
    SELECT * INTO dtx FROM chain_tx WHERE yap_tx_id = d.yap_tx_id;
  END IF;
  IF p.withdrawal_id IS NOT NULL THEN SELECT * INTO w FROM withdrawal WHERE id = p.withdrawal_id; END IF;
  IF p.obligation_id IS NOT NULL THEN
    SELECT * INTO ob FROM chain_obligation WHERE id = p.obligation_id;
    SELECT * INTO it FROM chain_intent WHERE obligation_id = p.obligation_id;
    IF it.status IS DISTINCT FROM 'FINAL' OR it.final_yap_tx_id IS DISTINCT FROM p.yap_tx_id THEN
      ok := false; why := 'obligation not FINAL with this transaction';
    ELSIF tx.fee > ob.max_fee OR tx.amount <> ob.amount OR tx.recipient IS DISTINCT FROM ob.recipient THEN
      ok := false; why := 'executed transaction differs from the obligation';
    END IF;
  END IF;

  CASE p.kind
    WHEN 'DEPOSIT_CREDIT' THEN
      IF EXISTS (SELECT 1 FROM app_user u WHERE u.id = p.user_id AND u.status = 'DELETED') THEN
        ok := false; why := 'no credit to an executed deletion: deposits with its old code go to suspense (PRV-DL2)';
      ELSIF d.purpose <> 'MEMBER' OR d.status <> 'CREDITED' OR d.user_id IS DISTINCT FROM p.user_id OR a_mem <> dtx.amount THEN
        ok := false; why := 'credit differs from the deposit';
      ELSIF p.yap_tx_id IS NOT NULL AND p.yap_tx_id <> d.yap_tx_id THEN
        ok := false; why := 'credit names another transaction';
      ELSIF p.yap_tx_id IS NULL AND (NOT EXISTS (SELECT 1 FROM posting q WHERE q.deposit_id = d.id AND q.kind = 'DEPOSIT_SUSPENSE')
                                       OR EXISTS (SELECT 1 FROM chain_obligation o WHERE o.deposit_id = d.id
                                                     AND o.cancel_state <> 'CANCELLED')) THEN
        ok := false; why := 'attribution needs a suspense arrival and no return obligation that is not CANCELLED (ACC-23)';
      END IF;
    WHEN 'DEPOSIT_SUSPENSE' THEN
      IF d.purpose <> 'MEMBER' OR d.status <> 'SUSPENSE' OR p.yap_tx_id <> d.yap_tx_id OR a_sus <> dtx.amount THEN
        ok := false; why := 'suspense arrival differs from the deposit';
      END IF;
    WHEN 'GRANT_BUDGET_FUNDING' THEN
      IF d.purpose <> 'GRANT_BUDGET' OR p.yap_tx_id <> d.yap_tx_id OR a_op <> dtx.amount THEN
        ok := false; why := 'funding differs from the deposit';
      END IF;
    WHEN 'OPERATOR_FUNDING' THEN
      IF NOT ((d.purpose = 'OPERATOR_FEES' AND of_pos = 1) OR (d.purpose = 'OPERATOR_EQUITY' AND oe_pos = 1))
         OR p.yap_tx_id <> d.yap_tx_id OR a_op <> dtx.amount THEN
        ok := false; why := 'funding differs from the deposit';
      END IF;
    WHEN 'DEPOSIT_RETURN' THEN
      IF d.status <> 'RETURNED' OR ob.kind <> 'DEPOSIT_RETURN' OR ob.deposit_id <> d.id OR -a_sus <> dtx.amount
         OR a_cr <> tx.amount OR a_nf <> tx.fee THEN
        ok := false; why := coalesce(nullif(why, ''), 'return differs from deposit or transaction');
      END IF;
    WHEN 'GRANT' THEN
      SELECT * INTO g FROM welcome_grant WHERE id = p.grant_id;
      IF g.status <> 'CREDITED' OR g.user_id <> p.user_id OR a_mem <> g.amount THEN
        ok := false; why := 'grant posting differs from the grant';
      END IF;
    WHEN 'WITHDRAWAL_REQUEST' THEN
      IF w.user_id <> p.user_id OR a_pw <> w.gross THEN ok := false; why := 'request differs from the withdrawal'; END IF;
    WHEN 'WITHDRAWAL_FINAL' THEN
      -- ordinary: pending gross -> net + executed fee + unused surcharge back to the member (WD-3);
      -- fee waived (WD-6): pending gross + fee_reserved -> net + executed fee + unused reserve back to operator_fees
      IF w.status <> 'FINAL' OR ob.withdrawal_id IS DISTINCT FROM w.id OR a_cr <> tx.amount OR tx.amount <> w.net OR a_nf <> tx.fee
         OR (NOT w.fee_waived AND (-a_pw <> w.gross OR a_mem <> w.gross - w.net - tx.fee OR of_pos <> 0))
         OR (w.fee_waived AND (-a_pw <> w.gross + w.fee_reserved OR a_mem <> 0
                               OR a_op <> w.fee_reserved - tx.fee)) THEN
        ok := false; why := coalesce(nullif(why, ''), 'final posting differs from withdrawal or transaction (WD-2, WD-3, WD-6)');
      END IF;
    WHEN 'FEE_WAIVER' THEN
      -- WD-6: only for a withdrawal of a CLOSING account that takes its whole available balance (member balance 0 at
      -- commit); the account-creation surcharge is waived at most once per closing
      IF NOT w.fee_waived OR w.user_id <> p.user_id OR a_pw <> w.fee_reserved
         OR NOT EXISTS (SELECT 1 FROM deletion_request r WHERE r.user_id = w.user_id AND r.phase = 'CLOSING'
                          AND r.cancelled_at IS NULL AND r.executed_at IS NULL)
         OR (SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = w.user_id) <> 0
         OR (w.fee_reserved > (SELECT min_fee FROM chain_network)
             AND EXISTS (SELECT 1 FROM withdrawal x WHERE x.user_id = w.user_id AND x.id <> w.id AND x.fee_waived
                           AND x.fee_reserved > (SELECT min_fee FROM chain_network) AND x.status <> 'REJECTED'
                           AND x.requested_at >= (SELECT r.requested_at FROM deletion_request r WHERE r.user_id = w.user_id))) THEN
        ok := false; why := 'fee waiver only for the final withdrawal of a CLOSING account (WD-6, SEC-W14)';
      END IF;
    WHEN 'WITHDRAWAL_REJECT' THEN
      -- ACC-23: release only if no signed transaction capable of execution exists for the obligation;
      -- a waived fee reserve goes back to operator_fees
      IF w.status <> 'REJECTED' OR a_mem <> w.gross OR a_op <> (CASE WHEN w.fee_waived THEN w.fee_reserved ELSE 0 END)
         OR EXISTS (SELECT 1 FROM chain_obligation o WHERE o.withdrawal_id = w.id
                       AND (o.cancel_state <> 'CANCELLED'
                            OR obligation_exec_state_of(o.id) NOT IN ('NEVER_SIGNED','PROVEN_NOT_EXECUTED'))) THEN
        ok := false; why := 'reject needs status REJECTED and no obligation, or a CANCELLED one that is NEVER_SIGNED or PROVEN_NOT_EXECUTED (WD-4, ACC-23)';
      END IF;
    WHEN 'ANCHOR_FEE' THEN
      IF ob.kind <> 'ANCHOR' OR tx.op <> 'BURN' OR a_nf <> tx.fee + tx.amount THEN
        ok := false; why := coalesce(nullif(why, ''), 'anchor fee differs from the burn');
      END IF;
    WHEN 'RESERVE_TRANSFER_FEE' THEN
      IF ob.kind <> 'RESERVE_TRANSFER' OR a_nf <> tx.fee THEN
        ok := false; why := coalesce(nullif(why, ''), 'transfer fee differs from the transaction');
      END IF;
    WHEN 'RESERVE_LOSS' THEN
      IF NOT EXISTS (SELECT 1 FROM reserve_address WHERE address = tx.sender)
         OR EXISTS (SELECT 1 FROM reserve_address WHERE address = tx.recipient)
         OR EXISTS (SELECT 1 FROM chain_intent i WHERE i.final_yap_tx_id = tx.yap_tx_id)
         OR a_cr <> (CASE WHEN tx.op = 'TRANSFER' THEN tx.amount ELSE 0 END)
         OR a_nf <> tx.fee + (CASE WHEN tx.op = 'BURN' THEN tx.amount ELSE 0 END) THEN
        ok := false; why := 'a loss is a foreign outbound reserve transaction, recorded at its exact amounts';
      END IF;
    WHEN 'CORRECTION' THEN
      SELECT * INTO cor FROM correction WHERE id = p.correction_id;
      IF cor.user_id <> p.user_id OR a_mem <> cor.amount THEN ok := false; why := 'correction posting differs from the correction'; END IF;
    WHEN 'UNCLAIMED_SWEEP' THEN
      -- only the member's explicit FORFEIT opt-in (PRV-DL10, accounting §10), once the grace period started;
      -- nothing moves to unclaimed by default and nothing is swept later (positions settle before the grace period)
      IF NOT EXISTS (SELECT 1 FROM deletion_request r JOIN app_user u ON u.id = r.user_id
                      WHERE r.user_id = p.user_id AND r.remainder_handling = 'FORFEIT' AND r.forfeit_acknowledged_at IS NOT NULL
                        AND r.phase = 'PENDING' AND r.cancelled_at IS NULL AND u.status IN ('DELETION_PENDING','DELETED')) THEN
        ok := false; why := 'only an acknowledged FORFEIT of an account in its grace period moves to unclaimed';
      END IF;
    WHEN 'ISSUANCE_FUNDING' THEN
      -- the immutable lifetime cap of the mode record bounds -balance(ISSUANCE); the balance is read after entry_apply()
      -- updated (and so locked) the ISSUANCE row in this transaction, so concurrent issuers are serialised
      -- the actor holds an OPERATOR grant valid at the posting time (granted, not yet revoked), as in the application
      IF NOT EXISTS (SELECT 1 FROM staff_grant sg WHERE sg.user_id = p.actor_user_id AND sg.role = 'OPERATOR'
                        AND sg.granted_at <= p.t AND (sg.revoked_at IS NULL OR sg.revoked_at > p.t)) THEN
        ok := false; why := 'the issuance actor holds no OPERATOR grant valid at the posting time';
      END IF;
      SELECT issuance_cap INTO iss_cap FROM deployment_mode_event WHERE kind = 'INIT';
      SELECT -balance INTO iss_total FROM ledger_account WHERE kind = 'ISSUANCE';
      IF ok AND (iss_cap IS NULL OR iss_total IS NULL OR iss_total > iss_cap) THEN
        ok := false; why := 'the issuance would exceed the cap recorded at initialisation';
      END IF;
    ELSE NULL;
  END CASE;
  -- backstop of the exposure freeze (accounting §9.5): read at commit, so a request that checked the flag earlier
  -- cannot slip a new stake, challenge lock/acceptance or grant past a freeze committed meanwhile
  IF ok AND p.kind IN ('STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT','GRANT')
     AND EXISTS (SELECT 1 FROM system_flag WHERE name = 'exposure_frozen' AND active) THEN
    ok := false; why := 'exposure_frozen: no new stakes, challenge locks or acceptances, or grants';
  END IF;
  IF NOT ok THEN
    RAISE EXCEPTION 'posting % (%) rejected: %', p.id, p.kind, why USING ERRCODE = 'check_violation';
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
  total               yip NOT NULL,                 -- escrow balance before settlement
  eligible_total      yip NOT NULL,
  late_refund_total   yip NOT NULL,
  winning_pool        yip,
  losing_pool         yip,
  residual            yip NOT NULL,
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
  stake_total      yip NOT NULL,                    -- market: all predictions; challenge: matched stake (A or F) or a
  eligible_stake   yip NOT NULL,
  payout           yip NOT NULL,                    -- includes own eligible stake back; includes residual share
  residual_share   smallint NOT NULL DEFAULT 0 CHECK (residual_share IN (0, 1)),   -- 1 yip of the largest-remainder residual
  late_refund      yip NOT NULL DEFAULT 0,
  amount           yip NOT NULL,                    -- credited to the member account
  -- 0009 c (D63): the salt of the line's yapbet.payout-line/1 record, kept for names-hidden lines so the member's own
  -- line and its inclusion proof can be re-presented after settlement (never shown to anyone else, never logged)
  salt             bytea CHECK (octet_length(salt) = 32),
  PRIMARY KEY (settlement_id, user_id),
  CHECK (amount = payout + late_refund),
  CHECK (stake_total = eligible_stake + late_refund),
  CHECK (residual_share <= payout)
);

-- At commit: an item that reached a terminal state holds no YAP, and SETTLED has its settlement row (ACC-6).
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
    RAISE EXCEPTION '% % is % but its escrow holds % yip', TG_TABLE_NAME, NEW.id, NEW.status, bal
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

-- At commit: escrow and pending-withdrawal accounts of terminal items stay at zero (no dust left behind, ACC-6).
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
  ELSIF a.kind = 'PENDING_WITHDRAWAL' THEN
    SELECT status INTO st FROM withdrawal WHERE id = a.withdrawal_id;
    IF st IN ('FINAL','REJECTED') AND a.balance <> 0 THEN
      RAISE EXCEPTION 'pending account of terminal withdrawal % is %', a.withdrawal_id, a.balance USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER entry_escrow_terminal AFTER INSERT ON entry
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION escrow_terminal_check();

-- At commit: wallet status <=> ledger postings (ACC-16, ACC-17). A deposit is CREDITED/SUSPENSE/RETURNED only with
-- its posting; a withdrawal holds exactly its gross in pending until FINAL/REJECTED; a credited grant has its posting.
CREATE FUNCTION wallet_status_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  k text[]; bal bigint; good boolean; st text; gross bigint;
BEGIN
  -- deferred: judge the row as it is at commit, not the (possibly intermediate) version of this event
  IF TG_TABLE_NAME = 'deposit' THEN
    SELECT status INTO st FROM deposit WHERE id = NEW.id;
    SELECT array_agg(kind::text) INTO k FROM posting WHERE deposit_id = NEW.id;
    good := CASE st
      WHEN 'SEEN'     THEN k IS NULL
      WHEN 'SUSPENSE' THEN k = ARRAY['DEPOSIT_SUSPENSE']
      WHEN 'CREDITED' THEN k && ARRAY['DEPOSIT_CREDIT','GRANT_BUDGET_FUNDING','OPERATOR_FUNDING']
      WHEN 'RETURNED' THEN k @> ARRAY['DEPOSIT_SUSPENSE','DEPOSIT_RETURN'] END;
  ELSIF TG_TABLE_NAME = 'withdrawal' THEN
    SELECT array_agg(p.kind::text) INTO k FROM posting p WHERE p.withdrawal_id = NEW.id;
    SELECT w.status, w.gross INTO st, gross FROM withdrawal w WHERE w.id = NEW.id;
    SELECT balance INTO bal FROM ledger_account WHERE kind = 'PENDING_WITHDRAWAL' AND withdrawal_id = NEW.id;
    good := k @> ARRAY['WITHDRAWAL_REQUEST'] AND CASE
      WHEN st = 'FINAL'    THEN k @> ARRAY['WITHDRAWAL_FINAL'] AND bal = 0
      WHEN st = 'REJECTED' THEN k @> ARRAY['WITHDRAWAL_REJECT'] AND bal = 0
      ELSE k <@ ARRAY['WITHDRAWAL_REQUEST','FEE_WAIVER']
           AND bal = gross + (SELECT CASE WHEN fee_waived THEN fee_reserved ELSE 0 END FROM withdrawal WHERE id = NEW.id) END;
  ELSE  -- welcome_grant
    SELECT status INTO st FROM welcome_grant WHERE id = NEW.id;
    good := (st = 'CREDITED') = EXISTS (SELECT 1 FROM posting WHERE grant_id = NEW.id);
  END IF;
  IF good IS NOT TRUE THEN
    RAISE EXCEPTION '% % status % disagrees with its ledger postings', TG_TABLE_NAME, NEW.id, st
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER deposit_status_check AFTER INSERT OR UPDATE OF status ON deposit
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION wallet_status_check();
CREATE CONSTRAINT TRIGGER withdrawal_status_check AFTER INSERT OR UPDATE OF status ON withdrawal
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION wallet_status_check();
CREATE CONSTRAINT TRIGGER welcome_grant_status_check AFTER INSERT OR UPDATE OF status ON welcome_grant
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION wallet_status_check();

-- ----------------------------------------------------------------------------------------------------------
-- 12. Reputation (semantics: reputation.md)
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
  stake_free            boolean NOT NULL,            -- reputation §2.9 Z3: no prediction with t < cutoff; checked below (REP-I7)
  PRIMARY KEY (market_id, user_id),
  CHECK (brier_e4 = (probability - CASE WHEN outcome_yes THEN 100 ELSE 0 END)
                  * (probability - CASE WHEN outcome_yes THEN 100 ELSE 0 END)),
  CHECK (season = to_char(settled_at AT TIME ZONE 'UTC', 'YYYY"-Q"Q'))
);
CREATE INDEX forecast_score_board_idx ON forecast_score (community_id, season, user_id);
-- REP-I7: stake_free equals its recomputation: true iff the member has no prediction with t < cutoff, where the
-- cutoff is the settlement's event time if set, else the market's close time (reputation.md §2.9 Z3).
CREATE FUNCTION forecast_score_stake_free_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  cutoff timestamptz;
BEGIN
  SELECT coalesce(s.event_time, m.close_at) INTO cutoff
    FROM settlement s JOIN market m ON m.id = s.market_id WHERE s.id = NEW.settlement_id;
  IF NEW.stake_free <> NOT EXISTS (SELECT 1 FROM prediction p WHERE p.market_id = NEW.market_id
                                      AND p.user_id = NEW.user_id AND p.t < cutoff) THEN
    RAISE EXCEPTION 'forecast_score %/%: stake_free disagrees with the predictions (REP-I7)', NEW.market_id, NEW.user_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER forecast_score_stake_free BEFORE INSERT ON forecast_score
  FOR EACH ROW EXECUTE FUNCTION forecast_score_stake_free_check();

-- ----------------------------------------------------------------------------------------------------------
-- 13. Evidence log, private leaves, signed heads, receipts (formats: canonical-formats.md)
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

-- 0009 b (D46, PRV-H2/H3/H6): the secrets of a names-hidden market's padded commitments — the pad salt of the dummy
-- leaves and the salt of the totals record (yapbet.set-totals/1 for PREDICTION_SET, yapbet.settlement-totals/1 for
-- PAYOUT_LINES). Written once when the tree is built; readable by the application role only (not readonly, not
-- maintenance); never returned, logged, audited or exported (proofs are computed from them server-side).
CREATE TABLE market_commitment_secret (            -- fact
  market_id      uuid NOT NULL REFERENCES market(id),
  community_id   uuid NOT NULL,
  tree           text NOT NULL CHECK (tree IN ('PREDICTION_SET','PAYOUT_LINES')),
  pad_salt       bytea NOT NULL CHECK (octet_length(pad_salt) = 32),
  totals_salt    bytea NOT NULL CHECK (octet_length(totals_salt) = 32),
  created_at     timestamptz NOT NULL,
  PRIMARY KEY (market_id, tree),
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

CREATE TABLE account_receipt (                     -- 0008, fact: server copy of a signed account receipt (canonical
  id             uuid PRIMARY KEY,                 -- formats §5.11); id = record.receipt_id. Per user, never
  user_id        uuid NOT NULL REFERENCES app_user(id),   -- community-scoped: never purged with a community
  receipt_type   text NOT NULL CHECK (receipt_type IN ('DEPOSIT','GRANT','WITHDRAWAL')),
  source_id      uuid NOT NULL,                    -- deposit, welcome_grant or withdrawal id
  stage          text NOT NULL CHECK (stage IN ('CREDITED','REQUESTED','FINAL','REJECTED')),
  body           bytea NOT NULL,                   -- JCS bytes of the yapbet.{deposit,grant,withdrawal}-receipt/1 record
  key_id         text NOT NULL REFERENCES signing_key(key_id),
  signature      bytea NOT NULL CHECK (octet_length(signature) = 64),
  created_at     timestamptz NOT NULL,             -- = record.issued_at
  CONSTRAINT account_receipt_source_stage_uq UNIQUE (user_id, receipt_type, source_id, stage),
  CONSTRAINT account_receipt_type_stage_check CHECK ((receipt_type = 'WITHDRAWAL') = (stage <> 'CREDITED'))
);
CREATE INDEX account_receipt_user_idx ON account_receipt (user_id, created_at DESC, id DESC);

-- ----------------------------------------------------------------------------------------------------------
-- 14. Moderation and audit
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
  status                text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED',
                                                                          'APPROVAL_FAILED')),
  created_at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at            timestamptz NOT NULL,
  decided_at            timestamptz,
  decided_by_user_id    uuid REFERENCES app_user(id),
  -- 0009 (D67, SEC-MO2, SEC-MO7): the screening configuration version that held the submission and the market created
  -- by an approval (validation re-run; consent still required for a subject)
  screening_version     text CHECK (screening_version ~ '^[a-z0-9][a-z0-9.-]{0,31}$'),
  market_id             uuid REFERENCES market(id),
  -- 0009 (M1.6 integration CR-A6, D79; owner decision 5 of the M1.6 acceptance): only author-facing reasons are stored
  -- here: the category of a rejection (X1-X16) and/or the moderator's message to the submitter; for APPROVAL_FAILED
  -- (an approval whose creation re-validation failed) the fixed author-facing failure class. The staff note and the
  -- internal failure detail go to the restricted audit log only (audit_event.reason / details).
  rejection_category    text CHECK (rejection_category ~ '^X([1-9]|1[0-6])$'),
  author_message        text CHECK (length(author_message) BETWEEN 1 AND 1000),
  approval_failure      text CHECK (approval_failure IN ('TIMES_NO_LONGER_VALID','ROLE_NOT_AVAILABLE',
                                                         'COMMUNITY_RULES_CHANGED','SUBMITTER_NOT_ELIGIBLE',
                                                         'CONTENT_NOT_ALLOWED','NO_LONGER_VALID')),
  -- 0010 b (D96): the challenge created by an approval (a held CHALLENGE request, SEC-MO6)
  challenge_id          uuid REFERENCES challenge(id),
  CHECK ((status = 'PENDING') = (decided_at IS NULL)),
  CONSTRAINT review_request_decision_check CHECK ((status IN ('APPROVED','REJECTED','APPROVAL_FAILED')) = (decided_by_user_id IS NOT NULL)
    AND (status = 'APPROVED') = (market_id IS NOT NULL OR challenge_id IS NOT NULL)
    AND (market_id IS NULL OR item_type = 'MARKET')
    AND (challenge_id IS NULL OR item_type = 'CHALLENGE')
    AND (rejection_category IS NULL OR status = 'REJECTED')
    AND (author_message IS NULL OR status = 'REJECTED')
    AND (status <> 'REJECTED' OR rejection_category IS NOT NULL OR author_message IS NOT NULL)
    AND (status = 'APPROVAL_FAILED') = (approval_failure IS NOT NULL))
);
COMMENT ON COLUMN review_request.payload IS 'PD: submitted text; row deleted 30 days after decision or expiry';
COMMENT ON COLUMN review_request.author_message IS 'PD: moderator text to the submitter; row deleted 30 days after decision or expiry';
CREATE INDEX review_request_pending_idx ON review_request (submitter_user_id, community_id) WHERE status = 'PENDING';
CREATE INDEX review_request_queue_idx ON review_request (status, created_at, id);

-- A request is decided once: PENDING -> APPROVED | REJECTED | EXPIRED | APPROVAL_FAILED, nothing else changes afterwards
-- (D67; APPROVAL_FAILED: M1.6 integration CR-A6).
CREATE FUNCTION review_request_transition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status <> 'PENDING' OR NEW.status = 'PENDING' THEN
    RAISE EXCEPTION 'review request %: % -> % not allowed', OLD.id, OLD.status, NEW.status
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER review_request_transition BEFORE UPDATE ON review_request
  FOR EACH ROW EXECUTE FUNCTION review_request_transition_guard();
CREATE TRIGGER review_request_immutable BEFORE UPDATE ON review_request
  FOR EACH ROW EXECUTE FUNCTION forbid_column_change('id','community_id','submitter_user_id','item_type','payload',
    'matched_categories','created_at','expires_at','screening_version');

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
-- 15. Notifications and outbox
-- ----------------------------------------------------------------------------------------------------------
CREATE TABLE outbox_message (
  id               uuid PRIMARY KEY,
  dedupe_key       text NOT NULL UNIQUE,
  channel          text NOT NULL CHECK (channel IN ('EMAIL','IN_APP')),
  -- revision 0006 (M1.3): NULL only for an email to an address without an account (the sign-up email, SEC-L2);
  -- the address is then the payload's "to" member
  user_id          uuid REFERENCES app_user(id),
  template         text NOT NULL,
  payload          jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
  available_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  attempts         integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  last_error       text,
  sent_at          timestamptz,
  dead_at          timestamptz,
  CHECK (sent_at IS NULL OR dead_at IS NULL),
  CONSTRAINT outbox_message_recipient_check CHECK (user_id IS NOT NULL OR (channel = 'EMAIL' AND payload ? 'to'))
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
-- 16. Idempotency, jobs, operations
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
  item_type        text NOT NULL CHECK (item_type IN ('MARKET','CHALLENGE','OUTBOX','JOB')),
  item_id          uuid NOT NULL,
  attempts         integer NOT NULL CHECK (attempts >= 1),
  first_failed_at  timestamptz NOT NULL,
  last_failed_at   timestamptz NOT NULL,
  last_error       text NOT NULL,
  next_attempt_at  timestamptz NOT NULL,
  quarantined_at   timestamptz,
  PRIMARY KEY (item_type, item_id)
);

CREATE TABLE job (                                 -- generic due-item queue (M1.1; database-design.md §8); no personal data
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

CREATE TABLE system_flag (                         -- freezes (accounting-invariants §7, §9.5)
  name        text PRIMARY KEY CHECK (name IN ('settlement_frozen','withdrawals_frozen','exposure_frozen')),
  active      boolean NOT NULL,
  reason      text NOT NULL,
  -- why it was raised: INVARIANT (ledger check), RESERVE_SHORTFALL, RECONCILE_STALLED (escalated INCONCLUSIVE or
  -- SURPLUS without a PASS), MANUAL. Only RECONCILE_STALLED is lifted by the gateway, and only by a PASS.
  cause       text NOT NULL DEFAULT 'MANUAL' CHECK (cause IN ('INVARIANT','RESERVE_SHORTFALL','RECONCILE_STALLED','MANUAL')),
  set_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
  set_by      text NOT NULL
);
-- The gateway may raise a freeze; it may lift one only if the freeze was raised for RECONCILE_STALLED and the latest
-- reserve run, started after the freeze was set, is a PASS (accounting §9.4 step 6). It may never downgrade an
-- active freeze's cause. Every other lift is a manual operator action (yapbet-admin) after a PASS.
CREATE FUNCTION system_flag_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  last_result text; last_started timestamptz;
BEGIN
  IF current_user = 'yapbet_gateway' AND TG_OP = 'UPDATE' AND OLD.active AND NEW.active
     AND OLD.cause <> 'RECONCILE_STALLED' AND NEW.cause IS DISTINCT FROM OLD.cause THEN
    RAISE EXCEPTION 'the chain gateway cannot change the cause of an active % freeze (%)', OLD.name, OLD.cause
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF current_user = 'yapbet_gateway' AND NOT NEW.active THEN
    SELECT r.result, r.started_at INTO last_result, last_started
      FROM invariant_check_run r WHERE r.kind = 'RESERVE' ORDER BY r.finished_at DESC, r.id DESC LIMIT 1;
    IF TG_OP = 'INSERT' OR OLD.cause <> 'RECONCILE_STALLED' OR NOT OLD.active
       OR last_result IS DISTINCT FROM 'PASS' OR last_started <= OLD.set_at THEN
      RAISE EXCEPTION 'the chain gateway cannot lift %', NEW.name USING ERRCODE = 'insufficient_privilege';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER system_flag_guard BEFORE INSERT OR UPDATE ON system_flag
  FOR EACH ROW EXECUTE FUNCTION system_flag_guard();

CREATE TABLE worker_heartbeat (                    -- deployment-and-operations.md: readiness of the worker and gateway
  worker_id      text PRIMARY KEY,
  started_at     timestamptz NOT NULL,
  beat_at        timestamptz NOT NULL
);

CREATE TABLE invariant_check_run (                 -- fact: ledger invariant runs (app) and reserve reconciliations (gateway)
  id              uuid PRIMARY KEY,
  kind            text NOT NULL DEFAULT 'INVARIANT' CHECK (kind IN ('INVARIANT','RESERVE')),
  started_at      timestamptz NOT NULL,
  finished_at     timestamptz NOT NULL,
  ok              boolean,                           -- RESERVE: true = PASS, false = SHORTFALL/SURPLUS, NULL = INCONCLUSIVE
  failures        jsonb NOT NULL DEFAULT '[]'::jsonb,
  cut_height      bigint CHECK (cut_height >= 1),    -- RESERVE: the height H of the cut (accounting §9.4)
  chain_balance   yip,                               -- RESERVE: Σ on-chain balances of the reserve set at H
  mirror_balance  bigint,                            -- RESERVE: −(chain_reserve + network_fees) as of H
  result          reconcile_result,                  -- RESERVE: PASS, INCONCLUSIVE, SHORTFALL, SURPLUS (accounting §9.4)
  explained_low   bigint,                            -- RESERVE: lowest on-chain total the ledger + in-flight txs explain
  explained_high  bigint,                            -- RESERVE: highest; NULL = unbounded (unobserved blocks may hold inflows)
  -- what started the run (revision 0005): SCHEDULED (periodic; RESERVE: counts towards the escalation K), EVENT
  -- (after chain activity), MANUAL (operator, restore drill, test teardown)
  run_trigger     text NOT NULL CHECK (run_trigger IN ('SCHEDULED','EVENT','MANUAL')),
  CHECK (kind = 'RESERVE' OR (ok IS NOT NULL AND cut_height IS NULL AND chain_balance IS NULL AND mirror_balance IS NULL
                              AND result IS NULL AND explained_low IS NULL AND explained_high IS NULL)),
  CHECK (kind = 'INVARIANT' OR result IS NOT NULL),
  CHECK (result IS NULL OR ok IS NOT DISTINCT FROM CASE result WHEN 'PASS' THEN true WHEN 'INCONCLUSIVE' THEN NULL ELSE false END),
  CHECK (result IS NULL OR result = 'INCONCLUSIVE'
         OR (cut_height IS NOT NULL AND chain_balance IS NOT NULL AND mirror_balance IS NOT NULL AND explained_low IS NOT NULL)),
  CHECK (result IS DISTINCT FROM 'PASS' OR (chain_balance = mirror_balance AND explained_low = mirror_balance
                                            AND explained_high = mirror_balance)),
  CHECK (result IS DISTINCT FROM 'SHORTFALL' OR chain_balance < explained_low OR failures <> '[]'::jsonb),
  CHECK (result IS DISTINCT FROM 'SURPLUS' OR (explained_high IS NOT NULL AND chain_balance > explained_high)),
  CHECK (explained_high IS NULL OR explained_low IS NULL OR explained_low <= explained_high)
);
CREATE FUNCTION check_run_writer_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (current_user = 'yapbet_gateway') <> (NEW.kind = 'RESERVE') AND current_user IN ('yapbet_gateway','yapbet_app') THEN
    RAISE EXCEPTION 'reserve runs are written by the gateway, invariant runs by the app' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER invariant_check_run_writer BEFORE INSERT ON invariant_check_run
  FOR EACH ROW EXECUTE FUNCTION check_run_writer_guard();

CREATE TABLE reserve_report (                      -- fact: daily signed reserve report (REQ-W8; accounting §9.7)
  id                  uuid PRIMARY KEY,
  period              date NOT NULL UNIQUE,
  reconciliation_id   uuid NOT NULL REFERENCES invariant_check_run(id),   -- a passing RESERVE run at the cut height
  cut_height          bigint NOT NULL CHECK (cut_height >= 1),
  body                bytea NOT NULL,                  -- JCS bytes of the report (canonical-formats.md)
  liabilities_root    sha256 NOT NULL,                 -- Merkle root over reserve_report_line leaves
  -- PRV-Y13a: merged totals only; members = Σ member accounts + escrows + pending withdrawals + operator_equity:unclaimed
  members_total       yip NOT NULL,
  suspense_total      yip NOT NULL,
  line_count          integer NOT NULL CHECK (line_count >= 1),   -- real balance lines (cohort minimums: 5 members, 10 public)
  publication         text NOT NULL CHECK (publication IN ('MEMBERS','PUBLIC')),
  key_id              text NOT NULL REFERENCES signing_key(key_id),
  signature           bytea NOT NULL CHECK (octet_length(signature) = 64),
  created_at          timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE reserve_report_line (                 -- fact: one leaf per member with a non-zero holding at the cut
  report_id           uuid NOT NULL REFERENCES reserve_report(id),
  user_id             uuid NOT NULL REFERENCES app_user(id),
  available           yip NOT NULL,
  locked              yip NOT NULL,
  pending_withdrawal  yip NOT NULL,
  leaf_hash           sha256 NOT NULL,
  PRIMARY KEY (report_id, user_id)
);

-- ----------------------------------------------------------------------------------------------------------
-- 17. Export and deletion (privacy-requirements.md)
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

CREATE TABLE deletion_request (                   -- privacy PRV-DL1/DL2/DL10; app_user.status = DELETION_PENDING in both phases
  user_id        uuid PRIMARY KEY REFERENCES app_user(id),
  requested_at   timestamptz NOT NULL,
  -- CLOSING: participation stops, items settle, the member withdraws (fee-free final withdrawal, WD-6);
  -- PENDING: the 7-day grace period, started automatically when nothing is locked or pending and only the chosen
  -- remainder (or nothing) is left; a credit during grace with WITHDRAW returns the request to CLOSING
  phase          text NOT NULL DEFAULT 'CLOSING' CHECK (phase IN ('CLOSING','PENDING')),
  remainder_handling text NOT NULL DEFAULT 'WITHDRAW' CHECK (remainder_handling IN ('WITHDRAW','KEEP_CLAIMABLE','FORFEIT')),
  forfeit_acknowledged_at timestamptz,
  grace_started_at timestamptz,
  effective_at   timestamptz,                       -- grace_started_at + 7 days (REQ-V3)
  cancelled_at   timestamptz,
  executed_at    timestamptz,
  CHECK ((phase = 'PENDING') = (grace_started_at IS NOT NULL)),
  CHECK ((grace_started_at IS NULL) = (effective_at IS NULL)),
  CHECK (effective_at IS NULL OR effective_at = grace_started_at + interval '7 days'),
  CHECK (remainder_handling <> 'FORFEIT' OR forfeit_acknowledged_at IS NOT NULL),
  CHECK (executed_at IS NULL OR phase = 'PENDING'),
  CHECK (cancelled_at IS NULL OR executed_at IS NULL)
);

-- KEEP_CLAIMABLE (PRV-DB2, privacy §5 row 39): the kept amount stays in the tombstone's member account; this row lets a
-- former member claim it with the one-time claim code or by proving control of the same email address
CREATE TABLE unclaimed_claim_record (
  user_id          uuid PRIMARY KEY REFERENCES app_user(id),   -- the tombstone
  claim_code_hmac  sha256 NOT NULL,                  -- HMAC(claim key, one-time claim code shown once to the member)
  email_hmac       sha256 NOT NULL,                  -- HMAC(claim key, normalised former email address)
  claim_key_version integer NOT NULL CHECK (claim_key_version >= 1),
  created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
  claimed_at       timestamptz
);

-- ----------------------------------------------------------------------------------------------------------
-- 18. Append-only guards on fact tables
-- ----------------------------------------------------------------------------------------------------------
DO $$
DECLARE
  t text;
  facts text[] := ARRAY['community_policy','market_rules','market_position','prediction',
    'forecast_revision','challenge_cancel_consent','resolution','dispute_claim','dispute_reviewer_claim',
    'challenge_decider_nomination','dispute_vote','dispute_verdict','evidence_item',
    'settlement','settlement_line','forecast_score','log_entry','private_leaf','signed_head','receipt',
    'moderation_action','invariant_check_run','membership_cmid','hidden_content','audit_checkpoint',
    'grant_email_exclusion','market_pseudonym','market_commitment_secret',
    'market_influence_declaration','market_exclusion'];
  -- ledger, wallet and chain facts: never updated by anyone, never deleted (not even by a community purge)
  ledger_facts text[] := ARRAY['posting','entry','correction','grant_policy','log_anchor',
    'reserve_report','reserve_report_line','account_receipt','deployment_mode_event'];
BEGIN
  FOREACH t IN ARRAY facts LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation()',
                   t || '_append_only', t);
    EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation()',
                   t || '_no_truncate', t);
  END LOOP;
  FOREACH t IN ARRAY ledger_facts LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation(''ledger'')',
                   t || '_append_only', t);
    EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation()',
                   t || '_no_truncate', t);
  END LOOP;
  -- guarded state tables of the ledger and chain: rows are never deleted or truncated
  FOREACH t IN ARRAY ARRAY['ledger_account','deposit','withdrawal','welcome_grant','withdrawal_address','deposit_code',
                           'chain_tx','chain_intent','reserve_address','chain_network','chain_obligation'] LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE TRUNCATE ON %I FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation()',
                   t || '_no_truncate', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['deposit','withdrawal','welcome_grant','withdrawal_address','deposit_code','reserve_address',
                           'chain_network','chain_obligation'] LOOP
    EXECUTE format('CREATE TRIGGER %I BEFORE DELETE ON %I FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation(''ledger'')',
                   t || '_no_delete', t);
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
-- 0009: drafts, consent decisions and provisional grant exclusions are append-only and deleted by retention only
CREATE TRIGGER market_draft_append_only BEFORE UPDATE OR DELETE ON market_draft
  FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation('retention');
CREATE TRIGGER market_draft_no_truncate BEFORE TRUNCATE ON market_draft
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();
CREATE TRIGGER market_consent_append_only BEFORE UPDATE OR DELETE ON market_consent
  FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation('retention');
CREATE TRIGGER market_consent_no_truncate BEFORE TRUNCATE ON market_consent
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();
CREATE TRIGGER grant_email_provisional_append_only BEFORE UPDATE OR DELETE ON grant_email_provisional
  FOR EACH ROW EXECUTE FUNCTION forbid_fact_mutation('retention');
CREATE TRIGGER grant_email_provisional_no_truncate BEFORE TRUNCATE ON grant_email_provisional
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_fact_mutation();

-- ----------------------------------------------------------------------------------------------------------
-- 19. Privileges (database-design.md §5)
-- ----------------------------------------------------------------------------------------------------------
RESET ROLE;
REVOKE ALL ON ALL TABLES IN SCHEMA yapbet FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA yapbet FROM PUBLIC;
GRANT SELECT ON ALL TABLES IN SCHEMA yapbet TO yapbet_readonly, yapbet_app, yapbet_maintenance;
-- signed transaction bytes are readable only by the gateway (and the owner): column grants
REVOKE SELECT ON chain_intent_attempt FROM yapbet_readonly, yapbet_app, yapbet_maintenance;
GRANT SELECT (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash, chain_id, fee, expires_at_ms, signed_at,
  tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount, tx_memo, verified_at, proof_height,
  proof_block_time_ms, proof_nonce, proven_at) ON chain_intent_attempt TO yapbet_readonly, yapbet_app, yapbet_maintenance;
-- 0009 b: commitment secrets are readable by the application role only (PRV-H6)
REVOKE SELECT ON market_commitment_secret FROM yapbet_readonly, yapbet_maintenance;

-- (a) facts: INSERT only
GRANT INSERT ON community_policy, invitation_use, market_rules, market_position, prediction, forecast_revision,
  challenge_cancel_consent, resolution, dispute_claim, dispute_reviewer_claim, challenge_decider_nomination,
  dispute_vote, dispute_verdict, evidence_item, correction, entry, settlement, settlement_line, forecast_score,
  log_entry, private_leaf, signed_head, receipt, moderation_action, invariant_check_run, audit_event,
  chain_obligation, grant_policy, log_anchor, reserve_report, reserve_report_line, account_receipt,
  grant_email_exclusion, market_pseudonym, market_commitment_secret, market_draft, market_consent,
  grant_email_provisional, market_influence_declaration, market_exclusion
  TO yapbet_app;
-- chain_obligation: terms are immutable; the app may set the cancellation columns (guarded by chain_obligation_cancel)
GRANT UPDATE (cancel_state, cancel_reason, cancel_requested_at, cancelled_at, cancel_actor_user_id) ON chain_obligation TO yapbet_app;
GRANT INSERT (id, kind, idempotency_key, asset, t, community_id, market_id, challenge_id, prediction_id, correction_id,
  user_id, deposit_id, withdrawal_id, grant_id, obligation_id, yap_tx_id, actor_user_id, reason)
  ON posting TO yapbet_app;                                                  -- not created_txid
GRANT INSERT (id, kind, asset, user_id, community_id, market_id, challenge_id, withdrawal_id, created_at)
  ON ledger_account TO yapbet_app;                                           -- not balance; no UPDATE at all

-- (b) mutable state: INSERT, UPDATE (guarded by transition / immutability triggers)
GRANT INSERT, UPDATE ON app_user, staff_grant, community, membership, invitation, market, challenge, dispute,
  market_comment, market_published_aggregate, log_head, report, review_request, outbox_message, notification,
  job_item_failure, system_flag, data_export, deletion_request, passkey_credential, user_session, login_request,
  webauthn_challenge, rate_counter, ip_hash_key, worker_heartbeat, community_closure_record,
  deposit_code, withdrawal_address, deposit, withdrawal, welcome_grant
  TO yapbet_app;
GRANT INSERT ON membership_cmid, hidden_content, audit_checkpoint, csp_report, deletion_journal TO yapbet_app;
GRANT INSERT, UPDATE ON unclaimed_claim_record TO yapbet_app;

-- (c) ephemeral: DELETE allowed
GRANT INSERT, UPDATE, DELETE ON idempotency_record TO yapbet_app;
GRANT DELETE ON job_item_failure, market_published_aggregate, challenge_block, webauthn_challenge, passkey_credential
  TO yapbet_app;
GRANT INSERT ON challenge_block TO yapbet_app;
GRANT INSERT, UPDATE ON job TO yapbet_app;
GRANT DELETE ON job TO yapbet_maintenance;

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
GRANT UPDATE (label) ON withdrawal_address TO yapbet_maintenance;
GRANT DELETE ON audit_event, outbox_message, notification, user_session, login_request, passkey_credential,
  webauthn_challenge, idempotency_record, data_export, rate_counter, review_request, report, invitation_use,
  invitation, challenge_block, csp_report, deletion_journal, unclaimed_claim_record, market_draft, market_consent,
  grant_email_provisional TO yapbet_maintenance;
GRANT INSERT ON audit_checkpoint, deletion_journal TO yapbet_maintenance;

-- (e) chain gateway: reads what it needs to sign, enforce limits and reconcile; writes only chain observations,
--     intents, attempts (with set-once proofs), the cursor, nonce allocation, reserve runs and freeze raises.
--     No access to personal data tables and no ledger writes.
GRANT SELECT ON chain_network, reserve_address, chain_tx, chain_obligation, chain_intent, chain_intent_attempt,
  withdrawal, withdrawal_address, deposit, ledger_account, posting, entry, system_flag, invariant_check_run, log_anchor,
  deployment_mode_event
  TO yapbet_gateway;
GRANT INSERT ON chain_tx, chain_intent, chain_intent_attempt, invariant_check_run, worker_heartbeat TO yapbet_gateway;
GRANT UPDATE (second_node_confirmed_at) ON chain_tx TO yapbet_gateway;
GRANT UPDATE (status, final_yap_tx_id, halted_reason, updated_at) ON chain_intent TO yapbet_gateway;
GRANT UPDATE (proof_height, proof_block_time_ms, proof_nonce, proven_at) ON chain_intent_attempt TO yapbet_gateway;
GRANT UPDATE (cursor_height, cursor_block_hash, cursor_updated_at) ON chain_network TO yapbet_gateway;
GRANT UPDATE (next_nonce) ON reserve_address TO yapbet_gateway;
GRANT INSERT, UPDATE ON system_flag TO yapbet_gateway;                       -- raise only (system_flag_guard)
GRANT SELECT, UPDATE (beat_at) ON worker_heartbeat TO yapbet_gateway;

GRANT EXECUTE ON FUNCTION ledger_lock_accounts(uuid[]) TO yapbet_app;
GRANT EXECUTE ON FUNCTION gateway_lock_obligation(uuid), obligation_signing_guard(uuid) TO yapbet_gateway;
GRANT EXECUTE ON FUNCTION obligation_exec_state_of(uuid) TO yapbet_app, yapbet_gateway, yapbet_readonly, yapbet_maintenance;
GRANT EXECUTE ON FUNCTION deployment_mode() TO yapbet_app, yapbet_gateway, yapbet_readonly, yapbet_maintenance;   -- 0012

ALTER ROLE yapbet_app      SET search_path = yapbet;
ALTER ROLE yapbet_gateway  SET search_path = yapbet;
ALTER ROLE yapbet_maintenance  SET search_path = yapbet;
ALTER ROLE yapbet_readonly SET search_path = yapbet;
ALTER ROLE yapbet_app SET default_transaction_isolation = 'read committed';
ALTER ROLE yapbet_gateway SET default_transaction_isolation = 'read committed';
REVOKE ALL ON FUNCTION yb_now() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION yb_now() TO yapbet_app, yapbet_maintenance, yapbet_readonly, yapbet_gateway;
