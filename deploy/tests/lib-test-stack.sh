# shellcheck shell=bash
# Shared set-up of the disposable test stack (sourced by test-*.sh): env file, secrets, provision, up, seed.
# Needs: $REPO $D $W (work dir), $PROJECT, $IMAGE, $SUBNET_OCTET, $HTTP_PORT_TEST.
make_env() {
cat > "$W/env" <<ENV
COMPOSE_PROJECT_NAME=$PROJECT
YAPBET_DEPLOYMENT_MODE=STANDALONE
YAPBET_ISSUANCE_CAP=1000000000000
SITE_ADDRESS=http://:80
YAPBET_APP_ORIGIN=https://yapbet.test
YAPBET_OPERATOR_ID=yapbet-drill
YAPBET_TERMS_VERSION=alpha-1
ACME_EMAIL=ops@yapbet.test
YAPBET_SMTP_HOST=smtpsink
YAPBET_SMTP_PORT=2525
YAPBET_SMTP_FROM=no-reply@yapbet.test
YAPBET_AUDIT_HEAD_INTERVAL_SECONDS=${AUDIT_INTERVAL:-86400}
AUDIT_HEAD_HOST_DIR=$W/audit-heads
YAPBET_IMAGE=$IMAGE
APP_UID=$(id -u)
APP_GID=$(id -g)
APP_SUBNET=172.30.$SUBNET_OCTET.0/24
APP_IP_RANGE=172.30.$SUBNET_OCTET.128/25
CADDY_APP_IP=172.30.$SUBNET_OCTET.2
HTTP_BIND=127.0.0.1
HTTP_PORT=$HTTP_PORT_TEST
API_PORT=$HTTP_PORT_TEST
HTTPS_PORT=$((HTTP_PORT_TEST + 353))
BACKUP_DIR=$W/backups
STATE_DIR=$W/state
SECRETS_DIR=$W/secrets
ENV
export ENV_FILE="$W/env" SECRETS_DIR="$W/secrets"
  export COMPOSE_OVERRIDE="$D/tests/compose.smtp-sink.yaml" SMTP_SINK_DIR="$W/smtp"
  # throw-away TLS certificate of the in-stack SMTP sink (the relay's certificate is verified like in production)
  mkdir -p "$W/smtp" "$W/secrets"; chmod 0700 "$W/secrets"
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2 -subj "/CN=smtpsink" \
    -addext "subjectAltName=DNS:smtpsink" -keyout "$W/smtp/key.pem" -out "$W/smtp/ca.pem" 2>/dev/null
  chmod 0644 "$W/smtp/key.pem" "$W/smtp/ca.pem"
  echo sink-user > "$W/secrets/smtp_username"; echo "sink-pass-$RANDOM$RANDOM" > "$W/secrets/smtp_password"
  chmod 0400 "$W/secrets/smtp_username" "$W/secrets/smtp_password"
}
dc() { docker compose --env-file "$ENV_FILE" -f "$D/compose.yaml" -f "$COMPOSE_OVERRIDE" "$@"; }
teardown() { dc --profile ops down -v --remove-orphans >/dev/null 2>&1 || true; }
bring_up() {
  teardown
  "$D/scripts/init-secrets.sh" --generate-backup-key "$W/backup.age.identity" >/dev/null
  "$D/scripts/provision.sh" >/dev/null 2>"$W/provision.err" || { cat "$W/provision.err"; return 1; }
  dc up -d --wait >/dev/null
  echo "stack up: $(dc ps --format '{{.Service}}={{.Health}}' | tr '\n' ' ')"
}
# TEST-ONLY: the admin CLI refuses issuance when YAPBET_ENVIRONMENT=production; these disposable stacks therefore run the one-off
# CLI with a non-production environment (-e below).  Production issues through the staff API with step-up.
seed() { # STANDALONE funding path: an operator, two ISSUANCE_FUNDING postings (cap set by provision.sh), member rows
  local op
  op="$(dc --profile ops run --rm -T migrate yapbet-admin create-staff --email op@drill.invalid --display-name "Drill Operator" --role OPERATOR \
    | python3 -c 'import json,sys;print(json.load(sys.stdin)["user_id"])')"
  for amt in 50000000 25000000; do
    dc --profile ops run --rm -T -e YAPBET_ENVIRONMENT=development migrate yapbet-admin issue-internal-currency --operator "$op" --amount "$amt" --confirm-amount "$amt" \
      --reason "restore drill test issuance of $amt yip" >/dev/null
  done
  dc --profile ops run --rm -T -v "$D/tests/seed_drill_data.py:/seed.py:ro" migrate python /seed.py 2>&1 | tail -1
}
# keep logs and JSON as evidence; drop throwaway keys, identities and (encrypted) backup data of the test
scrub_work() { rm -rf "$W/secrets" "$W/smtp" "$W/audit-heads" "$W"/*.identity "$W/backups" "$W/offsite" "$W/pristine" "$W/state/backup.lock"; }
