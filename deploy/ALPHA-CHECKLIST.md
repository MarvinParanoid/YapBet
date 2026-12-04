# YapBet Standalone alpha: owner checklist (existing VPS, 512 MiB application budget)

Target: the existing VPS, 1 vCPU, 1 GiB RAM with about 500-600 MiB free, 15 GB disk, other apps, an **existing reverse proxy**.
Nothing here has run on that VPS; it was exercised against disposable containers (see `docs/research/standalone-alpha-512-benchmark.md`).
`compose` below means `docker compose --env-file .env` run in `deploy/`. Longer explanations: [RUNBOOK.md](RUNBOOK.md).

## 0. What you get

| Container | Limit | Role |
|---|---|---|
| postgres 18.1 (pinned digest) | 288 MiB | database, internal network only |
| api | 128 MiB | `127.0.0.1:18000` only, your proxy forwards `/api/*` |
| worker | 96 MiB | settlement, e-mail outbox, audit-head signing, invariant checks (exactly one) |
| migrate (one-shot) | 192 MiB | only while installing/upgrading, never next to a busy stack |
| **Sum of the three that run** | **512 MiB** | no swap for the containers: pressure shows as a restart, never as slowness |

Caddy is **optional** (`COMPOSE_PROFILES=caddy`, +~40 MiB outside the budget) for a host without a proxy. The static web build is
served by your existing proxy from a host directory: no extra container. No monitoring stack, no paid service.

PostgreSQL at this size: `shared_buffers=64MB`, `effective_cache_size=160MB`, `work_mem=2MB`, `maintenance_work_mem=16MB`,
`max_connections=20` (api pool 6 + worker pool 3 + maintenance 2), `max_wal_size=192MB`, `min_wal_size=48MB`, `wal_compression=on`,
`jit=off`, checksums on, `fsync`/`synchronous_commit` on (correctness over speed).

## 1. Disk estimate for 15 GB

| Item | Size | Note |
|---|---|---|
| images: postgres 18.1 646 MB + app 265 MB x 2 tags (current + rollback) | about 1.2 GB | Caddy image +0.1 GB only with the profile |
| PostgreSQL empty cluster | about 0.05 GB | |
| WAL | at most 0.25 GB | `max_wal_size` 192 MB, monitor check `wal` |
| application data | measured about 50 KB per settled item (37 MB for 720 items incl. logs/receipts/notifications); plan 0.5 GB per 10 000 items | alpha scale (10-20 people) stays far below 1 GB for months |
| container logs | at most 0.1 GB | json-file, 10 MiB x 3 files per service, compressed |
| local backups | about 7 x set size (set = a few MB) | `BACKUP_RETENTION_DAYS=7`, `BACKUP_KEEP_MIN=3`; off-host copy is the real retention |
| audit heads | KB | one signed file per day |
| **Ours, total** | **about 2-3 GB** | leaves the rest of the 15 GB to the OS and neighbours |

Monitor `disk_free` warns below 2500 MiB free and is critical below 1200 MiB; `disk_docker`/`disk_backups` warn at 80 %.
Build the image **off the VPS** (a 1 GiB host should not run `uv sync`/`npm ci`) and ship it (section 3).

## 2. What to configure and which secrets to create

1. On the VPS: Docker + compose plugin, `age`, `python3`, `openssl`, `curl` (and `rclone` for section 6). A user `yapbet-ops` in group `docker`.
2. `git clone` the release tag to `/opt/yapbet`, then in `deploy/`: `cp env.example .env` and set
   `YAPBET_APP_ORIGIN` / `SITE_ADDRESS` (the public host name), `YAPBET_OPERATOR_ID`, `YAPBET_TERMS_VERSION`, `APP_UID` (your uid),
   `YAPBET_SMTP_*` (section 5), `YAPBET_IMAGE=yapbet-app:<release>`, `WEB_DIR`, `API_PORT` (a free loopback port),
   `BACKUP_DIR`/`STATE_DIR`. **Keep** `YAPBET_ISSUANCE_CAP=10000000000` (10 000 YAP, written once, never raisable).
   Leave `YAPBET_ENVIRONMENT` alone: the compose file fixes it to `production`.
3. Secrets as files (never in `.env`, never in git): `./scripts/init-secrets.sh --generate-backup-key ~/escrow/backup.age.identity`
   creates the five database passwords, `session.key`, `member_id.key`, the log-signing key and the age **public** recipient in `secrets/`.
   Put the SMTP username and password into `secrets/smtp_username` and `secrets/smtp_password`.
   **Move the age identity (the decryption key) off the VPS** (password manager + an offline copy) and escrow `secrets/` too:
   without `member_id.key`/`log_signing.key` a restored database is unusable.
4. `mkdir -p $BACKUP_DIR $STATE_DIR && chmod 700 ...`; `./scripts/preflight.sh` must print `preflight ok`.
   Preflight requires the audit-head directory to exist and be owned by `APP_UID`: `init-secrets.sh` creates it; after creating
   files as root run `chown -R $APP_UID:$APP_GID secrets audit-heads`.
5. The web build must carry the same terms version as the server: build with `VITE_TERMS_VERSION=$YAPBET_TERMS_VERSION`
   (the source default is `2026-12`; a mismatch makes sign-up acceptance fail).

### Docker installed as a snap (Ubuntu `snap install docker`)

Check with `snap list docker` or `docker info -f '{{.DockerRootDir}}'` (`/var/snap/docker/...`). The snap is confined:
* The docker snap documents that files the daemon needs should live in the **home directories** (`/root/...` for root,
  `/home/...`); the daemon has a private `/tmp`. Bind mounts and compose `secrets: file:` are such files. Put the checkout in
  `/root/yapbet` (or the operator's home), so that `secrets/` and `audit-heads/` live there (other stacks on the alpha host
  already bind-mount from `/root`; `/opt` was not tested).
* Directories used only by host processes are not affected: the host proxy's web root (`/srv/yapbet/web`), `BACKUP_DIR`, `STATE_DIR`.
* The CLI is `/snap/bin/docker`: cron files and systemd units need `/snap/bin` in `PATH`. The service is `snap.docker.dockerd`,
  not `docker.service`, so use `After=snap.docker.dockerd.service` in the units of section 7.
* Volumes live under `/var/snap/docker/common/var-lib-docker/volumes/`; a snap refresh restarts the daemon (containers restart by policy).

## 3. Install, upgrade and rollback commands

Each release has its **own image tag** (`yapbet-app:alpha-1`, `alpha-2` ...): never `:local`/`:latest`. Build on your own machine:

```
docker build -f deploy/Dockerfile --build-arg SERVICE_VERSION=alpha-1 -t yapbet-app:alpha-1 .      # repo root
docker save yapbet-app:alpha-1 | gzip | ssh yapbet-ops@vps 'gunzip | docker load'
(cd web && npm ci && npm run build) && rsync -a --delete web/dist/ yapbet-ops@vps:/srv/yapbet/web/   # WEB_DIR
```

**First install** (empty database, once): `./scripts/preflight.sh && ./scripts/provision.sh` runs `yapbet-migrate bootstrap --mode STANDALONE`,
`yapbet-migrate upgrade`, `yapbet-admin init-mode --mode STANDALONE --issuance-cap 10000000000`, `yapbet-admin register-log-key`,
`yapbet-admin bootstrap-ledger` and `yapbet-migrate check` (the order of the launch scenario `web/e2e/stack/launch_stack.py`).
**`init-mode` is one-time**: a second run is refused and the mode is sealed. Then `compose up -d --wait` and `./monitor/monitor.sh`.

**Upgrade** (migrations are forward-only; `downgrade` is refused in production):

```
./backup/backup.sh                                   # 1. pre-upgrade set; note its name (also pushed off-host)
git fetch --tags && git checkout alpha-2             # 2. new release; set YAPBET_IMAGE / YAPBET_SERVICE_VERSION in .env
./scripts/preflight.sh
compose stop api worker                              # 3. short maintenance window (the proxy answers 502)
compose --profile ops run --rm migrate yapbet-migrate upgrade && compose --profile ops run --rm migrate yapbet-migrate check
compose up -d --wait && ./monitor/monitor.sh         # 4. no CRIT; curl -s https://HOST/api/v1/capabilities shows mode STANDALONE
```

**Rollback**: keep the previous image tag on the host.
* No migration ran (the upgrade stopped before step 3's `upgrade`, or the release has none): set `YAPBET_IMAGE` back, `compose up -d --wait`.
* A migration ran: the old image cannot read the new schema. Restore the pre-upgrade set, with the OLD image tag in `.env`:
  `./backup/restore.sh --identity ~/escrow/backup.age.identity --set $BACKUP_DIR/daily/<pre-upgrade-set> --yes-destroy-pgdata`
  (data written after that backup is lost). Prove a set first, without touching anything: `./backup/restore-drill.sh --identity ... --set DIR`.

## 4. DNS and proxy

DNS: an A/AAAA record of the host name to the VPS (your existing record/certificate setup). Only the **loopback** port
`127.0.0.1:18000` is published; `/healthz` and `/readyz` must not be proxied (they show internal detail).

nginx (inside your existing `server { ... }` for the host name, TLS as you already have it):

```
root /srv/yapbet/web;                                  # WEB_DIR
add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
add_header X-Content-Type-Options nosniff always;
add_header Referrer-Policy no-referrer always;
add_header X-Frame-Options DENY always;
location /api/ { proxy_pass http://127.0.0.1:18000; proxy_set_header Host $host;
                 proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for; proxy_set_header X-Forwarded-Proto https;
                 proxy_read_timeout 35s; client_max_body_size 1m; }
location /.well-known/yapbet/ { proxy_pass http://127.0.0.1:18000; }
location ~ ^/(healthz|readyz)$ { return 404; }
location /assets/ { add_header Cache-Control "public, max-age=31536000, immutable"; try_files $uri =404; }
location / { try_files $uri /index.html; }
```

Caddy (existing Caddyfile; append the block, then `caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && systemctl reload caddy`).
A `handle` takes at most one inline path, and a block must open on its own line: multiple paths need a named matcher.

```
yapbet.example.org {
	encode zstd gzip

	request_body {
		max_size 1MB
	}

	header {
		Strict-Transport-Security "max-age=31536000; includeSubDomains"
		X-Content-Type-Options nosniff
		Referrer-Policy no-referrer
		X-Frame-Options DENY
		-Server
	}

	@internal path /healthz /readyz
	handle @internal {
		respond 404
	}

	@api path /api/* /.well-known/yapbet/*
	handle @api {
		reverse_proxy 127.0.0.1:18000 {
			transport http {
				read_timeout 35s
			}
		}
	}

	handle {
		root * /srv/yapbet/web
		@assets path /assets/*
		header @assets Cache-Control "public, max-age=31536000, immutable"
		try_files {path} /index.html
		file_server
	}

	log {
		output file /var/log/caddy/yapbet.log {
			roll_size 10MiB
			roll_keep 5
			roll_keep_for 336h
		}
	}
}
```

Checked with `caddy adapt` (caddy 2.11) and a routing test: SPA fallback, `/api/*` proxied, `/healthz` and `/readyz` 404, headers set.
The access log keeps at most 14 days (privacy requirement). The web root must be readable by the `caddy` user, so keep it outside `/root`.

The api trusts `X-Forwarded-For` from the Docker bridge subnet (`APP_SUBNET`, default `172.30.77.0/24`), which is where a host proxy's
connection appears from. If another network on the host uses that range, change `APP_SUBNET`/`APP_IP_RANGE` before the first `up`.
Host without a proxy: `COMPOSE_PROFILES=caddy`, `SITE_ADDRESS`, `ACME_EMAIL`, ports 80/443 free.

## 5. SMTP relay

Production accepts only the `smtp` sink. Any relay works (a transactional provider's free tier, or your mail host):
`YAPBET_SMTP_HOST`, `YAPBET_SMTP_PORT` (587 + `YAPBET_SMTP_SECURITY=starttls`, or 465 + `tls`; plain is refused),
`YAPBET_SMTP_FROM` (a sender at a domain you control, with SPF and DKIM set up at the relay), credentials in `secrets/smtp_username`
and `secrets/smtp_password`. Sign-up and login codes travel by this e-mail: test with your own address (step 9).

## 6. Off-host backup (S3-compatible bucket, encrypted, overwrite-protected)

Backups are `age`-encrypted on the VPS before they leave it; the bucket only ever holds ciphertext. **The decryption key (age
identity) is never on the VPS and never in the bucket**; the VPS only has the public recipient. Verified by
`deploy/tests/test-offsite-s3.sh` (local MinIO with Object Lock).

Owner setup, once, at an S3-compatible provider **independent of the VPS host** (Backblaze B2, Wasabi, Cloudflare R2, Hetzner, AWS ...):
1. Create ONE bucket **with Object Lock enabled** (this must be chosen at creation; it also enables versioning) in another provider
   or region than the VPS. Set a **default retention** (COMPLIANCE or GOVERNANCE, e.g. 30 days; objects cannot be deleted or
   overwritten-in-place until it expires). Add a lifecycle rule expiring noncurrent versions after the retention period, so storage stays bounded.
2. Create two access keys: an **admin key that stays with you** (password manager, never on the VPS), and a **VPS key** limited to
   `s3:PutObject`, `s3:GetObject`, `s3:GetObjectVersion`, `s3:ListBucket`, `s3:GetBucketLocation` on this bucket. **No** delete,
   no `PutObjectRetention`, no `BypassGovernanceRetention`, no bucket policy actions. (Policy template: `tests/test-offsite-s3.sh`.)
3. On the VPS install `rclone`, run `rclone config` once as `yapbet-ops`: a remote named `yapbet-offsite` (type s3, your provider's
   endpoint, the VPS key). `rclone lsd yapbet-offsite:` must work.
4. In `.env`:
   `BACKUP_OFFSITE=rclone:yapbet-offsite:BUCKET/backups` and `BACKUP_OFFSITE_HEADS=rclone:yapbet-offsite:BUCKET/audit-heads`.
   `backup.sh` then pushes every set, and the signed audit heads **append-only** (`rclone copy --immutable`: a modified head is an
   error, never an overwrite). Any other mechanism: `cmd:/abs/script`.
5. Where the decryption key lives: only in your escrow (password manager + offline copy). To restore anywhere: download a set
   (`rclone copy yapbet-offsite:BUCKET/backups/<set> ./<set>`), then `./backup/restore-drill.sh --identity <escrow file> --set ./<set>`.
6. What protection means: the VPS key can add objects; it cannot delete a locked object or version, and an overwrite only adds a
   NEWER version of the same name (two versions of one `audit-head-*.json` name = tampering, keep the first). Verify heads with the
   oldest version: `tools/verify_audit_head.py` (RUNBOOK 7a) plus the log-signing **public** key you keep off the host.

## 7. Monitor timer (light, no daemon)

`./monitor/monitor.sh` runs on the host through `docker compose exec`; one pass takes a few seconds. Install the systemd timer
(copy `systemd/yapbet-monitor.*` to `/etc/systemd/system/`, edit `/opt/yapbet` paths, `systemctl enable --now yapbet-monitor.timer`)
or the cron line in `systemd/crontab.example`; also `yapbet-backup.timer` (daily) and `yapbet-drill.timer` (weekly; the drill needs the
identity, so run it by hand from your machine instead, see RUNBOOK 4). Checks for this budget: `host_memory` (host MemAvailable
below 120 MiB warn, 60 MiB crit), `disk_free`, per-container memory vs limit (90 %), `oom`, `wal`, `containers`, `api_ready`,
`worker_heartbeat`, `job_backlog`, `invariant`, `backup_fresh`, `offsite`, `audit_head`. Alerts: `MONITOR_NOTIFIER` (e-mail/webhook/log), optional `HEARTBEAT_URL`.
Quick look: `docker stats --no-stream`.

## 8. Operator, grant policy and the first issuance (after provision, in this order)

`init-mode` created the singleton accounts and the 10 000 YAP cap; **no currency exists yet**. Production issuance is done by an
OPERATOR through the staff API/UI with step-up (a fresh passkey authentication); the admin CLI `issue-internal-currency` **refuses
`YAPBET_ENVIRONMENT=production`** (it exists for development and tests only).

1. First operator (account and passkey enrolment ticket): `compose --profile ops run --rm migrate yapbet-admin create-staff --email you@... --display-name "..." --role OPERATOR`
   prints the user id; `... yapbet-admin staff-passkey-enrolment --operator <id> --staff-user <id>` issues the one-time enrolment; open
   it in the browser on the production origin and register your passkey (a staff account has no password and no member balance).
2. **Mandatory first-start step:** publish the welcome-grant policy once (default 100 YAP per new member, 20 per day, 20 per inviter): `compose --profile ops run --rm migrate yapbet-admin publish-grant-policy --operator <id>`.
   Without it grants are paused.
3. First issuance into the **grant budget**, as the signed-in operator after a step-up, from the staff screen or by API:
   `POST /api/v1/staff/wallet/grant-budget/issuance` with CSRF token and `Idempotency-Key`, body
   `{"amount":"2000000000","confirm_amount":"2000000000","reason":"alpha welcome grants, first tranche (20 members x 100 YAP)"}`
   (`confirm_amount` must equal `amount`, else `400 VALIDATION_FAILED`; amounts are in yip: 1 YAP = 1 000 000 yip; the reason is audited,
   20-2000 characters; at most 10 issuances per day; over the cap: `409 ISSUANCE_CAP_EXCEEDED`). Check `GET /api/v1/staff/wallet/economy`
   (issued total, remaining cap, grant budget). Issue in tranches: the cap is immutable.
   Only members who join through an invitation receive the welcome grant, so you also need a first community and invitations.

## 9. Smoke test (before inviting anyone)

* `compose ps` all healthy; `./monitor/monitor.sh` no CRIT (expect WARN `offsite`/`drill_fresh` until section 6 and a drill are done).
* `curl -s https://HOST/api/v1/capabilities` shows `"mode":"STANDALONE"`; `https://HOST/readyz` is 404 (not proxied); the web app loads.
* Sign up with your own e-mail: the code arrives by the relay. Create a community, invite yourself from a second address, join: the 100 YAP welcome grant appears.
* `./backup/backup.sh` (off-host push OK), then `./backup/restore-drill.sh --identity <escrow> --latest` on your machine or here: `DRILL PASSED`.
* `docker stats --no-stream`: the three containers each below their limit with margin; `free -m` shows the host still has headroom.

## 10. Not part of this alpha

The 24 h soak with the co-hosting neighbour is an **owner-approved deferral, not a pass**. No point-in-time recovery (RPO up to 24 h),
no gateway, no YapChain, no public-internet scale claims.
