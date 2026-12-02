-- Downgrade of revision 0002 (development aid, T-MIG-04; production never runs down-migrations).
SET lock_timeout = '5s';
SET search_path = yapbet;

DROP TABLE job;
DELETE FROM job_item_failure WHERE item_type = 'JOB';
ALTER TABLE job_item_failure DROP CONSTRAINT job_item_failure_item_type_check;
ALTER TABLE job_item_failure ADD CONSTRAINT job_item_failure_item_type_check
  CHECK (item_type IN ('MARKET','CHALLENGE','OUTBOX'));
