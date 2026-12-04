#!/usr/bin/env bash
# REAL restore into the production stack's PostgreSQL volume (disaster recovery or rollback after a migration ran).
# DESTRUCTIVE: the pgdata volume is removed and recreated, so it needs --yes-destroy-pgdata.  Run restore-drill.sh on the same
# set first (it proves the set without touching anything).  Steps: checksums -> stop api+worker -> new pgdata -> decrypt +
# globals + pg_restore (plain text only in pipes) -> yapbet-migrate check (the running image must match the restored schema:
# after a rollback start the PREVIOUS image tag) -> invariant check -> start the stack.
#   restore.sh --identity /path/to/backup.age.identity --set DIR --yes-destroy-pgdata
# Data written after the backup is lost (RPO, RUNBOOK 4).  The age identity must come from the offline escrow.
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib.sh"
load_env
IDENT="${BACKUP_AGE_IDENTITY:-}"; SET=""; YES=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --identity) IDENT="$2"; shift 2 ;;
    --set) SET="$2"; shift 2 ;;
    --yes-destroy-pgdata) YES=1; shift ;;
    *) die "unknown argument $1" ;;
  esac
done
[[ -n "$IDENT" && -r "$IDENT" ]] || die "age identity file required (--identity)"
[[ -d "$SET" ]] || die "--set DIR (a backup set, local or downloaded from the off-site bucket) required"
[[ $YES -eq 1 ]] || die "refusing: this deletes the pgdata volume; add --yes-destroy-pgdata"
( cd "$SET" && sha256sum -c --quiet SHA256SUMS ) || die "checksum mismatch in $SET"
name="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["name"])' "$SET/manifest.json")"
log "restore: stopping api and worker, replacing the pgdata volume"
compose stop api worker >/dev/null 2>&1 || true
compose rm -sf postgres >/dev/null 2>&1 || true
docker volume rm "${COMPOSE_PROJECT_NAME}_pgdata" >/dev/null || die "could not remove the pgdata volume"
compose up -d --wait postgres >/dev/null
sleep 2; for _ in $(seq 1 30); do compose exec -T postgres pg_isready -U postgres -h 127.0.0.1 >/dev/null 2>&1 && break; sleep 1; done
# the entrypoint created an empty POSTGRES_DB: pg_restore --create needs it gone
compose exec -T postgres psql -U postgres -X -q -v ON_ERROR_STOP=1 -d postgres -c "DROP DATABASE IF EXISTS yapbet" >/dev/null
age -d -i "$IDENT" "$SET/$name.globals.sql.age" | sed '/^CREATE ROLE postgres;$/d' \
  | compose exec -T postgres psql -U postgres -X -q -v ON_ERROR_STOP=1 -d postgres >/dev/null || die "restore of globals failed (wrong identity?)"
age -d -i "$IDENT" "$SET/$name.dump.age" | compose exec -T postgres pg_restore -U postgres -d postgres --create --exit-on-error --no-password \
  || die "pg_restore failed"
compose --profile ops run --rm -T migrate yapbet-migrate check >/dev/null \
  || die "schema check failed: the running image does not match the restored schema (start the image tag the backup was taken with)"
out="$(compose --profile ops run --rm -T migrate yapbet-admin invariant-check --full)" || die "invariant check errored"
echo "$out" | python3 -c 'import json,sys;sys.exit(0 if json.loads(sys.stdin.read().strip().splitlines()[-1])["ok"] is True else 1)' \
  || die "invariant check reported failures: $out"
compose up -d --wait >/dev/null
log "RESTORED $name; check ./monitor/monitor.sh and keep grants/issuance paused until reviewed (data after the backup is lost)"
