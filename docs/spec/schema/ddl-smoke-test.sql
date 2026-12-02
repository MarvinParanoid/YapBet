-- Smoke test for docs/spec/schema/ddl.sql. Run with psql as a superuser on a database where ddl.sql was applied:
--   psql -v ON_ERROR_STOP=1 -f ddl-smoke-test.sql
-- Every check either succeeds or raises; the last line prints 'SMOKE TEST PASSED'.
-- Deferred (commit-time) checks are exercised twice: with a real COMMIT (sections 3 and 9) and, inside
-- sub-transactions, with SET CONSTRAINTS ALL IMMEDIATE, which fires the same deferred triggers early.

\set ON_ERROR_STOP on
SET client_min_messages = warning;
SET search_path = yapbet;
\o /dev/null

-- helper: run a statement list and require it to fail with the given SQLSTATE
CREATE FUNCTION pg_temp.expect_error(label text, stmt text, want text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE stmt;
    EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
  EXCEPTION WHEN OTHERS THEN
    IF SQLSTATE <> want THEN
      RAISE EXCEPTION 'FAIL %: expected SQLSTATE %, got % (%)', label, want, SQLSTATE, SQLERRM;
    END IF;
    RAISE NOTICE 'ok   % -> % %', label, SQLSTATE, SQLERRM;
    RETURN;
  END;
  RAISE EXCEPTION 'FAIL %: statement succeeded but should have failed with %', label, want;
END $$;
-- helper: 32-byte hash of a text (calls pg_catalog.sha256; a bare sha256('x') would be a cast to the yapbet.sha256 domain)
CREATE FUNCTION pg_temp.h(x text) RETURNS bytea LANGUAGE sql IMMUTABLE AS $$ SELECT pg_catalog.sha256(convert_to(x, 'UTF8')) $$;
SET client_min_messages = notice;

-- ---------------------------------------------------------------------------------------------------
-- 1. Fixture, written entirely as yapbet_app (proves the runtime grants are sufficient)
-- ---------------------------------------------------------------------------------------------------
SET ROLE yapbet_app;

INSERT INTO app_user (id, email, display_name, locale, age_confirmed_at, age_threshold, terms_version, terms_accepted_at) VALUES
  ('00000000-0000-7000-8000-000000000001', 'alice@example.test', 'Alice', 'en', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000002', 'bob@example.test',   'Bob',   'en', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000003', 'carol@example.test', 'Carol', 'ru', now(), 18, 't1', now());
INSERT INTO community (id, name, language, created_by_user_id) VALUES
  ('00000000-0000-7000-8000-0000000000c1', 'Smoke', 'en', '00000000-0000-7000-8000-000000000001');
INSERT INTO community_policy (community_id, version, allowance, min_stake, stake_cap, dispute_window_s, created_by_user_id)
  VALUES ('00000000-0000-7000-8000-0000000000c1', 1, 1000, 1, 250, 172800, '00000000-0000-7000-8000-000000000001');
INSERT INTO membership (community_id, user_id, role) VALUES
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 'OWNER'),
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'MEMBER'),
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000003', 'MEMBER');
INSERT INTO membership_cmid (community_id, user_id, key_version, cmid) VALUES
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 1, 'cmid-a'),
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, 'cmid-b'),
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000003', 1, 'cmid-c');
INSERT INTO log_head (community_id) VALUES ('00000000-0000-7000-8000-0000000000c1');
INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, visibility, ambiguity_rule,
                    status, close_at, resolve_by, opened_at, last_event_at, created_at, next_due_at) VALUES
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1', 1,
   '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000003', 'OPEN', 'INVALID',
   'OPEN', now() + interval '1 day', now() + interval '2 days', now(), now(), now(), now() + interval '1 day'),
  ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-0000000000c1', 1,
   '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000003', 'NAMES_HIDDEN', 'INVALID',
   'OPEN', now() + interval '1 day', now() + interval '2 days', now(), now(), now(), now() + interval '1 day');
INSERT INTO market_rules (market_id, version, community_id, question, yes_means, source_text, author_user_id, created_at, commitment_hash)
  VALUES ('00000000-0000-7000-8000-0000000000a1', 1, '00000000-0000-7000-8000-0000000000c1', 'Will it rain?', 'Rain at noon',
          'Weather service', '00000000-0000-7000-8000-000000000003', now(), pg_temp.h('r1'));
INSERT INTO ledger_account (id, community_id, kind, user_id, market_id) VALUES
  ('00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', 'ISSUANCE', NULL, NULL),
  ('00000000-0000-7000-8000-0000000001f1', '00000000-0000-7000-8000-0000000000c1', 'MEMBER', '00000000-0000-7000-8000-000000000001', NULL),
  ('00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1', 'MEMBER', '00000000-0000-7000-8000-000000000002', NULL),
  ('00000000-0000-7000-8000-0000000001f3', '00000000-0000-7000-8000-0000000000c1', 'MEMBER', '00000000-0000-7000-8000-000000000003', NULL),
  ('00000000-0000-7000-8000-0000000001e1', '00000000-0000-7000-8000-0000000000c1', 'MARKET_ESCROW', NULL, '00000000-0000-7000-8000-0000000000a1'),
  ('00000000-0000-7000-8000-0000000001e2', '00000000-0000-7000-8000-0000000000c1', 'MARKET_ESCROW', NULL, '00000000-0000-7000-8000-0000000000a2');

-- ---------------------------------------------------------------------------------------------------
-- 2. Balanced postings commit: two allowances, one stake
-- ---------------------------------------------------------------------------------------------------
BEGIN;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001f0','00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
  ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE',
   'allowance:c1:u1', now(), '00000000-0000-7000-8000-000000000001');
INSERT INTO entry (posting_id, account_id, community_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', -1000),
  ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000001f1', '00000000-0000-7000-8000-0000000000c1',  1000);
COMMIT;

BEGIN;
INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
  ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE',
   'allowance:c1:u2', now(), '00000000-0000-7000-8000-000000000002');
INSERT INTO entry (posting_id, account_id, community_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', -1000),
  ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1',  1000);
COMMIT;

BEGIN;
SELECT id FROM market WHERE id = '00000000-0000-7000-8000-0000000000a1' FOR UPDATE;
UPDATE market SET last_seq = 1, last_event_at = greatest(clock_timestamp(), last_event_at)
 WHERE id = '00000000-0000-7000-8000-0000000000a1';
INSERT INTO market_position (market_id, user_id, community_id, side, participant_no, first_seq, pmid, created_at) VALUES
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000000c1',
   'YES', 1, 1, 'pmid-a', now());
INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake) VALUES
  ('00000000-0000-7000-8000-000000000201', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
   '00000000-0000-7000-8000-000000000001', 1, now(), 'YES', 100);
INSERT INTO posting (id, community_id, kind, idempotency_key, t, market_id, prediction_id, user_id) VALUES
  ('00000000-0000-7000-8000-000000000103', '00000000-0000-7000-8000-0000000000c1', 'STAKE',
   'stake:00000000-0000-7000-8000-000000000201', now(), '00000000-0000-7000-8000-0000000000a1',
   '00000000-0000-7000-8000-000000000201', '00000000-0000-7000-8000-000000000001');
INSERT INTO entry (posting_id, account_id, community_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000103', '00000000-0000-7000-8000-0000000001f1', '00000000-0000-7000-8000-0000000000c1', -100),
  ('00000000-0000-7000-8000-000000000103', '00000000-0000-7000-8000-0000000001e1', '00000000-0000-7000-8000-0000000000c1',  100);
COMMIT;

DO $$
DECLARE b bigint[];
BEGIN
  SELECT array_agg(balance ORDER BY id) INTO b FROM ledger_account;
  -- order: e1 (market a1), e2 (market a2), f0 (issuance), f1 (u1), f2 (u2), f3 (u3)
  IF b <> ARRAY[100, 0, -2000, 900, 1000, 0]::bigint[] THEN RAISE EXCEPTION 'FAIL balances %', b; END IF;
  IF (SELECT sum(balance) FROM ledger_account) <> 0 THEN RAISE EXCEPTION 'FAIL community sum'; END IF;
  RAISE NOTICE 'ok   balanced postings committed; balances %', b;
END $$;

-- ---------------------------------------------------------------------------------------------------
-- 3. Unbalanced posting is rejected at a real COMMIT (deferred constraint trigger)
-- ---------------------------------------------------------------------------------------------------
\set ON_ERROR_STOP off
BEGIN;
INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
  ('00000000-0000-7000-8000-000000000104', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE',
   'allowance:c1:u3', now(), '00000000-0000-7000-8000-000000000003');
INSERT INTO entry (posting_id, account_id, community_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000104', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', -1000),
  ('00000000-0000-7000-8000-000000000104', '00000000-0000-7000-8000-0000000001f3', '00000000-0000-7000-8000-0000000000c1',  1001);
COMMIT;
\set ON_ERROR_STOP on
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM posting WHERE id = '00000000-0000-7000-8000-000000000104') THEN
    RAISE EXCEPTION 'FAIL unbalanced posting was committed';
  END IF;
  IF (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001f3') <> 0 THEN
    RAISE EXCEPTION 'FAIL balance changed by a rolled-back posting';
  END IF;
  RAISE NOTICE 'ok   unbalanced posting rolled back at COMMIT';
END $$;

-- ---------------------------------------------------------------------------------------------------
-- 4. Ledger rules (each in its own sub-transaction)
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('unbalanced posting (immediate)', $q$
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
    ('00000000-0000-7000-8000-000000000105', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE', 'k105', now(), '00000000-0000-7000-8000-000000000003');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000105', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', -5),
                           ('00000000-0000-7000-8000-000000000105', '00000000-0000-7000-8000-0000000001f3', '00000000-0000-7000-8000-0000000000c1', 4);
$q$, '23514');

SELECT pg_temp.expect_error('posting with a single entry', $q$
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
    ('00000000-0000-7000-8000-000000000106', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE', 'k106', now(), '00000000-0000-7000-8000-000000000003');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000106', '00000000-0000-7000-8000-0000000001f3', '00000000-0000-7000-8000-0000000000c1', 5);
$q$, '23514');

SELECT pg_temp.expect_error('negative member balance (stake above balance)', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 2, 2, 'pmid-b', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000202', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 2, now(), 'NO', 1001);
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000107', '00000000-0000-7000-8000-0000000000c1', 'STAKE', 'k107', now(),
     '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000202', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000107', '00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1', -1001),
                           ('00000000-0000-7000-8000-000000000107', '00000000-0000-7000-8000-0000000001e1', '00000000-0000-7000-8000-0000000000c1', 1001);
$q$, '23514');

SELECT pg_temp.expect_error('allowance may not credit an escrow account (shape)', $q$
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
    ('00000000-0000-7000-8000-000000000108', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE', 'k108', now(), '00000000-0000-7000-8000-000000000003');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000108', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', -5),
                           ('00000000-0000-7000-8000-000000000108', '00000000-0000-7000-8000-0000000001e2', '00000000-0000-7000-8000-0000000000c1', 5);
$q$, '23514');

SELECT pg_temp.expect_error('stake may not credit the issuance account (redistribution must not issue)', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, 1, 'pmid-b2', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000203', '00000000-0000-7000-8000-0000000000a2',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, now(), 'NO', 5);
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000109', '00000000-0000-7000-8000-0000000000c1', 'STAKE', 'k109', now(),
     '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000203', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000109', '00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1', -5),
                           ('00000000-0000-7000-8000-000000000109', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', 5);
$q$, '23514');

SELECT pg_temp.expect_error('stake into another market''s escrow', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, 1, 'pmid-b2', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000204', '00000000-0000-7000-8000-0000000000a2',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, now(), 'NO', 5);
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000110', '00000000-0000-7000-8000-0000000000c1', 'STAKE', 'k110', now(),
     '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000204', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000110', '00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1', -5),
                           ('00000000-0000-7000-8000-000000000110', '00000000-0000-7000-8000-0000000001e1', '00000000-0000-7000-8000-0000000000c1', 5);
$q$, '23514');

SELECT pg_temp.expect_error('correction may not debit a member', $q$
  INSERT INTO correction (id, community_id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000301', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 10,
     'reversal attempt that must be rejected', 'INC-1', '00000000-0000-7000-8000-000000000001', now());
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, correction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000000c1', 'CORRECTION', 'correction:301', now(),
     '00000000-0000-7000-8000-000000000301', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1', -10),
                           ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001f0', '00000000-0000-7000-8000-0000000000c1', 10);
$q$, '23514');

SELECT pg_temp.expect_error('entry added to a posting of an earlier transaction', $q$
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000001f3', '00000000-0000-7000-8000-0000000000c1', 1);
$q$, '23000');

SELECT pg_temp.expect_error('duplicate idempotency key on a posting', $q$
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id) VALUES
    ('00000000-0000-7000-8000-000000000112', '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE', 'allowance:c1:u1', now(), '00000000-0000-7000-8000-000000000001');
$q$, '23505');

SELECT pg_temp.expect_error('second side for the same member (REQ-P1)', $q$
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000205', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 9, now(), 'NO', 5);
$q$, '23503');

-- ---------------------------------------------------------------------------------------------------
-- 5. Privileges: yapbet_app cannot change or delete facts or balances
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('app UPDATE posting',  $q$ UPDATE posting SET t = now() $q$, '42501');
SELECT pg_temp.expect_error('app UPDATE entry',    $q$ UPDATE entry SET amount = amount $q$, '42501');
SELECT pg_temp.expect_error('app DELETE entry',    $q$ DELETE FROM entry $q$, '42501');
SELECT pg_temp.expect_error('app UPDATE prediction', $q$ UPDATE prediction SET stake = 1 $q$, '42501');
SELECT pg_temp.expect_error('app DELETE log_entry', $q$ DELETE FROM log_entry $q$, '42501');
SELECT pg_temp.expect_error('app TRUNCATE posting', $q$ TRUNCATE posting CASCADE $q$, '42501');
SELECT pg_temp.expect_error('app UPDATE balance',  $q$ UPDATE ledger_account SET balance = 1000000 $q$, '42501');
SELECT pg_temp.expect_error('app sets posting.created_txid',
  $q$ INSERT INTO posting (id, community_id, kind, idempotency_key, t, user_id, created_txid) VALUES
      (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', 'ALLOWANCE', 'kx', now(), '00000000-0000-7000-8000-000000000003', '1') $q$, '42501');
SELECT pg_temp.expect_error('app SELECT FOR UPDATE on ledger_account (must use ledger_lock_accounts)',
  $q$ SELECT * FROM ledger_account FOR UPDATE $q$, '42501');

-- ---------------------------------------------------------------------------------------------------
-- 6. State guards
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('illegal market transition OPEN -> PROPOSED',
  $q$ UPDATE market SET status = 'PROPOSED' WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23514');
SELECT pg_temp.expect_error('immutable market.close_at',
  $q$ UPDATE market SET close_at = close_at + interval '1 hour' WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23000');
SELECT pg_temp.expect_error('market SETTLED without settlement and with escrow 100',
  $q$ UPDATE market SET status = 'SETTLED', ended_at = now(), next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23514');

-- ---------------------------------------------------------------------------------------------------
-- 7. Settle market a1 (one-sided: only YES, outcome YES -> ONE_SIDED_REFUND / NO_LOSING_STAKE)
-- ---------------------------------------------------------------------------------------------------
BEGIN;
SELECT id FROM market WHERE id = '00000000-0000-7000-8000-0000000000a1' FOR UPDATE;
UPDATE market SET status = 'CLOSED' WHERE id = '00000000-0000-7000-8000-0000000000a1';
INSERT INTO resolution (id, community_id, market_id, proposer_user_id, outcome, t, window_ends_at) VALUES
  ('00000000-0000-7000-8000-000000000401', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1',
   '00000000-0000-7000-8000-000000000003', 'YES', now(), now() + interval '48 hours');
INSERT INTO evidence_item (id, community_id, resolution_id, added_by_user_id, kind, note, content_hash, created_at) VALUES
  ('00000000-0000-7000-8000-000000000501', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000401',
   '00000000-0000-7000-8000-000000000003', 'NOTE', 'It rained, photo in chat', pg_temp.h('note'), now());
UPDATE market SET status = 'PROPOSED' WHERE id = '00000000-0000-7000-8000-0000000000a1';
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001e1','00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO posting (id, community_id, kind, idempotency_key, t, market_id) VALUES
  ('00000000-0000-7000-8000-000000000113', '00000000-0000-7000-8000-0000000000c1', 'REFUND',
   'settle:00000000-0000-7000-8000-0000000000a1', now(), '00000000-0000-7000-8000-0000000000a1');
INSERT INTO entry VALUES
  ('00000000-0000-7000-8000-000000000113', '00000000-0000-7000-8000-0000000001e1', '00000000-0000-7000-8000-0000000000c1', -100),
  ('00000000-0000-7000-8000-000000000113', '00000000-0000-7000-8000-0000000001f1', '00000000-0000-7000-8000-0000000000c1',  100);
INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, resolution_id, scored,
                        total, eligible_total, late_refund_total, winning_pool, losing_pool, residual, posting_id,
                        input_commitment, output_commitment, t) VALUES
  ('00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1',
   'ONE_SIDED_REFUND', 'NO_LOSING_STAKE', 'YES', '00000000-0000-7000-8000-000000000401', true,
   100, 100, 0, 100, 0, 0, '00000000-0000-7000-8000-000000000113', pg_temp.h('in'), pg_temp.h('out'), now());
INSERT INTO settlement_line VALUES
  ('00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-000000000001', 'YES', 100, 100, 100, 0, 0, 100);
UPDATE market SET status = 'SETTLED', ended_at = now(), next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000a1';
COMMIT;
DO $$ BEGIN
  IF (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001e1') <> 0 THEN RAISE EXCEPTION 'FAIL escrow'; END IF;
  RAISE NOTICE 'ok   market settled; escrow 0';
END $$;

SELECT pg_temp.expect_error('second settlement for the same market', $q$
  INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, void_cause, scored,
     total, eligible_total, late_refund_total, residual, input_commitment, output_commitment, t) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1',
     'EVENT_VOID', 'CANCELLED', 'CANCELLED', 'ADMIN_CANCELLED', false, 0, 0, 0, 0, pg_temp.h('a'), pg_temp.h('b'), now());
$q$, '23505');

SELECT pg_temp.expect_error('settled market cannot change state', $q$
  UPDATE market SET status = 'DISPUTED' WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23514');

SELECT pg_temp.expect_error('stake into a settled market escrow fails at commit', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 2, 2, 'pmid-b', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000206', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 2, now(), 'NO', 5);
  INSERT INTO posting (id, community_id, kind, idempotency_key, t, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000114', '00000000-0000-7000-8000-0000000000c1', 'STAKE', 'k114', now(),
     '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000206', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000114', '00000000-0000-7000-8000-0000000001f2', '00000000-0000-7000-8000-0000000000c1', -5),
                           ('00000000-0000-7000-8000-000000000114', '00000000-0000-7000-8000-0000000001e1', '00000000-0000-7000-8000-0000000000c1', 5);
$q$, '23514');

SELECT pg_temp.expect_error('settlement kind/reason mismatch', $q$
  INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, scored,
     total, eligible_total, late_refund_total, winning_pool, losing_pool, residual, input_commitment, output_commitment, t) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a2',
     'WINNER', 'NO_LOSING_STAKE', 'YES', true, 0, 0, 0, 0, 0, 0, pg_temp.h('a'), pg_temp.h('b'), now());
$q$, '23514');

-- ---------------------------------------------------------------------------------------------------
-- 8. Challenge arithmetic constraint A = floor(a*F/c)
-- ---------------------------------------------------------------------------------------------------
INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means, source_text,
                       proposer_side, a, c, accept_deadline, close_at, last_event_at, created_at, next_due_at) VALUES
  ('00000000-0000-7000-8000-0000000000b1', '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000001',
   '00000000-0000-7000-8000-000000000002', 'Snow by Friday', 'Any snow', 'Window', 'YES', 100, 60,
   now() + interval '1 day', now() + interval '2 days', now(), now(), now() + interval '1 day');
SELECT pg_temp.expect_error('challenge A must equal floor(a*F/c)', $q$
  UPDATE challenge SET status = 'ACCEPTED', f = 25, a_matched = 42, accepted_at = now() WHERE id = '00000000-0000-7000-8000-0000000000b1' $q$, '23514');
UPDATE challenge SET status = 'ACCEPTED', f = 25, a_matched = 41, accepted_at = now() WHERE id = '00000000-0000-7000-8000-0000000000b1';
SELECT pg_temp.expect_error('challenge F immutable after acceptance', $q$
  UPDATE challenge SET f = 30, a_matched = 50 WHERE id = '00000000-0000-7000-8000-0000000000b1' $q$, '23514');

-- ---------------------------------------------------------------------------------------------------
-- 9. Log chain: gap-free and hash-linked
-- ---------------------------------------------------------------------------------------------------
INSERT INTO log_entry (community_id, idx, entry_type, source_id, prev_hash, payload, entry_hash, logged_at) VALUES
  ('00000000-0000-7000-8000-0000000000c1', 0, 'COMMUNITY_CREATED', '00000000-0000-7000-8000-0000000000c1', pg_temp.h(''), '\x00', pg_temp.h('e0'), now()),
  ('00000000-0000-7000-8000-0000000000c1', 1, 'MARKET_OPENED', '00000000-0000-7000-8000-0000000000a1', pg_temp.h('e0'), '\x01', pg_temp.h('e1'), now());
SELECT pg_temp.expect_error('log gap (idx 3 after 1)', $q$
  INSERT INTO log_entry (community_id, idx, entry_type, source_id, prev_hash, payload, entry_hash, logged_at) VALUES
  ('00000000-0000-7000-8000-0000000000c1', 3, 'MARKET_CLOSED', '00000000-0000-7000-8000-0000000000a1', pg_temp.h('e1'), '\x03', pg_temp.h('e3'), now()) $q$, '23503');
SELECT pg_temp.expect_error('log prev_hash mismatch', $q$
  INSERT INTO log_entry (community_id, idx, entry_type, source_id, prev_hash, payload, entry_hash, logged_at) VALUES
  ('00000000-0000-7000-8000-0000000000c1', 2, 'MARKET_CLOSED', '00000000-0000-7000-8000-0000000000a1', pg_temp.h('zz'), '\x02', pg_temp.h('e2'), now()) $q$, '23503');
SELECT pg_temp.expect_error('log duplicate source', $q$
  INSERT INTO log_entry (community_id, idx, entry_type, source_id, prev_hash, payload, entry_hash, logged_at) VALUES
  ('00000000-0000-7000-8000-0000000000c1', 2, 'MARKET_OPENED', '00000000-0000-7000-8000-0000000000a1', pg_temp.h('e1'), '\x02', pg_temp.h('e2'), now()) $q$, '23505');

-- idempotency record: same (user, key) twice
INSERT INTO idempotency_record (user_id, key, method, route, fingerprint, response_status, response_body, expires_at) VALUES
  ('00000000-0000-7000-8000-000000000001', '00000000-0000-4000-8000-000000000001', 'POST', '/v1/markets/{id}/predictions',
   pg_temp.h('req'), 201, '{}', now() + interval '24 hours');
SELECT pg_temp.expect_error('idempotency key reused', $q$
  INSERT INTO idempotency_record (user_id, key, method, route, fingerprint, response_status, response_body, expires_at) VALUES
  ('00000000-0000-7000-8000-000000000001', '00000000-0000-4000-8000-000000000001', 'POST', '/v1/markets/{id}/predictions',
   pg_temp.h('other'), 201, '{}', now() + interval '24 hours') $q$, '23505');

SELECT pg_temp.expect_error('forecast_score brier_e4 must match probability and outcome', $q$
  INSERT INTO forecast_revision VALUES ('00000000-0000-7000-8000-000000000701', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 7, now(), 70, NULL);
  INSERT INTO forecast_score VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
    '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-000000000701',
    70, true, 901, false, '2026-12-02 10:00:00+00', '2026-Q4') $q$, '23514');

RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 10. Owner/superuser is also blocked by the append-only triggers; the maintenance role may only tombstone
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('owner UPDATE posting (trigger)', $q$ UPDATE posting SET t = now() $q$, '42501');
SELECT pg_temp.expect_error('owner DELETE settlement (trigger)', $q$ DELETE FROM settlement_line $q$, '42501');
SELECT pg_temp.expect_error('owner UPDATE balance directly (trigger)', $q$ UPDATE ledger_account SET balance = 0 $q$, '42501');
SELECT pg_temp.expect_error('owner TRUNCATE entry (trigger)', $q$ TRUNCATE entry $q$, '42501');

SET ROLE yapbet_maintenance;
UPDATE evidence_item SET note = NULL, erased_at = now() WHERE id = '00000000-0000-7000-8000-000000000501';
SELECT pg_temp.expect_error('maintenance may not rewrite text', $q$
  UPDATE evidence_item SET url = 'http://x' WHERE id = '00000000-0000-7000-8000-000000000501' $q$, '42501');
SELECT pg_temp.expect_error('maintenance may not touch non-PD columns', $q$
  UPDATE evidence_item SET content_hash = pg_temp.h('x') WHERE id = '00000000-0000-7000-8000-000000000501' $q$, '42501');
SELECT pg_temp.expect_error('maintenance may not touch the ledger', $q$ UPDATE posting SET t = now() $q$, '42501');
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 11. Invariant queries from accounting-invariants.md §7 return no violations
-- ---------------------------------------------------------------------------------------------------
DO $$
BEGIN
  IF EXISTS (SELECT community_id FROM ledger_account GROUP BY community_id HAVING sum(balance) <> 0) THEN
    RAISE EXCEPTION 'FAIL ACC-1 community sum';
  END IF;
  IF EXISTS (SELECT 1 FROM ledger_account a
              WHERE a.balance <> coalesce((SELECT sum(amount) FROM entry e WHERE e.account_id = a.id), 0)) THEN
    RAISE EXCEPTION 'FAIL ACC-9 cached balance';
  END IF;
  IF EXISTS (SELECT 1 FROM ledger_account a JOIN market m ON m.id = a.market_id
              WHERE m.status NOT IN ('SETTLED','REJECTED')
                AND a.balance <> (SELECT coalesce(sum(stake), 0) FROM prediction p WHERE p.market_id = m.id)) THEN
    RAISE EXCEPTION 'FAIL ACC-5 escrow = open stakes';
  END IF;
  RAISE NOTICE 'ok   invariant queries clean';
END $$;

\echo 'SMOKE TEST PASSED'
