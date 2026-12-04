#!/usr/bin/env bash
# Test of monitor.sh against a DISPOSABLE stack: healthy baseline, then each fault is induced and must be reported by
# the right check, notified once (firing), and resolved when the fault is removed.  Evidence under $EVIDENCE_DIR.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"; D="$REPO/deploy"
EVID="${EVIDENCE_DIR:-$HOME/Projects/YapBet-evidence/alpha-d}"
RUN="monitor-test-$(date -u +%Y%m%dT%H%M%SZ)"; W="$EVID/$RUN"; mkdir -p "$W/backups" "$W/state"
exec > >(tee -a "$W/test.log") 2>&1
PROJECT="${TEST_PROJECT:-yapbetalphad}"; IMAGE="${TEST_IMAGE:-yapbet-alpha-d-app:local}"; SUBNET_OCTET=93; HTTP_PORT_TEST=18092
source "$D/tests/lib-test-stack.sh"; make_env
trap teardown EXIT
bring_up; seed
fails=0
mon() { MONITOR_VERBOSE=1 "$D/monitor/monitor.sh" >"$W/mon.out" 2>"$W/mon.err" || true; cp "$W/mon.out" "$W/mon-$((++MONN)).out"; }; MONN=0
lvl() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["checks"][sys.argv[2]]["level"])' "$W/state/monitor-status.json" "$1"; }
expect() { # expect <check> <level> <what>
  local got; got="$(lvl "$1")"
  if [[ "$got" == "$2" ]]; then echo "ok   $1 = $2 ($3)"; else echo "FAIL $1 = $got, wanted $2 ($3)"; fails=$((fails+1)); fi
}
alerts() { wc -l < "$W/state/alerts.log" 2>/dev/null || echo 0; }
pg() { dc exec -T postgres psql -U postgres -d yapbet -X -q -c "$1"; }

echo "== baseline before any backup: warnings expected, no CRIT except the missing backup =="
sleep 5; mon
expect containers OK "all up"; expect api_ready OK ""; expect worker_heartbeat OK ""; expect invariant OK "worker ran it at start"
expect backup_fresh CRIT "no backup yet"; expect drill_fresh WARN "no drill yet"; expect offsite WARN "no backup run"
expect deploy_mode OK "STANDALONE recorded by init-mode"
# the worker's first audit-head step ran at start, before any audit event existed; it repeats every <=1 h: restart it
dc restart worker >/dev/null
for _ in $(seq 1 45); do ls "$W"/audit-heads/audit-head-*.json >/dev/null 2>&1 && break; sleep 2; done
ls "$W"/audit-heads/audit-head-*.json >/dev/null 2>&1 && echo "ok   the worker wrote a signed audit head: $(ls "$W/audit-heads" | head -1)" || { echo "FAIL no audit head written by the worker"; fails=$((fails+1)); }
mon; expect audit_head OK "fresh head"
echo "== fault: audit head 32 h old (WARN), 3 days old (CRIT) =="
HEAD="$(ls "$W"/audit-heads/audit-head-*.json | head -1)"
touch -d '32 hours ago' "$HEAD"; mon; expect audit_head WARN "32 h old, interval 24 h"
touch -d '3 days ago' "$HEAD"; mon; expect audit_head CRIT "3 days old"
touch "$HEAD"; mon; expect audit_head OK "head fresh again"

echo "== after a backup and a drill: healthy =="
"$D/backup/backup.sh" >/dev/null 2>&1; "$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" >/dev/null 2>&1
mon; expect backup_fresh OK "fresh"; expect drill_fresh OK "fresh"; expect offsite WARN "none configured"
for c in deploy_mode audit_head containers api_ready worker_heartbeat job_backlog outbox freezes invariant wal db_connections disk_docker disk_backups host_memory disk_free oom memory; do expect $c OK "healthy"; done
n0="$(alerts)"; mon; [[ "$(alerts)" == "$n0" ]] && echo "ok   no repeat notification for an unchanged state" || { echo "FAIL repeated alert"; fails=$((fails+1)); }

echo "== fault: deployment mode record not STANDALONE (mode appended-only; forced with triggers off) =="
if pg "SET session_replication_role = replica; UPDATE yapbet.deployment_mode_event SET mode = 'YAPCHAIN_BACKED', issuance_cap = NULL;" 2>"$W/modefault.err"; then
  mon; expect deploy_mode CRIT "recorded mode YAPCHAIN_BACKED"
  pg "SET session_replication_role = replica; UPDATE yapbet.deployment_mode_event SET mode = 'STANDALONE', issuance_cap = 1000000000000;"
  mon; expect deploy_mode OK "mode restored"
else echo "note: mode fault not inducible ($(tail -1 "$W/modefault.err" | cut -c1-100)); deploy_mode only checked healthy"; fi
echo "== fault: stale worker heartbeat + overdue job =="
pg "UPDATE yapbet.worker_heartbeat SET beat_at = beat_at - interval '10 minutes';"
mon; expect worker_heartbeat CRIT "heartbeat 10 min old"
echo "== fault: invariant failure recorded, freeze active =="
pg "INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, failures, run_trigger) VALUES (gen_random_uuid(), 'INVARIANT', now(), now() + interval '1 second', false, '[{\"id\":\"ACC-2\"}]', 'MANUAL');"
pg "INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by) VALUES ('settlement_frozen', true, 'test', 'INVARIANT', 'monitor-test');"
mon; expect invariant CRIT "failed run"; expect freezes CRIT "settlement_frozen"
echo "== fault: backup stale (60 h) and a failed drill =="
touch -d '60 hours ago' "$W"/backups/daily/yapbet-*/manifest.json
echo '{"ts":"x","ok":false}' > "$W/state/drill-last.json"
mon; expect backup_fresh CRIT "60 h old"; expect drill_fresh CRIT "drill failed"
echo "== fault: worker container paused, api stopped =="
dc pause worker >/dev/null; dc stop api >/dev/null
mon; expect containers CRIT "worker paused/api stopped"; expect api_ready CRIT "api down"
echo "== alerts raised: $(alerts) =="; tail -n 12 "$W/state/alerts.log"
grep -q "\[firing\] CRIT .* worker_heartbeat" "$W/state/alerts.log" || { echo "FAIL no firing alert for worker_heartbeat"; fails=$((fails+1)); }

echo "== recovery =="
dc unpause worker >/dev/null; dc start api >/dev/null; sleep 8
pg "UPDATE yapbet.worker_heartbeat SET beat_at = clock_timestamp(); UPDATE yapbet.system_flag SET active = false;"
sleep 2; dc --profile ops run --rm -T migrate yapbet-admin invariant-check >/dev/null
"$D/backup/backup.sh" >/dev/null 2>&1; "$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" >/dev/null 2>&1
dc exec -T api python -c "print(1)" >/dev/null; sleep 20; mon
for c in containers api_ready worker_heartbeat invariant freezes backup_fresh drill_fresh; do expect $c OK "recovered"; done
grep -q "\[resolved\] OK .* worker_heartbeat" "$W/state/alerts.log" && echo "ok   resolved notification sent" || { echo "FAIL no resolved notification"; fails=$((fails+1)); }
echo "== status.json =="; cat "$W/state/monitor-status.json" | python3 -m json.tool | head -30
echo "RESULT: $([[ $fails -eq 0 ]] && echo PASS || echo "FAIL ($fails)")  evidence: $W"; scrub_work
exit $fails
