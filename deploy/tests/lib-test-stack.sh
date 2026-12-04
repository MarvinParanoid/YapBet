# shellcheck shell=bash
# Shared set-up of the disposable test stack (sourced by test-*.sh): env file, secrets, provision, up, seed.
# Needs: $REPO $D $W (work dir), $PROJECT, $IMAGE, $SUBNET_OCTET, $HTTP_PORT_TEST.
make_env() {
cat > "$W/env" <<ENV
COMPOSE_PROJECT_NAME=$PROJECT
YAPBET_DEPLOYMENT_MODE=STANDALONE
SITE_ADDRESS=http://:80
YAPBET_APP_ORIGIN=https://yapbet.test
YAPBET_OPERATOR_ID=yapbet-drill
YAPBET_TERMS_VERSION=alpha-1
ACME_EMAIL=ops@yapbet.test
YAPBET_IMAGE=$IMAGE
APP_UID=$(id -u)
APP_GID=$(id -g)
APP_SUBNET=172.30.$SUBNET_OCTET.0/24
APP_IP_RANGE=172.30.$SUBNET_OCTET.128/25
CADDY_APP_IP=172.30.$SUBNET_OCTET.2
HTTP_BIND=127.0.0.1
HTTP_PORT=$HTTP_PORT_TEST
HTTPS_PORT=$((HTTP_PORT_TEST + 353))
BACKUP_DIR=$W/backups
STATE_DIR=$W/state
SECRETS_DIR=$W/secrets
ENV
export ENV_FILE="$W/env" SECRETS_DIR="$W/secrets"
}
dc() { docker compose --env-file "$ENV_FILE" -f "$D/compose.yaml" "$@"; }
teardown() { dc --profile ops down -v --remove-orphans >/dev/null 2>&1 || true; }
bring_up() {
  teardown
  "$D/scripts/init-secrets.sh" --generate-backup-key "$W/backup.age.identity" >/dev/null
  "$D/scripts/provision.sh" >/dev/null 2>"$W/provision.err" || { cat "$W/provision.err"; return 1; }
  dc up -d --wait >/dev/null
  echo "stack up: $(dc ps --format '{{.Service}}={{.Health}}' | tr '\n' ' ')"
}
seed() {
  dc --profile ops run --rm -T -v "$REPO/backend/tests:/app/backend/tests:ro" -v "$D/tests/seed_drill_data.py:/seed.py:ro" \
    -e PYTHONPATH=/app/backend migrate python /seed.py 2>&1 | tail -1
  dc --profile ops run --rm -T migrate yapbet-admin create-staff --email op@drill.invalid --display-name "Drill Operator" --role OPERATOR >/dev/null
}
# keep logs and JSON as evidence; drop throwaway keys, identities and (encrypted) backup data of the test
scrub_work() { rm -rf "$W/secrets" "$W"/*.identity "$W/backups" "$W/offsite" "$W/pristine" "$W/state/backup.lock"; }
