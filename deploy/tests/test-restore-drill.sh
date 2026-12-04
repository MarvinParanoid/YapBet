#!/usr/bin/env bash
# Automated test of the backup + restore drill against a DISPOSABLE stack (compose project yapbetalphad by default).
#   deploy/tests/test-restore-drill.sh            full run; evidence under $EVIDENCE_DIR (default ~/Projects/YapBet-evidence/alpha-d)
# Steps: provision a fresh stack -> seed ledger rows -> backup (+ off-site dir) -> drill MUST pass ->
#        negative cases that MUST fail: bit-flipped file, wrong identity, tampered-with-valid-checksums file,
#        data that breaks a ledger invariant -> teardown.  Exit 0 only if every expectation holds.
# Never uses /tmp for results; never touches any stack other than its own project.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
D="$REPO/deploy"
EVID="${EVIDENCE_DIR:-$HOME/Projects/YapBet-evidence/alpha-d}"
RUN="drill-test-$(date -u +%Y%m%dT%H%M%SZ)"
W="$EVID/$RUN"; mkdir -p "$W/backups" "$W/state"
LOG="$W/test.log"; exec > >(tee -a "$LOG") 2>&1
PROJECT="${TEST_PROJECT:-yapbetalphad}"
IMAGE="${TEST_IMAGE:-yapbet-alpha-d-app:local}"; SUBNET_OCTET=92; HTTP_PORT_TEST=18091
echo "== restore-drill test $RUN (project $PROJECT, image $IMAGE) =="
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -q -f "$D/Dockerfile" -t "$IMAGE" "$REPO"
source "$D/tests/lib-test-stack.sh"
make_env
fails=0
expect_fail() { # expect_fail <label> <expected-reason-regex> <cmd...>: must fail, and for the stated reason
  local label="$1" reason="$2"; shift 2
  if "$@" >"$W/neg.out" 2>&1; then echo "NEGATIVE CASE NOT DETECTED: $label"; fails=$((fails+1))
  elif grep -Eq "ERROR: .*($reason)" "$W/neg.out"; then echo "negative case detected: $label -> $(grep -E 'ERROR: ' "$W/neg.out" | tail -1 | cut -c22-140)"
  else echo "NEGATIVE CASE FAILED FOR THE WRONG REASON: $label"; tail -3 "$W/neg.out"; fails=$((fails+1)); fi
}
trap teardown EXIT
bring_up
seed

echo "== 1. backup (with off-site dir target) =="
BACKUP_OFFSITE="dir:$W/offsite" "$D/backup/backup.sh"
set1="$(ls -d "$W"/backups/daily/yapbet-* | tail -1)"
test -d "$W/offsite/$(basename "$set1")" || { echo "off-site copy missing"; fails=$((fails+1)); }
echo "encrypted at rest: $(head -c 22 "$set1"/*.dump.age | head -1)"   # age header, not 'PGDMP'
if [[ "$(head -c 5 "$set1"/*.dump.age)" == PGDMP ]]; then echo "BACKUP IS NOT ENCRYPTED"; fails=$((fails+1)); fi

echo "== 2. restore drill (must pass) =="
"$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" || { echo "DRILL FAILED"; fails=$((fails+1)); }
cp "$W/state/drill-last.json" "$W/drill-pass.json"

echo "== 3. negative cases (each must be detected) =="
cp -a "$set1" "$W/pristine"
# a) one flipped bit in the stored dump
printf '\xff' | dd of="$set1/$(basename "$set1").dump.age" bs=1 seek=1000 conv=notrunc 2>/dev/null
expect_fail "bit-flipped dump (checksum)" "checksum mismatch" "$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" --set "$set1"
# b) tampered AND checksums fixed up: age's authentication must still reject it
( cd "$set1" && sha256sum ./*.dump.age ./*.globals.sql.age manifest.json | sed 's#\./##' > SHA256SUMS )
expect_fail "tampered file with fixed checksums (age authentication)" "pg_restore failed" "$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" --set "$set1"
# c) wrong identity
age-keygen -o "$W/wrong.identity" >/dev/null 2>&1
expect_fail "wrong decryption identity" "restore of globals" "$D/backup/restore-drill.sh" --identity "$W/wrong.identity" --set "$W/pristine"
# d) data that violates a ledger invariant is backed up faithfully; the drill must flag it
dc exec -T postgres psql -U postgres -d yapbet -X -q -c \
  "SET session_replication_role = replica; UPDATE yapbet.entry SET amount = amount + 7 WHERE ctid = (SELECT ctid FROM yapbet.entry LIMIT 1);"
"$D/backup/backup.sh"
set2="$(ls -d "$W"/backups/daily/yapbet-* | tail -1)"
expect_fail "ledger invariant violation in the backed-up data" "invariant check" "$D/backup/restore-drill.sh" --identity "$W/backup.age.identity" --set "$set2"
cp "$W/state/drill-last.json" "$W/drill-invariant-fail.json"

echo "== 4. leftovers =="
left="$(docker ps -a --filter name=yapbet-drill- -q | wc -l)"; echo "drill containers left: $left"; [[ "$left" == 0 ]] || fails=$((fails+1))
echo "RESULT: $([[ $fails -eq 0 ]] && echo PASS || echo "FAIL ($fails)")  evidence: $W"
scrub_work
exit $fails
