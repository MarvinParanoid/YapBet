#!/usr/bin/env bash
# Shared helpers for deploy/ scripts (sourced).  Resolves paths, loads .env, defines compose wrappers and logging.
# shellcheck shell=bash
set -euo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$DEPLOY_DIR/.env}"
SECRETS_DIR="${SECRETS_DIR:-$DEPLOY_DIR/secrets}"

load_env() {
  if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
  fi
  COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-yapbet}"
  BACKUP_DIR="${BACKUP_DIR:-/var/backups/yapbet}"
  STATE_DIR="${STATE_DIR:-/var/lib/yapbet-ops}"
  YAPBET_IMAGE="${YAPBET_IMAGE:-yapbet-app:local}"
  export SECRETS_DIR COMPOSE_PROJECT_NAME BACKUP_DIR STATE_DIR YAPBET_IMAGE
}

# compose <args>: the stack's compose with the env file (and the optional memory profile override).
compose() {
  local args=(--env-file "$ENV_FILE")
  [[ -n "${COMPOSE_EXTRA_ENV_FILE:-}" ]] && args+=(--env-file "$COMPOSE_EXTRA_ENV_FILE")
  local files=(-f "$DEPLOY_DIR/compose.yaml")
  [[ -n "${COMPOSE_OVERRIDE:-}" ]] && files+=(-f "$COMPOSE_OVERRIDE")   # tests only: the in-stack SMTP sink
  docker compose "${files[@]}" "${args[@]}" "$@"
}

# psql_admin <sql> [db]: one-value query as the postgres superuser over the container's local socket.
psql_admin() {
  compose exec -T postgres psql -U postgres -d "${2:-yapbet}" -X -v ON_ERROR_STOP=1 -Atc "$1"
}

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }
