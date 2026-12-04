# YapBet — laptop handover (2026-12-04)

For continuing YapBet development on another machine. Status at handover (refreshed 2026-12-04 evening):
**`v0.1.0-alpha.1` is published** (annotated tag on `1d06b52`, unchanged; the GitHub Release page still has to be created by the
owner, the automation token lacks the permission) — see the [release notes](releases/v0.1.0-alpha.1.md). `main` carries one
documentation follow-up after the tag (valid Caddy example and Docker snap notes in `deploy/ALPHA-CHECKLIST.md`).
A **private technical deployment** of the tagged release to the alpha VPS is being run separately (owner-only access, private
Mailpit, encrypted backups copied to the owner's laptop, local monitoring). **No participant is admitted, no YAP is issued, welcome
grants stay paused.** Publication, deployment and admission are separate owner approvals.

## 1. Get the code

```sh
git clone git@github.com:MarvinParanoid/YapBet.git && cd YapBet   # push works over SSH only
```

`main` on GitHub holds everything that is published. **Local-only branches** (research, experiments, the alpha stream
branches) are not published by owner rule; they are carried in a git bundle produced at handover:

```sh
# on the old machine (already done at handover): ~/Projects/YapBet-handover/yapbet-local-branches.bundle
git bundle verify yapbet-local-branches.bundle
git fetch yapbet-local-branches.bundle 'refs/heads/*:refs/remotes/local/*'   # then: git branch -r | grep local/
```

Evidence that is not in git (benchmarks, screenshots, integration logs, the deployment plan and helper scripts) is in
`~/Projects/YapBet-evidence/` on the old machine and, without any generated test secrets, in the handover archive
`yapbet-evidence-2026-12-04.tar.gz` next to the bundle; `SHA256SUMS` in the handover directory covers both files.
The VPS deployment log (`deploy-2026-12-04/`) belongs to the deployment run and is archived by it when it finishes.

**Never in git, the bundle or the archive:** credentials, private keys, the backup decryption key, server secrets. They live in
`~/escrow/` (mode 0700) on the old machine and are moved by the owner through a password manager / offline copy, not by copying
the handover directory.

Local-only branches worth knowing: `docs/alpha-launch-prep` (participant-admission review documents: rules and privacy notice
EN/RU drafts, admission decision sheet, deploy-today checklist; **kept on this branch until the owner's review**),
`research/*` and `experiment/*` (alpha research, migration PoC, benchmark), `alpha/*` (stream branches, merged), `demo/public-pages`,
`promo/teaser-yapchain-first`, `research/m0.2-market-economics`.

## 2. Toolchain (pinned; same as CI)

| Tool | Version |
|---|---|
| Python | 3.14 |
| uv | 0.13.7 (`python3 -m pip install "uv==0.13.7"`) |
| Node.js | 26.13.1 |
| Docker + Compose | any current version |
| PostgreSQL (tests) | image `postgres:18.1@sha256:1090bc3a8ccfb0b55f78a494d76f8d603434f7e4553543d6e807bc7bd6bbd17f` |
| YapChain (localnet tests only) | pin `093927a40d64a2b3f3a22d7591e495cd203cdcec`; images `yapbet-pin/yapchain:093927a`, `yapbet-pin/yapchain-cometbft:093927a`, built by `gateway/localnet/yapchain_localnet.py build` (~20 min); **never** build or tag `yapchain:local` |

## 3. Everyday commands

```sh
# backend (needs a PostgreSQL 18.1 container; use a fresh one per full run — roles are cluster-wide)
docker run -d --name yb-pg -e POSTGRES_PASSWORD=dev -p 127.0.0.1:55432:5432 postgres:18.1@sha256:1090bc3a8ccfb0b55f78a494d76f8d603434f7e4553543d6e807bc7bd6bbd17f
cd backend && uv sync --locked
export YAPBET_TEST_PG_URL=postgresql://postgres:dev@127.0.0.1:55432/postgres
uv run ruff check src tests migrations && uv run ruff format --check src tests migrations && uv run mypy && uv run lint-imports
for n in 05 06 07 08 09 10 11 12 13; do python3 migrations/tools/gen_00${n}_from_ddl.py --check; done
uv run pytest -q                      # ~2 134 tests, 20–30 min, serial by design

# gateway (fake chain; separate PostgreSQL cluster)
cd gateway && uv sync --locked && uv run pytest -q -m "not localnet"

# web
cd web && npm ci && npm run check && npx playwright test && npm run e2e:launch

# spec and docs
bash docs/spec/tools/validate_ddl.sh && bash docs/spec/tools/validate_openapi.sh && python3 tools/check_links.py
```

Real-localnet regression: see `.github/workflows/ci.yml` job "Real YapChain localnet (C2)" for the exact sequence.

## 4. Where things are

| What | Path |
|---|---|
| Decisions (D1–D126 + final alpha decisions) | `docs/product/decision-register.md` |
| Standalone contract (mode, issuance, `/capabilities`) | `docs/spec/standalone-contract.md` |
| M1.9 contracts (D86, exclusions, boards, DR-01) | `docs/spec/m1.9-integration-contracts.md` |
| Deployment (Compose, backup/restore, monitor, runbook, checklist) | `deploy/`, `deploy/RUNBOOK.md`, `deploy/ALPHA-CHECKLIST.md` |
| Frontend | `web/` (dark only; API client generated from `docs/spec/openapi/yapbet-api.yaml`) |
| Public demo (unchanged, do not modify) | `demo/`, GitHub Pages |
| Alpha scope, roadmap, migration design, benchmarks | `docs/research/` |

## 5. Rules that still apply

- Commit and push only with the owner's authorization; never force-push; publish only `main`.
- Conventional Commits; never commit secrets (test keys are generated at test time).
- Never modify YapChain or change the pin without separate approval.
- Financial correctness, authorization, privacy, security and data durability are never relaxed; automated keyword
  screening is best-effort only.

## 6. What is next

See the release notes §"Remaining work": owner actions for deployment and admission, the deferred items (24 h soak, D124
migration demonstration, YapChain-backed beta work), and the recommended small follow-ups.

**Deferred participant-admission requirements** (owner decision 2026-12-04; recorded on `docs/alpha-launch-prep` in
`docs/product/alpha-admission-decisions.md`): external SMTP relay, off-host backups in Backblaze B2 with Object Lock (protection proven
on the real bucket, not inferred from versioning), Telegram alert channel. Each blocks admission. The prepared configuration and owner
instructions are in the evidence archive (`deploy-prep-2026-12-04/`). Switching is a configuration change of the running install.

CI note: the serial backend job took 60 of its 75-minute budget on 2026-12-04; parallelise it or raise the budget before the next
substantial change.
