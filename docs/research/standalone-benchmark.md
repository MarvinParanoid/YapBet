# Standalone-like resource benchmark: harness, method and 24-hour soak procedure

> **PRELIMINARY PROXY MEASUREMENTS. NOT PRODUCTION READINESS.** This document describes a harness on the
> experimental branch `experiment/standalone-benchmark` (never merged into `main`). It measures the resource profile of
> the *current* backend (API + worker + PostgreSQL) behind a reverse proxy that also serves the built `demo/` static
> files. The real Standalone mode is not implemented; there is no gateway and no chain in this stack. Results say
> "this proxy workload fit/did not fit this budget on this host"; they do not say that a deployment is ready.

Status: harness written and smoke-tested (seconds-scale run, 40 users). **The measured benchmark has not been run
yet**; §9 is a placeholder for its numbers.

## 1. Question and target profiles

Owner question (2026-12-04): which VPS upgrade is enough for the application, as aggregate profiles of **all application
processes together** (API, worker, PostgreSQL, reverse proxy with static files):

| profile | CPU | memory for the whole stack |
|---|---|---|
| A | 1 vCPU | 1024 MiB |
| B | 1 vCPU | 768 MiB |
| C | 1 vCPU | 512 MiB |

Not optimised for 256/384 MiB. Likely target host (candidate, not a decision): 1 vCPU, 2 GiB RAM, 30 GB disk,
co-hosting existing apps that use about 650-700 MiB and intermittent CPU. Build tools and the load generator are outside
the measured budget.

## 2. Method

### 2.1 Architecture

```
 host (16 cores, shared)                                 docker network (private, nothing published but 127.0.0.1:1808x)
 ┌──────────────────────┐   http   ┌───────────────────── stack container: ONE cgroup ───────────────────────┐
 │ loadgen container    │─────────▶│ Caddy :8080 ── /api,/healthz,/readyz ─▶ yapbet-api :8000 (uvicorn, 1 proc) │
 │ (outside the budget) │  pg:5432 │       └── static demo/ dist (SPA fallback)                                  │
 │ asyncio + aiohttp    │─────────▶│ yapbet-worker (1 proc)        PostgreSQL 18 (checksums, scram)              │
 │ clock pump, monitor  │          │ supervisor.py (PID 1; restarts a dead child after 1 s, relays/counts logs)  │
 └──────────────────────┘          └─────────────────────────────────────────────────────────────────────────────┘
 bench.py (host, stdlib): starts/stops everything, samples the stack cgroup at 1 Hz, injects faults, writes results.
 init container (unlimited, one-shot): initdb, bootstrap, migrate, seed; not measured (like the deployment's `migrate`).
```

### 2.2 How the limits are applied (and why)

All four application processes run in **one container**, so one cgroup carries the whole profile:
`mem_limit = memswap_limit = <profile>` (no swap: memory pressure appears as OOM kills, the worst and most visible
failure) and `cpus = 1.0`. A shared limit is more faithful to the VPS than per-container limits that sum to the profile,
because on a VPS PostgreSQL, the API and the worker compete for one pool of RAM and one core: a limit per process would
hide the competition and make the page cache (which PostgreSQL relies on) count against nobody. The cost: the
supervisor (a stdlib Python process, a few MiB) is inside the cgroup; it replaces Docker's restart policy and is reported
as its own role. Per-process numbers come from `/proc/<pid>/status` (`RssAnon`, `RssFile`, `RssShmem`; PostgreSQL's
shared memory shows up as `RssShmem`), the totals from the cgroup (`memory.current`, `memory.peak`, `memory.stat`).

CPU modes (`--cpu-mode`):

* `pin` (default): the stack is pinned to one dedicated host core (`--app-cpuset`, default `15`) and also has `cpus=1.0`.
  This is what a 1-vCPU VPS really is (no parallelism, runnable processes queue). Saturation shows as CPU near 100 % and
  rising latency; `nr_throttled` stays 0 because the quota cannot be exceeded on one core.
* `quota`: CFS quota 1.0 over `--quota-cpuset` (default 4 cores). Bursts run in parallel and are then throttled
  (`nr_throttled`, `throttled_usec` are meaningful); latency under load differs from a real single core. Use it for the
  throttling counters and as a cross-check.

The load generator container is pinned to other cores (`--load-cpuset`, default `8-11`). On a busy host choose quiet
cores and record the host load; results from a noisy host are not comparable.

### 2.3 Stack configuration

Environment: `YAPBET_ENVIRONMENT=development` (the database clock `yb_now()` is the test clock: `clock_timestamp()` plus
`test_clock.offset`, installed by the seeder from `backend/tests/support/test_clock.sql`; `development` also skips the
test-only endpoints and test job kinds). Consequences to keep in mind: the application runs its **non-production
strict lock-order checking** (`strict_lock_order=not is_production`), which adds some CPU per transaction compared with
`production`, so CPU numbers are conservative (higher than production); production-only secret-file permission checks are
not exercised.

| Item | Value | Why |
|---|---|---|
| API | `yapbet-api`, one uvicorn process, DB pool max 8 (profile C: 6) | one vCPU: more processes only add memory |
| Worker | `yapbet-worker`, one process (the deployment allows exactly one), pool max 4 (C: 3) | |
| Worker intervals | due-job scan 5 s (default 30 s), invariant check 300 s (default 3600 s), chain steps 86400 s | faster scan and invariant check = conservative; chain steps are idle because there is no gateway/chain. The worker starts fine without chain config (it only scans empty chain tables once) |
| Outbox | `file` development sink on a shared volume | the load generator reads login codes from it (real e-mail-code login) |
| Rate limits | every catalog limit x1000, same windows (`BENCH_DEFAULT_RATE_LIMITS=1` keeps the defaults) | one load-generator address and ~120 members would otherwise be throttled; counters are still written |
| Proxy | Caddy 2.11, HTTP only on :8080 (no TLS, no ACME), gzip/zstd, JSON access log to stdout, `GOMEMLIMIT=64MiB` | TLS handshakes and HTTP/2 are not measured; add a note when comparing |
| Static | the real `demo/` production build (`npm run build`) | each VU may load `/` and its assets once at start |
| Allocator | `MALLOC_ARENA_MAX=2` for Python | usual tuning for threaded Python in small containers |
| Logging | Docker `local` driver, 20 MiB x 5; per-process byte counters in `/state/logbytes.json` | log growth per process |

PostgreSQL 18.1 (official image's binaries), `initdb --data-checksums`, `wal_level=replica`, `fsync`,
`synchronous_commit` and `full_page_writes` on, `jit=off`, `max_parallel_workers_per_gather=0`, `autovacuum_max_workers=2`,
`checkpoint_timeout=5min`, `log_min_duration_statement=1s`, `timezone=UTC`. WAL archiving (pgBackRest) is **not** run, so
the memory and I/O of backup/restic/monitoring sidecars are not in the numbers (they are in the soak procedure, §8).

| Setting | A: 1024 MiB | B: 768 MiB | C: 512 MiB |
|---|---|---|---|
| `shared_buffers` | 192 MB | 128 MB | 96 MB |
| `effective_cache_size` | 512 MB | 320 MB | 192 MB |
| `work_mem` | 4 MB | 4 MB | 2 MB |
| `maintenance_work_mem` | 48 MB | 32 MB | 24 MB |
| `max_connections` | 30 | 30 | 25 |
| `max_wal_size` | 512 MB | 384 MB | 256 MB |
| API / worker pool max | 8 / 4 | 8 / 4 | 6 / 3 |

Connection budget: API pool + worker pool + maintenance pool (2) + the load generator's single operations connection (a
superuser connection used for the clock pump, the monitor and verify, about 5-10 MiB inside the budget, documented) + 3
superuser-reserved is below `max_connections`. These values are starting points chosen by the usual rules of thumb for
small RAM (about 15-25 % of the budget as `shared_buffers`), not tuned results; the benchmark exists to see whether they
hold.

### 2.4 Seeded data and the funding path

The seeder (test-only, never a production flow) creates the chain network and reserve rows and the singleton ledger
accounts, then `BENCH_USERS` (default 120) members with a **credited deposit of 10 000 YAP each** (the M1.2 factory path:
`chain_tx` fact + `DEPOSIT_CREDIT` posting) and communities of 20 members (policy v1, memberships, member ids, signed
community-log entries; dispute window 1 day, the minimum the schema allows). Members log in through the real
e-mail-code flow, so welcome grants, gateway and chain are not involved.

## 3. Workload

Each virtual user is a seeded member with a session. Actions are chosen by weight and separated by exponential think
time (cap 5x the mean):

| action | weight | requests (latency group) |
|---|---|---|
| community feed | 22 | `feed`: open markets, activity, resolved markets, community log |
| read a market | 18 | `market_read`: market, comments, quote |
| stake | 14 | `write_stake`: place a prediction (1-5 YAP) |
| zero-stake forecast | 8 | `write_forecast` |
| comment | 8 | `write_comment` |
| create market | 3 | `write_market_create` (capped at 14 live per community) |
| challenge | 3 | `challenge`: create, then (background) decline 25 % / ignore 25 % / accept 50 %, then outcome proposal and confirmation (60 %) or silence |
| inbox | 10 | `notifications_tasks`: tasks, notifications, mark read |
| wallet | 5 | `wallet`: balance, my predictions |
| read settlement | 5 | `settlement_read` |
| load the SPA | 1 | `static` (index + assets) |

Background per market: the creator (resolver) proposes the outcome as soon as the worker has closed it (`resolution`),
nobody disputes, and the **worker settles after the dispute window** ("settlement on silence"). Disputes with votes and
staff flows are not driven. Login is the real two-step flow (`auth`, plus the end-to-end `auth_flow_total` including the
worker's e-mail delivery).

**Time**: a clock pump adds 3600 simulated seconds to `test_clock.offset` every 5 real seconds (720x). Markets stay open
20-60 real seconds, the 1-day dispute window takes 2 real minutes, challenges accept/close in 25/50 real seconds. A real
deployment sees the same state transitions spread over days, so *per-request* cost is realistic while *worker
activity per wall second* is higher than a real community with this many members (conservative for the worker, optimistic
for nothing). Session lifetimes (14-day idle, 60-day absolute) pass quickly at 720x; a 401 triggers a transparent
re-login, counted under `auth`.

### Phases (`bench.py`, scale 1.0)

| phase | what | length |
|---|---|---|
| idle | stack up, no load (30 s of warm-up is the readiness wait) | 60 s |
| login | all users log in (8 in parallel) | about 30 s |
| baseline | 20 VUs, think 3 s (about 7 requests/s offered) | 300 s |
| burst | 20 VUs, twice a 30 s burst to 60 VUs with think 0.7 s | 300 s |
| stress | 20, 40, 60, 80, 100, 120 VUs, think 0.7 s, 90 s per step | 540 s |
| chaos | 20 VUs, think 3 s; kill -9 API at 30 s, worker at 70 s, PostgreSQL postmaster at 120 s, clean PostgreSQL stop (SIGINT) at 190 s | 260 s |
| drain | no new work, clock at 3600x until every market/challenge is terminal | until empty, max 900 s |
| verify | invariant check and correctness queries | few seconds |
| idle_after | memory after load | 30 s |

## 4. What is measured and how

| Measure | Source | Notes |
|---|---|---|
| Memory total: current, peak, working set | stack cgroup `memory.current`, `memory.peak`, `memory.stat` (anon + shmem + kernel = working set; file = reclaimable page cache) | per phase: mean/max of 1 Hz samples; `memory.peak` is monotonic for the container (it cannot be reset without root), so the per-phase maximum is the sampled maximum |
| Memory per process | `/proc/<pid>/status` RssAnon/RssFile/RssShmem, summed per role (postgres, api, worker, caddy, supervisor) | PostgreSQL shared buffers appear as RssShmem of every backend; do not add roles' RSS to get the total, use the cgroup |
| CPU, throttling | `cpu.stat` `usage_usec`, `nr_throttled`, `throttled_usec` | CPU % of one core; peak over a 5 s window |
| I/O | `io.stat` read/write bytes | |
| OOM events | `memory.events` `oom`/`oom_kill`, `docker inspect` `OOMKilled` | any kill fails the profile |
| Latency per endpoint group | load generator (client side, through Caddy): p50/p95/p99/mean/max | per phase and per stage |
| Error rate | 5xx, timeouts, connection errors, unexpected 4xx; designed refusals (409/422 on races, market closed) are counted as `refused`, not errors | |
| Worker backlog | every 5 s: markets and challenges with `next_due_at <= yb_now()` and the age of the oldest (simulated seconds), pending outbox, due jobs | convert to real seconds by dividing by 720 |
| Settlement correctness | after drain: ledger invariants (`yapbet.ledger.invariants.violations`, accounting section 7), no stuck due item, one settlement per settled market, no settled market without a settlement row, no negative member balance, dead/pending outbox | |
| Storage | `pg_database_size`, `pg_ls_waldir`, WAL bytes generated, commits, deadlocks, temp bytes, connections | log bytes per process from the supervisor |
| Restart behaviour | `/healthz` and `/readyz` probes at 1 Hz through Caddy; worker `started_at` in `worker_heartbeat`; supervisor events | outage seconds per fault |

Outputs per profile: `results/<ts>/<MiB>MiB/{samples.csv, phases.json, summary.json, summary.md, loadgen/*.json}`.

## 5. Running it

```sh
# prerequisites: Docker with cgroup v2 + systemd driver (the sampler reads /sys/fs/cgroup/system.slice/docker-<id>.scope),
# Python 3 on the host (stdlib only), network access for the first image build.
tools/benchmark/bench.py --smoke                              # about 5 minutes: checks the harness, numbers are meaningless
tools/benchmark/bench.py --profiles 1024,768,512 \
    --app-cpuset 15 --load-cpuset 8-11                        # the measured run, results in tools/benchmark/results/<UTC>/
tools/benchmark/bench.py --profiles 1024 --cpu-mode quota     # throttling counters (CFS quota instead of one pinned core)
```

Expected duration per profile at scale 1.0: about 30 minutes without drain delays (60 s idle + about 30 s login + 300 s
baseline + 300 s burst + 540 s stress + 260 s chaos + typically 2-6 min drain + 30 s idle + roughly 10 s of container
start-up per phase), up to about 45 minutes when the drain needs its full 900 s. Three profiles: about 1.5-2.3 hours
plus a first image build of a few minutes (`nice`d). `--scale 0.5` halves every phase (not recommended for results).
Images: `yapbet-bench-stack:local` and `yapbet-bench-load:local` (never `yapchain:local`). Everything is removed at the end of
each profile (`docker compose down -v`).

## 6. Reading the results

* **Fits** a profile when: no OOM kill, `working_set_max` below 85 % of the limit in baseline/burst, error rate below 0.1 %
  outside the chaos phase, p95 below 500 ms for reads and 1 s for writes in baseline and burst, worker backlog (oldest due
  item) below 60 real seconds, verify `ok` true.
* **Knee** (stress): the first step where p95 of any group exceeds 1 s, or the error rate exceeds 1 %, or CPU is at or
  above 95 % for the whole step, or the worker backlog grows monotonically. The previous step is the sustainable
  concurrency of that profile on that host.
* Compare profiles by the same step; a difference between A/B/C mostly shows in the page cache (`file_cache_max`), PostgreSQL
  `RssAnon` and the eviction pressure (`io_read_mib` in stress), not in the CPU.
* Co-hosting: the 2 GiB host with 650-700 MiB used by other apps leaves roughly 1.3 GiB for the OS, page cache and this stack;
  the 768 MiB profile plus the page cache the host needs is the one to read most carefully. Intermittent CPU of the other
  apps is not simulated; run the `quota` mode and compare throttling to estimate the sensitivity.

## 7. Known limitations (all results inherit them)

1. The real Standalone mode does not exist; no gateway, no chain node, no chain traffic, no welcome grants.
2. `development` environment: strict lock-order checks on (extra CPU), no production secret-file checks.
3. Rate limits relaxed, one client address, plain HTTP (no TLS), one proxy hop, no Docker userland-proxy cost on the app
   path inside the network.
4. Accelerated clock (720x): the worker handles about 720 times more deadline events per wall second than real use with
   the same number of members; read-path numbers are per request and unaffected.
5. No WAL archiving, backups, monitoring exporters, restic or alerting sidecars; no log shipping.
6. Seeded data is small (120 members, 6 communities) and grows only during the run; a database in steady state after months
   (larger indexes, more vacuum work, `invariant_check` over more rows) is what the soak procedure is for.
7. The host is a shared 16-core machine; Docker overlay storage and the host's page cache sit under the cgroup.
8. Disputes, votes, evidence uploads, staff flows, passkeys, withdrawals and exports are not driven.
9. Fault injection kills processes inside the container, not the container or the host (no power-loss test).

## 8. 24-hour soak procedure for the eventually implemented Standalone stack

Run when the real Standalone stack exists (or on this harness as a rehearsal). The stack must be the production
configuration: `YAPBET_ENVIRONMENT=production`, real clock (`yb_now()` = `clock_timestamp()`), TLS at the proxy, WAL
archiving and backup sidecars on, monitoring exporters on, the target profile limit applied to the sum of everything on the
host that belongs to YapBet, and the co-hosted apps' real or replayed load next to it if the host is shared.

**Preconditions**: fresh volumes; migration and seed; `memory.peak` noted; host kernel and Docker versions recorded; no
other experiment on the host (or record its load); sampling at 1 Hz written to disk (cgroup, per-process RSS, `io.stat`,
disk usage of PostgreSQL data, WAL, logs and the evidence volume every minute).

**Workload (two variants)**

* *S1, real time, 24 h*: steady 10 VUs (think 20 s, about 0.5 request/s, a small community), a diurnal profile (x3 for two
  one-hour evening peaks, x0.2 between 02:00 and 06:00), 20 VUs with think 3 s for 10 minutes every 6 hours (burst),
  markets with realistic close times (hours) so that creation, closure, resolution and settlement overlap the whole day.
* *S2, accelerated clock, 24 h*: the measured benchmark's workload with the clock pump at 720x (about 720 simulated days
  of nothing but state; use 120x for about 120 days), to exercise retention jobs (30-day outbox purge, 32-day rate counters,
  session expiry), autovacuum, `invariant_check` growth and WAL/disk growth over months of simulated age. Only the test
  clock stack can run S2.

**Scheduled events (S1)**: hour 6: kill -9 API and worker (recovery, no lost writes); hour 12: kill -9 PostgreSQL and a
clean PostgreSQL restart; hour 18: stop and start the whole stack as a deploy would (`docker compose up -d` with the same
image); hour 20: restore a backup into a scratch database *outside* the limited cgroup (restore time and integrity, not
resource use); constant: backups and WAL archive push on their schedule.

**Hourly checks**: `invariant_check` run result (zero violations), worker heartbeat age, oldest due item age, pending/dead
outbox, quarantined jobs (`job_item_failure`), `n_dead_tup` of the largest tables and last autovacuum times, connection
count against `max_connections`, open file descriptors per process, disk free, log volume.

**Thresholds and pass/fail** (all must hold; any single OOM kill is a fail):

| Criterion | Pass |
|---|---|
| OOM kills (`memory.events`, `OOMKilled`) | 0 |
| Working set (anon + shmem + kernel) | maximum below 85 % of the limit; after hour 2 the hourly mean grows by less than 2 MiB/hour in a linear fit (no leak), and the end-of-day mean is within 10 % of the hour-2 mean |
| `memory.current` including page cache | may reach the limit (the kernel reclaims cache); `pgmajfault` rate and `io.stat` read bytes must not trend upwards (sign of cache starvation) |
| CPU | mean below 35 % of the core, 5-minute average below 80 %, `nr_throttled` / `nr_periods` below 5 % in the quota mode; no sustained saturation outside bursts |
| Latency | p95 below 500 ms (reads) and 1 s (writes), p99 below 2 s, per endpoint group over each hour; no hour more than 1.5x the first-hour p95 (no degradation with data growth) |
| Errors | below 0.1 % per hour outside the scheduled fault windows; 0 five-hundreds from application bugs (check logs) |
| Fault recovery | API restart recovered in 5 s, worker in 10 s, PostgreSQL crash recovery in 60 s (including API reconnection with no restart of the API); no lost acknowledged write (compare client acknowledgements with the database), no duplicate settlement, invariants zero after each event |
| Worker backlog | oldest due item below 60 s (below 2 minutes after a worker/PostgreSQL fault) and zero outstanding at the end |
| Settlement correctness | final `invariant_check` zero violations; every market past its deadlines is settled exactly once; ledger conservation holds; no negative member balance |
| Storage growth | linear projection of database + WAL + logs + evidence for 90 days stays below 40 % of the free disk of the 30 GB host after the other apps; WAL directory stays below `max_wal_size` + 25 %; Docker log volume below its cap; no unbounded file (Caddy access log rotates) |
| PostgreSQL health | no deadlocks, temp files below 100 MiB total, autovacuum ran on the large tables at least once per six hours of steady load, checkpoint frequency as configured (`log_checkpoints`) |
| Restart / deploy | the stack comes up healthy within 60 s of `docker compose up -d`; readiness green; no manual step |
| Co-hosting (if applicable) | the other apps' latency/CPU stays within their own pre-test envelope (record it first); the stack's page cache pressure does not push the host into swap |

Record a one-page result: profile, host, durations, the table above filled in, the hourly series (memory, CPU, p95, backlog,
database size), events and the decision (go / go with changes / no-go for the profile).

## 9. Results

Not measured yet. To be filled in after `bench.py --profiles 1024,768,512` runs on a quiet host: per-profile table
(baseline, burst, stress knee), idle and peak memory per process and total, CPU/throttling, restart recovery, storage
growth, verify results, and the recommendation for the 2 GiB / 1 vCPU / 30 GB candidate (clearly labelled PRELIMINARY
PROXY). Smoke-run numbers are not results.
