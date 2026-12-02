#!/usr/bin/env bash
# Start a throwaway PostgreSQL 18.1 container for the backend tests and print the superuser URL.
#
#   eval "$(scripts/pg-test.sh)"      # exports YAPBET_TEST_PG_URL
#   scripts/pg-test.sh stop           # removes the container
#
# The container is named yapbet-backend-pg-test-<uid> (one per user), listens on 127.0.0.1:${YAPBET_TEST_PG_PORT:-55432}
# and is started with --rm, data checksums and tmpfs storage, so nothing survives `stop`. The password is a fixed
# test-only value; the port is bound to loopback only.
set -euo pipefail

image="postgres:18.1"
name="yapbet-backend-pg-test-$(id -u)"
port="${YAPBET_TEST_PG_PORT:-55432}"
password="yapbet-test-superuser"

if [[ "${1:-start}" == "stop" ]]; then
  docker rm -f "$name" >/dev/null 2>&1 || true
  echo "stopped $name" >&2
  exit 0
fi

if ! docker inspect "$name" >/dev/null 2>&1; then
  docker run -d --rm --name "$name" \
    -e POSTGRES_PASSWORD="$password" \
    -e POSTGRES_INITDB_ARGS="--data-checksums" \
    -e TZ=UTC \
    -p "127.0.0.1:${port}:5432" \
    --tmpfs /var/lib/postgresql:rw \
    "$image" -c timezone=UTC -c max_connections=200 -c fsync=off >/dev/null
fi

for _ in $(seq 1 60); do
  if docker exec "$name" pg_isready -U postgres -h 127.0.0.1 >/dev/null 2>&1; then
    echo "export YAPBET_TEST_PG_URL=postgresql://postgres:${password}@127.0.0.1:${port}/postgres"
    exit 0
  fi
  sleep 0.5
done
echo "PostgreSQL did not become ready; see: docker logs $name" >&2
exit 1
