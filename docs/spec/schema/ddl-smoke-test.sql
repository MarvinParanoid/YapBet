-- Smoke test for docs/spec/schema/ddl.sql. Run with psql as a superuser on a database where ddl.sql was applied:
--   psql -v ON_ERROR_STOP=1 -f ddl-smoke-test.sql
-- Every check either succeeds or raises; the last line prints 'SMOKE TEST PASSED'.
-- Deferred (commit-time) checks are exercised twice: with a real COMMIT (section 4) and, inside
-- sub-transactions, with SET CONSTRAINTS ALL IMMEDIATE, which fires the same deferred triggers early.
-- Amounts are yip (1 YAP = 1 000 000 yip). Roles: yapbet_app writes the ledger and wallet rows, yapbet_gateway
-- writes chain observations, intents and attempts; each is checked to be unable to do the other's writes.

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
-- helper: a well-formed testnet address made of one repeated Bech32 character (checksums are the application's job)
CREATE FUNCTION pg_temp.ad(c text) RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT 'tyap1q' || repeat(c, 58) $$;
SET client_min_messages = notice;

-- Address legend: h = hot reserve, a = anchor, f = testnet faucet, u/v = member wallets, s = stranger, n = new address.

-- ---------------------------------------------------------------------------------------------------
-- 0. Deployment bootstrap (owner): network identity and reserve addresses
-- ---------------------------------------------------------------------------------------------------
INSERT INTO chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee, account_creation_fee,
                           max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
  VALUES ('yapchain-testnet-2', pg_temp.h('genesis'), 2, 'tyap', 1000, 1000000, 128, 3600000, 1000000000, 9);
INSERT INTO reserve_address (address, role, nonce_baseline, next_nonce, balance_cap) VALUES
  (pg_temp.ad('h'), 'HOT', 0, 0, 5000000000),
  (pg_temp.ad('a'), 'ANCHOR', 0, 0, NULL);

-- ---------------------------------------------------------------------------------------------------
-- 1. Fixture, written entirely as yapbet_app (proves the runtime grants are sufficient)
-- ---------------------------------------------------------------------------------------------------
SET ROLE yapbet_app;

INSERT INTO app_user (id, email, display_name, locale, age_confirmed_at, age_threshold, terms_version, terms_accepted_at) VALUES
  ('00000000-0000-7000-8000-000000000001', 'alice@example.test', 'Alice', 'en', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000002', 'bob@example.test',   'Bob',   'en', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000003', 'carol@example.test', 'Carol', 'ru', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000009', 'op@example.test',    'Operator', 'en', now(), 18, 't1', now());
INSERT INTO staff_grant (user_id, role) VALUES ('00000000-0000-7000-8000-000000000009', 'OPERATOR');
INSERT INTO community (id, name, language, created_by_user_id) VALUES
  ('00000000-0000-7000-8000-0000000000c1', 'Smoke', 'en', '00000000-0000-7000-8000-000000000001');
INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s, created_by_user_id)
  VALUES ('00000000-0000-7000-8000-0000000000c1', 1, 10000, 25000000, 172800, '00000000-0000-7000-8000-000000000001');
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
-- singleton accounts (created by the baseline migration in production), member accounts (one per user, global),
-- market escrows (community attribution through the market)
INSERT INTO ledger_account (id, kind) VALUES
  ('00000000-0000-7000-8000-0000000001c0', 'CHAIN_RESERVE'),
  ('00000000-0000-7000-8000-0000000001c1', 'NETWORK_FEES'),
  ('00000000-0000-7000-8000-0000000001c2', 'SUSPENSE_DEPOSIT'),
  ('00000000-0000-7000-8000-0000000001c3', 'OPERATOR_EQUITY'),
  ('00000000-0000-7000-8000-0000000001c4', 'GRANT_BUDGET'),
  ('00000000-0000-7000-8000-0000000001c5', 'OPERATOR_FEES');
INSERT INTO ledger_account (id, kind, user_id) VALUES
  ('00000000-0000-7000-8000-0000000001f1', 'MEMBER', '00000000-0000-7000-8000-000000000001'),
  ('00000000-0000-7000-8000-0000000001f2', 'MEMBER', '00000000-0000-7000-8000-000000000002'),
  ('00000000-0000-7000-8000-0000000001f3', 'MEMBER', '00000000-0000-7000-8000-000000000003');
INSERT INTO ledger_account (id, kind, community_id, market_id) VALUES
  ('00000000-0000-7000-8000-0000000001e1', 'MARKET_ESCROW', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1'),
  ('00000000-0000-7000-8000-0000000001e2', 'MARKET_ESCROW', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a2');
INSERT INTO deposit_code (id, user_id, code) VALUES
  ('00000000-0000-7000-8000-0000000002c1', '00000000-0000-7000-8000-000000000001', 'AAAAAAAAAAAAAAAA'),
  ('00000000-0000-7000-8000-0000000002c2', '00000000-0000-7000-8000-000000000002', 'BBBBBBBBBBBBBBBB');
INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
  VALUES (1, 100000000, 20, 50, '00000000-0000-7000-8000-000000000009');

SELECT pg_temp.expect_error('a second singleton account (one chain reserve only)',
  $q$ INSERT INTO ledger_account (id, kind) VALUES (gen_random_uuid(), 'CHAIN_RESERVE') $q$, '23505');
SELECT pg_temp.expect_error('a second member account for a user (one global balance, D24)',
  $q$ INSERT INTO ledger_account (id, kind, user_id) VALUES (gen_random_uuid(), 'MEMBER', '00000000-0000-7000-8000-000000000001') $q$, '23505');
SELECT pg_temp.expect_error('app may not write chain observations (no fake deposits)', $q$
  INSERT INTO chain_tx (tx_id, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce)
  VALUES (pg_temp.h('fake'), 11, 9, 1700000000000, 'TRANSFER', pg_temp.ad('u'), pg_temp.ad('h'), 999999999, 1000, 7) $q$, '42501');
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 2. Chain observations, written as yapbet_gateway (chain_watcher): faucet funding and member deposits
-- ---------------------------------------------------------------------------------------------------
SET ROLE yapbet_gateway;
INSERT INTO chain_tx (tx_id, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo) VALUES
  (pg_temp.h('tx-fund-eq'), 10, 0, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'), 1000000000, 1001000, 0, 'yapbet:fund:equity'),
  (pg_temp.h('tx-fund-gb'), 10, 1, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'),  500000000, 1000, 1, 'yapbet:fund:grants'),
  (pg_temp.h('tx-fund-of'), 10, 2, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'),   10000000, 1000, 2, 'yapbet:fund:fees'),
  (pg_temp.h('tx-d1'),      11, 0, 1700000005000, 'TRANSFER', pg_temp.ad('u'), pg_temp.ad('h'),   25000000, 1000, 0, 'AAAAAAAAAAAAAAAA'),
  (pg_temp.h('tx-d2'),      11, 1, 1700000005000, 'TRANSFER', pg_temp.ad('v'), pg_temp.ad('h'),   10000000, 1000, 0, 'BBBBBBBBBBBBBBBB'),
  (pg_temp.h('tx-d3'),      12, 0, 1700000010000, 'TRANSFER', pg_temp.ad('s'), pg_temp.ad('h'),    5000000, 1000, 0, ''),
  (pg_temp.h('tx-d4'),      12, 1, 1700000010000, 'TRANSFER', pg_temp.ad('v'), pg_temp.ad('h'),    2000000, 1000, 1, 'BBBBBBBBBBBBBBBB');
UPDATE chain_network SET cursor_height = 12, cursor_block_hash = pg_temp.h('block-12'), cursor_updated_at = now();
SELECT pg_temp.expect_error('observation that touches no reserve address', $q$
  INSERT INTO chain_tx (tx_id, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce)
  VALUES (pg_temp.h('tx-other'), 12, 2, 1700000010000, 'TRANSFER', pg_temp.ad('u'), pg_temp.ad('v'), 5, 1000, 1) $q$, '23514');
SELECT pg_temp.expect_error('observed transactions are immutable',
  $q$ UPDATE chain_tx SET amount = amount + 1 WHERE tx_id = pg_temp.h('tx-d1') $q$, '42501');
SELECT pg_temp.expect_error('chain cursor never moves back',
  $q$ UPDATE chain_network SET cursor_height = 11 $q$, '23514');
SELECT pg_temp.expect_error('gateway may not write ledger postings', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id) VALUES (gen_random_uuid(), 'CORRECTION', 'kg', now(),
    '00000000-0000-7000-8000-000000000001') $q$, '42501');
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 3. Ingest as yapbet_app: funding, deposit credits, suspense; one stake. Each effect in its own transaction.
-- ---------------------------------------------------------------------------------------------------
SET ROLE yapbet_app;
BEGIN;
INSERT INTO deposit (id, tx_id, purpose, status) VALUES
  ('00000000-0000-7000-8000-000000000d01', pg_temp.h('tx-fund-eq'), 'OPERATOR_EQUITY', 'CREDITED'),
  ('00000000-0000-7000-8000-000000000d02', pg_temp.h('tx-fund-gb'), 'GRANT_BUDGET', 'CREDITED'),
  ('00000000-0000-7000-8000-000000000d03', pg_temp.h('tx-fund-of'), 'OPERATOR_FEES', 'CREDITED');
INSERT INTO posting (id, kind, idempotency_key, t, deposit_id, chain_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000101', 'OPERATOR_FUNDING', 'deposit:fund-eq', now(), '00000000-0000-7000-8000-000000000d01', pg_temp.h('tx-fund-eq')),
  ('00000000-0000-7000-8000-000000000102', 'GRANT_BUDGET_FUNDING', 'deposit:fund-gb', now(), '00000000-0000-7000-8000-000000000d02', pg_temp.h('tx-fund-gb')),
  ('00000000-0000-7000-8000-000000000103', 'OPERATOR_FUNDING', 'deposit:fund-of', now(), '00000000-0000-7000-8000-000000000d03', pg_temp.h('tx-fund-of'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000001c0', -1000000000),
  ('00000000-0000-7000-8000-000000000101', '00000000-0000-7000-8000-0000000001c3',  1000000000),
  ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000001c0',  -500000000),
  ('00000000-0000-7000-8000-000000000102', '00000000-0000-7000-8000-0000000001c4',   500000000),
  ('00000000-0000-7000-8000-000000000103', '00000000-0000-7000-8000-0000000001c0',   -10000000),
  ('00000000-0000-7000-8000-000000000103', '00000000-0000-7000-8000-0000000001c5',    10000000);
COMMIT;

BEGIN;
INSERT INTO deposit (id, tx_id, purpose, status, user_id, deposit_code_id) VALUES
  ('00000000-0000-7000-8000-000000000d11', pg_temp.h('tx-d1'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000002c1');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, chain_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000111', 'DEPOSIT_CREDIT', 'deposit:tx-d1', now(), '00000000-0000-7000-8000-000000000001',
   '00000000-0000-7000-8000-000000000d11', pg_temp.h('tx-d1'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001c0', -25000000),
  ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001f1',  25000000);
COMMIT;

BEGIN;
INSERT INTO deposit (id, tx_id, purpose, status, user_id, deposit_code_id) VALUES
  ('00000000-0000-7000-8000-000000000d12', pg_temp.h('tx-d2'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-0000000002c2');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, chain_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000112', 'DEPOSIT_CREDIT', 'deposit:tx-d2', now(), '00000000-0000-7000-8000-000000000002',
   '00000000-0000-7000-8000-000000000d12', pg_temp.h('tx-d2'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000112', '00000000-0000-7000-8000-0000000001c0', -10000000),
  ('00000000-0000-7000-8000-000000000112', '00000000-0000-7000-8000-0000000001f2',  10000000);
COMMIT;

BEGIN;   -- no valid code: suspense (accounting §4.2)
INSERT INTO deposit (id, tx_id, purpose, status) VALUES
  ('00000000-0000-7000-8000-000000000d13', pg_temp.h('tx-d3'), 'MEMBER', 'SUSPENSE');
INSERT INTO posting (id, kind, idempotency_key, t, deposit_id, chain_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000113', 'DEPOSIT_SUSPENSE', 'deposit:tx-d3', now(), '00000000-0000-7000-8000-000000000d13', pg_temp.h('tx-d3'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000113', '00000000-0000-7000-8000-0000000001c0', -5000000),
  ('00000000-0000-7000-8000-000000000113', '00000000-0000-7000-8000-0000000001c2',  5000000);
COMMIT;

BEGIN;
SELECT id FROM market WHERE id = '00000000-0000-7000-8000-0000000000a1' FOR UPDATE;
UPDATE market SET last_seq = 1, last_event_at = greatest(clock_timestamp(), last_event_at)
 WHERE id = '00000000-0000-7000-8000-0000000000a1';
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001e1','00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO market_position (market_id, user_id, community_id, side, participant_no, first_seq, pmid, created_at) VALUES
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000000c1',
   'YES', 1, 1, 'pmid-a', now());
INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake) VALUES
  ('00000000-0000-7000-8000-000000000201', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
   '00000000-0000-7000-8000-000000000001', 1, now(), 'YES', 100000);
INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
  ('00000000-0000-7000-8000-000000000121', 'STAKE', 'stake:00000000-0000-7000-8000-000000000201', now(),
   '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1',
   '00000000-0000-7000-8000-000000000201', '00000000-0000-7000-8000-000000000001');
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000121', '00000000-0000-7000-8000-0000000001f1', -100000),
  ('00000000-0000-7000-8000-000000000121', '00000000-0000-7000-8000-0000000001e1',  100000);
COMMIT;

DO $$
DECLARE b bigint[];
BEGIN
  SELECT array_agg(balance ORDER BY id) INTO b FROM ledger_account;
  -- order: c0 chain_reserve, c1 network_fees, c2 suspense, c3 equity, c4 grant budget, c5 fees, e1, e2, f1, f2, f3
  IF b <> ARRAY[-1550000000, 0, 5000000, 1000000000, 500000000, 10000000, 100000, 0, 24900000, 10000000, 0]::bigint[] THEN
    RAISE EXCEPTION 'FAIL balances %', b;
  END IF;
  IF (SELECT sum(balance) FROM ledger_account) <> 0 THEN RAISE EXCEPTION 'FAIL ledger sum'; END IF;
  RAISE NOTICE 'ok   funding, deposits, suspense and a stake committed; balances %', b;
END $$;

-- ---------------------------------------------------------------------------------------------------
-- 4. Unbalanced posting is rejected at a real COMMIT (deferred constraint trigger)
-- ---------------------------------------------------------------------------------------------------
\set ON_ERROR_STOP off
BEGIN;
INSERT INTO posting (id, kind, idempotency_key, t, actor_user_id, reason) VALUES
  ('00000000-0000-7000-8000-000000000131', 'OPERATOR_TRANSFER', 'optransfer:1', now(), '00000000-0000-7000-8000-000000000009',
   'top up the fee float for anchors (smoke test)');
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000131', '00000000-0000-7000-8000-0000000001c3', -1000),
  ('00000000-0000-7000-8000-000000000131', '00000000-0000-7000-8000-0000000001c5',  1001);
COMMIT;
\set ON_ERROR_STOP on
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM posting WHERE id = '00000000-0000-7000-8000-000000000131') THEN
    RAISE EXCEPTION 'FAIL unbalanced posting was committed';
  END IF;
  IF (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001c5') <> 10000000 THEN
    RAISE EXCEPTION 'FAIL balance changed by a rolled-back posting';
  END IF;
  RAISE NOTICE 'ok   unbalanced posting rolled back at COMMIT';
END $$;

-- ---------------------------------------------------------------------------------------------------
-- 5. Ledger rules (each in its own sub-transaction)
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('unbalanced posting (immediate)', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, actor_user_id, reason) VALUES
    ('00000000-0000-7000-8000-000000000132', 'OPERATOR_TRANSFER', 'k132', now(), '00000000-0000-7000-8000-000000000009', 'unbalanced operator transfer attempt');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000132', '00000000-0000-7000-8000-0000000001c3', -5),
                           ('00000000-0000-7000-8000-000000000132', '00000000-0000-7000-8000-0000000001c5', 4);
$q$, '23514');

SELECT pg_temp.expect_error('posting creating YAP: member credit without a matching debit', $q$
  INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000301', '00000000-0000-7000-8000-000000000003', 5,
     'credit without a debit must be rejected', 'INC-0', '00000000-0000-7000-8000-000000000009', now());
  INSERT INTO posting (id, kind, idempotency_key, t, correction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000133', 'CORRECTION', 'correction:301', now(), '00000000-0000-7000-8000-000000000301',
     '00000000-0000-7000-8000-000000000003');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000133', '00000000-0000-7000-8000-0000000001f3', 5);
$q$, '23514');

SELECT pg_temp.expect_error('posting creating YAP: correction drawn on the chain reserve instead of operator equity', $q$
  INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000302', '00000000-0000-7000-8000-000000000003', 5,
     'unbacked credit must be rejected here', 'INC-0', '00000000-0000-7000-8000-000000000009', now());
  INSERT INTO posting (id, kind, idempotency_key, t, correction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000134', 'CORRECTION', 'correction:302', now(), '00000000-0000-7000-8000-000000000302',
     '00000000-0000-7000-8000-000000000003');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000134', '00000000-0000-7000-8000-0000000001c0', -5),
                           ('00000000-0000-7000-8000-000000000134', '00000000-0000-7000-8000-0000000001f3', 5);
$q$, '23514');

SELECT pg_temp.expect_error('posting creating YAP: deposit credit larger than the executed transaction', $q$
  INSERT INTO deposit (id, tx_id, purpose, status, user_id) VALUES
    ('00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002');
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, chain_tx_id) VALUES
    ('00000000-0000-7000-8000-000000000135', 'DEPOSIT_CREDIT', 'deposit:tx-d4', now(), '00000000-0000-7000-8000-000000000002',
     '00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'));
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000135', '00000000-0000-7000-8000-0000000001c0', -2000001),
                           ('00000000-0000-7000-8000-000000000135', '00000000-0000-7000-8000-0000000001f2', 2000001);
$q$, '23514');

SELECT pg_temp.expect_error('deposit credited twice: second deposit row for the same transaction', $q$
  INSERT INTO deposit (id, tx_id, purpose, status, user_id) VALUES
    (gen_random_uuid(), pg_temp.h('tx-d1'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000001') $q$, '23505');

SELECT pg_temp.expect_error('deposit credited twice: second credit posting for the same transaction', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, chain_tx_id) VALUES
    (gen_random_uuid(), 'DEPOSIT_CREDIT', 'deposit:tx-d1:again', now(), '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-000000000d11', pg_temp.h('tx-d1')) $q$, '23505');

SELECT pg_temp.expect_error('deposit credited twice: suspense attribution of an already credited deposit', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id) VALUES
    (gen_random_uuid(), 'DEPOSIT_CREDIT', 'deposit:tx-d1:attribute', now(), '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-000000000d11') $q$, '23505');

SELECT pg_temp.expect_error('deposit marked CREDITED without its posting', $q$
  INSERT INTO deposit (id, tx_id, purpose, status, user_id) VALUES
    (gen_random_uuid(), pg_temp.h('tx-d4'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002') $q$, '23514');

SELECT pg_temp.expect_error('negative member balance (stake above balance)', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 2, 2, 'pmid-b', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000202', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 2, now(), 'NO', 10000001);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000136', 'STAKE', 'k136', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000202', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000136', '00000000-0000-7000-8000-0000000001f2', -10000001),
                           ('00000000-0000-7000-8000-000000000136', '00000000-0000-7000-8000-0000000001e1', 10000001);
$q$, '23514');

SELECT pg_temp.expect_error('stake may not credit the chain reserve (shape)', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, 1, 'pmid-b2', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000203', '00000000-0000-7000-8000-0000000000a2',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, now(), 'NO', 50000);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000137', 'STAKE', 'k137', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000203', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000137', '00000000-0000-7000-8000-0000000001f2', -50000),
                           ('00000000-0000-7000-8000-000000000137', '00000000-0000-7000-8000-0000000001c0', 50000);
$q$, '23514');

SELECT pg_temp.expect_error('stake into another market''s escrow', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, 1, 'pmid-b2', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000204', '00000000-0000-7000-8000-0000000000a2',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, now(), 'NO', 50000);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000138', 'STAKE', 'k138', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000204', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000138', '00000000-0000-7000-8000-0000000001f2', -50000),
                           ('00000000-0000-7000-8000-000000000138', '00000000-0000-7000-8000-0000000001e1', 50000);
$q$, '23514');

SELECT pg_temp.expect_error('correction that debits a member', $q$
  INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000303', '00000000-0000-7000-8000-000000000002', 10,
     'reversal attempt that must be rejected', 'INC-1', '00000000-0000-7000-8000-000000000009', now());
  INSERT INTO posting (id, kind, idempotency_key, t, correction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000139', 'CORRECTION', 'correction:303', now(),
     '00000000-0000-7000-8000-000000000303', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000139', '00000000-0000-7000-8000-0000000001f2', -10),
                           ('00000000-0000-7000-8000-000000000139', '00000000-0000-7000-8000-0000000001c3', 10);
$q$, '23514');

SELECT pg_temp.expect_error('correction larger than operator equity (no YAP is created)', $q$
  INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000304', '00000000-0000-7000-8000-000000000002', 1000000001,
     'compensation larger than equity must fail', 'INC-2', '00000000-0000-7000-8000-000000000009', now());
  INSERT INTO posting (id, kind, idempotency_key, t, correction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000140', 'CORRECTION', 'correction:304', now(),
     '00000000-0000-7000-8000-000000000304', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000140', '00000000-0000-7000-8000-0000000001c3', -1000000001),
                           ('00000000-0000-7000-8000-000000000140', '00000000-0000-7000-8000-0000000001f2', 1000000001);
$q$, '23514');

SELECT pg_temp.expect_error('entry added to a posting of an earlier transaction', $q$
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001f3', 1);
$q$, '23000');

SELECT pg_temp.expect_error('duplicate idempotency key on a posting', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id) VALUES
    (gen_random_uuid(), 'DEPOSIT_CREDIT', 'deposit:tx-d2', now(), '00000000-0000-7000-8000-000000000002',
     '00000000-0000-7000-8000-000000000d13') $q$, '23505');

SELECT pg_temp.expect_error('second side for the same member (REQ-P1)', $q$
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000205', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 9, now(), 'NO', 50000);
$q$, '23503');

-- the rejected deposit of tx-d4 is now ingested correctly (otherwise reconciliation would see an unprocessed inflow)
BEGIN;
INSERT INTO deposit (id, tx_id, purpose, status, user_id, deposit_code_id) VALUES
  ('00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-0000000002c2');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, chain_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000135', 'DEPOSIT_CREDIT', 'deposit:tx-d4', now(), '00000000-0000-7000-8000-000000000002',
   '00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'));
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000135', '00000000-0000-7000-8000-0000000001c0', -2000000),
                         ('00000000-0000-7000-8000-000000000135', '00000000-0000-7000-8000-0000000001f2', 2000000);
COMMIT;

-- ---------------------------------------------------------------------------------------------------
-- 6. Welcome grant: once per user, from the faucet-funded grant budget
-- ---------------------------------------------------------------------------------------------------
BEGIN;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001c4','00000000-0000-7000-8000-0000000001f3']::uuid[]);
INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
  ('00000000-0000-7000-8000-000000000e01', '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000e99',
   '00000000-0000-7000-8000-000000000001', 1, 100000000, 'CREDITED', now(), now());
INSERT INTO posting (id, kind, idempotency_key, t, user_id, grant_id) VALUES
  ('00000000-0000-7000-8000-000000000141', 'GRANT', 'grant:00000000-0000-7000-8000-000000000003', now(),
   '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000e01');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000141', '00000000-0000-7000-8000-0000000001c4', -100000000),
                         ('00000000-0000-7000-8000-000000000141', '00000000-0000-7000-8000-0000000001f3', 100000000);
COMMIT;
SELECT pg_temp.expect_error('grant twice: a second grant row for the user', $q$
  INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000003', gen_random_uuid(), '00000000-0000-7000-8000-000000000002',
     1, 100000000, 'CREDITED', now(), now()) $q$, '23505');
SELECT pg_temp.expect_error('grant twice: a second posting for the same grant', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, grant_id) VALUES
    (gen_random_uuid(), 'GRANT', 'grant:again', now(), '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000e01') $q$, '23505');
SELECT pg_temp.expect_error('grant CREDITED without its posting', $q$
  INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000002', gen_random_uuid(), '00000000-0000-7000-8000-000000000001',
     1, 100000000, 'CREDITED', now(), now()) $q$, '23514');

-- ---------------------------------------------------------------------------------------------------
-- 7. Withdrawal through the chain gateway: request -> approval -> obligation -> intent -> FINAL posting
--    Fee reserved with the account-creation surcharge; the address existed at signing (WD-2), so the member
--    gets the unused surcharge back in the final posting.
-- ---------------------------------------------------------------------------------------------------
INSERT INTO withdrawal_address (id, user_id, address) VALUES
  ('00000000-0000-7000-8000-0000000003a1', '00000000-0000-7000-8000-000000000001', pg_temp.ad('n'));
SELECT pg_temp.expect_error('withdrawal with net below 1 yip (WD-2)', $q$
  INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1', pg_temp.ad('n'),
     1000, 1000, 0, now()) $q$, '23514');
BEGIN;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at) VALUES
  ('00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1',
   pg_temp.ad('n'), 5000000, 1001000, 3999000, now());
INSERT INTO ledger_account (id, kind, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000001d1', 'PENDING_WITHDRAWAL', '00000000-0000-7000-8000-0000000003b1');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-000000000151', 'WITHDRAWAL_REQUEST', 'withdrawal:00000000-0000-7000-8000-0000000003b1:request', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000151', '00000000-0000-7000-8000-0000000001f1', -5000000),
                         ('00000000-0000-7000-8000-000000000151', '00000000-0000-7000-8000-0000000001d1', 5000000);
COMMIT;
UPDATE withdrawal SET status = 'COOLING_OFF', cooling_off_until = now() + interval '24 hours'
 WHERE id = '00000000-0000-7000-8000-0000000003b1';
UPDATE withdrawal SET status = 'APPROVED', approved_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000004b1', 'obligation:WITHDRAWAL:00000000-0000-7000-8000-0000000003b1', 'WITHDRAWAL',
   pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('n'), 3999000, 1001000, 'yb:w:7Q2K', '00000000-0000-7000-8000-0000000003b1');
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, transfer_purpose, created_by_user_id) VALUES
  ('00000000-0000-7000-8000-0000000004b2', 'obligation:RESERVE_TRANSFER:anchor-float-1', 'RESERVE_TRANSFER',
   pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('a'), 2000000, 1001000, 'yb:r:1', 'TOP_UP_ANCHOR', '00000000-0000-7000-8000-000000000009');
SELECT pg_temp.expect_error('reserve transfer whose roles do not fit its purpose', $q$
  INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, transfer_purpose, created_by_user_id) VALUES
    (gen_random_uuid(), 'obligation:RESERVE_TRANSFER:bad', 'RESERVE_TRANSFER', pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('a'),
     2000000, 1000, 'yb:r:2', 'TOP_UP_HOT', '00000000-0000-7000-8000-000000000009') $q$, '23514');
SELECT pg_temp.expect_error('a second obligation for the same withdrawal', $q$
  INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id) VALUES
    (gen_random_uuid(), 'obligation:WITHDRAWAL:x', 'WITHDRAWAL', pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('n'), 3999000, 1001000,
     'yb:w:x', '00000000-0000-7000-8000-0000000003b1') $q$, '23505');
SELECT pg_temp.expect_error('member cancel after APPROVED (WD-4)', $q$
  UPDATE withdrawal SET status = 'REJECTED', rejected_at = now(), reject_reason = 'MEMBER_CANCELLED'
   WHERE id = '00000000-0000-7000-8000-0000000003b1' $q$, '23514');
SELECT pg_temp.expect_error('app may not create intents', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 0) $q$, '42501');
RESET ROLE;

SET ROLE yapbet_gateway;
BEGIN;   -- bind (sender, nonce) once and persist it before signing
SELECT next_nonce FROM reserve_address WHERE address = pg_temp.ad('h') FOR UPDATE;
INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
  ('00000000-0000-7000-8000-0000000005b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 0);
UPDATE reserve_address SET next_nonce = 1 WHERE address = pg_temp.ad('h');
COMMIT;
SELECT pg_temp.expect_error('intent (sender, nonce) duplicate', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b2', pg_temp.ad('h'), 0) $q$, '23505');
SELECT pg_temp.expect_error('a second intent for the same obligation', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 5) $q$, '23505');
BEGIN;   -- sign: exact bytes persisted before any broadcast
INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, tx_id, signed_bytes, chain_id, fee, expires_at_ms) VALUES
  ('00000000-0000-7000-8000-0000000006b1', '00000000-0000-7000-8000-0000000005b1', 1, pg_temp.h('tx-w1'),
   decode(repeat('ab', 120), 'hex'), 'yapchain-testnet-2', 1000, 1700003600000);
UPDATE chain_intent SET status = 'SIGNED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b1';
COMMIT;
UPDATE chain_intent SET status = 'BROADCAST', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b1';
SELECT pg_temp.expect_error('re-signing while the first attempt is not proven unexecuted', $q$
  INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, tx_id, signed_bytes, chain_id, fee, expires_at_ms) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000005b1', 2, pg_temp.h('tx-w1-b'), decode(repeat('cd', 120), 'hex'),
     'yapchain-testnet-2', 1000, 1700007200000) $q$, '23514');
SELECT pg_temp.expect_error('NOT_EXECUTED without a non-execution proof', $q$
  UPDATE chain_intent SET status = 'NOT_EXECUTED' WHERE id = '00000000-0000-7000-8000-0000000005b1' $q$, '23514');
SELECT pg_temp.expect_error('a proof whose block is not later than the expiry', $q$
  UPDATE chain_intent_attempt SET proof_height = 30, proof_block_time_ms = 1700003600000, proof_nonce = 0, proven_at = now()
   WHERE id = '00000000-0000-7000-8000-0000000006b1' $q$, '23514');
SELECT pg_temp.expect_error('a proof with nonce(sender) > n proves nothing', $q$
  UPDATE chain_intent_attempt SET proof_height = 30, proof_block_time_ms = 1700003600001, proof_nonce = 1, proven_at = now()
   WHERE id = '00000000-0000-7000-8000-0000000006b1' $q$, '23514');
SELECT pg_temp.expect_error('the gateway cannot lift a freeze', $q$
  INSERT INTO system_flag (name, active, reason, set_by) VALUES ('withdrawals_frozen', false, 'lift', 'gateway') $q$, '42501');
INSERT INTO system_flag (name, active, reason, set_by) VALUES ('withdrawals_frozen', true, 'smoke: raise works', 'gateway');
-- the watcher sees the executed transfer in block 20 and the intent becomes FINAL
INSERT INTO chain_tx (tx_id, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo) VALUES
  (pg_temp.h('tx-w1'), 20, 0, 1700000100000, 'TRANSFER', pg_temp.ad('h'), pg_temp.ad('n'), 3999000, 1000, 0, 'yb:w:7Q2K');
UPDATE chain_network SET cursor_height = 20, cursor_block_hash = pg_temp.h('block-20'), cursor_updated_at = now();
UPDATE chain_intent SET status = 'FINAL', final_tx_id = pg_temp.h('tx-w1'), updated_at = now()
 WHERE id = '00000000-0000-7000-8000-0000000005b1';
SELECT pg_temp.expect_error('a FINAL intent is terminal', $q$
  UPDATE chain_intent SET status = 'HALTED', halted_reason = 'x' WHERE id = '00000000-0000-7000-8000-0000000005b1' $q$, '23514');
RESET ROLE;
UPDATE system_flag SET active = false, reason = 'smoke: lifted by the operator', set_by = 'yapbet-admin' WHERE name = 'withdrawals_frozen';

SET ROLE yapbet_app;
SELECT pg_temp.expect_error('app may not read signed transaction bytes',
  $q$ SELECT signed_bytes FROM chain_intent_attempt $q$, '42501');
SELECT pg_temp.expect_error('app may not change intents',
  $q$ UPDATE chain_intent SET status = 'HALTED', halted_reason = 'x' $q$, '42501');
SELECT pg_temp.expect_error('withdrawal final: network fee entry differs from the executed fee', $q$
  UPDATE withdrawal SET status = 'SENT', sent_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  UPDATE withdrawal SET status = 'FINAL', final_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, chain_tx_id) VALUES
    ('00000000-0000-7000-8000-000000000152', 'WITHDRAWAL_FINAL', 'withdrawal:00000000-0000-7000-8000-0000000003b1:final', now(),
     '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.h('tx-w1'));
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001d1', -5000000),
                           ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c0', 3999000),
                           ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c1', 1001000);
$q$, '23514');
SELECT pg_temp.expect_error('withdrawal final without the network-fee entry (shape)', $q$
  UPDATE withdrawal SET status = 'SENT', sent_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  UPDATE withdrawal SET status = 'FINAL', final_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, chain_tx_id) VALUES
    ('00000000-0000-7000-8000-000000000152', 'WITHDRAWAL_FINAL', 'withdrawal:00000000-0000-7000-8000-0000000003b1:final', now(),
     '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.h('tx-w1'));
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001d1', -5000000),
                           ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c0', 5000000);
$q$, '23514');
SELECT pg_temp.expect_error('withdrawal FINAL status without the final posting', $q$
  UPDATE withdrawal SET status = 'SENT', sent_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  UPDATE withdrawal SET status = 'FINAL', final_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
$q$, '23514');
BEGIN;   -- WD-3: pending -> chain_reserve (net) + network_fees (executed fee) + member (unused surcharge)
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001c0','00000000-0000-7000-8000-0000000001c1',
  '00000000-0000-7000-8000-0000000001d1','00000000-0000-7000-8000-0000000001f1']::uuid[]);
UPDATE withdrawal SET status = 'SENT', sent_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
UPDATE withdrawal SET status = 'FINAL', final_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, chain_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000152', 'WITHDRAWAL_FINAL', 'withdrawal:00000000-0000-7000-8000-0000000003b1:final', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.h('tx-w1'));
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001d1', -5000000),
                         ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c0', 3999000),
                         ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c1', 1000),
                         ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001f1', 1000000);
COMMIT;
SELECT pg_temp.expect_error('duplicate payout: a second final posting for the withdrawal', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, chain_tx_id) VALUES
    (gen_random_uuid(), 'WITHDRAWAL_FINAL', 'withdrawal:again', now(), '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.h('tx-w1')) $q$, '23505');
DO $$
BEGIN
  IF (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001d1') <> 0
     OR (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001f1') <> 20900000
     OR (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001c1') <> 1000 THEN
    RAISE EXCEPTION 'FAIL withdrawal final balances';
  END IF;
  RAISE NOTICE 'ok   withdrawal final: pending 0, member got the unused surcharge back, network fee 1000';
END $$;

-- ---------------------------------------------------------------------------------------------------
-- 8. Privileges: yapbet_app cannot change or delete facts or balances
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('app UPDATE posting',  $q$ UPDATE posting SET t = now() $q$, '42501');
SELECT pg_temp.expect_error('app UPDATE entry',    $q$ UPDATE entry SET amount = amount $q$, '42501');
SELECT pg_temp.expect_error('app DELETE entry',    $q$ DELETE FROM entry $q$, '42501');
SELECT pg_temp.expect_error('app UPDATE prediction', $q$ UPDATE prediction SET stake = 1 $q$, '42501');
SELECT pg_temp.expect_error('app DELETE log_entry', $q$ DELETE FROM log_entry $q$, '42501');
SELECT pg_temp.expect_error('app TRUNCATE posting', $q$ TRUNCATE posting CASCADE $q$, '42501');
SELECT pg_temp.expect_error('app UPDATE balance',  $q$ UPDATE ledger_account SET balance = 1000000 $q$, '42501');
SELECT pg_temp.expect_error('app sets posting.created_txid',
  $q$ INSERT INTO posting (id, kind, idempotency_key, t, user_id, created_txid) VALUES
      (gen_random_uuid(), 'CORRECTION', 'kx', now(), '00000000-0000-7000-8000-000000000003', '1') $q$, '42501');
SELECT pg_temp.expect_error('app SELECT FOR UPDATE on ledger_account (must use ledger_lock_accounts)',
  $q$ SELECT * FROM ledger_account FOR UPDATE $q$, '42501');

-- ---------------------------------------------------------------------------------------------------
-- 9. State guards; zero-stake forecasts
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('illegal market transition OPEN -> PROPOSED',
  $q$ UPDATE market SET status = 'PROPOSED' WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23514');
SELECT pg_temp.expect_error('immutable market.close_at',
  $q$ UPDATE market SET close_at = close_at + interval '1 hour' WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23000');
SELECT pg_temp.expect_error('market SETTLED without settlement and with escrow 100000',
  $q$ UPDATE market SET status = 'SETTLED', ended_at = now(), next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000a1' $q$, '23514');

BEGIN;   -- P3: Bob forecasts without a stake (no position, no posting)
SELECT id FROM market WHERE id = '00000000-0000-7000-8000-0000000000a1' FOR UPDATE;
UPDATE market SET last_seq = 2 WHERE id = '00000000-0000-7000-8000-0000000000a1';
INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability, stake_free) VALUES
  ('00000000-0000-7000-8000-000000000702', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
   '00000000-0000-7000-8000-000000000002', 2, now(), 35, true);
COMMIT;
SELECT pg_temp.expect_error('stake-free revision by a member who has a position', $q$
  INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability, stake_free) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-000000000001', 3, now(), 60, true) $q$, '23514');
SELECT pg_temp.expect_error('ordinary revision without a position', $q$
  INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-000000000003', 3, now(), 60) $q$, '23503');

-- ---------------------------------------------------------------------------------------------------
-- 10. Settle market a1 (one-sided: only YES, outcome YES -> ONE_SIDED_REFUND / NO_LOSING_STAKE)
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
INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id) VALUES
  ('00000000-0000-7000-8000-000000000161', 'REFUND', 'settle:00000000-0000-7000-8000-0000000000a1', now(),
   '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1');
INSERT INTO entry VALUES
  ('00000000-0000-7000-8000-000000000161', '00000000-0000-7000-8000-0000000001e1', -100000),
  ('00000000-0000-7000-8000-000000000161', '00000000-0000-7000-8000-0000000001f1',  100000);
INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, resolution_id, scored,
                        total, eligible_total, late_refund_total, winning_pool, losing_pool, residual, posting_id,
                        input_commitment, output_commitment, t) VALUES
  ('00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1',
   'ONE_SIDED_REFUND', 'NO_LOSING_STAKE', 'YES', '00000000-0000-7000-8000-000000000401', true,
   100000, 100000, 0, 100000, 0, 0, '00000000-0000-7000-8000-000000000161', pg_temp.h('in'), pg_temp.h('out'), now());
INSERT INTO settlement_line VALUES
  ('00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-000000000001', 'YES', 100000, 100000, 100000, 0, 0, 100000);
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
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000003',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 2, 3, 'pmid-c', now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000206', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000003', 3, now(), 'NO', 50000);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000162', 'STAKE', 'k162', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000206', '00000000-0000-7000-8000-000000000003');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000162', '00000000-0000-7000-8000-0000000001f3', -50000),
                           ('00000000-0000-7000-8000-000000000162', '00000000-0000-7000-8000-0000000001e1', 50000);
$q$, '23514');

SELECT pg_temp.expect_error('settlement kind/reason mismatch', $q$
  INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, scored,
     total, eligible_total, late_refund_total, winning_pool, losing_pool, residual, input_commitment, output_commitment, t) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a2',
     'WINNER', 'NO_LOSING_STAKE', 'YES', true, 0, 0, 0, 0, 0, 0, pg_temp.h('a'), pg_temp.h('b'), now());
$q$, '23514');

-- ---------------------------------------------------------------------------------------------------
-- 11. Challenge arithmetic constraint A = floor(a*F/c)  (a = 1 YAP, c = 0.6 YAP, F = 0.25 YAP -> A = 416 666)
-- ---------------------------------------------------------------------------------------------------
INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means, source_text,
                       proposer_side, a, c, accept_deadline, close_at, last_event_at, created_at, next_due_at) VALUES
  ('00000000-0000-7000-8000-0000000000b1', '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000001',
   '00000000-0000-7000-8000-000000000002', 'Snow by Friday', 'Any snow', 'Window', 'YES', 1000000, 600000,
   now() + interval '1 day', now() + interval '2 days', now(), now(), now() + interval '1 day');
SELECT pg_temp.expect_error('challenge A must equal floor(a*F/c)', $q$
  UPDATE challenge SET status = 'ACCEPTED', f = 250000, a_matched = 416667, accepted_at = now() WHERE id = '00000000-0000-7000-8000-0000000000b1' $q$, '23514');
UPDATE challenge SET status = 'ACCEPTED', f = 250000, a_matched = 416666, accepted_at = now() WHERE id = '00000000-0000-7000-8000-0000000000b1';
SELECT pg_temp.expect_error('challenge F immutable after acceptance', $q$
  UPDATE challenge SET f = 300000, a_matched = 500000 WHERE id = '00000000-0000-7000-8000-0000000000b1' $q$, '23514');

-- ---------------------------------------------------------------------------------------------------
-- 12. Log chain: gap-free and hash-linked; idempotency records; forecast scores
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

INSERT INTO idempotency_record (user_id, key, method, route, fingerprint, response_status, response_body, expires_at) VALUES
  ('00000000-0000-7000-8000-000000000001', '00000000-0000-4000-8000-000000000001', 'POST', '/v1/markets/{id}/predictions',
   pg_temp.h('req'), 201, '{}', now() + interval '24 hours');
SELECT pg_temp.expect_error('idempotency key reused', $q$
  INSERT INTO idempotency_record (user_id, key, method, route, fingerprint, response_status, response_body, expires_at) VALUES
  ('00000000-0000-7000-8000-000000000001', '00000000-0000-4000-8000-000000000001', 'POST', '/v1/markets/{id}/predictions',
   pg_temp.h('other'), 201, '{}', now() + interval '24 hours') $q$, '23505');

SELECT pg_temp.expect_error('forecast_score brier_e4 must match probability and outcome', $q$
  INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability) VALUES
    ('00000000-0000-7000-8000-000000000701', '00000000-0000-7000-8000-0000000000a1',
     '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 7, now(), 70);
  INSERT INTO forecast_score VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
    '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-000000000701',
    70, true, 901, false, '2026-12-02 10:00:00+00', '2026-Q4', false) $q$, '23514');
SELECT pg_temp.expect_error('forecast_score stake_free must match the predictions (REP-I7)', $q$
  INSERT INTO forecast_score VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
    '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-000000000702',
    35, true, 4225, false, '2026-12-02 10:00:00+00', '2026-Q4', false) $q$, '23514');
INSERT INTO forecast_score VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1',
  '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-000000000601', '00000000-0000-7000-8000-000000000702',
  35, true, 4225, false, '2026-12-02 10:00:00+00', '2026-Q4', true);

RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 13. Owner/superuser is also blocked by the append-only triggers; the maintenance role may only tombstone
-- ---------------------------------------------------------------------------------------------------
SELECT pg_temp.expect_error('owner UPDATE posting (trigger)', $q$ UPDATE posting SET t = now() $q$, '42501');
SELECT pg_temp.expect_error('owner DELETE settlement (trigger)', $q$ DELETE FROM settlement_line $q$, '42501');
SELECT pg_temp.expect_error('owner UPDATE balance directly (trigger)', $q$ UPDATE ledger_account SET balance = 0 $q$, '42501');
SELECT pg_temp.expect_error('owner TRUNCATE entry (trigger)', $q$ TRUNCATE entry $q$, '42501');
SELECT pg_temp.expect_error('community purge cannot delete ledger postings', $q$
  SET LOCAL yapbet.purge_community = '00000000-0000-7000-8000-0000000000c1';
  DELETE FROM posting WHERE community_id = '00000000-0000-7000-8000-0000000000c1' $q$, '42501');
SELECT pg_temp.expect_error('owner DELETE deposit (trigger)', $q$ DELETE FROM deposit $q$, '42501');
SELECT pg_temp.expect_error('owner rewrites an observed transaction (trigger)', $q$ UPDATE chain_tx SET fee = 0 $q$, '42501');

SET ROLE yapbet_maintenance;
UPDATE evidence_item SET note = NULL, erased_at = now() WHERE id = '00000000-0000-7000-8000-000000000501';
SELECT pg_temp.expect_error('maintenance may not rewrite text', $q$
  UPDATE evidence_item SET url = 'http://x' WHERE id = '00000000-0000-7000-8000-000000000501' $q$, '42501');
SELECT pg_temp.expect_error('maintenance may not touch non-PD columns', $q$
  UPDATE evidence_item SET content_hash = pg_temp.h('x') WHERE id = '00000000-0000-7000-8000-000000000501' $q$, '42501');
SELECT pg_temp.expect_error('maintenance may not touch the ledger', $q$ UPDATE posting SET t = now() $q$, '42501');
SELECT pg_temp.expect_error('maintenance may not read signed bytes', $q$ SELECT signed_bytes FROM chain_intent_attempt $q$, '42501');
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 14. Invariant queries from accounting-invariants.md §7 return no violations; the reserve identity holds
-- ---------------------------------------------------------------------------------------------------
DO $$
DECLARE
  onchain numeric; mirror numeric; liabilities numeric;
BEGIN
  IF (SELECT sum(balance) FROM ledger_account) <> 0 THEN
    RAISE EXCEPTION 'FAIL ACC-1 ledger sum';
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
  -- the node's view, simulated from the observed executed transactions (inflows - outflows - fees of R)
  SELECT coalesce(sum(CASE WHEN r_in.address IS NOT NULL AND r_out.address IS NULL THEN t.amount ELSE 0 END), 0)
       - coalesce(sum(CASE WHEN r_out.address IS NOT NULL
                           THEN t.fee + (CASE WHEN r_in.address IS NULL THEN t.amount ELSE 0 END) ELSE 0 END), 0)
    INTO onchain
    FROM chain_tx t LEFT JOIN reserve_address r_in ON r_in.address = t.recipient
                    LEFT JOIN reserve_address r_out ON r_out.address = t.sender;
  SELECT -sum(balance) INTO mirror FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES');
  SELECT sum(balance) INTO liabilities FROM ledger_account WHERE kind NOT IN ('CHAIN_RESERVE','NETWORK_FEES');
  IF onchain <> mirror OR mirror <> liabilities THEN
    RAISE EXCEPTION 'FAIL reserve identity: on chain %, mirror %, liabilities + operator funds %', onchain, mirror, liabilities;
  END IF;
  IF EXISTS (SELECT 1 FROM chain_tx t WHERE NOT EXISTS (SELECT 1 FROM posting p WHERE p.chain_tx_id = t.tx_id)) THEN
    RAISE EXCEPTION 'FAIL ACC-15 an executed reserve transaction has no posting';
  END IF;
  RAISE NOTICE 'ok   invariant queries clean; reserve identity % = % = %', onchain, mirror, liabilities;
END $$;

\echo 'SMOKE TEST PASSED'
