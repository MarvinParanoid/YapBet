#!/usr/bin/env bash
# Restore drill (D122, T-BAK-05).  Restores a backup set into a FRESH, disposable PostgreSQL container (same pinned
# image, isolated network, no published ports) and proves it is usable:
#   1 checksums of the set        4 yapbet-migrate check (schema at the head this image expects)
#   2 age decrypt (identity file) 5 yapbet-admin invariant-check --full (ledger invariants, settle() replay)
#   3 globals + pg_restore        6 audit hash chain verify      7 data parity with the manifest
#   (4b the restored database carries the sealed STANDALONE mode record)
#                                 8 smoke: the API starts on the restored DB, /readyz = ready, an API route answers
# Records timings (the restore time is the RTO measurement) in $STATE_DIR/drill-last.json.  Exit 0 = all passed.
#
#   restore-drill.sh --identity /path/to/backup.age.identity [--set DIR | --latest] [--keep] [--mem 384m]
#   env: BACKUP_AGE_IDENTITY (default for --identity), SECRETS_DIR, ENV_FILE as for the other scripts.
# On a separate machine: copy the backup set, restore secrets/ from escrow, create .env, build the image, run this.
# Nothing here touches the production stack, its volumes or its network.
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib.sh"
load_env
IDENT="${BACKUP_AGE_IDENTITY:-}"; SET=""; KEEP=0; MEM="384m"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --identity) IDENT="$2"; shift 2 ;;
    --set) SET="$2"; shift 2 ;;
    --latest) SET=""; shift ;;
    --keep) KEEP=1; shift ;;
    --mem) MEM="$2"; shift 2 ;;
    *) die "unknown argument $1" ;;
  esac
done
[[ -n "$IDENT" && -r "$IDENT" ]] || die "age identity file required (--identity or BACKUP_AGE_IDENTITY)"
[[ -n "$SET" ]] || SET="$(find "$BACKUP_DIR/daily" -maxdepth 1 -mindepth 1 -type d -name 'yapbet-*' | sort | tail -1)"
[[ -d "$SET" ]] || die "no backup set found (BACKUP_DIR=$BACKUP_DIR)"
mkdir -p "$STATE_DIR"

ts="$(date -u +%Y%m%dT%H%M%SZ)"; id="yapbet-drill-$ts-$$"
PG_IMAGE="${DRILL_PG_IMAGE:-$(grep -m1 -E '^\s+image: postgres:' "$DEPLOY_DIR/compose.yaml" | awk '{print $2}')}"
NET="$id-net"; DB="$id-db"; API="$id-api"
declare -A T; declare -a RESULTS=()
t0=$SECONDS; stage_start=$SECONDS
step_ok() { T[$1]=$((SECONDS - stage_start)); RESULTS+=("\"$1\":true"); log "drill: $1 ok (${T[$1]}s)"; stage_start=$SECONDS; }
cleanup() {
  local rc=$?
  if [[ $KEEP -eq 0 ]]; then
    docker rm -f -v "$API" "$DB" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
  else log "drill: kept $DB, $API and $NET"; fi
  local status=false; [[ $rc -eq 0 ]] && status=true
  local times=""; for k in "${!T[@]}"; do times+="\"$k\":${T[$k]},"; done
  printf '{"ts":"%s","ok":%s,"set":"%s","total_seconds":%s,"passed":{%s},"seconds":{%s}}\n' "$ts" "$status" "$(basename "$SET")" \
    "$((SECONDS - t0))" "$(IFS=,; echo "${RESULTS[*]:-}")" "${times%,}" > "$STATE_DIR/drill-last.json"
  [[ $rc -eq 0 ]] && log "DRILL PASSED in $((SECONDS - t0))s ($(basename "$SET"))" || log "DRILL FAILED (rc=$rc) at $(basename "$SET")"
  exit $rc
}
trap cleanup EXIT

# 1. integrity of the stored files
( cd "$SET" && sha256sum -c --quiet SHA256SUMS ) || die "checksum mismatch in $SET"
name="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["name"])' "$SET/manifest.json")"
step_ok checksums

# fresh PostgreSQL, same image as production, private network, no published ports
docker network create --internal "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" --network-alias postgres --memory "$MEM" --memory-swap "$MEM" \
  -e POSTGRES_PASSWORD="drill-$RANDOM$RANDOM" -e POSTGRES_INITDB_ARGS="--data-checksums" -e TZ=UTC \
  "$PG_IMAGE" postgres -c timezone=UTC -c max_connections=30 -c shared_buffers=64MB -c jit=off >/dev/null
for _ in $(seq 1 60); do docker exec "$DB" pg_isready -U postgres -h 127.0.0.1 >/dev/null 2>&1 && break; sleep 1; done
docker exec "$DB" pg_isready -U postgres -h 127.0.0.1 >/dev/null || die "drill postgres did not start"
# the entrypoint restarts the server once after initdb; wait for the final one
sleep 2; for _ in $(seq 1 30); do docker exec "$DB" pg_isready -U postgres -h 127.0.0.1 >/dev/null 2>&1 && break; sleep 1; done
step_ok fresh_postgres

# 2+3. decrypt and restore (plain text only in a pipe)
# (the fresh cluster already has the bootstrap superuser: drop only its CREATE ROLE line)
age -d -i "$IDENT" "$SET/$name.globals.sql.age" | sed '/^CREATE ROLE postgres;$/d' | docker exec -i "$DB" psql -U postgres -X -q -v ON_ERROR_STOP=1 -d postgres >/dev/null \
  || die "restore of globals (roles) failed or decryption failed"
age -d -i "$IDENT" "$SET/$name.dump.age" | docker exec -i "$DB" pg_restore -U postgres -d postgres --create --exit-on-error --no-password \
  || die "pg_restore failed"
step_ok decrypt_and_restore

# app tooling runs in the production image against the restored DB (alias "postgres"), as the same non-root uid
mapfile -t ENVARGS < <(compose --profile ops config --format json | python3 -c '
import json,sys
cfg=json.load(sys.stdin)["services"]
env=dict(cfg["api"]["environment"]); env.update(cfg["migrate"]["environment"])
env["YAPBET_API_HOST"]="0.0.0.0"
for k,v in sorted(env.items()): print("-e"); print(f"{k}={v}")')
run_app() { docker run --rm --network "$NET" --user "${APP_UID:-10001}:${APP_GID:-10001}" --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --tmpfs /tmp --memory 256m -v "$SECRETS_DIR:/run/secrets:ro" "${ENVARGS[@]}" "$YAPBET_IMAGE" "$@"; }

# 4. schema at the expected head
run_app yapbet-migrate check >/dev/null || die "yapbet-migrate check failed (restored schema is not at this image's head)"
step_ok migrate_check
# 4b. the sealed deployment-mode record survived the restore and says STANDALONE (the API refuses to start otherwise)
mode_now="$(docker exec -i "$DB" psql -U postgres -d yapbet -X -v ON_ERROR_STOP=1 -At -c 'SELECT mode FROM yapbet.deployment_mode_event ORDER BY seq' | tr '\n' ' ')"
[[ "$mode_now" == "STANDALONE " ]] || die "restored deployment mode record is '${mode_now:-none}', expected STANDALONE"
step_ok mode_record
# 5. ledger invariants, full replay
out="$(run_app yapbet-admin invariant-check --full)" || die "invariant check errored"
echo "$out" | python3 -c 'import json,sys;sys.exit(0 if json.loads(sys.stdin.read().strip().splitlines()[-1])["ok"] is True else 1)' \
  || die "invariant check reported failures: $out"
step_ok invariant_check
# 6. audit chain
docker run --rm --network "$NET" --user "${APP_UID:-10001}:${APP_GID:-10001}" --read-only --tmpfs /tmp -v "$SECRETS_DIR:/run/secrets:ro" \
  "${ENVARGS[@]}" "$YAPBET_IMAGE" python /app/deploy/verify_audit.py >/dev/null || die "audit hash chain broken"
step_ok audit_chain
# 7. parity with the live database at backup time
parity_now="$(docker exec -i "$DB" psql -U postgres -d yapbet -X -v ON_ERROR_STOP=1 -At < "$DEPLOY_DIR/backup/parity.sql")" || die "parity query failed"
python3 - "$SET/manifest.json" "$parity_now" <<'PY' || die "data parity mismatch (see above)"
import json, sys
m = json.load(open(sys.argv[1]))
now = dict(l.split("=", 1) for l in sys.argv[2].splitlines() if "=" in l)
bad = []
for k, lo in m["parity_before"].items():
    hi, got = m["parity_after"][k], now.get(k)
    try:
        ok = int(lo) <= int(got) <= int(hi)        # append-only counters: between the two probes around the dump
    except (TypeError, ValueError):
        ok = got in (lo, hi)                       # hashes / revision ids
    if not ok: bad.append(f"{k}: backup [{lo}..{hi}] restored {got}")
if bad:
    print("\n".join(bad), file=sys.stderr); sys.exit(1)
print("parity ok:", ", ".join(f"{k}={now[k]}" for k in sorted(now) if not k.endswith("hash")))
PY
step_ok data_parity
# 8. smoke: the API serves from the restored database
docker run -d --name "$API" --network "$NET" --user "${APP_UID:-10001}:${APP_GID:-10001}" --read-only --cap-drop ALL \
  --tmpfs /tmp --memory 256m -v "$SECRETS_DIR:/run/secrets:ro" "${ENVARGS[@]}" "$YAPBET_IMAGE" yapbet-api >/dev/null
probe='import sys,urllib.request,urllib.error
def get(p):
    try: r=urllib.request.urlopen("http://127.0.0.1:8000"+p,timeout=3); return r.status, r.read().decode()
    except urllib.error.HTTPError as e: return e.code, e.read().decode()
s,b=get("/readyz"); assert s==200 and "\"ready\"" in b, (s,b)
assert "\"mode\"" in b and "STANDALONE" in b, b
s,b=get("/api/v1/users/me"); assert s==401, (s,b)
print("smoke ok")'
ok=0; for _ in $(seq 1 40); do docker exec "$API" python -c "$probe" >/dev/null 2>&1 && { ok=1; break; }; sleep 1; done
[[ $ok -eq 1 ]] || { docker logs "$API" 2>&1 | tail -5 >&2; die "smoke test failed (API on restored DB not ready)"; }
step_ok api_smoke
