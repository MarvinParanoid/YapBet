# YapBet alpha operations runbook (STANDALONE, single VPS)

Scope: one operator, Docker Compose in `deploy/`, no gateway, no node, no chain keys (D120). Provider and region are
open (D38 e-mail, D39 hosting): nothing here depends on either. Commands run in `deploy/` as the ops user
(`yapbet-ops`, member of the `docker` group, which is root-equivalent: operator only). `compose` below means
`docker compose --env-file .env` (add `--env-file profiles/mem-1024.env` on the 1024 MiB profile).

**Lean 512 MiB profile (the default, existing VPS with a reverse proxy): follow [ALPHA-CHECKLIST.md](ALPHA-CHECKLIST.md).** The api is
published on `127.0.0.1:API_PORT` for the host's proxy and Caddy runs only with `COMPOSE_PROFILES=caddy`; wherever this runbook
says "Caddy" it applies to that optional profile only. Limits: postgres 288 + api 128 + worker 96 = 512 MiB.

Honest limits: the backup is a **daily logical dump (RPO up to 24 h)**; there is no point-in-time recovery yet (section 5).
Everything here was exercised only against disposable containers on a development machine, never on a VPS.

## 1. First deploy (fresh database, D122)

1. Host: Debian stable/Ubuntu LTS, unattended security upgrades, `chrony`, SSH keys only, firewall allowing 22 (your
   addresses), 80, 443. Docker published ports bypass UFW: if you use UFW also add rules in `DOCKER-USER`. Install
   `docker`, `age`, `python3`, `openssl`, `curl`; create user `yapbet-ops`, add it to `docker`.
2. DNS: A/AAAA record of `SITE_ADDRESS` points at the VPS (ACME needs it).
3. `git clone`, `cd deploy`, `cp env.example .env`, edit (domain, origin, operator id, terms version, ACME contact, `APP_UID`,
   **the e-mail relay** `YAPBET_SMTP_*`, **the issuance cap** `YAPBET_ISSUANCE_CAP`, `AUDIT_HEAD_HOST_DIR`). Production starts only with
   the `smtp` sink, a relay with credentials and an audit-head directory; there is no log-only mode.
4. `./scripts/init-secrets.sh --generate-backup-key ~/escrow/backup.age.identity` then **move the identity off the VPS**
   (password manager + a second offline copy). `sudo chown -R $APP_UID: secrets audit-heads` if `APP_UID` is not your uid.
   Put the relay credentials from the provider into `secrets/smtp_username` and `secrets/smtp_password` (placeholders are
   created; preflight refuses them). `init-secrets.sh` also creates the audit-head directory (0700).
5. `mkdir -p $BACKUP_DIR $STATE_DIR` (mode 0700, owner yapbet-ops).
6. `docker build -f deploy/Dockerfile --build-arg SERVICE_VERSION=<release> -t yapbet-app:<release> .` (from the repo root;
   one tag per release, never `:local` or `:latest`; set `YAPBET_IMAGE` and `YAPBET_SERVICE_VERSION` in `.env`).
   Place the web build in `deploy/web/` (placeholder page until then).
7. `./scripts/preflight.sh && ./scripts/provision.sh`: roles, schema, then `yapbet-admin init-mode --mode STANDALONE
   --issuance-cap $YAPBET_ISSUANCE_CAP` (the sealed mode record and the STANDALONE singleton accounts; it needs a zero ledger
   and runs **once**: a second run is refused), log-signing key registration, `bootstrap-ledger` (idempotent; the order
   used by `provision.sh`, `deploy/ALPHA-CHECKLIST.md` and the tested launch scenario), schema check. The api and worker refuse to start without the mode record or when `YAPBET_DEPLOYMENT_MODE` disagrees; `/readyz`
   shows `mode`. The cap is immutable.
8. `compose up -d --wait`; check `compose ps` (all healthy) and `./monitor/monitor.sh` (expect WARN: offsite, drill; `deploy_mode` OK;
   `audit_head` OK once the first audit event exists and the worker has made its first pass).
9. Install timers: copy `systemd/*` to `/etc/systemd/system/`, adjust `/opt/yapbet` paths, `systemctl enable --now
   yapbet-monitor.timer yapbet-backup.timer yapbet-drill.timer` (or `systemd/crontab.example`).
10. Run `./backup/backup.sh`, then `./backup/restore-drill.sh --identity <identity>` once by hand. Nothing is "deployed"
    until a drill has passed.
11. First operator and funding (ALPHA-CHECKLIST 8, in this order): `yapbet-admin create-staff --role OPERATOR` (no grantor), `yapbet-admin
    staff-passkey-enrolment` (one-time code for the operator's first passkey), **`yapbet-admin publish-grant-policy --operator <id>` (MANDATORY:
    without it welcome grants are paused)**, then the OPERATOR issues the first currency through the staff UI/API with step-up
    (`POST /api/v1/staff/wallet/grant-budget/issuance`: `amount`, `confirm_amount` = `amount`, `reason`; into the grant budget, within the cap).
    The admin CLI `issue-internal-currency` refuses `YAPBET_ENVIRONMENT=production`; it is test-only (disposable stacks, benchmark).

## 2. Upgrade with migrations

1. `./backup/backup.sh` (on-demand pre-upgrade set) and note its name. Read the release notes for migration risk.
2. `git pull`; rebuild: `docker build ... -t yapbet-app:<commit> ..`; set `YAPBET_IMAGE`/`YAPBET_SERVICE_VERSION` in `.env`.
3. `./scripts/preflight.sh`. `compose stop api worker` (short maintenance window; Caddy keeps answering 502).
4. `compose run --rm migrate yapbet-migrate upgrade` then `... yapbet-migrate check` (must exit 0).
5. `compose up -d --wait`; `./monitor/monitor.sh` must show no CRIT; `curl -s https://$SITE/api/v1/users/me` answers 401.
6. Rollback: migrations are forward-only in production (`downgrade` is refused). No migration ran: set the previous image tag and `compose up -d`.
   A migration ran: `./backup/restore.sh --identity <escrow> --set <pre-upgrade set> --yes-destroy-pgdata` with the PREVIOUS image tag in `.env`
   (tested against a set downloaded from the off-site bucket: `tests/test-offsite-s3.sh`). Decide before step 4 if the migration is destructive.

## 3. Backup, retention, off-site

Daily by timer (`backup/backup.sh`): `pg_dump` + roles, age-encrypted to the public key(s) in `secrets/backup.age.recipients`,
manifest with SHA-256 sums and counts, 35-day local retention (`BACKUP_RETENTION_DAYS`, never fewer than `BACKUP_KEEP_MIN`=7 sets), then the off-site push
(`BACKUP_OFFSITE=none|dir:PATH|rclone:REMOTE:PATH|cmd:SCRIPT`). Off-site storage is an **owner decision (OPS-D3)**; use a
bucket in another provider/region, versioned or object-locked, credentials outside the VPS's reach for deletion.
`BACKUP_OFFSITE_HEADS` pushes the signed audit heads append-only (`rclone copy --immutable`) to a second path of the same bucket; setup,
least-privilege keys and Object Lock: ALPHA-CHECKLIST 6; proven by `tests/test-offsite-s3.sh`. Until one is set the monitor shows WARN `offsite`. Evidence-file backup is not needed (no uploads in the alpha).

**Retention periods (proposed for owner review, one table).** These are separate clocks; the privacy notice quotes this table.

| Data | Where | Period | Source / note |
|---|---|---|---|
| Local encrypted backup sets | `BACKUP_DIR` on the VPS (and copies on the owner's machine in the private deployment) | **35 days** (`BACKUP_RETENTION_DAYS=35`; newest `BACKUP_KEEP_MIN`=7 sets always kept) | spec SEC-B3 / D9; deployed value in the private deployment |
| Off-site immutable copies | bucket with Object Lock (**deferred**, not yet configured) | **35 days** proposed (same as local, so the off-site copy does not outlive the notice); lifecycle expires older versions | the Object Lock days were open; admission decision DEC-3 |
| Signed audit heads off-site | `audit-heads/` in the bucket | kept (KB per day, append-only, no lifecycle) | they contain no personal data beyond hashes and signed heads |
| Proxy access logs (raw IP) | `caddy_logs` volume or the existing proxy | **at most 14 days** | privacy notice. **Mismatch to fix:** `deploy/caddy/Caddyfile` has `roll_keep_for 720h` (30 days); set 336h before admission |
| Application and audit records | database | hashed IP in audit events; audit events 12 or 24 months (D9, owner chooses); raw IP in application logs at most 14 days | privacy notice section on retention |
| Deletion journal | database and its own export | 60 days (D9 default) | needed to re-apply erasures after a restore |
| Erased personal data inside backups | backups above | persists until the sets expire: up to 35 days locally and up to the off-site period | erasures are re-applied after any restore |

## 4. Restore and the weekly drill

Weekly drill (`backup/restore-drill.sh`): restores the newest set into a fresh scratch PostgreSQL container, then runs
`yapbet-migrate check`, `yapbet-admin invariant-check --full`, the audit hash-chain verify, a parity comparison with the live
counts at backup time and an API smoke test; it writes `drill-last.json` (the restore time is the RTO measurement).
Failure = CRIT `drill_fresh`. The drill needs the age identity: either keep a **dedicated drill identity** on the host (the
backups are then also encrypted to it: a host compromise can read the backups) or run the drill manually from the escrowed
identity. Owner decision; default is manual, before admission and after each release candidate, on a **separate machine**
(copy a set, restore `secrets/` from escrow, create `.env`, build the image, run the drill there).

Real restore after data loss:
1. `compose down`; keep the damaged volume until the restore is verified (`docker volume ls`).
2. Run the drill against the chosen set with `--keep` to prove it, or restore into the production volume: remove the
   `pgdata` volume, `compose up -d postgres`, then load as the drill does (`age -d ... | psql` for globals, `pg_restore
   --create`), `yapbet-migrate check`, start the stack.
3. Data written after the backup is lost (RPO); tell affected members; record the incident (section 7).
4. Run `yapbet-admin invariant-check --full` and the monitor; keep withdrawals/grants off until clean.

## 5. Secrets and key escrow; PITR choice

- Secrets live in `deploy/secrets/` (0400, never in git, preflight checks). Escrow a copy of the whole directory **and** the
  backup identity offline; without `session.key`/`member_id.key`/`log_signing.key` a restored database cannot be used
  (`member_id.key` and the log key are not re-creatable).
- Rotation: DB role passwords: change the file, `ALTER ROLE ... PASSWORD`, restart api/worker. `session.key`: replacing it logs
  everyone out (acceptable). `smtp_username`/`smtp_password`: replace the files, restart api/worker. (STANDALONE has no
  deposit-code key.)
  `member_id.key`, `log_signing.key`: **do not rotate without a design decision** (identity derivation, signed logs).
  Backup key: add a new recipient line, keep the old identity until old sets age out.
- **PITR / WAL archiving: not in the alpha.** `wal_level=replica` is set so enabling it later needs no schema change;
  the roadmap choice is pgBackRest with an encrypted off-site repository once the owner has chosen the storage (D3/D39).
  Until then data-loss exposure is up to 24 h; run `backup.sh` before risky operations.

## 6. Logs and rotation

Container logs: Docker `json-file` driver, 10 MiB x 3 files per service, rotated and compressed. Caddy access log: `/var/log/caddy/access.log` in the
`caddy_logs` volume, rolled at `ACCESS_LOG_ROLL_MB` (20) keeping 10 files / 30 days. Application logs are JSON lines with
secrets redacted; they contain no message payloads. View: `compose logs --since 1h api`. Reference volume: about 55 kB of
access log per 100 requests (benchmark section 9.6). `docker system df` and the `disk_docker` check watch the rest.

## 7. Incident basics

| Alert (monitor check) | First look | Action |
|---|---|---|
| `containers`, `api_ready` | `compose ps`, `compose logs --tail 100 <svc>` | `compose up -d`; if migrations check fails: image/DB revision mismatch, section 2 |
| `deploy_mode` | `compose run --rm migrate yapbet-migrate check`; psql: `SELECT * FROM yapbet.deployment_mode_event` | CRIT = the database is not STANDALONE-initialised or is the wrong database: **stop**, never edit the record; restore a correct backup |
| `audit_head` | `ls -l $AUDIT_HEAD_HOST_DIR`; worker log `audit_head.missing` / `audit_head.write_failed` | worker down or directory not writable by `APP_UID`; fix and restart; heads are not back-filled (one new head per interval) |
| `worker_heartbeat`, `job_backlog` | worker logs; DB reachable? | restart worker; a poison item shows in `outbox` (quarantined) |
| `invariant`, `freezes` | `yapbet-admin invariant-check --full` output | **do not lift the freeze** until the cause is understood; escalate to the developer; restore drill proves the last backup state |
| `backup_fresh`, `offsite` | `$STATE_DIR/backup-last.json`, backup logs | rerun `backup.sh`; fix disk/credentials |
| `drill_fresh` | `$STATE_DIR/drill-last.json`, which step failed | a failed drill is an emergency: backups may be unusable |
| `disk_*`, `wal` | `docker system df`, `du` of volumes | prune old images/logs; extend disk; never delete `pgdata` |
| `oom`, `memory`, `host_memory` | `docker stats`, `free -m`; the soak plan thresholds | a container at its limit repeatedly: next size up is the 768 MiB profile (`profiles/mem-768.env`, needs ~250 MiB more free on the host) |
| `disk_free` | `docker system df`, `du -sh $BACKUP_DIR` | `docker image prune` (old release tags), shorten `BACKUP_RETENTION_DAYS` |
| `cert_expiry` | `compose logs caddy` | ACME renewal blocked (port 80/443, DNS, rate limit) |

Suspected compromise: stop the stack (`compose down`), snapshot the disk, rotate every secret (section 5), restore from a
clean backup on a new host. Keep a dated incident note (what, when, impact, fix).
Alert channel is an owner decision (OPS-D4): set `MONITOR_NOTIFIER` (`monitor/notifiers/`), and `HEARTBEAT_URL` for an
external dead-man's switch; the host cannot report its own death.

### 7a. Signed audit-log heads (SEC-AL4)

The worker writes one signed head of the operator audit chain per day into `AUDIT_HEAD_HOST_DIR` (files
`audit-head-<seq>-<time>.json`). A head only protects anything once a copy exists **where the operator cannot rewrite it**:
copy new files off the host regularly (e.g. to a bucket with object lock or a friend's machine; the target is an owner
decision, D3) and keep the log-signing **public** key with them. Anyone can then run `python tools/verify_audit_head.py
--public-key <hex> <files>` without the application or database. The backup does not contain the heads (they are evidence
precisely because they live elsewhere); losing the host directory loses only the local copies.

## 8. BACKED mode later

BACKED adds `gateway` and `node` services (and their keys, DB role, network) in a separate override file. This stack must not
be edited in place to add them: preflight refuses chain variables in STANDALONE and the database's mode record
(`deployment_mode_event`, sealed) refuses a mismatching start; the `deploy_mode` monitor check would turn CRIT.
