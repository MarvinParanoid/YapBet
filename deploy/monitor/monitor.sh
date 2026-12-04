#!/usr/bin/env bash
# Essential monitoring for the single-VPS alpha: one pass = run every check, write $STATE_DIR/monitor-status.json,
# notify (pluggable) on state CHANGES and re-notify CRIT every MONITOR_RENOTIFY_HOURS (6).  Run every 5 minutes by
# systemd (deploy/systemd) or cron.  No extra container, no memory budget used: it runs on the host and talks to the
# stack through `docker compose exec` (read-only SQL as the postgres superuser over the container's local socket).
#
# Checks (name: WARN / CRIT thresholds):
#   containers        every service running and healthy                                  CRIT otherwise
#   api_ready         GET /readyz inside the api container = ready (db, migrations, clock, secrets)     CRIT
#   deploy_mode       the database's mode record exists and is STANDALONE (the mode is sealed, never changes)  CRIT
#   audit_head        newest signed audit-log head in the host directory: >1.25 intervals WARN, >2 intervals CRIT
#                     (the worker's own alert is audit_head.missing); none at all while audit events exist     WARN
#   worker_heartbeat  newest worker_heartbeat age                                       >120 s WARN, >300 s CRIT
#   job_backlog       oldest overdue job / market / challenge                           >120 s WARN, >600 s CRIT
#   outbox            stale (>15 min) pending or dead e-mail messages; quarantined items         WARN
#   freezes           any system_flag active (settlement/withdrawals/exposure frozen)           CRIT
#   invariant         last invariant_check run ok and younger than 2.5 h (worker runs hourly)    CRIT if failed, WARN if stale
#   disk              filesystem of the Docker data root and of BACKUP_DIR                 >80 % WARN, >90 % CRIT
#   wal               pg_wal size vs max_wal_size x 1.25                                        WARN
#   db_connections    connections vs max_connections                                       >80 % WARN
#   host_memory       host MemAvailable (co-hosted VPS): <120 MiB WARN, <60 MiB CRIT (HOST_MEM_*_MIB)
#   disk_free         absolute free MiB on the Docker filesystem: <2500 WARN, <1200 CRIT (DISK_FREE_*_MIB)
#   memory / oom      container memory vs limit (>90 % WARN); any OOM-killed container          CRIT
#   backup_fresh      newest backup set age                                           >26 h WARN, >50 h CRIT; last run failed CRIT
#   offsite           off-site push failed / not configured                                      WARN
#   drill_fresh       last restore drill age >8 d WARN; last drill failed CRIT
#   cert_expiry       TLS certificate days left (only when SITE_ADDRESS is a host name)      <14 d WARN, <7 d CRIT
#   clock             host clock synchronised (timedatectl)                                      WARN
# Exit status: 0 all OK, 1 at least one WARN, 2 at least one CRIT.  Notifier: $MONITOR_NOTIFIER (executable), see
# deploy/monitor/notifiers/.  Optional dead-man's switch: GET $HEARTBEAT_URL after every completed pass.
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib.sh"
load_env
NOW=$(date +%s)
mkdir -p "$STATE_DIR"
STATUS="$STATE_DIR/monitor-status.json"; NOTIFY_STATE="$STATE_DIR/monitor-notified.json"
NOTIFIER="${MONITOR_NOTIFIER:-$DEPLOY_DIR/monitor/notifiers/log.sh}"
declare -A LEVEL DETAIL
ORDER=()
rep() { ORDER+=("$1"); LEVEL[$1]="$2"; DETAIL[$1]="$3"; }
age_of_file() { echo $(( NOW - $(stat -c %Y "$1") )); }
json_get() { python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get(sys.argv[2],""))' "$1" "$2" 2>/dev/null || true; }
level_by() { # level_by <value> <warn> <crit>  (higher is worse)
  if (( $1 > $3 )); then echo CRIT; elif (( $1 > $2 )); then echo WARN; else echo OK; fi
}

# --- containers and readiness
ps_json="$(compose ps --all --format json 2>/dev/null || true)"
if [[ -z "$ps_json" ]]; then rep containers CRIT "docker compose ps returned nothing (docker down?)"; else
  bad="$(printf '%s\n' "$ps_json" | python3 "$DEPLOY_DIR/monitor/ps_unhealthy.py")"
  [[ -z "$bad" ]] && rep containers OK "all services running and healthy" || rep containers CRIT "$bad"
fi
probe='import urllib.request,urllib.error,json,sys
try:
    r=urllib.request.urlopen("http://127.0.0.1:8000/readyz",timeout=4); b=json.loads(r.read())
except urllib.error.HTTPError as e:
    b=json.loads(e.read())
print(b["status"], ",".join(b.get("failed",[])))
sys.exit(0 if b["status"]=="ready" else 1)'
if out="$(compose exec -T api python -c "$probe" 2>&1)"; then rep api_ready OK "ready"; else rep api_ready CRIT "$(echo "$out" | tail -1 | cut -c1-160)"; fi

# --- database-side metrics, one query
declare -A M
if rows="$(compose exec -T postgres psql -U postgres -d yapbet -X -v ON_ERROR_STOP=1 -At < "$DEPLOY_DIR/monitor/metrics.sql" 2>&1)"; then
  while IFS='=' read -r k v; do [[ "$k" =~ ^[a-z_]+$ ]] && M[$k]="$v"; done <<<"$rows"
else
  rep database CRIT "metrics query failed: $(echo "$rows" | tail -1 | cut -c1-140)"
fi
if [[ -n "${M[heartbeat_age]:-}" ]]; then
  h="${M[heartbeat_age]}"
  if [[ "$h" == none ]]; then rep worker_heartbeat CRIT "no heartbeat row"
  else rep worker_heartbeat "$(level_by "$h" 120 300)" "heartbeat ${h}s old"; fi
  worst=0; for k in job_due_age market_due_age challenge_due_age; do (( ${M[$k]:-0} > worst )) && worst=${M[$k]}; done
  rep job_backlog "$(level_by "$worst" 120 600)" "oldest overdue item ${worst}s (jobs ${M[job_due_age]}s, markets ${M[market_due_age]}s, challenges ${M[challenge_due_age]}s)"
  if (( ${M[outbox_stale]:-0} > 0 || ${M[outbox_dead]:-0} > 0 || ${M[quarantined]:-0} > 0 )); then
    rep outbox WARN "stale=${M[outbox_stale]} dead=${M[outbox_dead]} quarantined=${M[quarantined]}"
  else rep outbox OK "no stale/dead messages, nothing quarantined"; fi
  [[ -z "${M[freezes]:-}" ]] && rep freezes OK "none active" || rep freezes CRIT "active: ${M[freezes]}"
  if [[ "${M[inv_ok]}" == "false" ]]; then rep invariant CRIT "last invariant_check FAILED (${M[inv_age]}s ago)"
  elif [[ "${M[inv_ok]}" == "none" ]]; then rep invariant WARN "no invariant_check run recorded yet"
  elif (( ${M[inv_age]} > 9000 )); then rep invariant WARN "last passing run ${M[inv_age]}s ago (>2.5h; is the worker running?)"
  else rep invariant OK "passed ${M[inv_age]}s ago"; fi
  if [[ "${M[deploy_mode]:-none}" == STANDALONE ]]; then rep deploy_mode OK "STANDALONE (matches the asserted mode)"
  else rep deploy_mode CRIT "recorded mode is '${M[deploy_mode]:-none}', this stack requires STANDALONE (init-mode missing or wrong database?)"; fi
  # signed audit heads (SEC-AL4): file names carry the signing time; the directory is the worker's primary target
  ah="${AUDIT_HEAD_HOST_DIR:-$DEPLOY_DIR/audit-heads}"; [[ "$ah" == /* ]] || ah="$DEPLOY_DIR/$ah"
  ai="${YAPBET_AUDIT_HEAD_INTERVAL_SECONDS:-86400}"
  last_head="$({ find "$ah" -maxdepth 1 -name 'audit-head-*.json' 2>/dev/null || true; } | sort | tail -1)"
  if [[ ! -d "$ah" ]]; then rep audit_head CRIT "head directory $ah missing"
  elif [[ -z "$last_head" ]]; then
    if (( ${M[audit_events]:-0} > 0 )); then rep audit_head WARN "no signed audit head yet (${M[audit_events]} audit events; the first head follows the first worker pass)"
    else rep audit_head OK "no audit events yet, nothing to attest"; fi
  else
    ha=$(( NOW - $(stat -c %Y "$last_head") ))
    if (( ha > 2 * ai )); then lvl=CRIT; elif (( ha * 4 > ai * 5 )); then lvl=WARN; else lvl=OK; fi
    rep audit_head "$lvl" "newest head $(basename "$last_head") written ${ha}s ago (interval ${ai}s)"
  fi
  wal_limit=$(( ${M[max_wal_bytes]} * 5 / 4 ))
  (( ${M[wal_bytes]} > wal_limit )) && rep wal WARN "pg_wal ${M[wal_bytes]} B > 1.25 x max_wal_size (archiving/replication slot stuck?)" || rep wal OK "pg_wal ${M[wal_bytes]} B, database ${M[db_bytes]} B"
  pct=$(( ${M[connections]} * 100 / ${M[max_connections]} ))
  (( pct > 80 )) && rep db_connections WARN "${M[connections]}/${M[max_connections]}" || rep db_connections OK "${M[connections]}/${M[max_connections]}"
fi

# --- disk
for pair in "docker:$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)" "backups:$BACKUP_DIR"; do
  name="disk_${pair%%:*}"; path="${pair#*:}"
  if used="$(df --output=pcent "$path" 2>/dev/null | tail -1 | tr -dc 0-9)" && [[ -n "$used" ]]; then rep "$name" "$(level_by "$used" 80 90)" "${used}% used ($path)"
  else rep "$name" WARN "cannot stat $path"; fi
done

# --- host resources for the lean 512 MiB budget (co-hosted VPS: the neighbours decide how much of the host is really free;
# thresholds in MiB, override in .env: HOST_MEM_WARN_MIB / HOST_MEM_CRIT_MIB / DISK_FREE_WARN_MIB / DISK_FREE_CRIT_MIB)
mem_avail=$(( $(awk '/^MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null || echo 0) / 1024 ))
swap_used=$(awk '/^SwapTotal:/{t=$2} /^SwapFree:/{f=$2} END{print int((t-f)/1024)}' /proc/meminfo 2>/dev/null || echo 0)
mw="${HOST_MEM_WARN_MIB:-120}"; mc="${HOST_MEM_CRIT_MIB:-60}"
if (( mem_avail < mc )); then lv=CRIT; elif (( mem_avail < mw )); then lv=WARN; else lv=OK; fi
rep host_memory "$lv" "MemAvailable ${mem_avail} MiB (warn <${mw}, crit <${mc}), swap in use ${swap_used} MiB"
droot="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
free_mib="$(df -m --output=avail "$droot" 2>/dev/null | tail -1 | tr -dc 0-9)"
if [[ -n "$free_mib" ]]; then
  dw="${DISK_FREE_WARN_MIB:-2500}"; dc="${DISK_FREE_CRIT_MIB:-1200}"
  if (( free_mib < dc )); then lv=CRIT; elif (( free_mib < dw )); then lv=WARN; else lv=OK; fi
  rep disk_free "$lv" "${free_mib} MiB free on the Docker filesystem (warn <${dw}, crit <${dc}; 15 GB disk)"
fi

# --- memory and OOM
oom=""; mem_hot=""
for cid in $(compose ps -q 2>/dev/null || true); do
  [[ "$(docker inspect -f '{{.State.OOMKilled}}' "$cid")" == true ]] && oom+="$(docker inspect -f '{{.Name}}' "$cid") "
done
mapfile -t cids < <(compose ps -q 2>/dev/null)
if (( ${#cids[@]} )); then
  while read -r n pct; do [[ -n "$n" ]] && (( ${pct%.*} >= 90 )) && mem_hot+="$n=${pct}% "; done < <(
    docker stats --no-stream --format '{{.Name}} {{.MemPerc}}' "${cids[@]}" 2>/dev/null | tr -d '%')
fi
[[ -z "$oom" ]] && rep oom OK "no OOM-killed container" || rep oom CRIT "OOM-killed: $oom"
[[ -z "$mem_hot" ]] && rep memory OK "all containers below 90% of their limit" || rep memory WARN "$mem_hot"

# --- backups, off-site, drill
newest="$({ find "$BACKUP_DIR/daily" -maxdepth 1 -mindepth 1 -type d -name 'yapbet-*' 2>/dev/null || true; } | sort | tail -1)"
if [[ -z "$newest" ]]; then rep backup_fresh CRIT "no backup exists"
else
  a=$(( $(age_of_file "$newest/manifest.json") / 3600 ))
  lvl="$(level_by "$a" 26 50)"; d="newest $(basename "$newest"), ${a}h old"
  if [[ -f "$STATE_DIR/backup-last.json" && "$(json_get "$STATE_DIR/backup-last.json" ok)" == "False" ]]; then lvl=CRIT; d+="; last run FAILED"; fi
  rep backup_fresh "$lvl" "$d"
fi
if [[ -f "$STATE_DIR/backup-last.json" ]]; then
  tgt="$(json_get "$STATE_DIR/backup-last.json" offsite)"
  if [[ "$tgt" == none ]]; then rep offsite WARN "no off-site target configured: backups exist only on this host"
  elif [[ "$(json_get "$STATE_DIR/backup-last.json" offsite_ok)" == "False" ]]; then rep offsite WARN "last off-site push FAILED ($tgt)"
  else rep offsite OK "pushed to $tgt"; fi
else rep offsite WARN "no backup run recorded"; fi
if [[ -f "$STATE_DIR/drill-last.json" ]]; then
  da=$(( $(age_of_file "$STATE_DIR/drill-last.json") / 86400 ))
  if [[ "$(json_get "$STATE_DIR/drill-last.json" ok)" == "False" ]]; then rep drill_fresh CRIT "last restore drill FAILED"
  else rep drill_fresh "$(level_by "$da" 8 30)" "last passing drill ${da}d ago ($(json_get "$STATE_DIR/drill-last.json" total_seconds)s)"; fi
else rep drill_fresh WARN "no restore drill recorded yet"; fi

# --- TLS, clock
host="${SITE_ADDRESS:-}"
if [[ -n "$host" && "$host" != http://* && "$host" != :* ]]; then
  end="$(echo | timeout 8 openssl s_client -servername "$host" -connect "$host:${HTTPS_PORT:-443}" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2 || true)"
  if [[ -n "$end" ]]; then left=$(( ($(date -d "$end" +%s) - NOW) / 86400 )); lv=OK; (( left < 14 )) && lv=WARN; (( left < 7 )) && lv=CRIT; rep cert_expiry "$lv" "${left} days left"
  else rep cert_expiry WARN "could not read the certificate of $host"; fi
else rep cert_expiry OK "skipped (SITE_ADDRESS is not a public host name)"; fi
if command -v timedatectl >/dev/null; then
  [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" == yes ]] && rep clock OK "synchronised" || rep clock WARN "host clock not NTP-synchronised"
fi

# --- write status, notify on change
{
  printf '{"ts":%s,"host":"%s","checks":{' "$NOW" "$(uname -n)"
  first=1
  for k in "${ORDER[@]}"; do
    [[ $first -eq 1 ]] || printf ','; first=0
    printf '"%s":{"level":"%s","detail":%s}' "$k" "${LEVEL[$k]}" "$(python3 -c 'import json,sys;print(json.dumps(sys.argv[1]))' "${DETAIL[$k]}")"
  done
  printf '}}\n'
} > "$STATUS.tmp" && mv "$STATUS.tmp" "$STATUS"

[[ -f "$NOTIFY_STATE" ]] || echo '{}' > "$NOTIFY_STATE"
renotify=$(( ${MONITOR_RENOTIFY_HOURS:-6} * 3600 ))
worst=0
for k in "${ORDER[@]}"; do
  lv="${LEVEL[$k]}"; case "$lv" in WARN) (( worst < 1 )) && worst=1 ;; CRIT) worst=2 ;; esac
  prev="$(json_get "$NOTIFY_STATE" "$k")"            # "LEVEL:epoch" of the last notification or empty
  plevel="${prev%%:*}"; pts="${prev##*:}"; [[ "$prev" == *:* ]] || { plevel=OK; pts=0; }
  fire=""
  if [[ "$lv" != OK && "$lv" != "$plevel" ]]; then fire=firing
  elif [[ "$lv" == CRIT && $(( NOW - pts )) -ge $renotify ]]; then fire=firing
  elif [[ "$lv" == OK && "$plevel" != OK ]]; then fire=resolved; fi
  if [[ -n "$fire" ]]; then
    ALERT_HOST="$(uname -n)" ALERT_CHECK="$k" ALERT_SEVERITY="$lv" ALERT_STATE="$fire" ALERT_MESSAGE="${DETAIL[$k]}" \
      "$NOTIFIER" || log "notifier failed for $k"
    python3 - "$NOTIFY_STATE" "$k" "$lv:$NOW" <<'PY'
import json, sys
p, k, v = sys.argv[1:4]
d = json.load(open(p)); d[k] = v
json.dump(d, open(p, "w"))
PY
  fi
done
[[ -n "${HEARTBEAT_URL:-}" ]] && curl -fsS -m 10 -o /dev/null "$HEARTBEAT_URL" || true
[[ -n "${MONITOR_VERBOSE:-}" ]] && for k in "${ORDER[@]}"; do printf '%-18s %-5s %s\n' "$k" "${LEVEL[$k]}" "${DETAIL[$k]}"; done
exit $worst
