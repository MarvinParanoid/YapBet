#!/usr/bin/env bash
# Daily logical backup (D122).  pg_dump (custom format) of the application database + pg_dumpall --globals-only
# (roles and their password verifiers), both encrypted with age to the PUBLIC key(s) in secrets/backup.age.recipients,
# a manifest with SHA-256 sums and a data-parity probe, retention, and a push to the off-site target.
#
#   backup.sh                 one backup now (the systemd timer / cron entry runs this daily)
#   BACKUP_OFFSITE=...        none (default) | dir:/abs/path | rclone:remote:path | cmd:/abs/script
#   BACKUP_RETENTION_DAYS=35  delete local backups older than this, but always keep the newest BACKUP_KEEP_MIN (7)
#
# Plain-text data never touches the disk: pg_dump streams through age.  Exit: 0 ok, 1 backup failed, 3 backup ok but
# the off-site push failed (monitor.sh alerts on both).  What is NOT covered: caddy_data (ACME account/certs are
# re-issuable), the secrets directory (escrowed separately, RUNBOOK 5), and point-in-time recovery (see RUNBOOK 5).
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib.sh"
load_env
RECIPIENTS="${BACKUP_AGE_RECIPIENTS:-$SECRETS_DIR/backup.age.recipients}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-35}"
KEEP_MIN="${BACKUP_KEEP_MIN:-7}"
OFFSITE="${BACKUP_OFFSITE:-none}"
DB="${YAPBET_DB_NAME:-yapbet}"

[[ -s "$RECIPIENTS" ]] || die "age recipients file $RECIPIENTS missing or empty"
command -v age >/dev/null || die "age is not installed"
umask 077
mkdir -p "$BACKUP_DIR/daily" "$STATE_DIR"
exec 9>"$STATE_DIR/backup.lock"; flock -n 9 || die "another backup is running"

ts="$(date -u +%Y%m%dT%H%M%SZ)"
name="yapbet-$ts"
tmp="$BACKUP_DIR/daily/.tmp-$name"
final="$BACKUP_DIR/daily/$name"
rm -rf "$tmp"; mkdir -p "$tmp"
state_fail() { printf '{"ts":"%s","ok":false,"stage":"%s"}\n' "$ts" "$1" > "$STATE_DIR/backup-last.json"; rm -rf "$tmp"; die "backup failed at stage $1"; }

parity() { compose exec -T postgres psql -U postgres -d "$DB" -X -v ON_ERROR_STOP=1 -At < "$DEPLOY_DIR/backup/parity.sql"; }

log "backup $name: parity before"
parity_before="$(parity)" || state_fail parity-before
log "backup $name: pg_dump | age"
compose exec -T postgres nice -n 10 pg_dump -U postgres -d "$DB" --format=custom --compress=6 \
  | age -R "$RECIPIENTS" -o "$tmp/$name.dump.age" || state_fail pg_dump
log "backup $name: globals | age"
compose exec -T postgres pg_dumpall -U postgres --globals-only \
  | age -R "$RECIPIENTS" -o "$tmp/$name.globals.sql.age" || state_fail pg_dumpall
parity_after="$(parity)" || state_fail parity-after
[[ -s "$tmp/$name.dump.age" && -s "$tmp/$name.globals.sql.age" ]] || state_fail empty-output

pgver="$(psql_admin 'SHOW server_version' postgres || true)"
python3 - "$tmp" "$name" "$ts" "$pgver" "$parity_before" "$parity_after" <<'PY'
import hashlib, json, sys, pathlib
tmp, name, ts, pgver = sys.argv[1:5]
before, after = sys.argv[5], sys.argv[6]
def kv(s): return dict(line.split("=", 1) for line in s.splitlines() if "=" in line)
files = {}
for suffix in (".dump.age", ".globals.sql.age"):
    p = pathlib.Path(tmp, name + suffix)
    files[p.name] = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size}
manifest = {"format": "yapbet-backup/1", "name": name, "created_utc": ts, "postgres": pgver,
            "database": "yapbet", "files": files, "parity_before": kv(before), "parity_after": kv(after)}
pathlib.Path(tmp, "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
PY
[[ -s "$tmp/manifest.json" ]] || state_fail manifest
( cd "$tmp" && sha256sum "$name".dump.age "$name".globals.sql.age manifest.json > SHA256SUMS )
mv "$tmp" "$final"
bytes="$(du -sb "$final" | cut -f1)"
log "backup $name written: $bytes bytes"

# retention: remove by age, but never below KEEP_MIN newest sets
mapfile -t sets < <(find "$BACKUP_DIR/daily" -maxdepth 1 -mindepth 1 -type d -name 'yapbet-*' | sort -r)
for i in "${!sets[@]}"; do
  (( i < KEEP_MIN )) && continue
  if [[ -n "$(find "${sets[$i]}" -maxdepth 0 -mtime "+$RETENTION_DAYS")" ]]; then log "retention: removing ${sets[$i]}"; rm -rf "${sets[$i]}"; fi
done

rc=0
"$DEPLOY_DIR/backup/offsite.sh" "$final" || rc=3
printf '{"ts":"%s","ok":true,"dir":"%s","bytes":%s,"offsite":"%s","offsite_ok":%s}\n' \
  "$ts" "$final" "$bytes" "$OFFSITE" "$([[ $rc -eq 0 ]] && echo true || echo false)" > "$STATE_DIR/backup-last.json"
exit $rc
