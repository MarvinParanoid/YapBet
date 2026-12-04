#!/usr/bin/env bash
# Off-site target abstraction (owner decision OPS-D3: where the encrypted files go).  Called with one backup set dir.
# The files are ALREADY age-encrypted; the target only needs to store bytes.  Targets:
#   BACKUP_OFFSITE=none                    do nothing (alpha default until the owner chooses; monitor shows "offsite none")
#   BACKUP_OFFSITE=dir:/mnt/other-disk     copy into that directory (NFS/SSHFS/USB mount, or a test)
#   BACKUP_OFFSITE=rclone:remote:path      `rclone copy` to any rclone remote (S3-compatible, SFTP, B2 ...; remote configured
#                                          by the operator in rclone.conf; object-lock / versioning is a bucket setting)
#   BACKUP_OFFSITE=cmd:/abs/script         run /abs/script <backup-set-dir> (any other mechanism)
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
printf '{"ts":"%s","set":"%s","target":"%s"}\n' "$(date -u +%Y%m%dT%H%M%SZ)" "$base" "$target" > "$STATE_DIR/offsite-last.json"
log "offsite: $base pushed to $target"
