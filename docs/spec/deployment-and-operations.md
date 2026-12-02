# Deployment and Operations (Closed Alpha)

Status: **DRAFT (M0.5)**. Refines the M0.3 [deployment proposal](../architecture/deployment.md) for stage S0 (points
only, no chain). It is written for **one operator** running a closed alpha of a handful of communities of 2–30
members (REQ-N9). Nothing here is a performance or availability guarantee; what will be measured is listed in §12.
Secrets and backup security: [auth and security §9](auth-and-security.md). Data retention:
[privacy requirements](privacy-requirements.md).

## 1. Choices

| # | Topic | Choice | Alternatives | Why |
|---|---|---|---|---|
| OPS-1 | Packaging | **Docker Compose v2 on one VPS** | systemd units without containers; Kubernetes (rejected) | one file describes the stack; identical topology in CI E2E, staging and production; image digests pin everything |
| OPS-2 | Reverse proxy and TLS | **Caddy 2** with automatic ACME (Let's Encrypt, ZeroSSL fallback) | nginx + certbot | automatic certificate renewal and OCSP stapling with no cron; already assumed by M0.3 and [auth and security](auth-and-security.md) |
| OPS-3 | Database | **PostgreSQL 18** (the major is fixed in M1.1; the image is pinned by digest) | — | D17 |
| OPS-4 | Backups and PITR | **pgBackRest** (full + WAL archive, two repositories: local and off-site, client-side encryption) | WAL-G (single binary, good S3 support, fewer verification commands); Barman (needs a separate backup server) | built-in `verify`, `check`, `info`, time-based retention, repository encryption, parallel restore and well-documented PITR; one tool for both repositories |
| OPS-5 | Evidence files backup | **restic** to the same off-site provider, encrypted | rclone crypt | deduplicating, encrypted, `restic check` for verification |
| OPS-6 | Monitoring | **Prometheus + Alertmanager** on the host (internal network only, no Grafana required) **plus one external dead-man's switch** | Uptime Kuma (simpler, weaker on metrics-based alerts such as invariant failures and backup age); hosted monitoring (sends operational data to a third party) | rules as code in the repository; alerts by email; the external heartbeat catches "the whole host is down", which on-host monitoring cannot report |
| OPS-7 | Email | **transactional provider with an EU data region, tracking disabled** — owner decision with legal review (§10) | own SMTP on the VPS | deliverability of login links from a fresh VPS IP is unreliable and many VPS providers block port 25 |

## 2. Topology

```mermaid
flowchart LR
  U[Browser] -->|443 TLS| C
  subgraph VPS[One VPS — Docker Compose]
    C[caddy<br/>TLS, static SPA, /api proxy,<br/>security headers, rate limits]
    A[api<br/>FastAPI, 2 processes]
    W[worker<br/>advance_due, outbox, heads,<br/>invariant_check, retention, season_finalise]
    P[(postgres<br/>volume pgdata)]
    B[pgbackrest<br/>archive-push, scheduled backups]
    R[restic<br/>evidence files]
    M[prometheus + alertmanager]
    E[(evidence volume)]
  end
  C --> A
  A --> P
  W --> P
  A --> E
  P -->|WAL| B
  B -->|encrypted| O[(Off-site object storage)]
  R -->|encrypted| O
  W -->|API| X[Email provider]
  M -->|alerts| X
  M -->|heartbeat| D[External dead-man's switch]
```

| Service | Image | Network | Published ports | Notes |
|---|---|---|---|---|
| `caddy` | official, pinned digest | `edge`, `app` | **80, 443** only | serves `web/` static build; `index.html` fallback for non-API, non-asset paths ([frontend FE-4](frontend-integration.md#1-decisions-in-this-document)); `/api/*` and `/.well-known/yapbet/keys.json` (signed key set, [canonical formats §3.7](canonical-formats.md#37-published-key-set)) → `api:8000` |
| `api` | built in CI | `app`, `db` | none | runs as non-root uid; read-only root filesystem; evidence volume read-write |
| `worker` | same image, different command | `app`, `db` | none | exactly one instance in the alpha (jobs are safe with more, [state machines §10](domain-state-machines.md#10-background-jobs)) |
| `migrate` | same image, one-shot | `db` | none | runs migrations as the owner role during deployment only (SEC-DB1) |
| `postgres` | official, pinned digest | `db` (internal: true) | **none** — no `ports:` entry exists; Docker-published ports would bypass the host firewall | data on volume `pgdata`; `initdb --data-checksums` (set explicitly) |
| `pgbackrest` | built from the pinned release | `db` | none | shares the `pgdata` volume read-only for backups and the WAL spool |
| `restic` | official, pinned digest | none (egress only) | none | evidence volume read-only |
| `prometheus`, `alertmanager`, `node-exporter`, `postgres-exporter` | official, pinned digests | `mon`, `db` (exporter only) | none (Prometheus UI over an SSH tunnel) | |

Host baseline: a current Debian stable or Ubuntu LTS with automatic security updates; SSH with keys only, no root
login; host firewall allowing 22 (restricted to the operator's addresses where possible), 80, 443; `chrony` for
time (TIME-5: slewing, alert on steps); Docker log driver `local` with size caps; full-disk encryption if the
provider offers it. Region: chosen after legal review (REQ-N8).

## 3. PostgreSQL

| Setting | Value | Reason |
|---|---|---|
| Data checksums | on (initdb) | detect storage corruption (T9) |
| `wal_level` | `replica` | PITR |
| `archive_mode` / `archive_command` | `on` / `pgbackrest --stanza=yapbet archive-push %p` | continuous archiving |
| `archive_timeout` | `60s` | bounds data loss after a host loss to about a minute of committed transactions if the off-site push keeps up (to be measured, §12) |
| `fsync`, `full_page_writes`, `synchronous_commit` | `on` | correctness over latency (REQ-N1) |
| `timezone` | `UTC` | `timestamptz` display in logs and tools |
| Roles | owner (migrations), app (no DDL, append-only grants), maintenance (retention), backup, exporter (`pg_monitor`) | [auth §8.2](auth-and-security.md) |
| Connections | app pool sizes fixed in configuration; `max_connections` sized from M1.8 measurements | — |

## 4. Health and readiness

| Endpoint | Served by | Meaning | Checks |
|---|---|---|---|
| `GET /healthz` | api | **liveness**: the process can answer | none beyond the event loop; never touches the database (a DB outage must not cause restarts) |
| `GET /readyz` | api | **readiness**: safe to receive traffic | (1) database reachable (`SELECT 1` within 1 s); (2) `alembic_version` equals the head built into the image; (3) log-signing key loaded and its key id equals the active public key in the database; (4) the last `invariant_check` run did not fail; (5) `yb_now()` has the production definition and no test-clock table exists ([test strategy §2.1](test-strategy.md#21-test-clock)); (6) required secret files present with safe permissions (SEC-K1) |
| worker heartbeat | worker → table `worker_heartbeat` every 30 s | worker alive and looping | readiness of the worker = heartbeat younger than 2 min (exported as a metric) |

`/readyz` returns `503` with the names of failed checks (no secrets, no data). Settlement freeze (§11) is **not** a
readiness failure: reads and non-settling writes continue; it is reported in the body and as a metric.
Compose `healthcheck` uses `/readyz` for `api` so Caddy only routes to a ready container; both endpoints are
reachable only from the internal network (Caddy does not proxy them).

## 5. Logging

| Rule | Statement |
|---|---|
| Format | one JSON object per line on stdout: `ts` (UTC, RFC 3339), `level`, `service`, `version` (commit), `request_id` (SEC-AL7), `event`, and event-specific fields |
| Request log | method, route **template** (`/api/v1/communities/{id}/markets/{id}`), status, duration, response size, `request_id`, internal `user_id` if authenticated; **no** query strings, bodies, headers or cookies |
| Never logged | email addresses, display names, member-written text, evidence content, login tokens and codes, session tokens, CSRF tokens, idempotency fingerprints' inputs, secrets, raw IPs in application logs |
| IP addresses | only in Caddy access logs, needed for abuse handling; retained **≤ 14 days** (Caddy log roll `roll_keep_for 336h`); audit events store `ip_hash` only (SEC-AL3) |
| Retention | application and proxy logs ≤ 14 days on the host; not included in backups; not shipped off-host |
| Exceptions | stack traces logged with `request_id`; local variable capture disabled |
| Check | a CI log scan (T-OPS) runs the E2E suite with log capture and fails on email-like strings, tokens or IPs outside allowed fields |

The exact list of permitted personal data in logs is owned by [privacy requirements](privacy-requirements.md); if it
is stricter, it wins.

## 6. Monitoring and alerting

Metrics: `api` and `worker` expose Prometheus metrics on the internal network (`/metrics`, not proxied): request
counts and durations by route template and status, job runs and failures, due-item lag, outbox state, invariant
results, settlement-freeze flag, worker heartbeat, last signed head per community, restore-drill result. Exporters
give host and PostgreSQL metrics. pgBackRest and restic results are written as metrics by their scheduled jobs
(textfile collector).

Alerts (email to the operator; critical alerts also to a second address or phone push of the operator's choice):

| Alert | Condition (initial values, tuned after M1.8) | Severity |
|---|---|---|
| `InvariantCheckFailed` | last `invariant_check` result = failure (settlement is frozen automatically, REQ-N1) | critical |
| `SettlementOverdue` | any item with `next_due_at < now − 10 min` and not processed, or a `PROPOSED` market past `window_ends_at` by 10 min | critical |
| `SettlementFrozen` | freeze flag on for more than 5 min (reminder every 6 h) | warning |
| `WorkerDown` | worker heartbeat older than 2 min | critical |
| `ApiNotReady` | `/readyz` failing for 2 min | critical |
| `BackupStale` | last successful WAL archive push older than 10 min, or last successful full backup older than 26 h, or last off-site copy older than 26 h | critical |
| `EvidenceBackupStale` | last successful restic backup older than 26 h | warning |
| `RestoreDrillStale` | last successful restore drill older than 35 days | warning |
| `DiskSpace` | any filesystem > 80 % (warning), > 90 % (critical), or predicted full within 7 days | warning / critical |
| `CertExpiry` | certificate expires within 14 days (renewal failed) | warning |
| `ErrorRate` | 5xx > 2 % of requests over 10 min with ≥ 50 requests, or any 5xx on settlement paths | warning |
| `EmailDeliveryFailures` | outbox messages failed permanently > 3 in 1 h, or provider API errors for 15 min, or oldest pending message > 15 min | warning (critical for login emails) |
| `ClockStep` | chrony reports a step or `|offset| > 1 s` (TIME-5) | warning |
| `SignedHeadMissing` | a community with activity has no signed head for > 26 h | warning |
| `ExternalHeartbeatMissed` | raised by the external dead-man's switch when Alertmanager's watchdog stops (host down or monitoring broken) | critical |

Runbook entries for every alert live in `ops/runbooks/` (created in M1.8) and are linked from the alert annotation.

## 7. Backups and restore

### 7.1 Backups

| Item | Method | Schedule | Retention |
|---|---|---|---|
| PostgreSQL | pgBackRest: continuous WAL archive; **daily full backup** (database size at alpha scale makes daily full cheaper to reason about than full + incremental — revisit after M1.8 size measurements) | WAL continuous; full 03:00 UTC | **35 days** (time-based) in both repositories (SEC-B3) |
| Repositories | `repo1`: local volume on a separate disk if the provider offers one (fast restore); `repo2`: off-site S3-compatible object storage at another provider/region, **client-side encrypted** (`repo2-cipher-type=aes-256-cbc`), write-only credentials and object lock where available (SEC-B1/B2) | — | — |
| Evidence files | restic, encrypted, to the off-site storage | daily | 35 days (`restic forget --keep-within 35d` + `prune` weekly) |
| Deletion journal | exported with each backup and separately (SEC-B4) | daily | 35 days |
| Configuration | in git without secrets | — | — |
| Secrets and keys | escrow per SEC-K5, never in backups | on change | until superseded and the last backup that needs them expires |

Verification after every backup: `pgbackrest check` and `pgbackrest verify` (weekly for the full repository);
`restic check` weekly with `--read-data-subset=10%`.

### 7.2 Restore verification (scheduled drill)

| When | What |
|---|---|
| **Weekly**, automated on the host | restore the latest backup from `repo1` with PITR to "now − 5 min" into a scratch PostgreSQL container on an isolated network; run the application's `verify-restore` command: (1) migrations at head; (2) full `invariant_check`; (3) community-log hash chains and signatures; (4) audit-log chain (SEC-AL4) up to the restored point and comparison with the last emailed signed audit head; (5) last signed community heads match the restored rows; (6) row counts plausible vs production; write the result metric; destroy the scratch instance |
| **Monthly**, automated | the same from **`repo2` (off-site)**, proving the off-site copy and the encryption key work |
| **Before the alpha** and after any backup configuration change, manual | full drill on a **separate VPS** using only the escrowed backup key and off-site credentials (T-BAK-05): restore, start the full stack in maintenance mode, log in as a test user, record RTO |

### 7.3 Real restore (incident)

1. Freeze settlement and enable maintenance mode (§11).
2. Choose the restore point (PITR target time or the last consistent point before corruption).
3. Restore into a new data volume; keep the damaged volume for analysis.
4. Re-apply the deletion journal entries after the restore point (SEC-B4).
5. Verify as in §7.2.
6. Append an incident entry to every community log stating the restore point and that entries after a given index
   were lost (entry type to be defined in [canonical formats](canonical-formats.md); see §13), and re-issue signed
   heads.
7. **Receipts issued after the restore point** are valid operator signatures over facts the database no longer
   holds. They are honoured: members are told (in-app and by email) to submit them through the receipt-recovery
   form; the operator compensates affected members by **issuance-only corrections** (REQ-R8, never a debit) with a
   public correction entry. Re-creating lost predictions in markets that have since settled is not attempted.
8. Reopen; publish a post-incident note to affected communities.

## 8. Upgrades and rollback

### 8.1 Upgrade procedure

| Step | Action |
|---|---|
| 1 | CI builds images on `main` (all jobs green), tagged with the commit; the host pulls by digest |
| 2 | Announce the window in affected communities 24 h ahead if downtime is expected (alpha: maintenance windows of ≤ 30 min are acceptable) |
| 3 | `pgbackrest backup --type=full` (or confirm one from the last hour) and record the WAL position |
| 4 | Maintenance mode on (state-changing requests return `MAINTENANCE`); stop the worker |
| 5 | Run `migrate` (owner role). Migrations follow **expand/contract**: a release only *adds* (tables, nullable columns, new constraints validated `NOT VALID` → `VALIDATE`); removals and renames happen in a later release once no running code uses the old shape |
| 6 | Start new `api` and `worker`; wait for `/readyz`; run the smoke script (login as a test account in a test community, read a market, place and verify a prediction in a test community) |
| 7 | Maintenance mode off; watch error rate and settlement metrics for 30 min |

### 8.2 Rollback

| Situation | Action | Consequences |
|---|---|---|
| New code misbehaves, schema change was expand-only | redeploy the previous image digest; the schema stays (T-MIG-03 proves the previous release runs on it) | none for data |
| Migration failed midway | migrations run in a transaction where PostgreSQL allows; otherwise the migration is written to be re-runnable; fix forward | maintenance window extends |
| Data damaged by a bug (wrong postings, wrong settlement) | **fix forward**: freeze settlement, correct with issuance-only corrections and public correction entries (REQ-R8) | visible, logged corrections; no history rewrite |
| Unrecoverable corruption | **database restore as the last resort** (§7.3) | loses accepted actions after the restore point; community-log heads regress relative to heads members may hold, which members' receipts and head comparisons expose; receipts after the restore point are honoured by compensation; must be announced |

Down-migrations are never run in production.

## 9. Secrets on the host

Follows [auth and security §9](auth-and-security.md) (SEC-K1…K6). With Compose: secrets are files in
`/etc/yapbet/secrets/` (directory `0700`, files `0400`, owned by the uid the consuming container runs as), mounted as
Compose `secrets:` at `/run/secrets/…`; they are never passed as environment variables, command-line arguments or
build arguments. The application refuses to start if a file is missing, empty or readable by others (T-SEC-28).
Key escrow and rotation rehearsals: SEC-K5, SEC-K6.

## 10. Email delivery (owner decision, legal review)

| Option | Pros | Cons |
|---|---|---|
| **Transactional provider (recommended)**, EU data region, signed data-processing agreement, open/click tracking **disabled** | good deliverability for login links; bounce and complaint feedback; little to operate | a processor receives recipient addresses and email content (login links, notification text); provider choice needs legal review (REQ-N8) |
| Own SMTP (Postfix on the VPS) | no third-party processor | poor deliverability from new IPs, port 25 often blocked, reputation management, more to secure and monitor |

Rules for either: SPF, DKIM and DMARC (`p=quarantine` at least) on the sending domain; emails contain no market
content beyond titles where the privacy rules allow, never names-hidden participation; click tracking must stay off
because it rewrites login links; delivery failures are recorded in the outbox and alerted (§6). Emails are localised
server-side ([frontend §7](frontend-integration.md#7-accessibility-localisation-mobile)).

## 11. Incident procedure

| Switch | Effect | How |
|---|---|---|
| **Settlement freeze** | no settlement transaction commits anywhere: the worker skips settling transitions and request-time `advance` stops before any transition that settles; actions that would settle return `SETTLEMENT_FROZEN`; closing, proposing, disputing and predicting continue; deadlines keep their stored values and items settle when the freeze is lifted | set automatically by a failed `invariant_check` (REQ-N1); manually by `yapbet-admin settlement freeze --reason …` on the host; audit-logged; banner in the UI |
| **Maintenance mode** | all state-changing requests return `MAINTENANCE`; reads continue | `yapbet-admin maintenance on --reason …`; audit-logged |
| Lift | `… unfreeze` / `maintenance off` after the cause is fixed and `invariant_check` passes | audit-logged |

Steps: (1) detect (alert or report); (2) freeze or maintenance; (3) preserve evidence (logs within the 14-day
window, a fresh backup, the damaged volume); (4) diagnose against invariants and log chains; (5) fix forward
(corrections) or restore (§7.3); (6) notify affected communities within 72 h with what happened and what was done;
(7) for personal-data breaches, the legal notification duties apply (**legal**); (8) post-incident note in
`ops/incidents/` and a regression test (T-SECREG).

## 12. Capacity: measured in M1.8, not assumed

No capacity, latency or availability guarantee is made. The M0.3 figures are estimates. M1.8 measures, on the
production-like VPS class and records in its report:

| Measurement | Method |
|---|---|
| Latency (p50/p95/p99) of `placePrediction`, `getMarket`, `acceptChallenge`, settlement of a 30-predictor market, board reads | scripted load with fictional communities: 10 communities × 30 members, 1 request per 10 s per active member, plus bursts near `close_at` |
| Per-community serialisation (log head lock) | throughput and wait time of accepted actions in one community under concurrent load ([state machines §8.3](domain-state-machines.md#83-throughput-consequence)) |
| Resource use | CPU and RSS of each container at idle and under the load above; PostgreSQL cache hit ratio |
| Storage growth | bytes per prediction, per market, per log entry vs the M0.3 estimate (≈ 2.5 KB per prediction) |
| WAL volume per day and backup size / duration | from pgBackRest |
| Restore time (RTO) and data-loss window (RPO) | from the drills of §7.2 |
| Worker lag | due-item lag under load |
| Email | time from outbox insert to provider acceptance |

The owner then sets the alpha limits (number of communities, members) from these numbers.

## 13. Owner decisions and open points

| # | Decision | Recommended default |
|---|---|---|
| OPS-D1 | Hosting provider and region (REQ-N8, legal) | EU provider and region after legal review |
| OPS-D2 | Email: provider vs own SMTP (§10) | transactional provider, EU region, tracking off |
| OPS-D3 | Off-site backup provider | S3-compatible storage at a different provider than the VPS, object lock on |
| OPS-D4 | Critical-alert channel | email + one push channel the operator already uses |
| OPS-D5 | Staging | a second small VPS used for upgrade rehearsals and the pre-alpha restore drill; destroyed between uses to save cost |
| OPS-D6 | Restore incident log entry | ask the canonical-formats owner to add an incident entry type (§7.3 step 6) |
