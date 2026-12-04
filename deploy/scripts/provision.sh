#!/usr/bin/env bash
# First install on an EMPTY database (D122: the production database is fresh).  Not re-runnable after step 3: init-mode
# refuses a database that already has a mode record, which is the intent (the mode is written once and never changed).
#   1. start postgres   2. bootstrap roles/schema (--mode STANDALONE: no gateway login role)   3. migrate to head
#   4. `yapbet-admin init-mode --mode STANDALONE --issuance-cap $YAPBET_ISSUANCE_CAP`: the sealed mode record and the
#      STANDALONE singleton accounts (zero-ledger rule; it must precede every other ledger step)
#   5. register the log-signing public key   6. migrate check
# bootstrap-ledger (idempotent singleton accounts) follows register-log-key, as in the launch scenario web/e2e/stack/launch_stack.py.
# Nothing is issued here: production issuance is done by an OPERATOR through the staff API/UI with step-up and confirm_amount (the
# admin CLI issue-internal-currency refuses YAPBET_ENVIRONMENT=production; it is test-only).  First operator, passkey enrolment and
# publish-grant-policy (MANDATORY: without it welcome grants are paused) are the operator steps of ALPHA-CHECKLIST 8.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env
"$DEPLOY_DIR/scripts/preflight.sh"
compose up -d --wait postgres
run() { compose run --rm -T migrate "$@"; }
run yapbet-migrate bootstrap --mode STANDALONE   # no gateway login role: there is no gateway process
run yapbet-migrate upgrade
run yapbet-admin init-mode --mode STANDALONE --issuance-cap "${YAPBET_ISSUANCE_CAP:?set YAPBET_ISSUANCE_CAP (yip, immutable)}"
run yapbet-admin register-log-key
run yapbet-admin bootstrap-ledger
run yapbet-migrate check
log "provisioned (mode STANDALONE recorded); start the stack: docker compose --env-file .env up -d"
