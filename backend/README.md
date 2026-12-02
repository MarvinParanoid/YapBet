# YapBet backend (M1.1 foundation)

FastAPI API and worker of the modular monolith ([database design §1–§2](../docs/spec/database-design.md)). M1.1
contains infrastructure only: no balances, deposits, withdrawals, markets, challenges or authentication.

## Layout

| Path | Content |
|---|---|
| `src/yapbet/config.py` | environment configuration; secrets only from `*_PASSWORD_FILE` files (variables listed in the module docstring) |
| `src/yapbet/logging.py` | JSON lines, allow-listed fields, redaction of every secret read |
| `src/yapbet/db/` | pools per login role, `transaction()` + lock-order levels, `yb_now()` checks, bootstrap, Alembic runner |
| `src/yapbet/platform/` | idempotency (api.md §5), job queue, heartbeat, test-only effect |
| `src/yapbet/notifications/` | transactional outbox and development sinks |
| `src/yapbet/audit/` | hash-chained `audit_event` append and verification |
| `src/yapbet/api/`, `src/yapbet/worker/`, `src/yapbet/cli/` | API app, worker loop, console scripts |
| `migrations/` | Alembic with hand-written SQL (`migrations/sql/*.sql`); `0001` = the foundation subset of `ddl.sql`, `0002` = job queue |
| `tests/` | pytest against real PostgreSQL 18 |

## Commands

```sh
uv sync --locked                       # Python 3.14; every dependency pinned in uv.lock
eval "$(scripts/pg-test.sh)"           # throwaway postgres:18.1 on 127.0.0.1:55432, exports YAPBET_TEST_PG_URL
uv run ruff check src tests migrations
uv run ruff format --check src tests migrations
uv run mypy                            # strict, src/yapbet
uv run lint-imports                    # import-linter contracts (pyproject.toml)
uv run pytest                          # all tests (needs YAPBET_TEST_PG_URL)
scripts/pg-test.sh stop
```

Processes: `yapbet-migrate bootstrap` (administrator, once per cluster/database), `yapbet-migrate upgrade`,
`yapbet-api`, `yapbet-worker`. `YAPBET_ENVIRONMENT` defaults to `production`; production refuses to start without
the database URLs and private (`0400`/`0600`) password files it needs. `yapbet-migrate` finds the migrations in
`backend/migrations` (editable install) or in `YAPBET_MIGRATIONS_DIR`.

## Database roles

`ddl.sql`'s five `NOLOGIN` group roles are used through login roles created by `yapbet-migrate bootstrap`:
`yapbet_migrator` (→ `yapbet_owner`), `yapbet_app_login` (→ `yapbet_app`, API and worker),
`yapbet_maintenance_login` (→ `yapbet_maintenance`, worker retention), `yapbet_gateway_login`, `yapbet_readonly_login`.
Memberships are `INHERIT FALSE, SET TRUE` and each login role's default `role` is its group, so `current_user` is
always the group role the DDL's grants and triggers are written for.

## Decisions (M1.1)

- **Idempotency claim**: `ddl.sql`'s `idempotency_record` has no "in progress" state, so the claim of api.md ID-3 is a
  transaction-scoped advisory lock on `(principal, key)` taken first (lock level `IDEMPOTENCY_CLAIM`); the record is
  inserted last with the response (lock order step 6). A duplicate waits ≤ 5 s, then `409 IDEMPOTENCY_IN_PROGRESS`.
- **Principal before authentication**: keys are scoped to the nil UUID ("anonymous"); the test-only endpoint accepts
  `X-Test-Principal`. The FKs from `idempotency_record.user_id` and `outbox_message.user_id` to `app_user` are added
  with `app_user`.
- **Job queue**: `job` (revision 0002) is a minimal due-item queue with leases; failures and quarantine use
  `job_item_failure` with the added item type `JOB`.
- **Readiness** does not depend on the worker heartbeat (reported under `info`; `WorkerDown` is an alert).
- **Test-only code** (`POST /api/v1/test/effects`, job kinds `test_effect`/`test_fail`, failpoints) is active only with
  `YAPBET_ENVIRONMENT=test`; `test_clock` and `test_effect` exist only in test databases (created by the harness).
