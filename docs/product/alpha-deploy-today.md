# Alpha deploy: ordered owner-action checklist (existing VPS, 512 MiB lean profile)

Status: **DRAFT for owner review (2026-12-04); proposed values are the owner's proposals, not final admission approval.** Documentation only. A **private technical deployment** now runs on the VPS (state per step in the last column). Facts come from
[deploy/ALPHA-CHECKLIST.md](../../deploy/ALPHA-CHECKLIST.md) (CL), [deploy/RUNBOOK.md](../../deploy/RUNBOOK.md) (RB) and the
[512 MiB benchmark](../research/standalone-alpha-512-benchmark.md) (BM); those documents stay authoritative for commands.
Release: [v0.1.0-alpha.1](../releases/v0.1.0-alpha.1.md). `compose` = `docker compose --env-file .env`, run in `deploy/` as `yapbet-ops`.

**Two separate approvals are still needed and are NOT given by this document:** (1) the deployment itself (VPS changes,
accounts, DNS, a co-hosted app stopped); (2) admitting participants (see [admission decisions](alpha-admission-decisions.md)).
Deploying and smoke-testing with only the owner's own addresses is possible before admission; inviting anyone is not.

Target: 1 vCPU, 1 GiB RAM with ~500-600 MiB free, 15 GB disk, existing reverse proxy. Budget: postgres 288 + api 128 + worker 96 =
512 MiB (BM: peak 430 MiB incl. page cache, ~320 MiB non-reclaimable, no OOM; one 44-min run on a dev host, **24 h soak deferred, not passed**).
Disk: about 2-3 GB of ours (CL 1). Durations below are measured in BM only where stated; the rest are estimates (~).

## Where the private deployment stands (2026-12-04)

Running: owner-only basic auth in front of the app, a private Mailpit instead of an external SMTP relay, encrypted local backups
(`BACKUP_RETENTION_DAYS=35`) copied to the owner's machine, local monitoring. No participants, no issuance, grants paused.

| Still needed **before admission** (each blocks it; decision id in the [sheet](alpha-admission-decisions.md)) | Status |
|---|---|
| External SMTP and processor named in the notice (M2, M12) | deferred |
| Off-site storage with Object Lock, verified (B2; M2, M12) | deferred |
| Alert channel (Telegram; M2, M12) | deferred |
| Auditable forfeiture of a remaining Standalone balance before account erasure (`erase-member` refuses any account holding YAP today; M6) | outstanding, engineering or written operator process |
| Proxy access-log retention aligned to 14 days (`roll_keep_for 720h` in `deploy/caddy/Caddyfile` and the host Caddy block; M3) | outstanding |
| Final review of the participant rules and privacy notice, EN and RU (native RU read; M1, M11) | outstanding |
| Issuance of the first tranche from the 10,000 YAP cap (M12) | not done |
| Publish the grant policy and unpause grants (M12) | not done |
| Remove the owner-only basic auth (M12) | not done |
| Remaining mandatory decisions: rules and privacy approval, retention, jurisdiction, D42 items, go/no-go (M1, M3-M11, M13) | open |

Recorded 2026-12-04 as outstanding by owner instruction; none of these is implemented yet.

Deferred and unchanged: the 24-hour soak (not a pass), D124 migration demonstration and the YapChain-backed beta.

## Part A. Needs the owner's credentials or decisions (do these first)

| # | Action | Detail / decision | Done when | State (private deployment, 2026-12-04) |
|---|---|---|---|---|
| A1 | **Check real free memory; stop or move a co-hosted app if needed** | `free -m`, `docker stats --no-stream`. Need roughly 450-512 MiB available for the app (CL/BM). If less than ~450 MiB: move or stop the neighbour, or upsize the VPS (then the 768 MiB profile). Do not shrink the containers. | `MemAvailable` margin recorded [E5] | DONE (private) |
| A2 | **Domain and proxy config** | A/AAAA record to the VPS; add the nginx or Caddy block from CL 4 to the existing server config (static root `WEB_DIR`, `/api/*` and `/.well-known/yapbet/*` to `127.0.0.1:API_PORT`, `/healthz` and `/readyz` return 404, security headers). Set proxy access-log retention to **at most 14 days** (privacy requirement row 7). | host name and API_PORT chosen [E5] | DONE with owner-only basic auth; **before admission:** remove basic auth, confirm 14-day proxy log retention |
| A3 | **SMTP relay account and credentials** (D38) | Any relay; 587 + starttls or 465 + tls; sender at a domain you control with SPF and DKIM; data-processing terms accepted; open/click tracking off. Credentials go into `secrets/smtp_username` and `secrets/smtp_password`. | provider, region, terms, credentials [M2] | REPLACED by private Mailpit; **external SMTP still needed** (M12) |
| A4 | **S3-compatible bucket with Object Lock + least-privilege keys** (OPS-D3) | One bucket, Object Lock enabled at creation, other provider/region than the VPS, default retention (e.g. 30 days) and a lifecycle rule for noncurrent versions. Admin key stays with you; VPS key limited to Put/Get/GetVersion/ListBucket/GetBucketLocation (CL 6). | provider, region, retention days, two keys [M2] | **DEFERRED**; off-site storage with Object Lock still needed (M12) |
| A5 | **age backup key: generate and store offline** | Generated in B3 (`init-secrets.sh --generate-backup-key`), but **you** move the identity off the VPS (password manager + offline copy) and escrow `secrets/` (without `member_id.key` and `log_signing.key` a restored DB is unusable). | two copies exist, one offline [E5] | DONE (encrypted backups copied to the owner's machine); confirm identity and `secrets/` escrow |
| A6 | **Alert channel** (OPS-D4) | Choose `MONITOR_NOTIFIER` (e-mail, webhook or log) and optionally an external `HEARTBEAT_URL`. | channel chosen [M2] | local monitoring only; **alert channel still needed** (M12) |
| A7 | **Production secrets** | Review that no secret is in `.env` or git; SMTP files filled (placeholders are refused by preflight). | preflight accepts | DONE (private) |
| A8 | **Confirm the issuance cap: 10,000 YAP** | `YAPBET_ISSUANCE_CAP=10000000000` (yip). Written once at `init-mode`; **never raisable**. Decide now. | cap confirmed [M12] | cap fixed at `init-mode`; **no issuance yet** |
| A9 | **First operator e-mail and display name** | Used by `create-staff` (B8). A staff account has no password and no member balance; it needs its own mailbox. | address chosen [E5] | DONE (private) |
| A10 | **Grant policy values** | Defaults: 100 YAP per new member, 20 per day, 20 per inviter. Confirm or change (`--grant-amount`, `--daily-cap`, `--per-inviter-cap`). | values confirmed [M12] | values chosen; **grants paused, policy not published** |
| A11 | **Terms version and operator id** | `YAPBET_TERMS_VERSION` (default `alpha-1`) is what sign-up makes participants accept: set it to the approved rules/privacy versions; `YAPBET_OPERATOR_ID`. | values chosen [E5] | DONE for the private deployment; set to the approved version before admission (M11) |
| A12 | **Approve the deployment** | Explicit go for VPS changes. Participant admission remains a separate decision. | approval recorded [M13] | DONE for the private technical deployment; **admission is a separate approval** (M13) |

## Part B. Can be run or automated by the operator from the repo

Order matters; run top to bottom after Part A items A1-A12 are closed (B1 can start earlier). Verification is the last column.

| # | Step | Command (from CL/RB) | Time | Verify | State (private deployment, 2026-12-04) |
|---|---|---|---|---|---|
| B1 | Build image and web **off the VPS**, ship | `docker build -f deploy/Dockerfile --build-arg SERVICE_VERSION=alpha-1 -t yapbet-app:alpha-1 .`; `docker save yapbet-app:alpha-1 \| gzip \| ssh yapbet-ops@vps 'gunzip \| docker load'`; `(cd web && npm ci && npm run build) && rsync -a --delete web/dist/ yapbet-ops@vps:/srv/yapbet/web/` | ~ minutes (not measured) | `docker images` on the VPS shows the tag; web dir has `index.html` | DONE |
| B2 | Host prerequisites and clone | Docker + compose plugin, `age`, `python3`, `openssl`, `curl`, `rclone`; user `yapbet-ops` in `docker`; `git clone` the release tag to `/opt/yapbet` | ~ 10-20 min | `docker compose version`, `age --version` | DONE |
| B3 | `.env` and secrets | `cp env.example .env` and set host, origin, operator id, terms version, `APP_UID`, `YAPBET_SMTP_*`, `YAPBET_IMAGE=yapbet-app:alpha-1`, `WEB_DIR`, `API_PORT`, `BACKUP_DIR`/`STATE_DIR`, cap unchanged; `./scripts/init-secrets.sh --generate-backup-key ~/escrow/backup.age.identity`; then A5 | ~ 10 min | `ls secrets/` shows the files, 0400 | DONE (`BACKUP_RETENTION_DAYS=35`) |
| B4 | Off-site remote | `rclone config` (remote `yapbet-offsite`); set `BACKUP_OFFSITE=rclone:yapbet-offsite:BUCKET/backups` and `BACKUP_OFFSITE_HEADS=rclone:yapbet-offsite:BUCKET/audit-heads` | ~ 10 min | `rclone lsd yapbet-offsite:` works | **NOT DONE** (off-site deferred) |
| B5 | Preflight | `mkdir -p $BACKUP_DIR $STATE_DIR && chmod 700 ...; ./scripts/preflight.sh` | seconds | prints `preflight ok` | DONE |
| B6 | **First install (one-time)** | `./scripts/provision.sh` = `yapbet-migrate bootstrap --mode STANDALONE`, `upgrade`, `yapbet-admin init-mode --mode STANDALONE --issuance-cap 10000000000`, `register-log-key`, `bootstrap-ledger`, `yapbet-migrate check`. **`init-mode` runs once; a second run is refused.** | ~ 1-2 min | all steps exit 0; `check` exit 0 | DONE |
| B7 | Start the stack | `compose up -d --wait`; `./monitor/monitor.sh` | start ~10-30 s (restart after crash 6-7 s in BM); monitor ~3 s | `compose ps` all healthy; monitor no CRIT (WARN `offsite`/`drill_fresh` expected until B13-B14) | DONE |
| B8 | First operator + passkey | `compose --profile ops run --rm migrate yapbet-admin create-staff --email <A9> --display-name "..." --role OPERATOR` (prints id); `... yapbet-admin staff-passkey-enrolment --operator <id> --staff-user <id>`; open the one-time enrolment on the production origin and register the passkey | ~ 5 min | staff sign-in works with passkey | operator created (DONE); **passkey enrolment pending the owner** (code reissued on request) |
| B9 | **Publish grant policy (mandatory)** | `compose --profile ops run --rm migrate yapbet-admin publish-grant-policy --operator <id>` (add flags only if A10 changed values). Without it grants are paused. | seconds | staff economy view / later grant appears | **NOT DONE on purpose** (grants stay paused; M12) |
| B10 | **First issuance via the staff UI** | As the signed-in operator after step-up: `POST /api/v1/staff/wallet/grant-budget/issuance` (CSRF + `Idempotency-Key`), `{"amount":"2000000000","confirm_amount":"2000000000","reason":"alpha welcome grants, first tranche (20 members x 100 YAP)"}`. `confirm_amount` must equal `amount`; reason 20-2000 chars (audited). Tranches: the cap is immutable. The admin CLI refuses production. | seconds | `GET /api/v1/staff/wallet/economy` shows issued 2,000 YAP, remaining cap 8,000 | **NOT DONE on purpose** (no issuance; M12) |
| B11 | Timers | copy `systemd/yapbet-monitor.*` and `yapbet-backup.*` (and drill if wanted) to `/etc/systemd/system/`, edit `/opt/yapbet` paths, `systemctl enable --now yapbet-monitor.timer yapbet-backup.timer`; configure A6 | ~ 10 min | `systemctl list-timers` | DONE (local backups and monitoring) |
| B12 | Smoke test (owner's own addresses only) | `curl -s https://HOST/api/v1/capabilities` shows `"mode":"STANDALONE"`; `https://HOST/readyz` is 404; sign up (code arrives by the relay); create a community; invite yourself from a second address; the 100 YAP grant appears; `docker stats --no-stream` below limits; `free -m` headroom | ~ 20-30 min | all CL 9 items true | DONE with Mailpit only; **repeat with the external relay** |
| B13 | **First backup** | `./backup/backup.sh` (BM: 1.2 s, set ~6 MB) | seconds | `backup-last.json` fresh; object visible in the bucket; monitor `offsite` OK | DONE locally; off-site object **pending** |
| B14 | **Restore drill** (nothing is "deployed" until it passes) | `./backup/restore-drill.sh --identity <escrow file> --latest`, preferably on a separate machine with the offline key (BM: 11.7 s) | ~ 1-5 min | `DRILL PASSED` | DONE 2026-12-04 on the owner's laptop with the offline key (PASSED, 10 s); **repeat with the off-site set** |
| B15 | Verify audit head off-site | `tools/verify_audit_head.py` with the log-signing **public** key kept off the host (RB 7a); first head exists after the worker's first daily pass | next day | verification passes on the oldest bucket version | **pending** (needs off-site heads) |
| B16 | Clean up test data | Erase the test accounts with `yapbet-admin erase-member --user <id> --operator <id> --reason ... [--dry-run first]` (export first with `export-member` if wanted) | ~ minutes | test accounts gone; YAP already granted to test members stays counted in the issued total and the immutable cap (check the economy view) | **pending**, after the smoke tests (only test accounts) |

## Rollback and recovery (CL 3, RB 2 and 4)

* **Before first install succeeds:** `compose down`; the database is empty, so wipe the `pgdata` volume and start again. After `init-mode`, a database cannot be re-stamped: start from a fresh database.
* **Failed upgrade, no migration ran:** set the previous `YAPBET_IMAGE`, `compose up -d --wait` (keep the previous image tag on the host).
* **Failed upgrade, a migration ran (migrations are forward-only; `downgrade` is refused):** with the OLD image tag in `.env`, `./backup/restore.sh --identity ~/escrow/backup.age.identity --set $BACKUP_DIR/daily/<pre-upgrade-set> --yes-destroy-pgdata`. Data after that backup is lost (RPO up to 24 h; no point-in-time recovery). Always run `./backup/backup.sh` first. Prove a set without touching anything: `./backup/restore-drill.sh --identity ... --set DIR`.
* **Data loss or suspected compromise:** `compose down`, keep the damaged volume until restore is verified; restore from a clean off-site set (download with `rclone copy`), re-apply erasures (`export-deletion-journal` / `reapply-deletions`), run `yapbet-admin invariant-check --full`; rotate secrets (RB 5); tell affected members; write a dated incident note. A `deploy_mode` CRIT means a wrong or uninitialised database: stop, never edit the record.
* **Memory pressure (`host_memory` WARN below 120 MiB available):** move or stop the neighbour first; next step is more RAM and `profiles/mem-768.env`.
* **Stop the alpha quickly:** `compose stop api worker` (the proxy answers 502); balances are kept in the database and backups.

## What this checklist does not decide

Participant admission (rules, privacy notice, D42 items, retention, jurisdiction, processors, go/no-go) is in
[alpha-admission-decisions.md](alpha-admission-decisions.md). Participant-facing drafts:
[rules](alpha-participant-rules.md), [privacy notice](alpha-privacy-notice.md).
