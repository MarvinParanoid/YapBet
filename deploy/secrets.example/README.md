# secrets.example

Placeholders only. The real directory is `deploy/secrets/` (git-ignored), created by `scripts/init-secrets.sh`.
Every file is one value, mode `0400`, owned by the uid in `APP_UID`. Nothing here is a real secret.

| file | content | used by |
|---|---|---|
| `postgres.password` | PostgreSQL superuser password (bootstrap, backups, monitor) | postgres, migrate |
| `yapbet_app_login.password` | login role of API and worker | api, worker, migrate |
| `yapbet_maintenance_login.password` | login role of the worker's retention jobs | worker |
| `yapbet_migrator.password` | login role that owns migrations | migrate |
| `yapbet_gateway_login.password` | role created by the shared schema; unused in STANDALONE (random) | migrate (bootstrap) |
| `yapbet_readonly_login.password` | read-only role (staff exports, drills) | migrate (bootstrap) |
| `session.key` | 64 lower-case hex digits (`k_session`) | api, worker |
| `member_id.key` | 64 lower-case hex digits (`k_member`) | api, worker |
| `log_signing.key` | application log-signing Ed25519 key, produced by `yapbet-admin generate-log-key` (NOT a YapChain key) | api, worker |
| `smtp_username`, `smtp_password` | e-mail relay credentials from the provider (production requires the smtp sink) | api, worker |
| `backup.age.recipients` | age PUBLIC key(s) the backups are encrypted to (not secret; keep a copy with the escrow) | backup scripts |

The age PRIVATE identity (`backup.age.identity`) must NOT live on the VPS in normal operation: it is escrowed offline
(RUNBOOK 5). The weekly automated drill needs it only if you decide to keep a drill identity on the host (trade-off in
RUNBOOK 5).
