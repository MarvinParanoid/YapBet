# deploy/: YapBet closed alpha, STANDALONE, single VPS

Preparation-phase deliverable of Stream D (alpha). Nothing here has been run on a real VPS; everything was validated against
disposable containers. Operating instructions: [RUNBOOK.md](RUNBOOK.md). Soak plan:
[../docs/research/standalone-soak-plan.md](../docs/research/standalone-soak-plan.md).

| Path | Purpose |
|---|---|
| `compose.yaml`, `env.example`, `profiles/` | postgres 18.1 (digest), api, worker, caddy, one-shot migrate; limits 416+160+112+80 = 768 MiB, 1024 profile; `YAPBET_DEPLOYMENT_MODE` required |
| `Dockerfile` | application image from the lockfile, no dev group, pinned base digest, non-root uid 10001 |
| `caddy/`, `web/` | TLS (ACME), headers, proxy of `/api/*`, static SPA directory (placeholder), rotated access log |
| `secrets.example/`, `scripts/init-secrets.sh` | secrets as files (real ones in git-ignored `secrets/`) |
| `scripts/` | `preflight.sh`, `provision.sh` (first install), shared `lib.sh`, container health probes |
| `backup/` | `backup.sh` (age-encrypted pg_dump + roles, retention), `offsite.sh` (target abstraction), `restore-drill.sh` |
| `monitor/`, `systemd/` | `monitor.sh` (16 checks), pluggable notifiers, timers/cron |
| `soak/` | co-hosting interference container for the 24 h soak |
| `tests/` | `test-compose-config.sh`, `test-restore-drill.sh`, `test-monitor.sh` (disposable stacks, evidence outside the repo) |

Not here: gateway, YapChain node, chain keys (D120). BACKED mode adds them later in a separate override. Waiting for Stream B:
the mode record (`yapbet-migrate init-mode`), the app-side assertion of `YAPBET_DEPLOYMENT_MODE`, `/readyz` mode field.
Open owner decisions: D38 e-mail provider (the worker has only the `log` sink; `YAPBET_OUTBOX_SINK=log` sends nothing), D39 hosting
and region, off-site backup storage (OPS-D3), alert channel (OPS-D4), whether the weekly drill identity may live on the host.
