#!/usr/bin/env bash
# Off-site target abstraction (owner decision OPS-D3: where the encrypted files go).  Called with one backup set dir.
# The files are ALREADY age-encrypted; the target only needs to store bytes.  Targets:
#   BACKUP_OFFSITE=none                    do nothing (alpha default until the owner chooses; monitor shows "offsite none")
#   BACKUP_OFFSITE=dir:/mnt/other-disk     copy into that directory (NFS/SSHFS/USB mount, or a test)
#   BACKUP_OFFSITE=rclone:remote:path      `rclone copy` to any rclone remote (S3-compatible, SFTP, B2 ...; remote configured
#                                          by the operator in rclone.conf; object-lock / versioning is a bucket setting)
#   BACKUP_OFFSITE=cmd:/abs/script         run /abs/script <backup-set-dir> (any other mechanism)
# Signed audit-log heads (RUNBOOK 7a) travel separately: with BACKUP_OFFSITE_HEADS=<same target syntax, other path> the host's
# AUDIT_HEAD_HOST_DIR is pushed too, APPEND-ONLY (rclone --immutable: a head that already exists remotely with other content
# is an error, never overwritten).  Use a bucket with Object Lock + versioning and credentials without delete (ALPHA-CHECKLIST 6).
# Records $STATE_DIR/offsite-last.json on success.  Exit 0 on success (or none), non-zero on failure.
source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib.sh"
load_env
set_dir="${1:?usage: offsite.sh <backup set dir>}"
target="${BACKUP_OFFSITE:-none}"
base="$(basename "$set_dir")"
mkdir -p "$STATE_DIR"
case "$target" in
  none) log "offsite: none configured (backups exist only on this host!)"; exit 0 ;;
  dir:*) dest="${target#dir:}"; mkdir -p "$dest" && cp -a "$set_dir" "$dest/" && ( cd "$dest/$base" && sha256sum -c --quiet SHA256SUMS ) ;;
  rclone:*) command -v rclone >/dev/null || { log "offsite: rclone not installed"; exit 1; }
            rclone copy --checksum "$set_dir" "${target#rclone:}/$base" ;;
  cmd:*) "${target#cmd:}" "$set_dir" ;;
  *) log "offsite: unknown target '$target'"; exit 1 ;;
esac || { log "offsite push FAILED ($target)"; exit 1; }
if [[ -n "${BACKUP_OFFSITE_HEADS:-}" ]]; then
  hsrc="${AUDIT_HEAD_HOST_DIR:-$DEPLOY_DIR/audit-heads}"; [[ "$hsrc" == /* ]] || hsrc="$DEPLOY_DIR/$hsrc"
  ht="$BACKUP_OFFSITE_HEADS"
  case "$ht" in
    rclone:*) rclone copy --immutable --checksum "$hsrc" "${ht#rclone:}" ;;
    dir:*) mkdir -p "${ht#dir:}" && cp -an "$hsrc"/. "${ht#dir:}/" ;;
    cmd:*) "${ht#cmd:}" "$hsrc" ;;
    *) false ;;
  esac || { log "offsite: audit-head push FAILED ($ht)"; exit 1; }
  log "offsite: audit heads pushed to $ht"
fi
printf '{"ts":"%s","set":"%s","target":"%s"}\n' "$(date -u +%Y%m%dT%H%M%SZ)" "$base" "$target" > "$STATE_DIR/offsite-last.json"
log "offsite: $base pushed to $target"
