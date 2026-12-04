# deploy/: YapBet closed alpha, STANDALONE, single VPS

Preparation-phase deliverable of Stream D (alpha). Nothing here has been run on a real VPS; everything was validated against
disposable containers. Operating instructions: [RUNBOOK.md](RUNBOOK.md). Soak plan:
[../docs/research/standalone-soak-plan.md](../docs/research/standalone-soak-plan.md).

| Path | Purpose |
|---|---|
| `compose.yaml`, `env.example`, `profiles/` | postgres 18.1 (digest), api (127.0.0.1 only), worker, one-shot migrate; **lean default 288+128+96 = 512 MiB** for a VPS with an existing reverse proxy; Caddy optional (`COMPOSE_PROFILES=caddy`); 768/1024 MiB profiles; json-file log rotation |
| `ALPHA-CHECKLIST.md` | the owner's short path: configure, secrets, proxy snippets, SMTP, issuance, backups to S3, monitor timer, smoke test |
| `bench/` | the 512 MiB benchmark harness (real stack, co-hosting neighbour, chaos, backup/restore); results in `docs/research/standalone-alpha-512-benchmark.md` |
| `Dockerfile` | application image from the lockfile, no dev group, pinned base digest, non-root uid 10001 |
| `caddy/`, `web/` | TLS (ACME), headers, proxy of `/api/*`, static SPA directory (placeholder), rotated access log |
| `secrets.example/`, `scripts/init-secrets.sh` | secrets as files (real ones in git-ignored `secrets/`) |
| `scripts/` | `preflight.sh`, `provision.sh` (first install), shared `lib.sh`, container health probes |
| `backup/` | `backup.sh` (age-encrypted pg_dump + roles, retention), `offsite.sh` (rclone/dir/cmd targets, append-only audit heads), `restore-drill.sh` (proof), `restore.sh` (real restore) |
| `monitor/`, `systemd/` | `monitor.sh` (18 checks), pluggable notifiers, timers/cron |
| `soak/` | co-hosting interference container for the 24 h soak |
| `tests/` | `test-compose-config.sh`, `test-restore-drill.sh`, `test-monitor.sh`, `test-offsite-s3.sh` (local MinIO, Object Lock) (disposable stacks, evidence outside the repo) |

Not here: gateway, YapChain node, chain keys (D120). BACKED mode adds them later in a separate override. Wired to the
integrated backend: `provision.sh` runs `yapbet-admin init-mode --mode STANDALONE --issuance-cap` (sealed mode record; the
api/worker assert `YAPBET_DEPLOYMENT_MODE` against it; `/readyz` reports `mode`); production requires the `smtp` outbox sink
(relay + credential files) and `YAPBET_AUDIT_HEAD_DIR` (monitor check `audit_head`, RUNBOOK 7a). The test stacks use an in-stack
SMTP relay (`tests/compose.smtp-sink.yaml`).
Open owner decisions: D38 e-mail provider (any SMTP relay works; none is chosen), D39 hosting
and region, off-site backup storage (OPS-D3), alert channel (OPS-D4), whether the weekly drill identity may live on the host.
