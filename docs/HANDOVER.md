# YapBet — handover (end-of-day freeze, 2026-12-04)

For continuing YapBet later, from GitHub. Development is **frozen** at this point: no feature, research or infrastructure work is
in progress, every worktree is clean and nothing is running. **Every branch is on GitHub** (owner instruction at the freeze: push
all valuable non-sensitive branches, including WIP and research); outgoing history was scanned for secrets and personal data first.

## 1. Status

- **`v0.1.0-alpha.1` is published**: annotated tag object `511443f` on `1d06b5230fb476d4815974c78b49e0b0a4b59136`, unchanged since
  publication. Release notes: [releases/v0.1.0-alpha.1.md](releases/v0.1.0-alpha.1.md). **No GitHub Release page exists** (the
  automation token lacks the permission; owner action).
- **`main`** = the commit that adds this file, on top of `80aa8a5`: the tag plus valid Caddy example and Docker snap notes
  (`6e23aec`), the earlier handover refresh (`064227e`), a test-only fix for a flaky identity test (`80aa8a5`, CI green) and this
  file (documentation only).
- **A private technical deployment** of the tag runs on the alpha VPS (section 7). **No participant is admitted, no YAP is issued,
  welcome grants stay paused.** Admission is a separate owner decision with open prerequisites (section 6).

## 2. Get the code

```sh
git clone git@github.com:MarvinParanoid/YapBet.git && cd YapBet          # push works over SSH only
git branch -r                                                            # all branches below are on origin
```

A git bundle of the same refs is kept as a backup in the handover directory (`~/Projects/YapBet-handover/` on the old machine).

### Branches (all on GitHub; only `main` is the product line, the rest are review, research and history)

| Branch | Tip | What |
|---|---|---|
| `main` | this commit, on `80aa8a5` | product line + this file |
| `docs/alpha-launch-prep` | `402af08` | participant-admission review documents (rules and privacy notice EN/RU drafts, admission decision sheet, deploy-today checklist, deferred requirements, outstanding admission work). **Drafts for owner review; do not merge without approval.** |
| `alpha/a`, `alpha/b`, `alpha/c`, `alpha/d` | `f30b682`, `faa5ce1`, `46a22cc`, `591cf27` | alpha stream branches, already integrated into `main` |
| `research/alpha-rescope`, `research/alpha-scope`, `research/alpha-roadmap`, `research/standalone-arch`, `research/overnight-2026-12-04` | `c41603f`, `f679249`, `86cb401`, `99ca39c`, `e43138a` | alpha research and the consolidated overnight report |
| `experiment/standalone-migration`, `experiment/standalone-benchmark` | `64922f9`, `72e7643` | migration PoC (feasibility only), benchmark harness |
| `research/m0.2-market-economics` | `609031f` | M0.2 economics (accepted; already merged into `main`; do not modify) |
| `demo/public-pages` | `ad1aa41` | source of the public GitHub Pages demo (do not modify) |
| `promo/teaser-yapchain-first` | `0a0fab5` | teaser (accepted; already contained in `main`) |

Each branch had its own worktree under `~/Projects/YapBet-*` on the old machine; recreate worktrees as needed with `git worktree add`.

## 3. Toolchain (pinned; same as CI)

| Tool | Version |
|---|---|
| Python | 3.14 |
| uv | 0.13.7 (`python3 -m pip install "uv==0.13.7"`) |
| Node.js | 26.13.1 |
| Docker + Compose | any current version |
| PostgreSQL (tests) | image `postgres:18.1@sha256:1090bc3a8ccfb0b55f78a494d76f8d603434f7e4553543d6e807bc7bd6bbd17f` |
| YapChain (localnet tests only) | pin `093927a40d64a2b3f3a22d7591e495cd203cdcec`; images `yapbet-pin/yapchain:093927a`, `yapbet-pin/yapchain-cometbft:093927a`, built by `gateway/localnet/yapchain_localnet.py build` (~20 min); **never** build or tag `yapchain:local` |
| Deployment from the laptop | `ssh` alias `tw-vps` (root) in `~/.ssh/config`, `age` (backup decryption), `gh` (CI) |

No configuration file is needed for development; test keys are generated at test time. The deployment's configuration and secrets
live on the VPS and, encrypted, in the owner's escrow (section 8).

## 4. Build, test and run

```sh
# backend (needs a PostgreSQL 18.1 container; use a fresh one per full run — roles are cluster-wide)
eval "$(backend/scripts/pg-test.sh)"     # throwaway loopback container, exports YAPBET_TEST_PG_URL; stop: backend/scripts/pg-test.sh stop
cd backend && uv sync --locked
uv run ruff check src tests migrations && uv run ruff format --check src tests migrations && uv run mypy && uv run lint-imports
for n in 05 06 07 08 09 10 11 12 13; do python3 migrations/tools/gen_00${n}_from_ddl.py --check; done
uv run pytest -q                      # ~2 134 tests, 20–35 min, serial by design

# gateway (fake chain; separate PostgreSQL cluster)
cd gateway && uv sync --locked && uv run pytest -q -m "not localnet"

# web
cd web && npm ci && npm run check && npx playwright test && npm run e2e:launch

# spec and docs
bash docs/spec/tools/validate_ddl.sh && bash docs/spec/tools/validate_openapi.sh && python3 tools/check_links.py

# economics outputs (ignored, regenerable): research/economics on research/m0.2-market-economics
python3 -m yapbet_sim.experiments          # ~6 min -> results/, out/raw/
```

Local stack and deployment: `deploy/RUNBOOK.md` (Compose, provision, init-mode, backup/restore drill, monitor) and
`deploy/ALPHA-CHECKLIST.md`. Real-localnet regression: `.github/workflows/ci.yml`, job "Real YapChain localnet (C2)".

## 5. CI

| Commit | Run | Result |
|---|---|---|
| `80aa8a5` | https://github.com/MarvinParanoid/YapBet/actions/runs/47408325711 | **12/12 green** (backend 35 min of its 75-min budget) |
| `6e23aec` | https://github.com/MarvinParanoid/YapBet/actions/runs/47365335876 | 11/12, backend failed on the flaky test fixed in `80aa8a5` (superseded) |
| `1d06b52` (tag) | https://github.com/MarvinParanoid/YapBet/actions/runs/47352622962 | 12/12 green |

The run for this handover commit (documentation only) was started at the freeze and **not awaited**; check it first when resuming
(`gh run list --branch main --limit 3`). Research and review branches are not built by CI.

## 6. Open items

**Known defects** (found on the private deployment; not fixed, development frozen):
- `/staff` starts a passkey step-up before a passkey exists; repeated visits hit the 5-per-hour-per-session limit (429).
- Staff passkey registration must be completed within 5 minutes of signing in.
- Report filter `IN_REVIEW` returns 400: the UI and OpenAPI offer it, the backend rejects it (per D113).

**Blockers before participant admission** (recorded on `docs/alpha-launch-prep` `402af08`, `docs/product/alpha-admission-decisions.md`
and `alpha-deploy-today.md`; each blocks admission):
- external SMTP relay, off-host backups in Backblaze B2 with Object Lock (protection proven on the real bucket, not inferred from
  versioning), Telegram alert channel — configuration and owner instructions prepared in the evidence archive
  (`deploy-prep-2026-12-04/OWNER-CREDENTIALS.md`, `ops/`); switching is a configuration change of the running install;
- auditable forfeiture of a remaining balance before erasure;
- 14-day retention of proxy logs;
- final review of the participant rules and privacy notice;
- the remaining mandatory decisions M1–M13 of the admission decision sheet;
- first issuance, unpausing the grant policy, removing site-wide basic auth (and with it the 401→403 rewrite).

**Deferred decisions and work** (release notes §"Remaining work"): 24 h soak, D124 migration demonstration on a real Standalone
localnet, YapChain-backed beta work. CI: the serial backend job varies between 35 and 60 minutes of its 75-minute budget;
parallelise or raise it before the next substantial change.

## 7. Deployment (private technical deployment, 2026-12-04)

- **Live** on the alpha VPS (ssh alias `tw-vps`). Site address, operator account and host details are deliberately not in this
  public repository: see `DEPLOYMENT-RECORD.md` in the deployment evidence archive. Whole site behind owner-only Caddy basic auth
  (password in `~/escrow/yapbet-site-access.txt`).
- **Release:** tag `v0.1.0-alpha.1` (`1d06b52`) in `/root/yapbet`; image `yapbet-app:v0.1.0-alpha.1`; host override
  `/root/yapbet/deploy/compose.host.yaml` (private Mailpit; `no-new-privileges` cleared because of the snap Docker AppArmor profile).
- **Mail:** private Mailpit only; view with `ssh -L 8025:127.0.0.1:8025 tw-vps`, then http://localhost:8025.
- **Operator:** one OPERATOR staff account; passkey enrolled 2026-12-04 20:00Z and stored in the owner's Google Password Manager
  (no password login exists; losing the passkey means re-enrolment via `yapbet-admin staff-passkey-enrolment` on the VPS); login,
  logout and passkey step-up verified.
- **Economy:** STANDALONE, immutable cap 10,000 YAP; no issuance, grant policy v1 published paused, no invitations, no participants.
- **Ops:** `/etc/cron.d/yapbet` runs the monitor and hostwatch every 5 min (alerts to `/var/lib/yapbet-ops/alerts.log`). Daily
  encrypted backup at 03:10, 35 days kept, to the owner's age recipient (`~/escrow/yapbet-backup.age.recipient`); restoring
  needs `~/escrow/yapbet-backup.age.identity`. Restore drill passed on the laptop.
- **Deviations** (`DEPLOYMENT-RECORD.md`): Caddy rewrites the app's 401 to 403 (basic auth plus the app's 401 made browsers drop
  the site password; remove together with basic auth at admission). Oldometr/Memonator stopped with data kept, its backup cron
  paused (`#YAPBET-PAUSED`).
- **Open watch item:** sustained low-grade swap paging on the host; no OOM, latency fine, upgrade trigger not fired (step 21).
- **Rollback:** `DEPLOYMENT-RECORD.md` §Rollback (compose `stop`, never `down -v`; restore the Caddyfile backup; re-enable Oldometr).
- **Evidence:** `yapbet-deployment-evidence-2026-12-04.tar.gz` in the handover directory.

## 8. Evidence, artifacts and protected files

Handover directory `~/Projects/YapBet-handover/` (verify with `sha256sum -c SHA256SUMS`):

| File | Content |
|---|---|
| `yapbet-local-branches.bundle` | all local branches + the tag |
| `yapbet-evidence-2026-12-04.tar.gz` | `~/Projects/YapBet-evidence` without the deployment log and without generated test secrets: benchmarks, screenshots, integration and regression logs, deployment plan, owner credential instructions, ops helper scripts |
| `yapbet-deployment-evidence-2026-12-04.tar.gz` | deployment log `deploy-2026-12-04/` (steps 01–21, `DEPLOYMENT-RECORD.md`; hashes and codes redacted) |
| `yapbet-artifacts-2026-12-04.tar.gz` | non-reproducible files outside git: teaser originals, teaser review zip, local run logs |
| `vps-backups/`, `vps-audit-heads/` | encrypted backup set `yapbet-20261204T153858Z` (restore drill passed), signed audit head |

**Never in git, the bundle or the archives.** Transfer separately via password manager plus one offline copy; do not regenerate:

| Protected file (old machine) | What |
|---|---|
| `~/.ssh/github` (+ `.pub`) | GitHub push key (`Host github.com` in `~/.ssh/config`) |
| `~/.ssh/tw-vps` (+ `.pub`), `~/.ssh/config` | VPS access (`Host tw-vps`) |
| GitHub CLI login | token in the desktop keyring (`gh auth login` again on a new machine; the token cannot create Releases) |
| `~/escrow/yapbet-backup.age.identity` | backup decryption key (never on the VPS) |
| `~/escrow/yapbet-secrets-escrow.tar.age` | server secrets, `.env`, host override, Mailpit certs (encrypted to the backup key) |
| `~/escrow/yapbet-site-access.txt` | site basic-auth password |
| `~/escrow/yapbet-credentials.env` | template for the deferred SMTP/B2/Telegram credentials (empty) |
| the operator passkey | in Google Password Manager, synced with the owner's Google account (already off the machine; recovery = re-enrolment, see section 7) |
| server-side secrets | on the VPS under `/root/yapbet/deploy/secrets/` and `.env` (copy in `yapbet-secrets-escrow.tar.age`) |

`~/escrow/yapbet-backup.age.recipient` and `yapbet-log-signing.pub` are public; `yapbet-operator-enrolment.json` holds only a
consumed code.

## 9. Where things are in the repository

| What | Path |
|---|---|
| Decisions (D1–D126 + final alpha decisions) | `docs/product/decision-register.md` |
| Standalone contract (mode, issuance, `/capabilities`) | `docs/spec/standalone-contract.md` |
| M1.9 contracts (D86, exclusions, boards, DR-01) | `docs/spec/m1.9-integration-contracts.md` |
| Deployment (Compose, backup/restore, monitor, runbook, checklist) | `deploy/`, `deploy/RUNBOOK.md`, `deploy/ALPHA-CHECKLIST.md` |
| Frontend | `web/` (dark only; API client generated from `docs/spec/openapi/yapbet-api.yaml`) |
| Public demo (unchanged, do not modify) | `demo/`, GitHub Pages |
| Alpha scope, roadmap, migration design, benchmarks | `docs/research/` |

## 10. Rules that still apply

- Commit and push only with the owner's authorization; never force-push; publish only `main`; never move published tags.
- Conventional Commits; never commit secrets.
- Never modify YapChain or change the pin without separate approval.
- Financial correctness, authorization, privacy, security and data durability are never relaxed; automated keyword
  screening is best-effort only.

## 11. First step when resuming

Restore the protected files (section 8), clone (section 2), check the CI run of this commit
(`gh run list --branch main --limit 3`), confirm the tag still points to `1d06b52`, and confirm the deployment is healthy
(`ssh tw-vps 'tail -n 20 /var/lib/yapbet-ops/alerts.log'`). Then continue with the owner review of `docs/alpha-launch-prep`.
