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
-- helpers: deterministic stand-in signed bytes for a label, and their two identifiers (pinned interface R-1)
CREATE FUNCTION pg_temp.sb(x text) RETURNS bytea LANGUAGE sql IMMUTABLE AS $$ SELECT convert_to(rpad('signed:' || x, 96, '.'), 'UTF8') $$;
CREATE FUNCTION pg_temp.ytx(x text) RETURNS bytea LANGUAGE sql IMMUTABLE AS
  $$ SELECT pg_catalog.sha256('\x0b'::bytea || convert_to('YAP/txid/v1', 'UTF8') || pg_temp.sb(x)) $$;
CREATE FUNCTION pg_temp.ctx(x text) RETURNS bytea LANGUAGE sql IMMUTABLE AS $$ SELECT pg_catalog.sha256(pg_temp.sb(x)) $$;
-- helper: insert an attempt whose decoded fields are read from its obligation and intent (verification decoder stand-in)
CREATE FUNCTION pg_temp.att(p_id uuid, p_intent uuid, p_no int, p_label text, p_fee bigint, p_exp bigint,
                            p_amount_delta bigint DEFAULT 0) RETURNS void LANGUAGE sql AS $$
  INSERT INTO yapbet.chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash, signed_bytes, chain_id, fee,
         expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount, tx_memo, verified_at)
  SELECT p_id, i.id, p_no, pg_temp.ytx(p_label), pg_temp.ctx(p_label), pg_temp.sb(p_label), 'yapchain-testnet-2', p_fee,
         p_exp, o.sender, i.nonce, o.op, o.recipient, o.amount + p_amount_delta, o.memo, clock_timestamp()
    FROM yapbet.chain_intent i JOIN yapbet.chain_obligation o ON o.id = i.obligation_id WHERE i.id = p_intent;
$$;
SET client_min_messages = notice;

-- Address legend: h = hot reserve, c = cold reserve, a = anchor, f = testnet faucet, u/v = member wallets, s = stranger,
-- n = new address.

-- ---------------------------------------------------------------------------------------------------
-- 0. Deployment bootstrap (owner): network identity and reserve addresses
-- ---------------------------------------------------------------------------------------------------
-- the deployment mode record (revision 0012): without it every posting and the chain identity are refused (fail closed)
SELECT pg_temp.expect_error('no mode record: the chain identity is refused', $q$INSERT INTO chain_network (chain_id,
  genesis_hash, protocol_version, address_hrp, min_fee, account_creation_fee, max_memo_bytes, max_tx_ttl_ms,
  second_node_threshold, cursor_height) VALUES ('x', pg_temp.h('x'), 2, 'tyap', 1000, 1000000, 128, 3600000, 1, 0)$q$, '23514');
SELECT pg_temp.expect_error('STANDALONE is refused on a database with a (zero-balance) chain-kind account', $q$DO $do$ BEGIN
  INSERT INTO ledger_account (id, kind) VALUES (gen_random_uuid(), 'NETWORK_FEES');
  INSERT INTO deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap, provenance, provenance_detail)
    VALUES (1, 'INIT', 'STANDALONE', 'smoke-test', gen_random_uuid(), 1000, 'ADMIN_INIT', '{}');
END $do$$q$, '23514');
INSERT INTO deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap, provenance, provenance_detail)
  VALUES (1, 'INIT', 'YAPCHAIN_BACKED', 'smoke-test', gen_random_uuid(), NULL, 'ADMIN_INIT', '{}');
SELECT pg_temp.expect_error('the mode record is never updated', $q$UPDATE deployment_mode_event SET mode = 'STANDALONE', issuance_cap = 1$q$, '42501');
SELECT pg_temp.expect_error('the mode record is never deleted', $q$DELETE FROM deployment_mode_event$q$, '42501');
SELECT pg_temp.expect_error('there is exactly one mode record', $q$INSERT INTO deployment_mode_event (seq, kind, mode, operator_id,
  economy_id, issuance_cap, provenance, provenance_detail) VALUES (2, 'INIT', 'YAPCHAIN_BACKED', 'x', gen_random_uuid(), NULL, 'ADMIN_INIT', '{}')$q$, '23514');
INSERT INTO chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee, account_creation_fee,
                           max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
  VALUES ('yapchain-testnet-2', pg_temp.h('genesis'), 2, 'tyap', 1000, 1000000, 128, 3600000, 1000000000, 9);
INSERT INTO reserve_address (address, role, nonce_baseline, next_nonce, balance_cap) VALUES
  (pg_temp.ad('h'), 'HOT', 0, 0, 5000000000),
  (pg_temp.ad('c'), 'COLD', 0, 0, NULL),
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
  ('00000000-0000-7000-8000-0000000001c5', 'OPERATOR_FEES'),
  ('00000000-0000-7000-8000-0000000001c6', 'UNCLAIMED');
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
  INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce)
  VALUES (pg_temp.h('fake'), pg_temp.h('cb:fake'), 11, 9, 1700000000000, 'TRANSFER', pg_temp.ad('u'), pg_temp.ad('h'), 999999999, 1000, 7) $q$, '42501');
RESET ROLE;

-- ---------------------------------------------------------------------------------------------------
-- 2. Chain observations, written as yapbet_gateway (chain_watcher): faucet funding and member deposits
-- ---------------------------------------------------------------------------------------------------
SET ROLE yapbet_gateway;
INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo) VALUES
  (pg_temp.h('tx-fund-eq'), pg_temp.h('cb:tx-fund-eq'), 10, 0, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'), 1000000000, 1001000, 0, 'yapbet:fund:equity'),
  (pg_temp.h('tx-fund-gb'), pg_temp.h('cb:tx-fund-gb'), 10, 1, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'),  500000000, 1000, 1, 'yapbet:fund:grants'),
  (pg_temp.h('tx-fund-of'), pg_temp.h('cb:tx-fund-of'), 10, 2, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'),   10000000, 1000, 2, 'yapbet:fund:fees'),
  (pg_temp.h('tx-d1'), pg_temp.h('cb:tx-d1'),      11, 0, 1700000005000, 'TRANSFER', pg_temp.ad('u'), pg_temp.ad('h'),   25000000, 1000, 0, 'AAAAAAAAAAAAAAAA'),
  (pg_temp.h('tx-d2'), pg_temp.h('cb:tx-d2'),      11, 1, 1700000005000, 'TRANSFER', pg_temp.ad('v'), pg_temp.ad('h'),   10000000, 1000, 0, 'BBBBBBBBBBBBBBBB'),
  (pg_temp.h('tx-d3'), pg_temp.h('cb:tx-d3'),      12, 0, 1700000010000, 'TRANSFER', pg_temp.ad('s'), pg_temp.ad('h'),    5000000, 1000, 0, ''),
  (pg_temp.h('tx-d4'), pg_temp.h('cb:tx-d4'),      12, 1, 1700000010000, 'TRANSFER', pg_temp.ad('v'), pg_temp.ad('h'),    2000000, 1000, 1, 'BBBBBBBBBBBBBBBB');
UPDATE chain_network SET cursor_height = 12, cursor_block_hash = pg_temp.h('block-12'), cursor_updated_at = now();
SELECT pg_temp.expect_error('observation that touches no reserve address', $q$
  INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce)
  VALUES (pg_temp.h('tx-other'), pg_temp.h('cb:tx-other'), 12, 2, 1700000010000, 'TRANSFER', pg_temp.ad('u'), pg_temp.ad('v'), 5, 1000, 1) $q$, '23514');
SELECT pg_temp.expect_error('observed transactions are immutable',
  $q$ UPDATE chain_tx SET amount = amount + 1 WHERE yap_tx_id = pg_temp.h('tx-d1') $q$, '42501');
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
INSERT INTO deposit (id, yap_tx_id, purpose, status) VALUES
  ('00000000-0000-7000-8000-000000000d01', pg_temp.h('tx-fund-eq'), 'OPERATOR_EQUITY', 'CREDITED'),
  ('00000000-0000-7000-8000-000000000d02', pg_temp.h('tx-fund-gb'), 'GRANT_BUDGET', 'CREDITED'),
  ('00000000-0000-7000-8000-000000000d03', pg_temp.h('tx-fund-of'), 'OPERATOR_FEES', 'CREDITED');
INSERT INTO posting (id, kind, idempotency_key, t, deposit_id, yap_tx_id) VALUES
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
INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id, deposit_code_id) VALUES
  ('00000000-0000-7000-8000-000000000d11', pg_temp.h('tx-d1'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000002c1');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, yap_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000111', 'DEPOSIT_CREDIT', 'deposit:tx-d1', now(), '00000000-0000-7000-8000-000000000001',
   '00000000-0000-7000-8000-000000000d11', pg_temp.h('tx-d1'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001c0', -25000000),
  ('00000000-0000-7000-8000-000000000111', '00000000-0000-7000-8000-0000000001f1',  25000000);
COMMIT;

BEGIN;
INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id, deposit_code_id) VALUES
  ('00000000-0000-7000-8000-000000000d12', pg_temp.h('tx-d2'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-0000000002c2');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, yap_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000112', 'DEPOSIT_CREDIT', 'deposit:tx-d2', now(), '00000000-0000-7000-8000-000000000002',
   '00000000-0000-7000-8000-000000000d12', pg_temp.h('tx-d2'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000112', '00000000-0000-7000-8000-0000000001c0', -10000000),
  ('00000000-0000-7000-8000-000000000112', '00000000-0000-7000-8000-0000000001f2',  10000000);
COMMIT;

BEGIN;   -- no valid code: suspense (accounting §4.2)
INSERT INTO deposit (id, yap_tx_id, purpose, status) VALUES
  ('00000000-0000-7000-8000-000000000d13', pg_temp.h('tx-d3'), 'MEMBER', 'SUSPENSE');
INSERT INTO posting (id, kind, idempotency_key, t, deposit_id, yap_tx_id) VALUES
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
INSERT INTO market_pseudonym (market_id, user_id, community_id, label, pmid, created_at) VALUES
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000000c1',
   480213, 'pmid-a', now());
INSERT INTO market_position (market_id, user_id, community_id, side, first_seq, created_at) VALUES
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000000c1',
   'YES', 1, now());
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
  -- order: c0 chain_reserve, c1 network_fees, c2 suspense, c3 equity, c4 grant budget, c5 fees, c6 unclaimed, e1, e2, f1, f2, f3
  IF b <> ARRAY[-1550000000, 0, 5000000, 1000000000, 500000000, 10000000, 0, 100000, 0, 24900000, 10000000, 0]::bigint[] THEN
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
  INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES
    ('00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002');
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, yap_tx_id) VALUES
    ('00000000-0000-7000-8000-000000000135', 'DEPOSIT_CREDIT', 'deposit:tx-d4', now(), '00000000-0000-7000-8000-000000000002',
     '00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'));
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000135', '00000000-0000-7000-8000-0000000001c0', -2000001),
                           ('00000000-0000-7000-8000-000000000135', '00000000-0000-7000-8000-0000000001f2', 2000001);
$q$, '23514');

SELECT pg_temp.expect_error('deposit credited twice: second deposit row for the same transaction', $q$
  INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES
    (gen_random_uuid(), pg_temp.h('tx-d1'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000001') $q$, '23505');

SELECT pg_temp.expect_error('deposit credited twice: second credit posting for the same transaction', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, yap_tx_id) VALUES
    (gen_random_uuid(), 'DEPOSIT_CREDIT', 'deposit:tx-d1:again', now(), '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-000000000d11', pg_temp.h('tx-d1')) $q$, '23505');

SELECT pg_temp.expect_error('deposit credited twice: suspense attribution of an already credited deposit', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id) VALUES
    (gen_random_uuid(), 'DEPOSIT_CREDIT', 'deposit:tx-d1:attribute', now(), '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-000000000d11') $q$, '23505');

SELECT pg_temp.expect_error('deposit marked CREDITED without its posting', $q$
  INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES
    (gen_random_uuid(), pg_temp.h('tx-d4'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002') $q$, '23514');

SELECT pg_temp.expect_error('negative member balance (stake above balance)', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 195028, 'pmid-b', now());
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 2, now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000202', '00000000-0000-7000-8000-0000000000a1',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 2, now(), 'NO', 10000001);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000136', 'STAKE', 'k136', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000202', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000136', '00000000-0000-7000-8000-0000000001f2', -10000001),
                           ('00000000-0000-7000-8000-000000000136', '00000000-0000-7000-8000-0000000001e1', 10000001);
$q$, '23514');

SELECT pg_temp.expect_error('stake may not credit the chain reserve (shape)', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 266299, 'pmid-b2', now());
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000203', '00000000-0000-7000-8000-0000000000a2',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, now(), 'NO', 50000);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000137', 'STAKE', 'k137', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000203', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000137', '00000000-0000-7000-8000-0000000001f2', -50000),
                           ('00000000-0000-7000-8000-000000000137', '00000000-0000-7000-8000-0000000001c0', 50000);
$q$, '23514');

SELECT pg_temp.expect_error('stake into another market''s escrow', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 345489, 'pmid-b2', now());
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, now());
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
INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id, deposit_code_id) VALUES
  ('00000000-0000-7000-8000-000000000d14', pg_temp.h('tx-d4'), 'MEMBER', 'CREDITED', '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-0000000002c2');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id, yap_tx_id) VALUES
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
SELECT pg_temp.expect_error('reject after APPROVED without cancelling the obligation (ACC-23)', $q$
  UPDATE withdrawal SET status = 'REJECTED', rejected_at = now(), reject_reason = 'MEMBER_CANCELLED'
   WHERE id = '00000000-0000-7000-8000-0000000003b1' $q$, '23514');
-- staff review (SEC-W7, revision 0004): approval needs an APPROVED review; decided once, by staff, before approval;
-- a review rejection ends REJECTED / STAFF_REJECTED. Rolled back: only the guards are exercised here.
BEGIN;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at, review_required) VALUES
  ('00000000-0000-7000-8000-0000000003b2', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1',
   pg_temp.ad('n'), 1000000, 1000, 999000, now(), true),
  ('00000000-0000-7000-8000-0000000003b3', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1',
   pg_temp.ad('n'), 1000000, 1000, 999000, now(), true);
SELECT pg_temp.expect_error('a withdrawal inserted with a review decision (revision 0005)', $q$
  INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at, review_required,
                          review_decision, reviewed_by_user_id, reviewed_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1', pg_temp.ad('n'),
     1000000, 1000, 999000, now(), true, 'APPROVED', '00000000-0000-7000-8000-000000000009', now()) $q$, '23514');
SELECT pg_temp.expect_error('approval of a withdrawal under review without an APPROVED review (SEC-W7)', $q$
  UPDATE withdrawal SET status = 'APPROVED', approved_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b2' $q$, '23514');
SELECT pg_temp.expect_error('a review decided by the member, not staff', $q$
  UPDATE withdrawal SET review_decision = 'APPROVED', reviewed_by_user_id = '00000000-0000-7000-8000-000000000001',
         reviewed_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b2' $q$, '23514');
SELECT pg_temp.expect_error('a review decision without its time', $q$
  UPDATE withdrawal SET review_decision = 'APPROVED', reviewed_by_user_id = '00000000-0000-7000-8000-000000000009'
   WHERE id = '00000000-0000-7000-8000-0000000003b2' $q$, '23514');
SELECT pg_temp.expect_error('a required review cannot be dropped', $q$
  UPDATE withdrawal SET review_required = false WHERE id = '00000000-0000-7000-8000-0000000003b2' $q$, '23514');
UPDATE withdrawal SET review_decision = 'APPROVED', reviewed_by_user_id = '00000000-0000-7000-8000-000000000009',
       reviewed_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b2';
SELECT pg_temp.expect_error('the review decision is recorded once', $q$
  UPDATE withdrawal SET review_decision = 'REJECTED' WHERE id = '00000000-0000-7000-8000-0000000003b2' $q$, '23514');
UPDATE withdrawal SET status = 'APPROVED', approved_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b2';
SELECT pg_temp.expect_error('a review rejection that does not end the withdrawal STAFF_REJECTED', $q$
  UPDATE withdrawal SET review_decision = 'REJECTED', reviewed_by_user_id = '00000000-0000-7000-8000-000000000009',
         reviewed_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b3' $q$, '23514');
UPDATE withdrawal SET review_decision = 'REJECTED', reviewed_by_user_id = '00000000-0000-7000-8000-000000000009',
       reviewed_at = now(), status = 'REJECTED', rejected_at = now(), reject_reason = 'STAFF_REJECTED'
 WHERE id = '00000000-0000-7000-8000-0000000003b3';
DO $$ BEGIN RAISE NOTICE 'ok   staff review: approved after an APPROVED review; review rejection ends STAFF_REJECTED'; END $$;
ROLLBACK;
SELECT pg_temp.expect_error('app may not create intents', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 0) $q$, '42501');
RESET ROLE;

SET ROLE yapbet_gateway;
SELECT pg_temp.expect_error('nonce allocated without a signed attempt (nonce hole at commit)', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 0) $q$, '23514');
-- one transaction under the obligation lock: allocate (sender, nonce), sign, persist the exact bytes; then (outside the
-- database) journal append + fsync, then broadcast (state machines §11.3, gateway order G1–G4)
BEGIN;
SELECT count(*) FROM gateway_lock_obligation('00000000-0000-7000-8000-0000000004b1');
SELECT next_nonce FROM reserve_address WHERE address = pg_temp.ad('h') FOR UPDATE;
INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
  ('00000000-0000-7000-8000-0000000005b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 0);
UPDATE reserve_address SET next_nonce = 1 WHERE address = pg_temp.ad('h');
SELECT pg_temp.expect_error('decoded signed transaction differs from the obligation (amount)', $q$
  SELECT pg_temp.att(gen_random_uuid(), '00000000-0000-7000-8000-0000000005b1', 1, 'tx-w1-bad', 1000, 1700003600000, 1) $q$, '23514');
SELECT pg_temp.expect_error('fee outside the gateway limits (not min_fee or min_fee + creation)', $q$
  SELECT pg_temp.att(gen_random_uuid(), '00000000-0000-7000-8000-0000000005b1', 1, 'tx-w1-fee', 2000, 1700003600000) $q$, '23514');
SELECT pg_temp.expect_error('yap_tx_id that is not H_tag(YAP/txid/v1, bytes)', $q$
  INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash, signed_bytes, chain_id, fee,
     expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount, tx_memo, verified_at)
  VALUES (gen_random_uuid(), '00000000-0000-7000-8000-0000000005b1', 1, pg_temp.ctx('tx-w1'), pg_temp.ctx('tx-w1'),
     pg_temp.sb('tx-w1'), 'yapchain-testnet-2', 1000, 1700003600000, pg_temp.ad('h'), 0, 'TRANSFER', pg_temp.ad('n'),
     3999000, 'yb:w:7Q2K', now()) $q$, '23514');
SELECT pg_temp.att('00000000-0000-7000-8000-0000000006b1', '00000000-0000-7000-8000-0000000005b1', 1, 'tx-w1', 1000, 1700003600000);
UPDATE chain_intent SET status = 'SIGNED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b1';
COMMIT;
SELECT pg_temp.expect_error('a used nonce for another obligation (no live duplicate, no gap)', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b2', pg_temp.ad('h'), 0) $q$, '23514');
SELECT pg_temp.expect_error('a nonce above the allocator (gap)', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b2', pg_temp.ad('h'), 5) $q$, '23514');
SELECT pg_temp.expect_error('a second intent for the same obligation', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 1) $q$, '23505');
UPDATE chain_intent SET status = 'BROADCAST', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b1';
SELECT pg_temp.expect_error('re-signing while the first attempt is not proven unexecuted', $q$
  SELECT pg_temp.att(gen_random_uuid(), '00000000-0000-7000-8000-0000000005b1', 2, 'tx-w1-b', 1000, 1700007200000) $q$, '23514');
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
INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo) VALUES
  (pg_temp.ytx('tx-w1'), pg_temp.ctx('tx-w1'), 20, 0, 1700000100000, 'TRANSFER', pg_temp.ad('h'), pg_temp.ad('n'), 3999000, 1000, 0, 'yb:w:7Q2K');
UPDATE chain_network SET cursor_height = 20, cursor_block_hash = pg_temp.h('block-20'), cursor_updated_at = now();
UPDATE chain_intent SET status = 'FINAL', final_yap_tx_id = pg_temp.ytx('tx-w1'), updated_at = now()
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
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, yap_tx_id) VALUES
    ('00000000-0000-7000-8000-000000000152', 'WITHDRAWAL_FINAL', 'withdrawal:00000000-0000-7000-8000-0000000003b1:final', now(),
     '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.ytx('tx-w1'));
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001d1', -5000000),
                           ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c0', 3999000),
                           ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c1', 1001000);
$q$, '23514');
SELECT pg_temp.expect_error('withdrawal final without the network-fee entry (shape)', $q$
  UPDATE withdrawal SET status = 'SENT', sent_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  UPDATE withdrawal SET status = 'FINAL', final_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b1';
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, yap_tx_id) VALUES
    ('00000000-0000-7000-8000-000000000152', 'WITHDRAWAL_FINAL', 'withdrawal:00000000-0000-7000-8000-0000000003b1:final', now(),
     '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.ytx('tx-w1'));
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
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, yap_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000152', 'WITHDRAWAL_FINAL', 'withdrawal:00000000-0000-7000-8000-0000000003b1:final', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.ytx('tx-w1'));
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001d1', -5000000),
                         ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c0', 3999000),
                         ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001c1', 1000),
                         ('00000000-0000-7000-8000-000000000152', '00000000-0000-7000-8000-0000000001f1', 1000000);
COMMIT;
SELECT pg_temp.expect_error('duplicate payout: a second final posting for the withdrawal', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id, obligation_id, yap_tx_id) VALUES
    (gen_random_uuid(), 'WITHDRAWAL_FINAL', 'withdrawal:again', now(), '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-0000000003b1', '00000000-0000-7000-8000-0000000004b1', pg_temp.ytx('tx-w1')) $q$, '23505');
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
-- 7b. Cancellation of chain obligations (state machines §11.2/§11.3, ACC-23): no release from an ambiguous
--     obligation; cancel and signing serialised by the obligation row lock; grant caps; freezes
-- ---------------------------------------------------------------------------------------------------
-- w2: approved, cancelled by the member before anything was signed (NEVER_SIGNED) -> released at once
BEGIN;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at) VALUES
  ('00000000-0000-7000-8000-0000000003b2', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1',
   pg_temp.ad('n'), 2000000, 1000, 1999000, now());
INSERT INTO ledger_account (id, kind, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000001d2', 'PENDING_WITHDRAWAL', '00000000-0000-7000-8000-0000000003b2');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-000000000153', 'WITHDRAWAL_REQUEST', 'withdrawal:00000000-0000-7000-8000-0000000003b2:request', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b2');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000153', '00000000-0000-7000-8000-0000000001f1', -2000000),
                         ('00000000-0000-7000-8000-000000000153', '00000000-0000-7000-8000-0000000001d2', 2000000);
COMMIT;
UPDATE withdrawal SET status = 'APPROVED', approved_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b2';
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000004b3', 'obligation:WITHDRAWAL:00000000-0000-7000-8000-0000000003b2', 'WITHDRAWAL',
   pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('n'), 1999000, 1000, 'yb:w:w2', '00000000-0000-7000-8000-0000000003b2');
SELECT pg_temp.expect_error('release posting while the obligation is not cancelled (ACC-23)', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
    ('00000000-0000-7000-8000-000000000154', 'WITHDRAWAL_REJECT', 'withdrawal:00000000-0000-7000-8000-0000000003b2:reject', now(),
     '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b2');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000154', '00000000-0000-7000-8000-0000000001d2', -2000000),
                           ('00000000-0000-7000-8000-000000000154', '00000000-0000-7000-8000-0000000001f1', 2000000);
$q$, '23514');
SELECT pg_temp.expect_error('cancel request without signed bytes must cancel directly', $q$
  UPDATE chain_obligation SET cancel_state = 'CANCEL_REQUESTED', cancel_reason = 'MEMBER_CANCELLED', cancel_requested_at = now()
   WHERE id = '00000000-0000-7000-8000-0000000004b3' $q$, '23514');
BEGIN;   -- member cancel: withdrawal lock, obligation lock (the gateway's lock of record), release in one transaction
SELECT id FROM withdrawal WHERE id = '00000000-0000-7000-8000-0000000003b2' FOR UPDATE;
SELECT id FROM chain_obligation WHERE id = '00000000-0000-7000-8000-0000000004b3' FOR UPDATE;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001d2','00000000-0000-7000-8000-0000000001f1']::uuid[]);
UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancel_reason = 'MEMBER_CANCELLED', cancel_requested_at = now(),
       cancelled_at = now(), cancel_actor_user_id = '00000000-0000-7000-8000-000000000001'
 WHERE id = '00000000-0000-7000-8000-0000000004b3';
UPDATE withdrawal SET status = 'REJECTED', rejected_at = now(), reject_reason = 'MEMBER_CANCELLED'
 WHERE id = '00000000-0000-7000-8000-0000000003b2';
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-000000000154', 'WITHDRAWAL_REJECT', 'withdrawal:00000000-0000-7000-8000-0000000003b2:reject', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b2');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000154', '00000000-0000-7000-8000-0000000001d2', -2000000),
                         ('00000000-0000-7000-8000-000000000154', '00000000-0000-7000-8000-0000000001f1', 2000000);
COMMIT;
SELECT pg_temp.expect_error('a cancelled obligation cannot be revived',
  $q$ UPDATE chain_obligation SET cancel_state = 'NONE', cancel_reason = NULL, cancel_requested_at = NULL, cancelled_at = NULL
       WHERE id = '00000000-0000-7000-8000-0000000004b3' $q$, '23514');
SELECT pg_temp.expect_error('obligation terms are immutable',
  $q$ UPDATE chain_obligation SET amount = amount + 1 WHERE id = '00000000-0000-7000-8000-0000000004b3' $q$, '42501');
RESET ROLE;
SET ROLE yapbet_gateway;
SELECT pg_temp.expect_error('gateway allocates a nonce for a cancelled obligation', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b3', pg_temp.ad('h'), 1) $q$, '23514');
RESET ROLE;

-- w3: signed attempt, outcome UNKNOWN; staff rejects -> CANCEL_PENDING_PROOF; release only after the proof
SET ROLE yapbet_app;
BEGIN;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001f1']::uuid[]);
INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at) VALUES
  ('00000000-0000-7000-8000-0000000003b3', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003a1',
   pg_temp.ad('n'), 3000000, 1000, 2999000, now());
INSERT INTO ledger_account (id, kind, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000001d3', 'PENDING_WITHDRAWAL', '00000000-0000-7000-8000-0000000003b3');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-000000000155', 'WITHDRAWAL_REQUEST', 'withdrawal:00000000-0000-7000-8000-0000000003b3:request', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b3');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000155', '00000000-0000-7000-8000-0000000001f1', -3000000),
                         ('00000000-0000-7000-8000-000000000155', '00000000-0000-7000-8000-0000000001d3', 3000000);
COMMIT;
UPDATE withdrawal SET status = 'APPROVED', approved_at = now() WHERE id = '00000000-0000-7000-8000-0000000003b3';
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000004b4', 'obligation:WITHDRAWAL:00000000-0000-7000-8000-0000000003b3', 'WITHDRAWAL',
   pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('n'), 2999000, 1000, 'yb:w:w3', '00000000-0000-7000-8000-0000000003b3');
RESET ROLE;
SET ROLE yapbet_gateway;
BEGIN;
SELECT count(*) FROM gateway_lock_obligation('00000000-0000-7000-8000-0000000004b4');
SELECT next_nonce FROM reserve_address WHERE address = pg_temp.ad('h') FOR UPDATE;
INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
  ('00000000-0000-7000-8000-0000000005b4', '00000000-0000-7000-8000-0000000004b4', pg_temp.ad('h'), 1);
UPDATE reserve_address SET next_nonce = 2 WHERE address = pg_temp.ad('h');
SELECT pg_temp.att('00000000-0000-7000-8000-0000000006b4', '00000000-0000-7000-8000-0000000005b4', 1, 'tx-w3', 1000, 1700003600000);
UPDATE chain_intent SET status = 'SIGNED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b4';
COMMIT;
UPDATE chain_intent SET status = 'BROADCAST', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b4';
UPDATE chain_intent SET status = 'UNKNOWN', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b4';
RESET ROLE;
SET ROLE yapbet_app;
SELECT pg_temp.expect_error('staff rejection of an UNKNOWN withdrawal releases nothing (ACC-23)', $q$
  UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancel_reason = 'STAFF_REJECTED', cancel_requested_at = now(),
         cancelled_at = now() WHERE id = '00000000-0000-7000-8000-0000000004b4' $q$, '23514');
SELECT pg_temp.expect_error('withdrawal REJECTED while its attempt may still execute', $q$
  UPDATE withdrawal SET status = 'REJECTED', rejected_at = now(), reject_reason = 'STAFF_REJECTED'
   WHERE id = '00000000-0000-7000-8000-0000000003b3' $q$, '23514');
SELECT pg_temp.expect_error('CANCEL_PENDING_PROOF without the obligation cancel request', $q$
  UPDATE withdrawal SET status = 'CANCEL_PENDING_PROOF', cancel_requested_at = now(), cancel_reason = 'STAFF_REJECTED'
   WHERE id = '00000000-0000-7000-8000-0000000003b3' $q$, '23514');
BEGIN;   -- staff rejection after signing: stop broadcasting, wait for proof or execution
SELECT id FROM withdrawal WHERE id = '00000000-0000-7000-8000-0000000003b3' FOR UPDATE;
SELECT id FROM chain_obligation WHERE id = '00000000-0000-7000-8000-0000000004b4' FOR UPDATE;
UPDATE chain_obligation SET cancel_state = 'CANCEL_REQUESTED', cancel_reason = 'STAFF_REJECTED', cancel_requested_at = now(),
       cancel_actor_user_id = '00000000-0000-7000-8000-000000000009' WHERE id = '00000000-0000-7000-8000-0000000004b4';
UPDATE withdrawal SET status = 'CANCEL_PENDING_PROOF', cancel_requested_at = now(), cancel_reason = 'STAFF_REJECTED'
 WHERE id = '00000000-0000-7000-8000-0000000003b3';
COMMIT;
SELECT pg_temp.expect_error('release posting while CANCEL_PENDING_PROOF', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
    ('00000000-0000-7000-8000-000000000156', 'WITHDRAWAL_REJECT', 'withdrawal:00000000-0000-7000-8000-0000000003b3:reject', now(),
     '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b3');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000156', '00000000-0000-7000-8000-0000000001d3', -3000000),
                           ('00000000-0000-7000-8000-000000000156', '00000000-0000-7000-8000-0000000001f1', 3000000);
$q$, '23514');
RESET ROLE;
SET ROLE yapbet_gateway;
-- the proof: final block later than the expiry, nonce(hot) = 1 <= 1
UPDATE chain_intent_attempt SET proof_height = 31, proof_block_time_ms = 1700003600001, proof_nonce = 1, proven_at = now()
 WHERE id = '00000000-0000-7000-8000-0000000006b4';
UPDATE chain_intent SET status = 'NOT_EXECUTED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b4';
SELECT pg_temp.expect_error('replacement attempt after the cancel request', $q$
  SELECT pg_temp.att(gen_random_uuid(), '00000000-0000-7000-8000-0000000005b4', 2, 'tx-w3-b', 1000, 1700007200000) $q$, '23514');
SELECT pg_temp.expect_error('intent CANCELLED before its obligation is CANCELLED', $q$
  UPDATE chain_intent SET status = 'CANCELLED' WHERE id = '00000000-0000-7000-8000-0000000005b4' $q$, '23514');
RESET ROLE;
SET ROLE yapbet_app;
BEGIN;   -- proven not executed: obligation CANCELLED, withdrawal REJECTED, pending released
SELECT id FROM withdrawal WHERE id = '00000000-0000-7000-8000-0000000003b3' FOR UPDATE;
SELECT id FROM chain_obligation WHERE id = '00000000-0000-7000-8000-0000000004b4' FOR UPDATE;
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001d3','00000000-0000-7000-8000-0000000001f1']::uuid[]);
UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancelled_at = now() WHERE id = '00000000-0000-7000-8000-0000000004b4';
UPDATE withdrawal SET status = 'REJECTED', rejected_at = now(), reject_reason = 'STAFF_REJECTED'
 WHERE id = '00000000-0000-7000-8000-0000000003b3';
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-000000000156', 'WITHDRAWAL_REJECT', 'withdrawal:00000000-0000-7000-8000-0000000003b3:reject', now(),
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000003b3');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000156', '00000000-0000-7000-8000-0000000001d3', -3000000),
                         ('00000000-0000-7000-8000-000000000156', '00000000-0000-7000-8000-0000000001f1', 3000000);
COMMIT;
RESET ROLE;
SET ROLE yapbet_gateway;
-- the unused nonce 1 is not a hole: the intent becomes CANCELLED and nonce 1 is re-bound to the next obligation
UPDATE chain_intent SET status = 'CANCELLED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b4';
BEGIN;
SELECT count(*) FROM gateway_lock_obligation('00000000-0000-7000-8000-0000000004b2');
SELECT next_nonce FROM reserve_address WHERE address = pg_temp.ad('h') FOR UPDATE;
INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
  ('00000000-0000-7000-8000-0000000005b2', '00000000-0000-7000-8000-0000000004b2', pg_temp.ad('h'), 1);
SELECT pg_temp.att('00000000-0000-7000-8000-0000000006b2', '00000000-0000-7000-8000-0000000005b2', 1, 'tx-topup-anchor', 1001000, 1700007200000);
UPDATE chain_intent SET status = 'SIGNED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b2';
COMMIT;
RESET ROLE;
DO $$
BEGIN
  IF (SELECT balance FROM ledger_account WHERE id = '00000000-0000-7000-8000-0000000001f1') <> 20900000
     OR (SELECT balance FROM ledger_account WHERE id IN ('00000000-0000-7000-8000-0000000001d2')) <> 0
     OR (SELECT balance FROM ledger_account WHERE id IN ('00000000-0000-7000-8000-0000000001d3')) <> 0
     OR yapbet.obligation_exec_state_of('00000000-0000-7000-8000-0000000004b4') <> 'PROVEN_NOT_EXECUTED'
     OR yapbet.obligation_exec_state_of('00000000-0000-7000-8000-0000000004b3') <> 'NEVER_SIGNED' THEN
    RAISE EXCEPTION 'FAIL cancellation balances or states';
  END IF;
  RAISE NOTICE 'ok   cancelled withdrawals released only when NEVER_SIGNED or PROVEN_NOT_EXECUTED; nonce 1 re-bound';
END $$;

-- deposit return: an open return blocks attribution; cancelled before signing -> attribution allowed
SET ROLE yapbet_app;
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, deposit_id, created_by_user_id) VALUES
  ('00000000-0000-7000-8000-0000000004b5', 'obligation:DEPOSIT_RETURN:00000000-0000-7000-8000-000000000d13:1', 'DEPOSIT_RETURN',
   pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('s'), 4999000, 1000, 'yb:r:d13', '00000000-0000-7000-8000-000000000d13',
   '00000000-0000-7000-8000-000000000009');
SELECT pg_temp.expect_error('a second open return for the same deposit', $q$
  INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, deposit_id, created_by_user_id) VALUES
    (gen_random_uuid(), 'obligation:DEPOSIT_RETURN:00000000-0000-7000-8000-000000000d13:2', 'DEPOSIT_RETURN',
     pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('s'), 4999000, 1000, 'yb:r:d13b', '00000000-0000-7000-8000-000000000d13',
     '00000000-0000-7000-8000-000000000009') $q$, '23505');
SELECT pg_temp.expect_error('attribution while a return obligation is open', $q$
  UPDATE deposit SET status = 'CREDITED', user_id = '00000000-0000-7000-8000-000000000002',
         attributed_by_user_id = '00000000-0000-7000-8000-000000000009' WHERE id = '00000000-0000-7000-8000-000000000d13';
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id) VALUES
    ('00000000-0000-7000-8000-000000000157', 'DEPOSIT_CREDIT', 'deposit:tx-d3:attribute', now(),
     '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-000000000d13');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000157', '00000000-0000-7000-8000-0000000001c2', -5000000),
                           ('00000000-0000-7000-8000-000000000157', '00000000-0000-7000-8000-0000000001f2', 5000000);
$q$, '23514');
BEGIN;
SELECT id FROM deposit WHERE id = '00000000-0000-7000-8000-000000000d13' FOR UPDATE;
SELECT id FROM chain_obligation WHERE id = '00000000-0000-7000-8000-0000000004b5' FOR UPDATE;
UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancel_reason = 'STAFF_CANCELLED', cancel_requested_at = now(),
       cancelled_at = now(), cancel_actor_user_id = '00000000-0000-7000-8000-000000000009'
 WHERE id = '00000000-0000-7000-8000-0000000004b5';
UPDATE deposit SET status = 'CREDITED', user_id = '00000000-0000-7000-8000-000000000002',
       attributed_by_user_id = '00000000-0000-7000-8000-000000000009' WHERE id = '00000000-0000-7000-8000-000000000d13';
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001c2','00000000-0000-7000-8000-0000000001f2']::uuid[]);
INSERT INTO posting (id, kind, idempotency_key, t, user_id, deposit_id) VALUES
  ('00000000-0000-7000-8000-000000000157', 'DEPOSIT_CREDIT', 'deposit:tx-d3:attribute', now(),
   '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-000000000d13');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000157', '00000000-0000-7000-8000-0000000001c2', -5000000),
                         ('00000000-0000-7000-8000-000000000157', '00000000-0000-7000-8000-0000000001f2', 5000000);
COMMIT;

-- revision 0005: a YapBet-signed transfer carries an EMPTY memo (canonical formats §5.11); at most 128 bytes
BEGIN;
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, transfer_purpose, created_by_user_id) VALUES
  (gen_random_uuid(), 'obligation:RESERVE_TRANSFER:empty-memo', 'RESERVE_TRANSFER', pg_temp.ad('h'), 'TRANSFER',
   pg_temp.ad('c'), 1, 1000, '\x'::bytea, 'SWEEP_TO_COLD', '00000000-0000-7000-8000-000000000009');
SELECT pg_temp.expect_error('an obligation memo above 128 bytes', $q$
  INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, transfer_purpose, created_by_user_id)
  VALUES (gen_random_uuid(), 'obligation:RESERVE_TRANSFER:long-memo', 'RESERVE_TRANSFER', pg_temp.ad('h'), 'TRANSFER',
          pg_temp.ad('c'), 1, 1000, convert_to(repeat('m', 129), 'UTF8'), 'SWEEP_TO_COLD',
          '00000000-0000-7000-8000-000000000009') $q$, '23514');
DO $$ BEGIN RAISE NOTICE 'ok   obligation with an empty memo accepted'; END $$;
ROLLBACK;

-- hot -> cold sweep: protective transfers may still be signed while withdrawals are frozen; withdrawals may not
INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, transfer_purpose, created_by_user_id) VALUES
  ('00000000-0000-7000-8000-0000000004b6', 'obligation:RESERVE_TRANSFER:sweep-1', 'RESERVE_TRANSFER',
   pg_temp.ad('h'), 'TRANSFER', pg_temp.ad('c'), 1000000000, 1001000, 'yb:r:s1', 'SWEEP_TO_COLD', '00000000-0000-7000-8000-000000000009');
RESET ROLE;
INSERT INTO system_flag (name, active, reason, cause, set_by) VALUES ('withdrawals_frozen', true, 'smoke: shortfall', 'RESERVE_SHORTFALL', 'gateway')
  ON CONFLICT (name) DO UPDATE SET active = true, reason = excluded.reason, cause = excluded.cause, set_at = clock_timestamp();
SET ROLE yapbet_gateway;
SELECT pg_temp.expect_error('signing a withdrawal while withdrawals are frozen', $q$
  INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-0000000004b1', pg_temp.ad('h'), 2) $q$, '23514');
BEGIN;
SELECT count(*) FROM gateway_lock_obligation('00000000-0000-7000-8000-0000000004b6');
SELECT next_nonce FROM reserve_address WHERE address = pg_temp.ad('h') FOR UPDATE;
INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES
  ('00000000-0000-7000-8000-0000000005b6', '00000000-0000-7000-8000-0000000004b6', pg_temp.ad('h'), 2);
UPDATE reserve_address SET next_nonce = 3 WHERE address = pg_temp.ad('h');
SELECT pg_temp.att('00000000-0000-7000-8000-0000000006b6', '00000000-0000-7000-8000-0000000005b6', 1, 'tx-sweep-1', 1000, 1700007200000);
UPDATE chain_intent SET status = 'SIGNED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b6';
COMMIT;
-- revision 0005: a never-sent (SIGNED) attempt proven not executed goes straight to NOT_EXECUTED (rolled back)
BEGIN;
UPDATE chain_intent_attempt SET proof_height = 33, proof_block_time_ms = 1700007200001, proof_nonce = 2, proven_at = now()
 WHERE id = '00000000-0000-7000-8000-0000000006b6';
UPDATE chain_intent SET status = 'NOT_EXECUTED', updated_at = now() WHERE id = '00000000-0000-7000-8000-0000000005b6';
DO $$ BEGIN RAISE NOTICE 'ok   SIGNED -> NOT_EXECUTED with a proof for its attempt'; END $$;
ROLLBACK;
SELECT pg_temp.expect_error('the gateway cannot lift a shortfall freeze, even after a PASS', $q$
  INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, cut_height, chain_balance, mirror_balance,
                                   result, explained_low, explained_high, run_trigger)
    VALUES (gen_random_uuid(), 'RESERVE', clock_timestamp(), clock_timestamp(), true, 31, 1, 1, 'PASS', 1, 1, 'SCHEDULED');
  UPDATE system_flag SET active = false, reason = 'pass', set_by = 'gateway' WHERE name = 'withdrawals_frozen' $q$, '42501');
SELECT pg_temp.expect_error('a PASS run whose totals differ', $q$
  INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, cut_height, chain_balance, mirror_balance,
                                   result, explained_low, explained_high, run_trigger)
    VALUES (gen_random_uuid(), 'RESERVE', clock_timestamp(), clock_timestamp(), true, 31, 2, 1, 'PASS', 1, 1, 'SCHEDULED') $q$, '23514');
SELECT pg_temp.expect_error('a SURPLUS run inside the explained range', $q$
  INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, cut_height, chain_balance, mirror_balance,
                                   result, explained_low, explained_high, run_trigger)
    VALUES (gen_random_uuid(), 'RESERVE', clock_timestamp(), clock_timestamp(), false, 31, 5, 5, 'SURPLUS', 5, 5, 'SCHEDULED') $q$, '23514');
-- escalated INCONCLUSIVE: exposure frozen with cause RECONCILE_STALLED; the gateway lifts it only after a later PASS
INSERT INTO system_flag (name, active, reason, cause, set_by) VALUES ('exposure_frozen', true, 'smoke: 6 inconclusive runs', 'RECONCILE_STALLED', 'gateway');
SELECT pg_temp.expect_error('lifting a stalled-reconciliation freeze without a later PASS', $q$
  UPDATE system_flag SET active = false, reason = 'no pass yet', set_by = 'gateway' WHERE name = 'exposure_frozen' $q$, '42501');
RESET ROLE;
SET ROLE yapbet_app;
SELECT pg_temp.expect_error('new stake while exposure is frozen (commit-time backstop)', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 424679, 'pmid-b3', now());
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 1, now());
  INSERT INTO prediction VALUES ('00000000-0000-7000-8000-000000000207', '00000000-0000-7000-8000-0000000000a2',
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 1, now(), 'NO', 50000);
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, prediction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000158', 'STAKE', 'k158', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000207', '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000158', '00000000-0000-7000-8000-0000000001f2', -50000),
                           ('00000000-0000-7000-8000-000000000158', '00000000-0000-7000-8000-0000000001e2', 50000);
$q$, '23514');
RESET ROLE;
SET ROLE yapbet_gateway;
INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, cut_height, chain_balance, mirror_balance,
                                 result, explained_low, explained_high, run_trigger)
  VALUES ('00000000-0000-7000-8000-0000000009a1', 'RESERVE', clock_timestamp(), clock_timestamp(), true, 32, 7, 7, 'PASS', 7, 7, 'SCHEDULED');
UPDATE system_flag SET active = false, reason = 'smoke: lifted by a PASS', set_by = 'gateway' WHERE name = 'exposure_frozen';
RESET ROLE;
UPDATE system_flag SET active = false, reason = 'smoke: lifted by the operator after a PASS', set_by = 'yapbet-admin'
 WHERE name = 'withdrawals_frozen';

-- grants: daily cap, inviter cap and budget enforced by the database
SET ROLE yapbet_app;
INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
  VALUES (2, 100000000, 20, 1, '00000000-0000-7000-8000-000000000009');
SELECT pg_temp.expect_error('grant above the daily cap (one already credited today)', $q$
  INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000002', gen_random_uuid(), '00000000-0000-7000-8000-000000000003',
     2, 100000000, 'CREDITED', now(), now()) $q$, '23514');
SELECT pg_temp.expect_error('grant under an old policy version', $q$
  INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000002', gen_random_uuid(), '00000000-0000-7000-8000-000000000003',
     1, 100000000, 'CREDITED', now(), now()) $q$, '23514');
INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
  VALUES (3, 100000000, 1, 20, '00000000-0000-7000-8000-000000000009');
SELECT pg_temp.expect_error('grant above the per-inviter cap', $q$
  INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000002', gen_random_uuid(), '00000000-0000-7000-8000-000000000001',
     3, 100000000, 'CREDITED', now(), now()) $q$, '23514');
INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
  VALUES (4, 1000000000, 20, 20, '00000000-0000-7000-8000-000000000009');
SELECT pg_temp.expect_error('grant larger than the funded budget (no overdraft)', $q$
  INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t, credited_at) VALUES
    ('00000000-0000-7000-8000-000000000e02', '00000000-0000-7000-8000-000000000002', gen_random_uuid(),
     '00000000-0000-7000-8000-000000000003', 4, 1000000000, 'CREDITED', now(), now());
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, grant_id) VALUES
    ('00000000-0000-7000-8000-000000000159', 'GRANT', 'grant:00000000-0000-7000-8000-000000000002', now(),
     '00000000-0000-7000-8000-000000000002', '00000000-0000-7000-8000-000000000e02');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000159', '00000000-0000-7000-8000-0000000001c4', -1000000000),
                           ('00000000-0000-7000-8000-000000000159', '00000000-0000-7000-8000-0000000001f2', 1000000000);
$q$, '23514');

-- account deletion by closing (privacy PRV-DL2, PRV-DL10): fee-free final withdrawal; no sweep without FORFEIT
INSERT INTO withdrawal_address (id, user_id, address) VALUES
  ('00000000-0000-7000-8000-0000000003a3', '00000000-0000-7000-8000-000000000003', pg_temp.ad('u'));
SELECT pg_temp.expect_error('fee waiver for an account that is not closing (WD-6)', $q$
  INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, fee_waived, requested_at) VALUES
    ('00000000-0000-7000-8000-0000000003b4', '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-0000000003a3',
     pg_temp.ad('u'), 100000000, 1000, 100000000, true, now());
  INSERT INTO ledger_account (id, kind, withdrawal_id) VALUES
    ('00000000-0000-7000-8000-0000000001d4', 'PENDING_WITHDRAWAL', '00000000-0000-7000-8000-0000000003b4');
  INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
    ('00000000-0000-7000-8000-000000000160', 'WITHDRAWAL_REQUEST', 'withdrawal:b4:request', now(),
     '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-0000000003b4'),
    ('00000000-0000-7000-8000-000000000163', 'FEE_WAIVER', 'withdrawal:b4:fee-waiver', now(),
     '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-0000000003b4');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000160', '00000000-0000-7000-8000-0000000001f3', -100000000),
                           ('00000000-0000-7000-8000-000000000160', '00000000-0000-7000-8000-0000000001d4', 100000000),
                           ('00000000-0000-7000-8000-000000000163', '00000000-0000-7000-8000-0000000001c5', -1000),
                           ('00000000-0000-7000-8000-000000000163', '00000000-0000-7000-8000-0000000001d4', 1000);
$q$, '23514');
INSERT INTO deletion_request (user_id, requested_at) VALUES ('00000000-0000-7000-8000-000000000003', now());
BEGIN;   -- the final withdrawal of the whole balance while CLOSING: the operator reserves the fee (FEE_WAIVER)
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001c5','00000000-0000-7000-8000-0000000001f3']::uuid[]);
INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, fee_waived, requested_at) VALUES
  ('00000000-0000-7000-8000-0000000003b4', '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-0000000003a3',
   pg_temp.ad('u'), 100000000, 1000, 100000000, true, now());
INSERT INTO ledger_account (id, kind, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-0000000001d4', 'PENDING_WITHDRAWAL', '00000000-0000-7000-8000-0000000003b4');
INSERT INTO posting (id, kind, idempotency_key, t, user_id, withdrawal_id) VALUES
  ('00000000-0000-7000-8000-000000000160', 'WITHDRAWAL_REQUEST', 'withdrawal:b4:request', now(),
   '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-0000000003b4'),
  ('00000000-0000-7000-8000-000000000163', 'FEE_WAIVER', 'withdrawal:b4:fee-waiver', now(),
   '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-0000000003b4');
INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000160', '00000000-0000-7000-8000-0000000001f3', -100000000),
                         ('00000000-0000-7000-8000-000000000160', '00000000-0000-7000-8000-0000000001d4', 100000000),
                         ('00000000-0000-7000-8000-000000000163', '00000000-0000-7000-8000-0000000001c5', -1000),
                         ('00000000-0000-7000-8000-000000000163', '00000000-0000-7000-8000-0000000001d4', 1000);
COMMIT;
SELECT pg_temp.expect_error('release to unclaimed without an acknowledged FORFEIT', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, user_id) VALUES
    ('00000000-0000-7000-8000-000000000164', 'UNCLAIMED_SWEEP', 'unclaimed:bob:forfeit', now(), '00000000-0000-7000-8000-000000000002');
  INSERT INTO entry VALUES ('00000000-0000-7000-8000-000000000164', '00000000-0000-7000-8000-0000000001f2', -1000),
                           ('00000000-0000-7000-8000-000000000164', '00000000-0000-7000-8000-0000000001c6', 1000);
$q$, '23514');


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
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000003',
    '00000000-0000-7000-8000-0000000000c1', 511788, 'pmid-c', now());
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000003',
    '00000000-0000-7000-8000-0000000000c1', 'NO', 3, now());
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
SELECT pg_temp.expect_error('owner rewrites obligation terms (trigger)', $q$ UPDATE chain_obligation SET amount = amount + 1 $q$, '23000');
SELECT pg_temp.expect_error('owner deletes an obligation (trigger)', $q$ DELETE FROM chain_obligation $q$, '42501');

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
-- 13a. Revision 0005: one terminal posting per market; funding deposits wait SEEN for the second node (DEP-4) and
--      Q15 does not report them while they wait (rolled back)
-- ---------------------------------------------------------------------------------------------------
SET ROLE yapbet_app;
SELECT pg_temp.expect_error('a second terminal posting (REFUND after REFUND) for market a1', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id) VALUES
    (gen_random_uuid(), 'REFUND', 'settle:a1:again', now(), '00000000-0000-7000-8000-0000000000c1',
     '00000000-0000-7000-8000-0000000000a1') $q$, '23505');
RESET ROLE;
BEGIN;
SET ROLE yapbet_gateway;
INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient, amount, fee, nonce, memo) VALUES
  (pg_temp.h('tx-fund-big'), pg_temp.h('cb:tx-fund-big'), 10, 3, 1700000000000, 'TRANSFER', pg_temp.ad('f'), pg_temp.ad('h'),
   2000000000, 1000, 3, 'yapbet:fund:grants');
SET ROLE yapbet_app;
INSERT INTO deposit (id, yap_tx_id, purpose, status) VALUES
  ('00000000-0000-7000-8000-000000000d21', pg_temp.h('tx-fund-big'), 'GRANT_BUDGET', 'SEEN');
SET CONSTRAINTS ALL IMMEDIATE;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM chain_tx t
              WHERE t.height <= (SELECT cursor_height FROM chain_network) - 2
                AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)
                AND NOT EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id AND d.status = 'SEEN')) THEN
    RAISE EXCEPTION 'FAIL Q15 reports a funding deposit that waits SEEN for the second node';
  END IF;
  RAISE NOTICE 'ok   funding deposit SEEN (DEP-4 wait), not reported by Q15';
END $$;
SELECT pg_temp.expect_error('a funding deposit cannot go to suspense', $q$
  UPDATE deposit SET status = 'SUSPENSE' WHERE id = '00000000-0000-7000-8000-000000000d21' $q$, '23514');
SET CONSTRAINTS ALL DEFERRED;
UPDATE deposit SET status = 'CREDITED', updated_at = now() WHERE id = '00000000-0000-7000-8000-000000000d21';
SELECT count(*) FROM ledger_lock_accounts(ARRAY['00000000-0000-7000-8000-0000000001c0','00000000-0000-7000-8000-0000000001c4']::uuid[]);
INSERT INTO posting (id, kind, idempotency_key, t, deposit_id, yap_tx_id) VALUES
  ('00000000-0000-7000-8000-000000000171', 'GRANT_BUDGET_FUNDING', 'deposit:fund-big', now(), '00000000-0000-7000-8000-000000000d21', pg_temp.h('tx-fund-big'));
INSERT INTO entry (posting_id, account_id, amount) VALUES
  ('00000000-0000-7000-8000-000000000171', '00000000-0000-7000-8000-0000000001c0', -2000000000),
  ('00000000-0000-7000-8000-000000000171', '00000000-0000-7000-8000-0000000001c4',  2000000000);
SET CONSTRAINTS ALL IMMEDIATE;
DO $$ BEGIN RAISE NOTICE 'ok   confirmed funding deposit SEEN -> CREDITED with its GRANT_BUDGET_FUNDING posting'; END $$;
ROLLBACK;

-- ---------------------------------------------------------------------------------------------------
-- 13a. Revision 0006 (M1.3): signup address and single-use ticket; sign-up email without an account
-- ---------------------------------------------------------------------------------------------------
BEGIN;
INSERT INTO login_request (id, email_hash, purpose, token_hash, code_hmac, handle_hash, expires_at, signup_email)
  VALUES ('00000000-0000-7000-8000-00000000a601', pg_temp.h('su-email'), 'SIGNUP', pg_temp.h('su-token'),
          pg_temp.h('su-code'), pg_temp.h('su-handle'), now() + interval '15 minutes', 'new@example.org');
UPDATE login_request SET consumed_at = now(), signup_ticket_hash = pg_temp.h('su-ticket'),
       signup_ticket_expires_at = now() + interval '15 minutes'
 WHERE id = '00000000-0000-7000-8000-00000000a601';
UPDATE login_request SET signup_completed_at = now() WHERE id = '00000000-0000-7000-8000-00000000a601';
SELECT pg_temp.expect_error('a SIGNUP request without its address (revision 0006)', $q$
  INSERT INTO login_request (id, email_hash, purpose, token_hash, code_hmac, handle_hash, expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('su2'), 'SIGNUP', pg_temp.h('su2-t'), pg_temp.h('su2-c'), pg_temp.h('su2-h'),
          now() + interval '15 minutes') $q$, '23514');
SELECT pg_temp.expect_error('a LOGIN request carrying a signup address (revision 0006)', $q$
  INSERT INTO login_request (id, email_hash, purpose, token_hash, code_hmac, handle_hash, expires_at, signup_email)
  VALUES (gen_random_uuid(), pg_temp.h('li2'), 'LOGIN', pg_temp.h('li2-t'), pg_temp.h('li2-c'), pg_temp.h('li2-h'),
          now() + interval '15 minutes', 'x@example.org') $q$, '23514');
SELECT pg_temp.expect_error('a signup ticket before the request was verified (revision 0006)', $q$
  INSERT INTO login_request (id, email_hash, purpose, token_hash, code_hmac, handle_hash, expires_at, signup_email,
                             signup_ticket_hash, signup_ticket_expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('su3'), 'SIGNUP', pg_temp.h('su3-t'), pg_temp.h('su3-c'), pg_temp.h('su3-h'),
          now() + interval '15 minutes', 'y@example.org', pg_temp.h('su3-k'), now() + interval '15 minutes') $q$, '23514');
INSERT INTO outbox_message (id, dedupe_key, channel, user_id, template, payload)
  VALUES (gen_random_uuid(), 'smoke:signup-email', 'EMAIL', NULL, 'signup_code', '{"to": "new@example.org"}');
SELECT pg_temp.expect_error('an outbox message without a user and without an address (revision 0006)', $q$
  INSERT INTO outbox_message (id, dedupe_key, channel, user_id, template, payload)
  VALUES (gen_random_uuid(), 'smoke:no-recipient', 'IN_APP', NULL, 't', '{"to": "a@example.org"}') $q$, '23514');
DO $$ BEGIN RAISE NOTICE 'ok   revision 0006 signup ticket and sign-up email rules'; END $$;
ROLLBACK;

-- ---------------------------------------------------------------------------------------------------
-- 13b. Revision 0007 (M1.3 integration): corrections only by an active OPERATOR (database level, as the app role);
--      salts of rules, challenge terms and evidence descriptors are 32 bytes; deposit codes use the database clock
-- ---------------------------------------------------------------------------------------------------
BEGIN;
SET LOCAL ROLE yapbet_app;
SELECT pg_temp.expect_error('app role: a correction created by a member who is not staff (revision 0007)', $q$
  INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000701', '00000000-0000-7000-8000-000000000003', 5,
     'a member must never create a correction', 'INC-7', '00000000-0000-7000-8000-000000000001', now()) $q$, '23514');
SELECT pg_temp.expect_error('app role: a correction approved by a member who is not staff (revision 0007)', $q$
  INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, approved_by_user_id, t) VALUES
    ('00000000-0000-7000-8000-000000000702', '00000000-0000-7000-8000-000000000003', 5,
     'the approver must be an operator too', 'INC-7', '00000000-0000-7000-8000-000000000009',
     '00000000-0000-7000-8000-000000000002', now()) $q$, '23514');
-- an operator's correction row is accepted; once the grant is revoked, its CORRECTION posting is refused
INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t) VALUES
  ('00000000-0000-7000-8000-000000000703', '00000000-0000-7000-8000-000000000003', 5,
   'an operator correction row is accepted', 'INC-7', '00000000-0000-7000-8000-000000000009', now());
UPDATE staff_grant SET revoked_at = now() WHERE user_id = '00000000-0000-7000-8000-000000000009';
SELECT pg_temp.expect_error('app role: a CORRECTION posting after the creator lost the OPERATOR grant (revision 0007)', $q$
  INSERT INTO posting (id, kind, idempotency_key, t, correction_id, user_id) VALUES
    ('00000000-0000-7000-8000-000000000704', 'CORRECTION', 'correction:703', now(),
     '00000000-0000-7000-8000-000000000703', '00000000-0000-7000-8000-000000000003') $q$, '23514');
RESET ROLE;
SELECT pg_temp.expect_error('challenge terms salt is immutable (revision 0007)', $q$
  UPDATE challenge SET terms_salt = pg_temp.h('other salt') $q$, '23000');
DO $$ BEGIN
  IF (SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_attribute a
        ON a.attrelid = d.adrelid AND a.attnum = d.adnum
       WHERE d.adrelid = 'yapbet.deposit_code'::regclass AND a.attname = 'created_at') <> 'yb_now()' THEN
    RAISE EXCEPTION 'FAIL deposit_code.created_at default is not yb_now()';
  END IF;
  IF (SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_attribute a
        ON a.attrelid = d.adrelid AND a.attnum = d.adnum
       WHERE d.adrelid = 'yapbet.chain_tx'::regclass AND a.attname = 'observed_at') <> 'yb_now()' THEN
    RAISE EXCEPTION 'FAIL chain_tx.observed_at default is not yb_now()';
  END IF;
  IF (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'yapbet'
        AND (table_name, column_name) IN (('market_rules','salt'), ('challenge','terms_salt'),
                                          ('evidence_item','descriptor_salt'), ('dispute_claim','claim_salt'))) <> 4 THEN
    RAISE EXCEPTION 'FAIL salt columns of revision 0007';
  END IF;
  IF (SELECT count(*) FROM pg_constraint WHERE connamespace = 'yapbet'::regnamespace AND contype = 'c'
        AND conrelid IN ('yapbet.market_rules'::regclass, 'yapbet.challenge'::regclass, 'yapbet.evidence_item'::regclass,
                         'yapbet.dispute_claim'::regclass)  -- 0009 adds settlement_line.salt (section 13d)
        AND pg_get_constraintdef(oid) ~ 'octet_length\((salt|terms_salt|descriptor_salt|claim_salt)\) = 32') <> 4 THEN
    RAISE EXCEPTION 'FAIL salt length checks of revision 0007';
  END IF;
  RAISE NOTICE 'ok   revision 0007 operator-only corrections, salt columns, deposit_code clock';
END $$;
ROLLBACK;

-- ---------------------------------------------------------------------------------------------------
-- 13c. Revision 0008 (M1.5 foundation): account receipts (append-only, one per source and stage, never deleted);
--      house-rules version; security hold and suspension end; email-change target and operator reassignment;
--      email-link session label; session-bound WebAuthn challenges; grant e-mail exclusion; sealed deposit codes;
--      the staff passkey enrolment purpose
-- ---------------------------------------------------------------------------------------------------
BEGIN;
INSERT INTO signing_key (key_id, purpose, algorithm, public_key, activated_at)
  VALUES (encode(pg_temp.h('smoke key 0008'), 'hex'), 'LOG_SIGNING', 'ED25519', pg_temp.h('smoke pub 0008'), now() - interval '1 day');
SET LOCAL ROLE yapbet_app;
INSERT INTO account_receipt (id, user_id, receipt_type, source_id, stage, body, key_id, signature, created_at) VALUES
  ('00000000-0000-7000-8000-000000000801', '00000000-0000-7000-8000-000000000001', 'DEPOSIT',
   '00000000-0000-7000-8000-000000000d01', 'CREDITED', '\x7b7d', encode(pg_temp.h('smoke key 0008'), 'hex'),
   pg_temp.h('s1') || pg_temp.h('s2'), now()),
  ('00000000-0000-7000-8000-000000000802', '00000000-0000-7000-8000-000000000001', 'WITHDRAWAL',
   '00000000-0000-7000-8000-000000000d02', 'REQUESTED', '\x7b7d', encode(pg_temp.h('smoke key 0008'), 'hex'),
   pg_temp.h('s1') || pg_temp.h('s2'), now()),
  ('00000000-0000-7000-8000-000000000803', '00000000-0000-7000-8000-000000000001', 'WITHDRAWAL',
   '00000000-0000-7000-8000-000000000d02', 'FINAL', '\x7b7d', encode(pg_temp.h('smoke key 0008'), 'hex'),
   pg_temp.h('s1') || pg_temp.h('s2'), now());
SELECT pg_temp.expect_error('a second account receipt for the same source and stage (revision 0008)', $q$
  INSERT INTO account_receipt (id, user_id, receipt_type, source_id, stage, body, key_id, signature, created_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000001', 'DEPOSIT', '00000000-0000-7000-8000-000000000d01',
     'CREDITED', '\x7b7d', encode(pg_temp.h('smoke key 0008'), 'hex'), pg_temp.h('s1') || pg_temp.h('s2'), now()) $q$, '23505');
SELECT pg_temp.expect_error('a grant receipt at a withdrawal stage (revision 0008)', $q$
  INSERT INTO account_receipt (id, user_id, receipt_type, source_id, stage, body, key_id, signature, created_at) VALUES
    (gen_random_uuid(), '00000000-0000-7000-8000-000000000001', 'GRANT', gen_random_uuid(), 'FINAL', '\x7b7d',
     encode(pg_temp.h('smoke key 0008'), 'hex'), pg_temp.h('s1') || pg_temp.h('s2'), now()) $q$, '23514');
SELECT pg_temp.expect_error('app role: an account receipt is never updated (revision 0008)', $q$
  UPDATE account_receipt SET body = '\x5b5d' WHERE id = '00000000-0000-7000-8000-000000000801' $q$, '42501');
INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (pg_temp.h('old@example.test'), '00000000-0000-7000-8000-000000000002');
SELECT pg_temp.expect_error('an address excluded twice (revision 0008)', $q$
  INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (pg_temp.h('old@example.test'), '00000000-0000-7000-8000-000000000003') $q$, '23505');
SELECT pg_temp.expect_error('suspended_until on an active account (revision 0008)', $q$
  UPDATE app_user SET suspended_until = now() + interval '1 day' WHERE id = '00000000-0000-7000-8000-000000000003' $q$, '23514');
UPDATE app_user SET status = 'SUSPENDED', suspended_until = now() + interval '7 days',
       security_hold_until = now() + interval '24 hours' WHERE id = '00000000-0000-7000-8000-000000000003';
UPDATE community SET house_rules_version = house_rules_version + 1 WHERE id = '00000000-0000-7000-8000-0000000000c1';
SELECT pg_temp.expect_error('house_rules_version 0 (revision 0008)', $q$
  UPDATE community SET house_rules_version = 0 WHERE id = '00000000-0000-7000-8000-0000000000c1' $q$, '23514');
INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, expires_at, email_change_to)
  VALUES (gen_random_uuid(), pg_temp.h('ec'), '00000000-0000-7000-8000-000000000001', 'EMAIL_CHANGE', pg_temp.h('ec-t'),
          pg_temp.h('ec-c'), pg_temp.h('ec-h'), now() + interval '15 minutes', 'alice.new@example.test');
INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, expires_at, email_change_to,
                           reassignment_ref, reassignment_confirmed_at, reassignment_effective_at)
  VALUES (gen_random_uuid(), pg_temp.h('ra'), '00000000-0000-7000-8000-000000000002', 'EMAIL_CHANGE', pg_temp.h('ra-t'),
          pg_temp.h('ra-c'), pg_temp.h('ra-h'), now() + interval '7 days', 'bob.new@example.test', 'TICKET-1', now(),
          now() + interval '72 hours');
INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('en'), '00000000-0000-7000-8000-000000000009', 'STAFF_PASSKEY_ENROL', pg_temp.h('en-t'),
          pg_temp.h('en-c'), pg_temp.h('en-h'), now() + interval '24 hours');
SELECT pg_temp.expect_error('an EMAIL_CHANGE request without its target (revision 0008)', $q$
  INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('ec2'), '00000000-0000-7000-8000-000000000001', 'EMAIL_CHANGE', pg_temp.h('ec2-t'),
          pg_temp.h('ec2-c'), pg_temp.h('ec2-h'), now() + interval '15 minutes') $q$, '23514');
SELECT pg_temp.expect_error('a LOGIN request with an email-change target (revision 0008)', $q$
  INSERT INTO login_request (id, email_hash, purpose, token_hash, code_hmac, handle_hash, expires_at, email_change_to)
  VALUES (gen_random_uuid(), pg_temp.h('ec3'), 'LOGIN', pg_temp.h('ec3-t'), pg_temp.h('ec3-c'), pg_temp.h('ec3-h'),
          now() + interval '15 minutes', 'x@example.test') $q$, '23514');
SELECT pg_temp.expect_error('a staff passkey enrolment without its staff user (revision 0008)', $q$
  INSERT INTO login_request (id, email_hash, purpose, token_hash, code_hmac, handle_hash, expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('en2'), 'STAFF_PASSKEY_ENROL', pg_temp.h('en2-t'), pg_temp.h('en2-c'),
          pg_temp.h('en2-h'), now() + interval '24 hours') $q$, '23514');
SELECT pg_temp.expect_error('a reassignment confirmed without its effective time (revision 0008)', $q$
  INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, expires_at,
                             email_change_to, reassignment_ref, reassignment_confirmed_at)
  VALUES (gen_random_uuid(), pg_temp.h('ra2'), '00000000-0000-7000-8000-000000000002', 'EMAIL_CHANGE', pg_temp.h('ra2-t'),
          pg_temp.h('ra2-c'), pg_temp.h('ra2-h'), now() + interval '7 days', 'b2@example.test', 'TICKET-2', now()) $q$, '23514');
INSERT INTO user_session (id, user_id, token_hash, csrf_token_hash, auth_method, authenticated_at, idle_expires_at,
                          absolute_expires_at, link_other_device)
  VALUES ('00000000-0000-7000-8000-000000000810', '00000000-0000-7000-8000-000000000001', pg_temp.h('st'), pg_temp.h('sc'),
          'EMAIL_LINK', now(), now() + interval '14 days', now() + interval '60 days', true);
INSERT INTO webauthn_challenge (id, user_id, challenge, purpose, expires_at, session_id)
  VALUES (gen_random_uuid(), '00000000-0000-7000-8000-000000000001', pg_temp.h('wa1'), 'REGISTER', now() + interval '5 minutes',
          '00000000-0000-7000-8000-000000000810');
INSERT INTO webauthn_challenge (id, challenge, purpose, expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('wa2'), 'AUTHENTICATE', now() + interval '5 minutes');
SELECT pg_temp.expect_error('a REGISTER challenge without its session (revision 0008)', $q$
  INSERT INTO webauthn_challenge (id, user_id, challenge, purpose, expires_at)
  VALUES (gen_random_uuid(), '00000000-0000-7000-8000-000000000001', pg_temp.h('wa3'), 'REGISTER', now() + interval '5 minutes') $q$, '23514');
SELECT pg_temp.expect_error('the same challenge twice (revision 0008)', $q$
  INSERT INTO webauthn_challenge (id, challenge, purpose, expires_at)
  VALUES (gen_random_uuid(), pg_temp.h('wa2'), 'AUTHENTICATE', now() + interval '5 minutes') $q$, '23505');
-- sealed deposit codes (SEC-DC2): seal once, then clear the plaintext; a sealed row never changes again
UPDATE deposit_code SET code_hmac = pg_temp.h('hmac A'), code_ciphertext = pg_temp.h('ct A') || '\x000102030405060708090a0b'::bytea,
       key_version = 1 WHERE id = '00000000-0000-7000-8000-0000000002c1';
UPDATE deposit_code SET code = NULL WHERE id = '00000000-0000-7000-8000-0000000002c1';
INSERT INTO deposit_code (id, user_id, code_hmac, code_ciphertext, key_version)
  VALUES ('00000000-0000-7000-8000-0000000002c3', '00000000-0000-7000-8000-000000000003', pg_temp.h('hmac C'),
          pg_temp.h('ct C') || '\x000102030405060708090a0b'::bytea, 1);
SELECT pg_temp.expect_error('clearing an unsealed plaintext code (revision 0008)', $q$
  UPDATE deposit_code SET code = NULL WHERE id = '00000000-0000-7000-8000-0000000002c2' $q$, '23000');
SELECT pg_temp.expect_error('re-sealing a sealed code (revision 0008)', $q$
  UPDATE deposit_code SET code_hmac = pg_temp.h('hmac A2') WHERE id = '00000000-0000-7000-8000-0000000002c1' $q$, '23000');
SELECT pg_temp.expect_error('setting a plaintext on a sealed code (revision 0008)', $q$
  UPDATE deposit_code SET code = 'CCCCCCCCCCCCCCCC' WHERE id = '00000000-0000-7000-8000-0000000002c3' $q$, '23000');
SELECT pg_temp.expect_error('a half-sealed code (revision 0008)', $q$
  INSERT INTO deposit_code (id, user_id, code, code_hmac) VALUES (gen_random_uuid(), '00000000-0000-7000-8000-000000000009',
    'DDDDDDDDDDDDDDDD', pg_temp.h('hmac D')) $q$, '23514');
SELECT pg_temp.expect_error('a code stored neither plain nor sealed (revision 0008)', $q$
  INSERT INTO deposit_code (id, user_id) VALUES (gen_random_uuid(), '00000000-0000-7000-8000-000000000009') $q$, '23514');
RESET ROLE;
SELECT pg_temp.expect_error('owner: an account receipt is never deleted, not even by a community purge (revision 0008)', $q$
  DELETE FROM account_receipt WHERE id = '00000000-0000-7000-8000-000000000801' $q$, '42501');
SET LOCAL ROLE yapbet_maintenance;
SELECT pg_temp.expect_error('maintenance: an excluded grant address is never deleted (revision 0008)', $q$
  DELETE FROM grant_email_exclusion $q$, '42501');
RESET ROLE;
DO $$ BEGIN RAISE NOTICE 'ok   revision 0008 account receipts, account flags, email change, passkey challenges, sealed codes'; END $$;
ROLLBACK;

-- ---------------------------------------------------------------------------------------------------
-- 13d. Revision 0009 (M1.6 foundation): random market-scoped pseudonyms in their own table; names-hidden commitment
--      secrets (application role only); payout-line salts; the rounded names-hidden batch; the screening version and
--      the influence declaration; consent drafts bound by hash; provisional grant exclusions (D75); review requests
-- ---------------------------------------------------------------------------------------------------
BEGIN;
SET LOCAL ROLE yapbet_app;
-- (a) pseudonyms: a large random label space, unique per market, one per member, never deleted; a position needs one
INSERT INTO market_pseudonym (market_id, user_id, community_id, label, pmid, created_at) VALUES
  ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-0000000000c1',
   731904, 'pmid-a2-a', now());
SELECT pg_temp.expect_error('a pseudonym label in the old 1..99 space (revision 0009)', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 42, 'pmid-a2-b', now()) $q$, '23514');
SELECT pg_temp.expect_error('the same label twice in one market (revision 0009)', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000002',
    '00000000-0000-7000-8000-0000000000c1', 731904, 'pmid-a2-b', now()) $q$, '23505');
SELECT pg_temp.expect_error('a second pseudonym for one member in one market (revision 0009)', $q$
  INSERT INTO market_pseudonym VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000001',
    '00000000-0000-7000-8000-0000000000c1', 222222, 'pmid-a2-a2', now()) $q$, '23505');
SELECT pg_temp.expect_error('a position without a pseudonym (revision 0009)', $q$
  INSERT INTO market_position VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000003',
    '00000000-0000-7000-8000-0000000000c1', 'YES', 7, now()) $q$, '23503');
SELECT pg_temp.expect_error('app role: a pseudonym is never deleted (labels are never reused, revision 0009)', $q$
  DELETE FROM market_pseudonym WHERE market_id = '00000000-0000-7000-8000-0000000000a2' $q$, '42501');
-- (b) commitment secrets: 32-byte salts, written once, read by the application role only
INSERT INTO market_commitment_secret (market_id, community_id, tree, pad_salt, totals_salt, created_at) VALUES
  ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-0000000000c1', 'PREDICTION_SET', pg_temp.h('pad'),
   pg_temp.h('tot'), now());
SELECT pg_temp.expect_error('a short pad salt (revision 0009)', $q$
  INSERT INTO market_commitment_secret VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-0000000000c1',
    'PAYOUT_LINES', '\x00', pg_temp.h('tot2'), now()) $q$, '23514');
SELECT pg_temp.expect_error('a second secret for the same tree (revision 0009)', $q$
  INSERT INTO market_commitment_secret VALUES ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-0000000000c1',
    'PREDICTION_SET', pg_temp.h('pad2'), pg_temp.h('tot2'), now()) $q$, '23505');
SELECT pg_temp.expect_error('app role: a commitment secret is never updated (revision 0009)', $q$
  UPDATE market_commitment_secret SET pad_salt = pg_temp.h('x') $q$, '42501');
RESET ROLE;
SET LOCAL ROLE yapbet_readonly;
SELECT pg_temp.expect_error('readonly role cannot read commitment secrets (revision 0009)', $q$
  SELECT pad_salt FROM market_commitment_secret $q$, '42501');
RESET ROLE;
SET LOCAL ROLE yapbet_maintenance;
SELECT pg_temp.expect_error('maintenance role cannot read commitment secrets (revision 0009)', $q$
  SELECT totals_salt FROM market_commitment_secret $q$, '42501');
RESET ROLE;
SET LOCAL ROLE yapbet_app;
-- (c) payout-line salts are 32 bytes
SELECT pg_temp.expect_error('a payout-line salt that is not 32 bytes (revision 0009)', $q$
  INSERT INTO settlement_line (settlement_id, user_id, side, stake_total, eligible_stake, payout, amount, salt)
  SELECT id, '00000000-0000-7000-8000-000000000002', 'NO', 0, 0, 0, 0, '\x0102' FROM settlement LIMIT 1 $q$, '23514');
-- (d) the names-hidden batch holds only rounded, showable values
INSERT INTO market_published_aggregate (market_id, as_of, shown, computed_at)
  VALUES ('00000000-0000-7000-8000-0000000000a2', date_trunc('hour', now()), false, now());
UPDATE market_published_aggregate SET shown = true, predictors = 'RANGE_3_4', yes_share_pct = 35,
       pool_total_rounded = 95000000, community_probability_pct = 60, as_of = date_trunc('hour', now()) + interval '30 minutes'
 WHERE market_id = '00000000-0000-7000-8000-0000000000a2';
SELECT pg_temp.expect_error('a shown batch without its pool figures (revision 0009)', $q$
  UPDATE market_published_aggregate SET yes_share_pct = NULL WHERE market_id = '00000000-0000-7000-8000-0000000000a2' $q$, '23514');
SELECT pg_temp.expect_error('an unrounded share (revision 0009)', $q$
  UPDATE market_published_aggregate SET yes_share_pct = 37 WHERE market_id = '00000000-0000-7000-8000-0000000000a2' $q$, '23514');
SELECT pg_temp.expect_error('a pool total of 105 YAP (10 YAP steps from 100 YAP, revision 0009)', $q$
  UPDATE market_published_aggregate SET pool_total_rounded = 105000000 WHERE market_id = '00000000-0000-7000-8000-0000000000a2' $q$, '23514');
SELECT pg_temp.expect_error('an exact pool total below 100 YAP (revision 0009)', $q$
  UPDATE market_published_aggregate SET pool_total_rounded = 96000000 WHERE market_id = '00000000-0000-7000-8000-0000000000a2' $q$, '23514');
SELECT pg_temp.expect_error('a withheld batch with a community probability (revision 0009)', $q$
  UPDATE market_published_aggregate SET shown = false, predictors = NULL, yes_share_pct = NULL, pool_total_rounded = NULL
   WHERE market_id = '00000000-0000-7000-8000-0000000000a2' $q$, '23514');
-- (e) screening version: well-formed and immutable
SELECT pg_temp.expect_error('a malformed screening version (revision 0009)', $q$
  INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, visibility, ambiguity_rule,
                      status, close_at, resolve_by, opened_at, last_event_at, created_at, next_due_at, screening_version)
  VALUES (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000003',
          '00000000-0000-7000-8000-000000000003', 'OPEN', 'INVALID', 'OPEN', now() + interval '1 day',
          now() + interval '2 days', now(), now(), now(), now() + interval '1 day', 'v 1') $q$, '23514');
SELECT pg_temp.expect_error('screening version is immutable (revision 0009)', $q$
  UPDATE market SET screening_version = 'screening-2026.12-1' WHERE id = '00000000-0000-7000-8000-0000000000a2' $q$, '23000');
-- (g) consent drafts: deadline = min(created + 72 h, close - 15 min); decisions bound to the latest draft by hash
SELECT pg_temp.expect_error('a consent deadline other than min(created + 72 h, close - 15 min) (revision 0009)', $q$
  INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, subject_user_id, visibility,
                      ambiguity_rule, status, close_at, resolve_by, consent_deadline, last_event_at, created_at, next_due_at)
  VALUES (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000003',
          '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000002', 'OPEN', 'INVALID', 'PENDING_CONSENT',
          now() + interval '10 days', now() + interval '11 days', now() + interval '96 hours', now(), now(),
          now() + interval '96 hours') $q$, '23514');
SELECT pg_temp.expect_error('an impossible consent deadline (close in 10 minutes, revision 0009)', $q$
  INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, subject_user_id, visibility,
                      ambiguity_rule, status, close_at, resolve_by, consent_deadline, last_event_at, created_at, next_due_at)
  VALUES (gen_random_uuid(), '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000003',
          '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000002', 'OPEN', 'INVALID', 'PENDING_CONSENT',
          now() + interval '10 minutes', now() + interval '1 day', now() - interval '5 minutes', now(), now(),
          now() - interval '5 minutes') $q$, '23514');
INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, subject_user_id, visibility,
                    ambiguity_rule, status, close_at, resolve_by, consent_deadline, last_event_at, created_at, next_due_at,
                    screening_version)
  VALUES ('00000000-0000-7000-8000-0000000000a3', '00000000-0000-7000-8000-0000000000c1', 1,
          '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000002',
          'OPEN', 'INVALID', 'PENDING_CONSENT', now() + interval '1 day', now() + interval '2 days',
          now() + interval '1 day' - interval '15 minutes', now(), now(), now() + interval '1 day' - interval '15 minutes',
          'screening-2026.12-1');
INSERT INTO market_draft (market_id, version, community_id, question, yes_means, source_text, draft_hash, author_user_id, created_at)
  VALUES ('00000000-0000-7000-8000-0000000000a3', 1, '00000000-0000-7000-8000-0000000000c1', 'Will Bob ship it?', 'Shipped',
          'Release notes', pg_temp.h('draft v1'), '00000000-0000-7000-8000-000000000003', now());
SELECT pg_temp.expect_error('a draft version gap (revision 0009)', $q$
  INSERT INTO market_draft VALUES ('00000000-0000-7000-8000-0000000000a3', 3, '00000000-0000-7000-8000-0000000000c1', 'Q',
    'Y', 'S', pg_temp.h('draft v3'), '00000000-0000-7000-8000-000000000003', now()) $q$, '23514');
SELECT pg_temp.expect_error('opening without the subject''s consent (revision 0009)', $q$
  UPDATE market SET status = 'OPEN', opened_at = now() WHERE id = '00000000-0000-7000-8000-0000000000a3' $q$, '23514');
SELECT pg_temp.expect_error('a consent decision by someone other than the subject (revision 0009)', $q$
  INSERT INTO market_consent VALUES ('00000000-0000-7000-8000-0000000000a3', 1, pg_temp.h('draft v1'),
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 'CONSENTED', now()) $q$, '23514');
SELECT pg_temp.expect_error('a consent bound to another text (hash mismatch, revision 0009)', $q$
  INSERT INTO market_consent VALUES ('00000000-0000-7000-8000-0000000000a3', 1, pg_temp.h('other text'),
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'CONSENTED', now()) $q$, '23503');
SELECT pg_temp.expect_error('a consent at the deadline (revision 0009)', $q$
  INSERT INTO market_consent VALUES ('00000000-0000-7000-8000-0000000000a3', 1, pg_temp.h('draft v1'),
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'CONSENTED',
    now() + interval '1 day' - interval '15 minutes') $q$, '23514');
-- a material change: version 2; a consent to version 1 is no longer possible
INSERT INTO market_draft VALUES ('00000000-0000-7000-8000-0000000000a3', 2, '00000000-0000-7000-8000-0000000000c1',
  'Will Bob ship it by Friday?', 'Shipped', 'Release notes', pg_temp.h('draft v2'), '00000000-0000-7000-8000-000000000003', now());
SELECT pg_temp.expect_error('a consent to a superseded draft (revision 0009)', $q$
  INSERT INTO market_consent VALUES ('00000000-0000-7000-8000-0000000000a3', 1, pg_temp.h('draft v1'),
    '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'CONSENTED', now()) $q$, '23514');
INSERT INTO market_consent VALUES ('00000000-0000-7000-8000-0000000000a3', 2, pg_temp.h('draft v2'),
  '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'CONSENTED', now());
SELECT pg_temp.expect_error('a draft change after the consent (revision 0009)', $q$
  INSERT INTO market_draft VALUES ('00000000-0000-7000-8000-0000000000a3', 3, '00000000-0000-7000-8000-0000000000c1', 'Q',
    'Y', 'S', pg_temp.h('draft v3'), '00000000-0000-7000-8000-000000000003', now()) $q$, '23514');
UPDATE market SET status = 'OPEN', opened_at = now() WHERE id = '00000000-0000-7000-8000-0000000000a3';
-- (i) influence declarations (D76): contiguous, role exact, append-only; a correction is a new row
INSERT INTO market_influence_declaration (market_id, user_id, seq, community_id, role, value, declared_at) VALUES
  ('00000000-0000-7000-8000-0000000000a3', '00000000-0000-7000-8000-000000000003', 1, '00000000-0000-7000-8000-0000000000c1',
   'CREATOR', 'UNSURE', now()),
  ('00000000-0000-7000-8000-0000000000a3', '00000000-0000-7000-8000-000000000001', 1, '00000000-0000-7000-8000-0000000000c1',
   'PARTICIPANT', 'NO', now()),
  ('00000000-0000-7000-8000-0000000000a3', '00000000-0000-7000-8000-000000000001', 2, '00000000-0000-7000-8000-0000000000c1',
   'PARTICIPANT', 'YES', now());
SELECT pg_temp.expect_error('a declaration value other than YES/NO/UNSURE (revision 0009)', $q$
  INSERT INTO market_influence_declaration VALUES ('00000000-0000-7000-8000-0000000000a3',
    '00000000-0000-7000-8000-000000000002', 1, '00000000-0000-7000-8000-0000000000c1', 'PARTICIPANT', 'MAYBE', now()) $q$, '23514');
SELECT pg_temp.expect_error('a declaration seq gap (revision 0009)', $q$
  INSERT INTO market_influence_declaration VALUES ('00000000-0000-7000-8000-0000000000a3',
    '00000000-0000-7000-8000-000000000001', 4, '00000000-0000-7000-8000-0000000000c1', 'PARTICIPANT', 'NO', now()) $q$, '23514');
SELECT pg_temp.expect_error('a participant declaring as the creator (revision 0009)', $q$
  INSERT INTO market_influence_declaration VALUES ('00000000-0000-7000-8000-0000000000a3',
    '00000000-0000-7000-8000-000000000002', 1, '00000000-0000-7000-8000-0000000000c1', 'CREATOR', 'NO', now()) $q$, '23514');
SELECT pg_temp.expect_error('app role: a declaration is never changed (corrections are new rows, revision 0009)', $q$
  UPDATE market_influence_declaration SET value = 'NO' $q$, '42501');
SELECT pg_temp.expect_error('app role: a draft is never changed (revision 0009)', $q$
  UPDATE market_draft SET question = 'changed' $q$, '42501');
-- (f) provisional grant exclusions: shared by many accounts, never deleted by the app; GRANTED stays unique
INSERT INTO grant_email_provisional (email_hash, user_id) VALUES
  (pg_temp.h('shared@example.test'), '00000000-0000-7000-8000-000000000001'),
  (pg_temp.h('shared@example.test'), '00000000-0000-7000-8000-000000000002');
SELECT pg_temp.expect_error('one provisional hash twice for one account (revision 0009)', $q$
  INSERT INTO grant_email_provisional (email_hash, user_id) VALUES
    (pg_temp.h('shared@example.test'), '00000000-0000-7000-8000-000000000001') $q$, '23505');
INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (pg_temp.h('shared@example.test'), '00000000-0000-7000-8000-000000000001');
SELECT pg_temp.expect_error('a second GRANTED owner of one identifier (first issuance wins, revision 0009)', $q$
  INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES
    (pg_temp.h('shared@example.test'), '00000000-0000-7000-8000-000000000002') $q$, '23505');
SELECT pg_temp.expect_error('app role: a provisional exclusion is never deleted (revision 0009)', $q$
  DELETE FROM grant_email_provisional $q$, '42501');
-- review requests (D67): decided once, with staff and (approval) the created market; only author-facing reasons are
-- stored (owner decision 5 of the M1.6 acceptance; the staff note goes to the audit log)
INSERT INTO review_request (id, community_id, submitter_user_id, item_type, payload, matched_categories, expires_at,
                            screening_version)
  VALUES ('00000000-0000-7000-8000-000000000901', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'MARKET', '{}', ARRAY['X7'], now() + interval '72 hours', 'screening-2026.12-1'),
         ('00000000-0000-7000-8000-000000000902', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'MARKET', '{}', ARRAY['X1'], now() + interval '72 hours', 'screening-2026.12-1');
SELECT pg_temp.expect_error('an approval without its market (revision 0009)', $q$
  UPDATE review_request SET status = 'APPROVED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009'
   WHERE id = '00000000-0000-7000-8000-000000000901' $q$, '23514');
SELECT pg_temp.expect_error('a rejection without a category or an author message (revision 0009, decision 5)', $q$
  UPDATE review_request SET status = 'REJECTED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009'
   WHERE id = '00000000-0000-7000-8000-000000000901' $q$, '23514');
SELECT pg_temp.expect_error('an author message on an approval (revision 0009, decision 5)', $q$
  UPDATE review_request SET status = 'APPROVED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009',
         market_id = '00000000-0000-7000-8000-0000000000a3', author_message = 'fine'
   WHERE id = '00000000-0000-7000-8000-000000000901' $q$, '23514');
SELECT pg_temp.expect_error('an empty author message (revision 0009, decision 5)', $q$
  UPDATE review_request SET status = 'REJECTED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009',
         author_message = '' WHERE id = '00000000-0000-7000-8000-000000000901' $q$, '23514');
UPDATE review_request SET status = 'APPROVED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009',
       market_id = '00000000-0000-7000-8000-0000000000a3'
 WHERE id = '00000000-0000-7000-8000-000000000901';
UPDATE review_request SET status = 'EXPIRED', decided_at = now() WHERE id = '00000000-0000-7000-8000-000000000902';
SELECT pg_temp.expect_error('a decided request is decided again (revision 0009)', $q$
  UPDATE review_request SET status = 'REJECTED', author_message = 'late', market_id = NULL
   WHERE id = '00000000-0000-7000-8000-000000000901' $q$, '23514');
-- APPROVAL_FAILED and rejection_category (0009 as amended at the M1.6 integration, CR-A6, and by decision 5)
INSERT INTO review_request (id, community_id, submitter_user_id, item_type, payload, matched_categories, expires_at,
                            screening_version)
  VALUES ('00000000-0000-7000-8000-000000000903', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'MARKET', '{}', ARRAY['X2'], now() + interval '72 hours', 'screening-2026.12-2'),
         ('00000000-0000-7000-8000-000000000904', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'MARKET', '{}', ARRAY['X8'], now() + interval '72 hours', 'screening-2026.12-2'),
         ('00000000-0000-7000-8000-000000000905', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'MARKET', '{}', ARRAY['MEMBER_NAMED'], now() + interval '72 hours', 'screening-2026.12-2');
SELECT pg_temp.expect_error('a failed approval without its failure class (revision 0009, CR-A6)', $q$
  UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = now(),
         decided_by_user_id = '00000000-0000-7000-8000-000000000009' WHERE id = '00000000-0000-7000-8000-000000000903' $q$, '23514');
SELECT pg_temp.expect_error('a failure class outside the fixed set (revision 0009, decision 5)', $q$
  UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = now(), approval_failure = 'close time passed',
         decided_by_user_id = '00000000-0000-7000-8000-000000000009' WHERE id = '00000000-0000-7000-8000-000000000903' $q$, '23514');
SELECT pg_temp.expect_error('a failed approval with a market (revision 0009, CR-A6)', $q$
  UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = now(), approval_failure = 'TIMES_NO_LONGER_VALID',
         decided_by_user_id = '00000000-0000-7000-8000-000000000009', market_id = '00000000-0000-7000-8000-0000000000a3'
   WHERE id = '00000000-0000-7000-8000-000000000903' $q$, '23514');
SELECT pg_temp.expect_error('a rejection category on a failed approval (revision 0009, CR-A6)', $q$
  UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = now(), approval_failure = 'TIMES_NO_LONGER_VALID',
         decided_by_user_id = '00000000-0000-7000-8000-000000000009', rejection_category = 'X2'
   WHERE id = '00000000-0000-7000-8000-000000000903' $q$, '23514');
SELECT pg_temp.expect_error('an author message on a failed approval (revision 0009, decision 5)', $q$
  UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = now(), approval_failure = 'TIMES_NO_LONGER_VALID',
         decided_by_user_id = '00000000-0000-7000-8000-000000000009', author_message = 'too late'
   WHERE id = '00000000-0000-7000-8000-000000000903' $q$, '23514');
UPDATE review_request SET status = 'APPROVAL_FAILED', decided_at = now(), approval_failure = 'TIMES_NO_LONGER_VALID',
       decided_by_user_id = '00000000-0000-7000-8000-000000000009' WHERE id = '00000000-0000-7000-8000-000000000903';
SELECT pg_temp.expect_error('a rejection category outside X1-X16 (revision 0009, CR-A6)', $q$
  UPDATE review_request SET status = 'REJECTED', decided_at = now(),
         decided_by_user_id = '00000000-0000-7000-8000-000000000009', rejection_category = 'X17'
   WHERE id = '00000000-0000-7000-8000-000000000904' $q$, '23514');
SELECT pg_temp.expect_error('a failure class on a rejection (revision 0009, decision 5)', $q$
  UPDATE review_request SET status = 'REJECTED', decided_at = now(), rejection_category = 'X8',
         decided_by_user_id = '00000000-0000-7000-8000-000000000009', approval_failure = 'NO_LONGER_VALID'
   WHERE id = '00000000-0000-7000-8000-000000000904' $q$, '23514');
UPDATE review_request SET status = 'REJECTED', decided_at = now(), author_message = 'Markets about a person''s health are not allowed.',
       decided_by_user_id = '00000000-0000-7000-8000-000000000009', rejection_category = 'X8'
 WHERE id = '00000000-0000-7000-8000-000000000904';
-- a rejection with an author message only (no prohibited category, e.g. a held MEMBER_NAMED submission)
UPDATE review_request SET status = 'REJECTED', decided_at = now(), author_message = 'Name the member as the subject.',
       decided_by_user_id = '00000000-0000-7000-8000-000000000009'
 WHERE id = '00000000-0000-7000-8000-000000000905';
SELECT pg_temp.expect_error('a failed approval is decided again (revision 0009, CR-A6)', $q$
  UPDATE review_request SET status = 'APPROVED', market_id = '00000000-0000-7000-8000-0000000000a3'
   WHERE id = '00000000-0000-7000-8000-000000000903' $q$, '23514');
RESET ROLE;
SET LOCAL ROLE yapbet_maintenance;
DELETE FROM grant_email_provisional WHERE user_id = '00000000-0000-7000-8000-000000000002';
DELETE FROM market_consent WHERE market_id = '00000000-0000-7000-8000-0000000000a3';
DELETE FROM market_draft WHERE market_id = '00000000-0000-7000-8000-0000000000a3';
SELECT pg_temp.expect_error('maintenance: pseudonyms are not deleted by retention (revision 0009)', $q$
  DELETE FROM market_pseudonym $q$, '42501');
RESET ROLE;
DO $$ BEGIN RAISE NOTICE 'ok   revision 0009 pseudonyms, commitment secrets, line salts, batch, screening, consent drafts, provisional exclusions, review requests'; END $$;
ROLLBACK;

-- ---------------------------------------------------------------------------------------------------
-- 13e. Revision 0010 (M1.7 foundation): the challenge screening version (immutable), a held challenge request that an
--      approval turns into a challenge, and no non-terminal challenge without a time exit (D89, D96)
-- ---------------------------------------------------------------------------------------------------
BEGIN;
INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means, source_text,
                       proposer_side, a, c, accept_deadline, close_at, last_event_at, created_at, next_due_at,
                       screening_version) VALUES
  ('00000000-0000-7000-8000-0000000000b2', '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000001',
   '00000000-0000-7000-8000-000000000002', 'Rain by Friday', 'Any rain', 'Window', 'NO', 1000000, 600000,
   now() + interval '1 day', now() + interval '2 days', now(), now(), now() + interval '1 day', 'screening-2026.12-3');
SELECT pg_temp.expect_error('a malformed challenge screening version (revision 0010)', $q$
  INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means, source_text,
                         proposer_side, a, c, accept_deadline, close_at, last_event_at, created_at, next_due_at,
                         screening_version) VALUES
    ('00000000-0000-7000-8000-0000000000b3', '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-000000000002', 'Rain by Friday', 'Any rain', 'Window', 'NO', 1000000, 600000,
     now() + interval '1 day', now() + interval '2 days', now(), now(), now() + interval '1 day', 'Bad Version') $q$, '23514');
SELECT pg_temp.expect_error('the challenge screening version is immutable (revision 0010)', $q$
  UPDATE challenge SET screening_version = 'screening-2026.12-1' WHERE id = '00000000-0000-7000-8000-0000000000b2' $q$, '23000');
SELECT pg_temp.expect_error('an open challenge without a due time (revision 0010, D89)', $q$
  INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means, source_text,
                         proposer_side, a, c, accept_deadline, close_at, last_event_at, created_at, next_due_at) VALUES
    ('00000000-0000-7000-8000-0000000000b4', '00000000-0000-7000-8000-0000000000c1', 1, '00000000-0000-7000-8000-000000000001',
     '00000000-0000-7000-8000-000000000002', 'Rain by Friday', 'Any rain', 'Window', 'NO', 1000000, 600000,
     now() + interval '1 day', now() + interval '2 days', now(), now(), NULL) $q$, '23514');
SELECT pg_temp.expect_error('an accepted challenge cannot lose its due time (revision 0010, D89)', $q$
  UPDATE challenge SET next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000b1' $q$, '23514');
-- a closed challenge waits for the H9 deadline: close_at + 14 days
UPDATE challenge SET status = 'CLOSED', next_due_at = close_at + interval '14 days' WHERE id = '00000000-0000-7000-8000-0000000000b1';
SELECT pg_temp.expect_error('a closed challenge without a due time (revision 0010, D89)', $q$
  UPDATE challenge SET next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000b1' $q$, '23514');
-- a held CHALLENGE request approved by staff points at the challenge it created
INSERT INTO review_request (id, community_id, submitter_user_id, item_type, payload, matched_categories, expires_at,
                            screening_version)
  VALUES ('00000000-0000-7000-8000-000000000911', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'CHALLENGE', '{}', ARRAY['X7'], now() + interval '72 hours', 'screening-2026.12-3'),
         ('00000000-0000-7000-8000-000000000912', '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001',
          'MARKET', '{}', ARRAY['X7'], now() + interval '72 hours', 'screening-2026.12-3');
SELECT pg_temp.expect_error('a challenge approval without its challenge (revision 0010)', $q$
  UPDATE review_request SET status = 'APPROVED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009'
   WHERE id = '00000000-0000-7000-8000-000000000911' $q$, '23514');
SELECT pg_temp.expect_error('a market request approved with a challenge (revision 0010)', $q$
  UPDATE review_request SET status = 'APPROVED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009',
         challenge_id = '00000000-0000-7000-8000-0000000000b2'
   WHERE id = '00000000-0000-7000-8000-000000000912' $q$, '23514');
UPDATE review_request SET status = 'APPROVED', decided_at = now(), decided_by_user_id = '00000000-0000-7000-8000-000000000009',
       challenge_id = '00000000-0000-7000-8000-0000000000b2'
 WHERE id = '00000000-0000-7000-8000-000000000911';
DO $$ BEGIN RAISE NOTICE 'ok   revision 0010 challenge screening version, challenge approval, due-time check'; END $$;
ROLLBACK;

-- ---------------------------------------------------------------------------------------------------
-- 13f. Revision 0011 (M1.8 foundation): no non-terminal market without a time exit (D114), the salt of a dispute vote
-- ---------------------------------------------------------------------------------------------------
BEGIN;
INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, visibility, ambiguity_rule,
                    status, close_at, resolve_by, opened_at, last_event_at, created_at, next_due_at) VALUES
  ('00000000-0000-7000-8000-0000000000a9', '00000000-0000-7000-8000-0000000000c1', 1,
   '00000000-0000-7000-8000-000000000003', '00000000-0000-7000-8000-000000000003', 'OPEN', 'INVALID',
   'OPEN', now() + interval '1 day', now() + interval '2 days', now(), now(), now(), now() + interval '1 day');
SELECT pg_temp.expect_error('an open market without a due time (revision 0011, D114)', $q$
  UPDATE market SET next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000a9' $q$, '23514');
SELECT pg_temp.expect_error('a closed market without a due time (revision 0011, D114)', $q$
  UPDATE market SET status = 'CLOSED', next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000a9' $q$, '23514');
-- a closed market waits for the M10 deadline: resolve_by + 144 hours
UPDATE market SET status = 'CLOSED', next_due_at = resolve_by + interval '144 hours'
 WHERE id = '00000000-0000-7000-8000-0000000000a9';
SELECT pg_temp.expect_error('a closed market cannot lose its due time (revision 0011, D114)', $q$
  UPDATE market SET next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000a9' $q$, '23514');
SELECT pg_temp.expect_error('a vote without its salt (revision 0011)', $q$
  INSERT INTO dispute_vote (dispute_id, community_id, user_id, vote, t)
    VALUES ('00000000-0000-7000-8000-0000000000d9', '00000000-0000-7000-8000-0000000000c1',
            '00000000-0000-7000-8000-000000000002', 'YES', now()) $q$, '23502');
SELECT pg_temp.expect_error('a vote salt of the wrong length (revision 0011)', $q$
  INSERT INTO dispute_vote (dispute_id, community_id, user_id, vote, t, salt)
    VALUES ('00000000-0000-7000-8000-0000000000d9', '00000000-0000-7000-8000-0000000000c1',
            '00000000-0000-7000-8000-000000000002', 'YES', now(), '\x0102') $q$, '23514');
DO $$ BEGIN RAISE NOTICE 'ok   revision 0011 market due-time check, vote salt'; END $$;
ROLLBACK;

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
  IF EXISTS (SELECT 1 FROM chain_tx t WHERE NOT EXISTS (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)) THEN
    RAISE EXCEPTION 'FAIL ACC-15 an executed reserve transaction has no posting';
  END IF;
  RAISE NOTICE 'ok   invariant queries clean; reserve identity % = % = %', onchain, mirror, liabilities;
END $$;

\echo 'SMOKE TEST PASSED'
