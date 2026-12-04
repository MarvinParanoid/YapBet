SET search_path = yapbet, pg_catalog;
SELECT 'heartbeat_age=' || coalesce((extract(epoch FROM clock_timestamp() - max(beat_at)))::bigint::text, 'none') FROM worker_heartbeat
UNION ALL SELECT 'job_due_age=' || coalesce((extract(epoch FROM clock_timestamp() - min(due_at)))::bigint, 0)
  FROM job WHERE done_at IS NULL AND due_at < clock_timestamp() AND (leased_until IS NULL OR leased_until < clock_timestamp())
UNION ALL SELECT 'market_due_age=' || coalesce((extract(epoch FROM clock_timestamp() - min(next_due_at)))::bigint, 0)
  FROM market WHERE next_due_at IS NOT NULL AND next_due_at < clock_timestamp()
UNION ALL SELECT 'challenge_due_age=' || coalesce((extract(epoch FROM clock_timestamp() - min(next_due_at)))::bigint, 0)
  FROM challenge WHERE next_due_at IS NOT NULL AND next_due_at < clock_timestamp()
UNION ALL SELECT 'outbox_stale=' || count(*) FROM outbox_message
  WHERE sent_at IS NULL AND dead_at IS NULL AND available_at < clock_timestamp() - interval '15 minutes'
UNION ALL SELECT 'outbox_dead=' || count(*) FROM outbox_message WHERE dead_at IS NOT NULL
UNION ALL SELECT 'quarantined=' || count(*) FROM job_item_failure WHERE quarantined_at IS NOT NULL
UNION ALL SELECT 'freezes=' || coalesce(string_agg(name, ','), '') FROM system_flag WHERE active
UNION ALL SELECT 'inv_ok=' || coalesce((SELECT ok::text FROM invariant_check_run WHERE kind = 'INVARIANT' ORDER BY finished_at DESC LIMIT 1), 'none')
UNION ALL SELECT 'inv_age=' || coalesce((SELECT extract(epoch FROM clock_timestamp() - finished_at)::bigint::text FROM invariant_check_run WHERE kind = 'INVARIANT' ORDER BY finished_at DESC LIMIT 1), 'none')
UNION ALL SELECT 'deploy_mode=' || coalesce((SELECT mode FROM deployment_mode_event ORDER BY seq LIMIT 1), 'none')
UNION ALL SELECT 'audit_events=' || (SELECT count(*) FROM audit_event)
UNION ALL SELECT 'db_bytes=' || pg_database_size(current_database())
UNION ALL SELECT 'wal_bytes=' || coalesce((SELECT sum(size) FROM pg_ls_waldir()), 0)
UNION ALL SELECT 'max_wal_bytes=' || (SELECT setting::bigint * 1024 * 1024 FROM pg_settings WHERE name = 'max_wal_size')
UNION ALL SELECT 'connections=' || count(*) FROM pg_stat_activity WHERE datname = current_database()
UNION ALL SELECT 'max_connections=' || (SELECT setting FROM pg_settings WHERE name = 'max_connections');
