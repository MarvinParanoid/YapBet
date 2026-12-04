-- EXPERIMENTAL revision 0099 (standalone migration PoC; docs/research/standalone-migration-design.md). Never merged.
SET lock_timeout = '5s';
SET search_path = yapbet;

-- 1. widen domains, CHECKs and the singleton index by rewriting their current definitions (additive text edits)
DO $$
DECLARE r record; d text; n int;
BEGIN
  FOR r IN SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE contypid = 'yapbet.account_kind'::regtype LOOP
    d := replace(r.def, '''MEMBER''::text', '''MEMBER''::text, ''ISSUANCE''::text');
    IF d = r.def THEN RAISE EXCEPTION 'account_kind definition not rewritable: %', r.def; END IF;
    EXECUTE format('ALTER DOMAIN account_kind DROP CONSTRAINT %I', r.conname);
    EXECUTE format('ALTER DOMAIN account_kind ADD CONSTRAINT %I %s', r.conname, d);
  END LOOP;
  FOR r IN SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE contypid = 'yapbet.posting_kind'::regtype LOOP
    d := replace(r.def, '''DEPOSIT_CREDIT''::text', '''DEPOSIT_CREDIT''::text, ''ISSUANCE_FUNDING''::text, ''ISSUANCE_RETIREMENT''::text, ''MIGRATION_FUNDING''::text');
    IF d = r.def THEN RAISE EXCEPTION 'posting_kind definition not rewritable: %', r.def; END IF;
    EXECUTE format('ALTER DOMAIN posting_kind DROP CONSTRAINT %I', r.conname);
    EXECUTE format('ALTER DOMAIN posting_kind ADD CONSTRAINT %I %s', r.conname, d);
  END LOOP;

  FOR r IN SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE conrelid = 'yapbet.ledger_account'::regclass
                  AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%CHAIN_RESERVE%' LOOP
    EXECUTE format('ALTER TABLE ledger_account DROP CONSTRAINT %I', r.conname);
    IF r.def LIKE '%>= 0%' THEN
      EXECUTE format('ALTER TABLE ledger_account ADD CONSTRAINT %I CHECK (kind IN (''CHAIN_RESERVE'',''ISSUANCE'') OR balance >= 0)', r.conname);
    ELSE
      EXECUTE format('ALTER TABLE ledger_account ADD CONSTRAINT %I CHECK (kind NOT IN (''CHAIN_RESERVE'',''ISSUANCE'') OR balance <= 0)', r.conname);
    END IF;
  END LOOP;
  DROP INDEX ledger_account_singleton_uq;
  CREATE UNIQUE INDEX ledger_account_singleton_uq ON ledger_account (kind)
    WHERE kind IN ('SUSPENSE_DEPOSIT','OPERATOR_EQUITY','GRANT_BUDGET','UNCLAIMED','OPERATOR_FEES','NETWORK_FEES','CHAIN_RESERVE','ISSUANCE');

  FOR r IN SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint
            WHERE conrelid = 'yapbet.posting'::regclass AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%RESERVE_LOSS%' LOOP
    IF r.def LIKE '%actor_user_id%' THEN
      d := replace(r.def, '''UNCLAIMED_CLAIM''::text', '''UNCLAIMED_CLAIM''::text, ''ISSUANCE_FUNDING''::text, ''ISSUANCE_RETIREMENT''::text, ''MIGRATION_FUNDING''::text');
    ELSE
      d := replace(r.def, '''RESERVE_LOSS''::text', '''RESERVE_LOSS''::text, ''MIGRATION_FUNDING''::text');
    END IF;
    IF d = r.def THEN RAISE EXCEPTION 'posting CHECK not rewritable: %', r.def; END IF;
    EXECUTE format('ALTER TABLE posting DROP CONSTRAINT %I', r.conname);
    EXECUTE format('ALTER TABLE posting ADD CONSTRAINT %I %s', r.conname, d);
  END LOOP;

  -- posting_check: purely additive WHEN branch in shape_ok; the real checks of the new kinds live in posting_check_poc
  d := pg_get_functiondef('yapbet.posting_check()'::regprocedure);
  n := (length(d) - length(replace(d, 'ELSE false END;', ''))) / length('ELSE false END;');
  IF n <> 1 THEN RAISE EXCEPTION 'posting_check: expected one shape_ok terminator, found %', n; END IF;
  d := replace(d, 'ELSE false END;', 'WHEN ''ISSUANCE_FUNDING'' THEN true WHEN ''ISSUANCE_RETIREMENT'' THEN true WHEN ''MIGRATION_FUNDING'' THEN true ELSE false END;');
  EXECUTE d;
END $$;

-- 2. mode history, journal, funding marker
CREATE TABLE deployment_mode_event (
  seq            bigserial PRIMARY KEY,
  kind           text NOT NULL CHECK (kind IN ('INIT','MIGRATION')),
  from_mode      text CHECK (from_mode = 'STANDALONE'),
  to_mode        text NOT NULL CHECK (to_mode IN ('STANDALONE','YAPCHAIN_BACKED')),
  economy_id     uuid NOT NULL,
  manifest_hash  bytea,
  snapshot_hash  bytea,
  funded_total   bigint,
  cut_txid       xid8 NOT NULL DEFAULT pg_current_xact_id(),
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK ((kind = 'INIT') = (from_mode IS NULL)),
  CHECK (kind = 'INIT' OR (to_mode = 'YAPCHAIN_BACKED' AND manifest_hash IS NOT NULL AND funded_total IS NOT NULL))
);
CREATE UNIQUE INDEX deployment_mode_event_kind_uq ON deployment_mode_event (kind);

CREATE FUNCTION current_mode() RETURNS text LANGUAGE plpgsql AS $$
BEGIN  -- no row = the pre-Standalone behaviour (BACKED); the real design fails closed instead
  RETURN coalesce((SELECT to_mode FROM deployment_mode_event ORDER BY seq DESC LIMIT 1), 'YAPCHAIN_BACKED');
END $$;

CREATE TABLE migration_journal (
  id           bigserial PRIMARY KEY,
  migration_id uuid NOT NULL,
  step         text NOT NULL,
  state        text NOT NULL CHECK (state IN ('STARTED','DONE','FAILED','ABORTED')),
  inputs_hash  bytea,
  outputs      jsonb NOT NULL DEFAULT '{}'::jsonb,
  operator     text NOT NULL,
  at           timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE migration_funding_tx (
  yap_tx_id      sha256 PRIMARY KEY REFERENCES chain_tx(yap_tx_id),
  mode_event_seq bigint NOT NULL REFERENCES deployment_mode_event(seq),
  amount         bigint NOT NULL CHECK (amount >= 1)
);
CREATE FUNCTION append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege'; END $$;
CREATE TRIGGER dme_append_only BEFORE UPDATE OR DELETE ON deployment_mode_event FOR EACH ROW EXECUTE FUNCTION append_only();
CREATE TRIGGER mj_append_only BEFORE UPDATE OR DELETE ON migration_journal FOR EACH ROW EXECUTE FUNCTION append_only();
CREATE TRIGGER mft_append_only BEFORE UPDATE OR DELETE ON migration_funding_tx FOR EACH ROW EXECUTE FUNCTION append_only();
GRANT SELECT ON deployment_mode_event, migration_journal, migration_funding_tx
  TO yapbet_readonly, yapbet_app, yapbet_maintenance, yapbet_gateway;

-- 3. the mode row guard (BEFORE) and the commit-time check of the cut (deferred constraint trigger)
CREATE FUNCTION mode_event_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_user NOT IN (SELECT rolname FROM pg_roles WHERE rolname = 'yapbet_owner' OR rolsuper) THEN
    RAISE EXCEPTION 'only the owner role writes the mode history' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.kind = 'MIGRATION' THEN
    IF current_mode() <> 'STANDALONE' THEN RAISE EXCEPTION 'migration requires STANDALONE' USING ERRCODE = 'check_violation'; END IF;
    IF NOT EXISTS (SELECT 1 FROM migration_journal j WHERE j.step = 'FUNDING_VERIFIED' AND j.state = 'DONE'
                    AND j.inputs_hash = NEW.manifest_hash) THEN
      RAISE EXCEPTION 'no FUNDING_VERIFIED journal row for this manifest' USING ERRCODE = 'check_violation';
    END IF;
    IF (SELECT count(*) FROM system_flag WHERE active AND cause = 'MANUAL') < 3 THEN
      RAISE EXCEPTION 'the three MANUAL freezes must be active at the cut' USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER mode_event_guard BEFORE INSERT ON deployment_mode_event FOR EACH ROW EXECUTE FUNCTION mode_event_guard();

CREATE FUNCTION mode_event_cut_check() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
DECLARE iss bigint; posted bigint; marked bigint; txs bigint;
BEGIN
  SELECT coalesce(sum(balance), 0) INTO iss FROM ledger_account WHERE kind = 'ISSUANCE';
  IF iss <> 0 THEN RAISE EXCEPTION 'cut: ISSUANCE balance is %, must be 0', iss USING ERRCODE = 'check_violation'; END IF;
  SELECT coalesce(sum(e.amount), 0) INTO posted FROM posting p JOIN entry e ON e.posting_id = p.id
    JOIN ledger_account a ON a.id = e.account_id
   WHERE p.kind = 'MIGRATION_FUNDING' AND p.created_txid = NEW.cut_txid AND a.kind = 'CHAIN_RESERVE';
  IF -posted <> NEW.funded_total THEN
    RAISE EXCEPTION 'cut: MIGRATION_FUNDING postings total %, manifest says %', -posted, NEW.funded_total USING ERRCODE = 'check_violation';
  END IF;
  SELECT coalesce(sum(m.amount), 0), count(*) INTO marked, txs FROM migration_funding_tx m JOIN chain_tx t ON t.yap_tx_id = m.yap_tx_id
   WHERE m.mode_event_seq = NEW.seq AND t.amount = m.amount;
  IF marked <> NEW.funded_total OR txs < 1 THEN
    RAISE EXCEPTION 'cut: funding markers total %, manifest says %', marked, NEW.funded_total USING ERRCODE = 'check_violation';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM chain_network) OR NOT EXISTS (SELECT 1 FROM reserve_address WHERE role = 'HOT') THEN
    RAISE EXCEPTION 'cut: network and HOT reserve address must be registered' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER mode_event_cut AFTER INSERT ON deployment_mode_event DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW WHEN (NEW.kind = 'MIGRATION') EXECUTE FUNCTION mode_event_cut_check();

-- 4. the seal: chain tables accept inserts only while the (transaction-visible) mode is YAPCHAIN_BACKED
CREATE FUNCTION assert_backed_mode() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
BEGIN
  IF current_mode() <> 'YAPCHAIN_BACKED' THEN
    RAISE EXCEPTION 'chain table % is sealed while the deployment is %', TG_TABLE_NAME, current_mode() USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER seal_chain_network BEFORE INSERT ON chain_network FOR EACH ROW EXECUTE FUNCTION assert_backed_mode();
CREATE TRIGGER seal_reserve_address BEFORE INSERT ON reserve_address FOR EACH ROW EXECUTE FUNCTION assert_backed_mode();
CREATE TRIGGER seal_chain_tx BEFORE INSERT ON chain_tx FOR EACH ROW EXECUTE FUNCTION assert_backed_mode();
CREATE TRIGGER seal_deposit BEFORE INSERT ON deposit FOR EACH ROW EXECUTE FUNCTION assert_backed_mode();
CREATE TRIGGER seal_withdrawal BEFORE INSERT ON withdrawal FOR EACH ROW EXECUTE FUNCTION assert_backed_mode();

-- 5. checks of the three new posting kinds
CREATE FUNCTION posting_check_poc() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = yapbet AS $$
DECLARE
  p posting%ROWTYPE; m deployment_mode_event%ROWTYPE; tx chain_tx%ROWTYPE;
  n int; iss_neg int; iss_pos int; gb_pos int; oe_pos int; oe_neg int; gb_neg int; of_neg int; cr_neg int; a_cr bigint;
BEGIN
  SELECT * INTO p FROM posting WHERE id = NEW.id;
  SELECT count(*),
         count(*) FILTER (WHERE a.kind = 'ISSUANCE' AND e.amount < 0), count(*) FILTER (WHERE a.kind = 'ISSUANCE' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'GRANT_BUDGET' AND e.amount > 0), count(*) FILTER (WHERE a.kind = 'OPERATOR_EQUITY' AND e.amount > 0),
         count(*) FILTER (WHERE a.kind = 'OPERATOR_EQUITY' AND e.amount < 0), count(*) FILTER (WHERE a.kind = 'GRANT_BUDGET' AND e.amount < 0),
         count(*) FILTER (WHERE a.kind = 'OPERATOR_FEES' AND e.amount < 0), count(*) FILTER (WHERE a.kind = 'CHAIN_RESERVE' AND e.amount < 0),
         coalesce(sum(e.amount) FILTER (WHERE a.kind = 'CHAIN_RESERVE'), 0)
    INTO n, iss_neg, iss_pos, gb_pos, oe_pos, oe_neg, gb_neg, of_neg, cr_neg, a_cr
    FROM entry e JOIN ledger_account a ON a.id = e.account_id WHERE e.posting_id = p.id;
  IF p.kind = 'ISSUANCE_FUNDING' THEN
    IF current_mode() <> 'STANDALONE' OR NOT (n = 2 AND iss_neg = 1 AND gb_pos + oe_pos = 1) THEN
      RAISE EXCEPTION 'ISSUANCE_FUNDING % rejected (mode % or shape)', p.id, current_mode() USING ERRCODE = 'check_violation';
    END IF;
  ELSIF p.kind = 'ISSUANCE_RETIREMENT' THEN
    IF current_mode() <> 'STANDALONE' OR NOT (n = 2 AND iss_pos = 1 AND oe_neg + gb_neg + of_neg = 1) THEN
      RAISE EXCEPTION 'ISSUANCE_RETIREMENT % rejected (mode % or shape)', p.id, current_mode() USING ERRCODE = 'check_violation';
    END IF;
  ELSIF p.kind = 'MIGRATION_FUNDING' THEN
    SELECT * INTO m FROM deployment_mode_event WHERE kind = 'MIGRATION';
    SELECT * INTO tx FROM chain_tx WHERE yap_tx_id = p.yap_tx_id;
    IF m.seq IS NULL OR p.created_txid <> m.cut_txid THEN
      RAISE EXCEPTION 'MIGRATION_FUNDING % only in the transaction of the MIGRATION mode row', p.id USING ERRCODE = 'check_violation';
    END IF;
    IF NOT (n = 2 AND cr_neg = 1 AND iss_pos = 1 AND a_cr = -tx.amount) OR tx.recipient NOT IN (SELECT address FROM reserve_address)
       OR tx.sender IN (SELECT address FROM reserve_address) OR NOT EXISTS (SELECT 1 FROM migration_funding_tx x WHERE x.yap_tx_id = p.yap_tx_id) THEN
      RAISE EXCEPTION 'MIGRATION_FUNDING % differs from its funding transaction', p.id USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER posting_check_poc AFTER INSERT ON posting DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW WHEN (NEW.kind IN ('ISSUANCE_FUNDING','ISSUANCE_RETIREMENT','MIGRATION_FUNDING')) EXECUTE FUNCTION posting_check_poc();
