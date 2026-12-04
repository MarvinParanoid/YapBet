SET search_path = yapbet, pg_catalog;
-- Data-parity probe, run at backup time (on the live DB) and again after a restore (drill); the two outputs must match.
-- One line per metric "name=value".  Only counts and a hash tip; nothing personal.
SELECT 'app_user=' || count(*) FROM app_user
UNION ALL SELECT 'ledger_account=' || count(*) FROM ledger_account
UNION ALL SELECT 'posting=' || count(*) FROM posting
UNION ALL SELECT 'market=' || count(*) FROM market
UNION ALL SELECT 'community=' || count(*) FROM community
UNION ALL SELECT 'settlement=' || count(*) FROM settlement
UNION ALL SELECT 'audit_event=' || count(*) FROM audit_event
UNION ALL SELECT 'audit_tip_seq=' || coalesce(max(seq), 0) FROM audit_event
UNION ALL SELECT 'audit_tip_hash=' || coalesce((SELECT entry_hash::text FROM audit_event ORDER BY seq DESC LIMIT 1), 'none')
UNION ALL SELECT 'alembic=' || coalesce(max(version_num), 'none') FROM alembic_version
ORDER BY 1;
