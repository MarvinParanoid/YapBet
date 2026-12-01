# Deployment and Operations

Status: **PROPOSED (M0.3)**. All YapBet figures are **estimates** from stated assumptions, not measurements.
YapChain figures marked [M] are measurements from the YapChain M2.8.2/M2.8.4c reports. Nothing here claims the
complete ecosystem fits a small VPS; that needs measurement (M0.4/M1).

## 1. Topology

```mermaid
flowchart TB
  subgraph VPS["Single VPS (alpha and small public)"]
    C[Caddy: TLS, static SPA, rate limits]
    A[app-api (2 workers)]
    W[app-worker: jobs, deadlines, digests, outbox, reconciliation]
    P[(PostgreSQL)]
    G[chain-gateway (S1+), separate OS user]
    N[YapChain full node (S1+), non-validator]
  end
  B[(Off-site encrypted backups)]
  E[Email provider]
  C-->A-->P
  W-->P
  W-->G-->N
  W-->E
  P-. WAL + base backups .->B
```

- **S0 (prototype, closed alpha):** Caddy, app-api, app-worker, PostgreSQL. No chain.
- **S1+:** add the chain gateway and a YapChain **full node** (not a validator; validators are YapChain operators'
  concern). A second, independently operated node endpoint is configured for cross-checks.
- Process supervision with systemd or Docker Compose; one host. No Kubernetes, no broker.

## 2. Environments

| Environment | Composition | Notes |
|---|---|---|
| Local development | Docker Compose: PostgreSQL, app (api + worker), Vite dev server; optional YapChain localnet via YapChain's existing `scripts/ops/yapnode.py` (read-only use of YapChain) | seed data, fake email sink |
| Closed alpha (S0) | 1 VPS (2 vCPU, 2–4 GB RAM, 40–80 GB SSD) | points only |
| Small public deployment (S1–S3) | same VPS class + full node | add monitoring and tested restores before YAP (S2) |

## 3. Load assumptions

Registered users ≠ concurrent users ≠ active markets. Assumptions (to be replaced by alpha data):
weekly-active share 30 %; 4 predictions per active user per week; average community size 8; 2 new markets per
community per week; peak concurrency 3 % of registered users; 1 request per 10 s per concurrent user.

| Registered users | Communities | Weekly active | Peak concurrent | Peak req/s | Predictions/year | Markets/year | Open markets at a time |
|---|---|---|---|---|---|---|---|
| 100 | ~12 | 30 | 3 | < 1 | ~6 000 | ~1 250 | ~25 |
| 1 000 | ~125 | 300 | 30 | ~3 | ~62 000 | ~13 000 | ~250 |
| 10 000 | ~1 250 | 3 000 | 300 | ~30 | ~620 000 | ~130 000 | ~2 500 |

## 4. Resource estimates

Row-size assumptions: per prediction ≈ 2.5 KB including revision, two ledger entries, log entry, receipt and
indexes; per market ≈ 5 KB including rules, commitments and settlement. Evidence files capped (proposal 2 MB each,
images/PDF only).

| | 100 users | 1 000 users | 10 000 users |
|---|---|---|---|
| CPU | < 5 % of 1 vCPU | < 10 % of 2 vCPU | ~ 20–40 % of 2 vCPU at peak (estimate) |
| RAM (YapBet: PostgreSQL ~0.5 GB, api 2×~100 MB, worker ~100 MB, Caddy ~30 MB) | ~0.8 GB | ~1 GB | ~1.5 GB (larger PG cache) |
| DB growth/year (rows) | ~25 MB | ~250 MB | ~2.5 GB |
| Evidence files/year (5 % of markets with 1 MB) | ~60 MB | ~650 MB | ~6.5 GB |
| WAL archive + base backups (30-day retention) | < 1 GB | ~2 GB | ~10–20 GB off-site |
| Chain tx/year under H1 (anchors 365 + deposits/withdrawals: 10 % of users × 4) | ~400 | ~760 | ~4 400 |
| Full node growth/year (idle ≈ 0.45 GB [M] + ~1.6 KB per tx [M]) | ~0.45 GB | ~0.45 GB | ~0.46 GB |
| Full node RAM (CometBFT 57–108 MiB + yapd 8–10 MiB RSS [M], plus page cache) | ~0.2–0.3 GB | same | same |

Under I1/I4 chain volume would instead scale with predictions (~1 tx per stake + ~0.7 per payout/refund): about
1 million tx/year at 10 000 users — still small for a node's storage (≈ 1.6 GB/year [M per-tx figure]) but large
for one operator outbox with sequential nonces.

**Ecosystem on one small VPS.** YapChain's own measurements show a 4-validator + full-node test deployment
peaking at 455 MiB and ~4 % of 2 cores [M], and ~0.45 GB/year per node at the production heartbeat [M]. Adding
YapBet (~1–1.5 GB) and a YapScan instance (unknown) suggests a 4 GB / 80 GB VPS is *plausible* for a test
ecosystem, but this is not measured and validators of a real network should not share a host with applications.

## 5. Backups and recovery

| Item | Method | RPO / RTO target (proposal) |
|---|---|---|
| PostgreSQL | continuous WAL archiving + weekly base backup (pgBackRest or WAL-G), encrypted, off-site | RPO ≤ 5 min (S2+), ≤ 24 h acceptable in S0; RTO ≤ 4 h |
| Evidence files | daily encrypted sync (restic) off-site | 24 h |
| Log-signing key, gateway keystores | encrypted keystore files + offline copies in two places; cold reserve key never on the server | — |
| Configuration | in the repository (without secrets) | — |
| Restore test | monthly: restore to a scratch instance, run invariant checks A1–A5 and hash-chain verification | — |

Recovery procedure after a restore: (1) start in maintenance mode; (2) verify invariants and hash chains; (3) run
chain reconciliation (intents vs `/executed`, reserve balances, deposit cursor re-scan from the last safe height);
(4) re-issue signed heads; (5) reopen. Members' receipts created after the restore point but lost in the restore
are evidence of the gap and must be honoured (incident procedure).

## 6. Monitoring

Health checks (api, worker heartbeat, DB), disk usage and growth, backup freshness, restore-test age, invariant
check results, worker job lag and deadline misses, and from S1: node height lag vs a second node, outbox
queue age per sender, reconciliation mismatches, hot-wallet balance vs cap, certificate expiry. Alerts by email
(and later Telegram). Uptime Kuma or Prometheus node/postgres exporters with a few alert rules; nothing heavier.

## 7. Secrets

| Secret | Holder | Protection |
|---|---|---|
| Session/HMAC server keys | app | file readable only by the app user; rotation plan |
| Log-signing key (Ed25519) | app (S0) → gateway (S1+) | keystore; offline backup |
| Anchor key, hot reserve key | gateway only (separate OS user) | YapChain keystore (Argon2id + XChaCha20-Poly1305); unlocked at start (systemd credential or manual passphrase — owner trade-off between unattended restarts and key exposure) |
| Cold reserve key | offline, never on the server | manual top-ups |
| Email and backup credentials | app / backup job | scoped API keys |

## 8. Operational cost (estimate)

| Item | Monthly |
|---|---|
| VPS 2 vCPU / 4 GB / 80 GB class | ≈ €5–10 |
| Off-site backup storage (≤ 100 GB) | ≈ €1–4 |
| Transactional email (free tier at alpha volumes) | €0–5 |
| Domain | ≈ €1 |
| YAP for anchors and fees | ≈ 0.365 YAP/year for daily anchors + 1.001 YAP once for the anchor account (testnet-2) |
| **Total** | **≈ €8–20** |

Time cost is the real constraint: the design keeps routine operations to backups, updates, reports and alerts.
