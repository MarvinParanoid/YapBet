#!/usr/bin/env bash
# Validate docs/spec/schema/ddl.sql against a real PostgreSQL.
#
# Usage (from anywhere):  docs/spec/tools/validate_ddl.sh
# Env:
#   PG_IMAGE  Docker image to start (default postgres:18.1; postgres:17.7 also passes)
#   PGURL     instead of Docker, a superuser URL of a SCRATCH server, e.g. postgresql://postgres:pw@localhost/postgres
#             (needs a local psql; creates and drops databases yapbet_validate_1/2 and cluster roles yapbet_*)
#
# Steps: start a throwaway container (or use PGURL) -> apply ddl.sql to an empty database -> run
# ddl-smoke-test.sql -> apply ddl.sql again to a second empty database (roles already exist) -> clean up.
# Exit status is non-zero on any failure.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCHEMA_DIR="$(cd "$HERE/../schema" && pwd)"
IMAGE="${PG_IMAGE:-postgres:18.1}"
NAME="yapbet-ddl-validate-$$"
DB1=yapbet_validate_1
DB2=yapbet_validate_2

if [ -n "${PGURL:-}" ]; then
  MODE="server $PGURL"
  FILES="$SCHEMA_DIR"
  psql_db() { local db="$1"; shift; psql "$(echo "$PGURL" | sed -E "s#/[^/?]*([?].*)?\$#/$db\1#")" -v ON_ERROR_STOP=1 -X -q "$@"; }
  cleanup() { psql_db postgres -c "drop database if exists $DB1" -c "drop database if exists $DB2" >/dev/null 2>&1 || true; }
else
  MODE="image $IMAGE"
  FILES=/schema
  psql_db() { local db="$1"; shift; docker exec -i "$NAME" psql -U postgres -d "$db" -v ON_ERROR_STOP=1 -X -q "$@"; }
  cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
  trap cleanup EXIT
  docker run -d --rm --name "$NAME" -e POSTGRES_PASSWORD=validate \
    -v "$SCHEMA_DIR:/schema:ro" "$IMAGE" >/dev/null
  ready=0
  for _ in $(seq 1 60); do
    # the image runs a temporary server during initdb and then restarts; wait for the final one
    if docker logs "$NAME" 2>&1 | grep -q 'init process complete' \
       && docker exec "$NAME" psql -U postgres -d postgres -qAt -c 'select 1' >/dev/null 2>&1; then ready=1; break; fi
    sleep 1
  done
  [ "$ready" = 1 ] || { echo "PostgreSQL did not become ready"; exit 1; }
fi
trap cleanup EXIT
cleanup_dbs() { psql_db postgres -c "drop database if exists $DB1" -c "drop database if exists $DB2" >/dev/null; }
if [ -n "${PGURL:-}" ]; then cleanup_dbs; fi

psql_db postgres -c "create database $DB1" -c "create database $DB2" >/dev/null
echo "== server $(psql_db postgres -At -c 'show server_version')  ($MODE)"

echo "== applying ddl.sql to an empty database"
psql_db "$DB1" -f "$FILES/ddl.sql"
echo "== tables in schema yapbet: $(psql_db "$DB1" -At -c "select count(*) from pg_tables where schemaname = 'yapbet'")"

echo "== running ddl-smoke-test.sql"
OUT="$(psql_db "$DB1" -f "$FILES/ddl-smoke-test.sql" 2>&1)" || { echo "$OUT"; echo "SMOKE TEST FAILED"; exit 1; }
echo "$OUT" | grep -E 'NOTICE:  ok' | sed -E 's/^psql:[^ ]+ //' || true
# Section 3 must produce exactly one ERROR: the real COMMIT of the unbalanced posting.
# here-strings, not `echo | grep -q`: with pipefail grep -q's early exit SIGPIPEs echo once the output is large (status 141)
if [ "$(grep -c 'ERROR:' <<<"$OUT")" -ne 1 ] || ! grep -q 'ERROR:  posting .* does not balance' <<<"$OUT"; then
  echo "$OUT"; echo "expected exactly one ERROR (unbalanced posting rejected at COMMIT)"; exit 1
fi
grep -q 'SMOKE TEST PASSED' <<<"$OUT" || { echo "$OUT"; exit 1; }
echo "SMOKE TEST PASSED"

echo "== applying ddl.sql to a second empty database (roles already exist)"
psql_db "$DB2" -f "$FILES/ddl.sql"
echo "OK: ddl.sql applies cleanly and the smoke test passed ($MODE)"
