#!/usr/bin/env bash
# First install on an EMPTY database (D122: the production database is fresh).  Idempotent where the commands are.
#   1. start postgres   2. bootstrap roles/schema   3. migrate to head   4. register the log-signing public key
#   5. bootstrap ledger singleton accounts   6. (Stream B) init-mode STANDALONE   7. migrate check
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env
"$DEPLOY_DIR/scripts/preflight.sh"
compose up -d --wait postgres
run() { compose run --rm -T migrate "$@"; }
run yapbet-migrate bootstrap
run yapbet-migrate upgrade
run yapbet-admin register-log-key
run yapbet-admin bootstrap-ledger
if run yapbet-migrate init-mode --help >/dev/null 2>&1; then
  run yapbet-migrate init-mode --mode STANDALONE
else
  log "WAITING FOR STREAM B: 'yapbet-migrate init-mode' does not exist in this image; the deployment mode record is NOT set."
fi
run yapbet-migrate check
log "provisioned; start the stack: docker compose --env-file .env up -d"
