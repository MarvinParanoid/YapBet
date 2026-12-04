# Standalone alpha at 512 MiB / 1 pinned vCPU: measured benchmark

Date 2026-12-04, application revision = main `8af4126` merged into `alpha/deploy-512`, image built from that tree
(`yapbet-app`, 252.5 MB). Harness: `deploy/bench/` (adapted from `experiment/standalone-benchmark`). Raw evidence:
`~/Projects/YapBet-evidence/alpha-512/measured-8af4126/` (`samples.csv` at 0.5 Hz, per-phase loadgen JSON with 1 Hz probes and
5 s monitor rows, `summary.json`, `final.json`, `analysis.md`, logs); deploy test evidence in `.../alpha-512/tests2/`.

> **Scope.** One 44-minute run on a 16-core development host (AMD Ryzen 7 9700X, load average 0.7 at start), not on the real VPS.
> The 1 vCPU is emulated by pinning all containers and the neighbour to one host core; the memory limits are cgroup limits with
> no swap. Cache behaviour, disk speed and the kernel of the real VPS differ. The **24 h soak is an owner-approved deferral, not a
> pass**; nothing here is a statement about week-long behaviour.

## Setup

* Real stack from `deploy/compose.yaml` at the lean limits: postgres 18.1 288 MiB, api 128 MiB, worker 96 MiB (sum 512), no Caddy.
* Initialised through `provision.sh` (`bootstrap --mode STANDALONE`, `upgrade`, `init-mode STANDALONE --issuance-cap 10000000000`,
  `register-log-key`, `bootstrap-ledger`); then, **non-production only** (`YAPBET_ENVIRONMENT=development`, file e-mail sink, test
  clock, rate limits x1000): first operator, `publish-grant-policy`, and CLI issuance of 4 000 YAP into the grant budget.
  (Production issues through the staff API with step-up; the CLI refuses production.)
* Workload: 16 participants in 2 communities, real sign-up by e-mail code, invitations, joins (16 welcome grants of 100 YAP),
  then weighted actions (feeds, reads, stakes, forecasts, comments, market creation and resolution, challenges, inbox, wallet).
  Phases: idle 2 min, baseline 15 min (think 4 s), **burst 5 min (think 0.4 s, 16 users, about 59 req/s)**, recovery 8 min,
  chaos 8 min (crash-kill of api, worker, postgres under load), drain, verification, backup and restore drill.
  A database test clock runs 720x so deadlines and the 48 h dispute window pass in seconds and the worker settles.
* Neighbour: a container holding 400 MiB resident (limit 440) with CPU bursts (30 s every about 90 s) on the **same core**.
* Monitor: `monitor.sh` run every 5 minutes like the timer.

## Results

| container | limit | idle mean | peak memory.current | peak anonymous | CPU baseline | CPU burst | OOM kills |
|---|---|---|---|---|---|---|---|
| postgres | 288 MiB | 94 | 288 (page cache fills to the limit and is reclaimed) | 157 | 3 % | 22 % | 0 |
| api | 128 MiB | 74 | 94 | 89 | 4 % | 24 % | 0 |
| worker | 96 MiB | 37 | 78 | 73 | 2 % | 2 % | 0 |

App total: idle 204 MiB, maximum memory.current 430 MiB of 512; anonymous (non-reclaimable) peak about 320 MiB.

| phase | requests | rps | errors | p50 ms | p95 ms | p99 ms |
|---|---|---|---|---|---|---|
| baseline (15 min) | 5 941 | 6.6 | 1 (0.02 %) | 8.8 | 37.8 | 63.4 |
| burst (5 min) | 17 574 | 58.6 | 0 | 12.1 | 90.8 | 193.4 |
| recovery (8 min) | 3 267 | 6.8 | 0 | 11.2 | 38.0 | 59.0 |
| chaos (8 min) | 4 194 | 8.7 | 32 (0.76 %) | 10.3 | 39.7 | 72.6 |

Errors count transport failures and unexpected statuses; business refusals (market closed, other side, insufficient balance,
not eligible: 2 400 of them, by design of the random workload) are separate. The 32 chaos errors are 30 refused connections
while the api or postgres was restarting and 2 `500 INTERNAL_ERROR`; the single baseline error is one invalid login token.
Write p95 in the burst was 214 ms, read p95 145 ms.

* **Worker backlog:** the oldest overdue item never exceeded about 5 real seconds (3 848 simulated); nothing stuck at the end.
* **Settlement correctness:** 437 markets settled, 116 challenges settled (96 expired, 71 declined); 553 settlement rows =
  exactly one per settled item, none for unsettled items, no duplicates, no negative balances, escrow empty after settlement,
  ledger balances sum to 0 and equal the issued 4 000 YAP (members 1 600, grant budget 2 400). `yapbet-admin invariant-check --full`
  passed after the run (1.9 s). 0 ERROR log lines in api and worker, 0 dead outbox messages.
* **Restart recovery (SIGKILL of the main process, restart policy):** api healthy again in 6.3 s, worker 7.3 s, postgres
  6.3 s (crash recovery; api ready again at the same time). Each restart count 1; no data loss, invariants clean afterwards.
  Note: a plain `docker kill` counts as a manual stop and is NOT restarted by `unless-stopped`; crashes and OOM kills are.
* **Database and disk:** database 13.9 to 50.6 MiB for 437 markets, 283 challenges, 1 515 predictions, 2 613 postings (about
  50 KB per settled item with its receipts, notifications, idempotency records and signed log); pg_wal 16 to 48 MiB; data
  directory 122 MiB at the end; retained container logs 13 MiB in total; max 10 database connections of 20.
* **Backup and restore:** backup 1.2 s, set 5.9 MB; restore drill 11.7 s end to end, all steps green (checksums, decrypt,
  restore, schema check, mode record, invariant check, audit chain, parity, API smoke).
* **Monitor:** 8 passes, 3.1 s each. Non-OK checks seen: `memory` WARN (postgres page cache near its limit), `clock`, and the
  expected `backup_fresh`/`offsite`/`drill_fresh` before the first backup.
* Readiness probes: 2 172 at 1 Hz, 3 not 200 (the restarts), max 811 ms.

## Verdict for the existing VPS (1 vCPU, 1 GiB total, about 500-600 MiB available, 15 GB disk)

**512 MiB is sufficient for a 10-20 person alpha in this test.** Real memory need is about 320 MiB anonymous at peak, the rest is
reclaimable page cache, with no OOM kill, no swap, and latency far below any interactive threshold even at 59 req/s on a core
shared with a bursting neighbour. CPU use stayed below 30 % of the core per service. **The margin on the host is the risk, not the
application:** if the VPS really has only 500-600 MiB free, the 512 MiB budget uses almost all of it, and kernel page cache for
the database competes with the neighbours; the `host_memory` monitor check (warn below 120 MiB available) is the early signal.
If the host is found to have less than about 450 MiB free in practice, the first reduction is not to shrink the containers
(api 74-94 MiB and worker 37-78 MiB are close to what they need) but to move or stop the neighbour; the smallest useful upgrade is
the next RAM step of the VPS (2 GiB), after which the 768 MiB profile (`profiles/mem-768.env`) applies. Disk: about 2-3 GB for
the images, WAL, logs and a week of backups, plus roughly 50 KB per settled item, far below 15 GB.

Not covered: 24 h soak (deferred by the owner), real TLS/proxy hop, real SMTP relay latency, real disk and kernel, more than 16
active participants, and long-term table growth (autovacuum and index bloat over weeks).
