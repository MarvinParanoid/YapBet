#!/usr/bin/env bash
# Create deploy/secrets/ (mode 0400 files, directory 0700).  Idempotent: never overwrites an existing file.
#   ./scripts/init-secrets.sh [--generate-backup-key IDENTITY_PATH]
# --generate-backup-key writes a NEW age identity to IDENTITY_PATH (put it OFFLINE, never on the VPS) and its public
# key to secrets/backup.age.recipients.  Without it, you must create secrets/backup.age.recipients yourself.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env
APP_UID="${APP_UID:-10001}"; APP_GID="${APP_GID:-10001}"
umask 077
mkdir -p "$SECRETS_DIR"; chmod 0700 "$SECRETS_DIR"
AUDIT_HEAD_HOST_DIR="${AUDIT_HEAD_HOST_DIR:-$DEPLOY_DIR/audit-heads}"
[[ "$AUDIT_HEAD_HOST_DIR" == /* ]] || AUDIT_HEAD_HOST_DIR="$DEPLOY_DIR/$AUDIT_HEAD_HOST_DIR"
mkdir -p "$AUDIT_HEAD_HOST_DIR"; chmod 0700 "$AUDIT_HEAD_HOST_DIR"   # signed audit heads; the worker (APP_UID) writes here

new() { # new <name> <generator command...>
  local f="$SECRETS_DIR/$1"; shift
  if [[ -e "$f" ]]; then log "keep   $f"; return; fi
  "$@" > "$f"; chmod 0400 "$f"; log "create $f"
}
rand_pw() { openssl rand -base64 36 | tr -d '\n=+/' | cut -c1-40; }
rand_hex() { openssl rand -hex 32; }

for n in postgres yapbet_app_login yapbet_maintenance_login yapbet_migrator yapbet_gateway_login yapbet_readonly_login; do
  new "$n.password" rand_pw
done
new session.key rand_hex
new member_id.key rand_hex
# e-mail relay credentials come from the provider (D38): placeholders until the operator replaces them (preflight refuses)
placeholder() { echo REPLACE-ME-from-the-email-provider; }
new smtp_username placeholder
new smtp_password placeholder

if [[ ! -e "$SECRETS_DIR/log_signing.key" ]]; then
  # the application log-signing key is produced by the application's own tool, inside the production image
  docker run --rm --network none --user "$(id -u):$(id -g)" -v "$SECRETS_DIR:/out" -e YAPBET_ENVIRONMENT=development \
    "$YAPBET_IMAGE" yapbet-admin generate-log-key --out /out/log_signing.key >/dev/null
  chmod 0400 "$SECRETS_DIR/log_signing.key"; log "create $SECRETS_DIR/log_signing.key"
fi

if [[ "${1:-}" == "--generate-backup-key" ]]; then
  ident="${2:?usage: --generate-backup-key IDENTITY_PATH}"
  [[ -e "$ident" ]] && die "$ident exists; refusing to overwrite"
  age-keygen -o "$ident" 2>/dev/null; chmod 0400 "$ident"
  age-keygen -y "$ident" > "$SECRETS_DIR/backup.age.recipients"; chmod 0444 "$SECRETS_DIR/backup.age.recipients"
  log "age identity written to $ident: MOVE IT OFFLINE (escrow) now; only the public key stays in secrets/"
fi
[[ -s "$SECRETS_DIR/backup.age.recipients" ]] || log "WARNING: secrets/backup.age.recipients missing; backups will refuse to run"

if [[ "$(id -u)" == "0" ]]; then
  chown -R "$APP_UID:$APP_GID" "$SECRETS_DIR" "$AUDIT_HEAD_HOST_DIR"
elif [[ "$(id -u)" != "$APP_UID" ]]; then
  log "NOTE: files are owned by uid $(id -u); containers run as APP_UID=$APP_UID. Run: sudo chown -R $APP_UID:$APP_GID $SECRETS_DIR $AUDIT_HEAD_HOST_DIR (or set APP_UID=$(id -u) in .env)"
fi
