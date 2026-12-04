#!/usr/bin/env bash
# Refuse to deploy a misconfigured stack.  Exit 0 = ok.  Run before every `up`.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env
fail=0
bad() { log "PREFLIGHT FAIL: $*"; fail=1; }

[[ -f "$ENV_FILE" ]] || bad "$ENV_FILE missing (cp env.example .env)"
[[ "${YAPBET_DEPLOYMENT_MODE:-}" == "STANDALONE" ]] || bad "YAPBET_DEPLOYMENT_MODE must be STANDALONE (this stack has no gateway/node, D120)"
[[ "${YAPBET_ISSUANCE_CAP:-}" =~ ^[1-9][0-9]{0,17}$ ]] || bad "YAPBET_ISSUANCE_CAP must be a positive integer (yip); it is written once by init-mode and can never be raised"
for v in $(env | grep -E '^(YAPBET_(GATEWAY|CHAIN|YAPCHAIN|NODE|RESERVE|ANCHOR)|YAPCHAIN_)' | cut -d= -f1); do bad "chain variable $v is set; not allowed in STANDALONE"; done
[[ "${YAPBET_APP_ORIGIN:-}" == https://* || "${SITE_ADDRESS:-}" == http://* ]] || bad "YAPBET_APP_ORIGIN must be https://"
[[ "${YAPBET_APP_ORIGIN:-}" == *example.org* ]] && bad "YAPBET_APP_ORIGIN still the example value"
if [[ ",${COMPOSE_PROFILES:-}," == *,caddy,* ]]; then   # the optional bundled Caddy (hosts without a reverse proxy)
  [[ -n "${SITE_ADDRESS:-}" && -n "${ACME_EMAIL:-}" ]] || bad "COMPOSE_PROFILES=caddy needs SITE_ADDRESS and ACME_EMAIL"
  [[ "${SITE_ADDRESS:-}" == *example.org* && "${SITE_ADDRESS:-}" != http://* ]] && bad "SITE_ADDRESS still the example value"
else
  [[ "${API_PORT:-18000}" =~ ^[0-9]+$ ]] || bad "API_PORT must be a port number (the api is published on 127.0.0.1:API_PORT for the host's reverse proxy)"
fi

need=(postgres.password yapbet_app_login.password yapbet_maintenance_login.password yapbet_migrator.password
      yapbet_readonly_login.password session.key member_id.key log_signing.key smtp_username smtp_password)
for f in "${need[@]}"; do
  p="$SECRETS_DIR/$f"
  [[ -s "$p" ]] || { bad "secret $f missing or empty"; continue; }
  mode="$(stat -c %a "$p")"; [[ "$mode" == "400" || "$mode" == "600" ]] || bad "secret $f has mode $mode (want 0400)"
  [[ "$(stat -c %u "$p")" == "${APP_UID:-10001}" ]] || bad "secret $f is not owned by APP_UID=${APP_UID:-10001}"
  grep -q 'REPLACE-ME' "$p" && bad "secret $f still holds a placeholder"
done
for f in session.key member_id.key; do grep -Eq '^[0-9a-f]{64}$' "$SECRETS_DIR/$f" 2>/dev/null || bad "$f must be 64 lower-case hex digits"; done
[[ -n "${YAPBET_SMTP_HOST:-}" && "${YAPBET_SMTP_HOST:-}" != *example.org* ]] || bad "YAPBET_SMTP_HOST is unset or still the example value (the smtp sink is required in production)"
[[ "${YAPBET_SMTP_SECURITY:-starttls}" == starttls || "${YAPBET_SMTP_SECURITY:-}" == tls ]] || bad "YAPBET_SMTP_SECURITY must be starttls or tls"
AH="${AUDIT_HEAD_HOST_DIR:-$DEPLOY_DIR/audit-heads}"
[[ "$AH" == /* ]] || AH="$DEPLOY_DIR/$AH"
if [[ -d "$AH" ]]; then
  [[ "$(stat -c %u "$AH")" == "${APP_UID:-10001}" ]] || bad "audit head directory $AH is not owned by APP_UID=${APP_UID:-10001} (the worker could not write heads)"
else bad "audit head directory $AH missing (provision.sh creates it; YAPBET_AUDIT_HEAD_DIR is required in production)"; fi
[[ -s "$SECRETS_DIR/backup.age.recipients" ]] || bad "secrets/backup.age.recipients missing (backups need an age public key)"
[[ -d "$BACKUP_DIR" ]] || bad "BACKUP_DIR $BACKUP_DIR does not exist"
if git -C "$DEPLOY_DIR" ls-files --error-unmatch secrets >/dev/null 2>&1; then bad "deploy/secrets is tracked by git"; fi
compose config -q >/dev/null 2>&1 || bad "docker compose config does not validate"
[[ $fail -eq 0 ]] && log "preflight ok"
exit $fail
