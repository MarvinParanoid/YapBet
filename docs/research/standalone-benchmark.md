# Standalone-like resource benchmark: harness, method and 24-hour soak procedure

> **PRELIMINARY PROXY MEASUREMENTS. NOT PRODUCTION READINESS.** This document describes a harness on the
> experimental branch `experiment/standalone-benchmark` (never merged into `main`). It measures the resource profile of
> the *current* backend (API + worker + PostgreSQL) behind a reverse proxy that also serves the built `demo/` static
> files. The real Standalone mode is not implemented; there is no gateway and no chain in this stack. Results say
> "this proxy workload fit/did not fit this budget on this host"; they do not say that a deployment is ready.

Status: harness written, smoke-tested and run (2026-12-04, three profiles plus a quota pass); results in §9.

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

## 9. Results (PRELIMINARY PROXY: no Standalone mode yet, test-funded balances, development environment)

Run 2026-12-04 on a quiet 16-core host (load about 0.5, nothing else running). Pin mode: stack on core 15, load generator on
cores 8-11; `bench.py --profiles 1024,768,512`, then `--cpu-mode quota --profiles 1024`. Raw results were written to a scratch
directory (not committed; they are reproducible with the command above).

**Production mode was not possible and was not needed for fidelity.** `YAPBET_ENVIRONMENT=production` refuses the file mail sink
(the only sink that lets the load generator read login codes) and its readiness check rejects the test clock, which the load
model needs to reach settlement (the dispute window is at least one day). The only strict-order difference between
`development` and `production` is whether a lock-order violation raises or is logged; the tracking itself runs in both, so no
measurable CPU is attributable to it (estimated well under 1 %). Other development differences (production-only readiness and
secret-file checks) are not on the request path. Rate limits: production defaults except the six `login.*` / `code_wrong.*`
limits (x1000), because every login comes from one address and the 720x clock makes hourly windows last 5 real seconds. No 429
was observed in any phase.

### 9.1 Outcome per profile

| | 1024 MiB | 768 MiB | 512 MiB |
|---|---|---|---|
| OOM kills / `OOMKilled` | 0 / false | 0 / false | 0 / false |
| Verify (ledger invariants, one settlement per market, nothing stuck, no negative balance) | ok; 783 markets settled; 184 challenges settled, 131 expired, 106 declined | ok; 781 / 204 / 120 / 105 | ok; 783 / 216 / 109 / 101 |
| Idle: cgroup memory.current (working set) | 178 (177) MiB | 177 (176) | 176 (175) |
| Baseline (20 VUs): memory.current max / working set max | 348 / 343 MiB | 347 / 337 | 323 / 311 |
| Burst (to 60 VUs): working set max | 401 MiB | 404 | 367 |
| Stress (to 120 VUs): memory.current max / working set max | 772 / 526 MiB | 743 / 522 | 513 / 474 (92 % of limit) |
| After load, idle: working set | 417 MiB | 420 | 363 |
| CPU mean: baseline / burst / stress | 9 / 28 / 80 % of one core | 9 / 27 / 80 % | 10 / 27 / 80 % |
| Peak 5 s CPU in burst | 83 % | 83 % | 84 % |
| Error rate outside chaos | 0 % | 0 % | 0 % |
| Error rate in chaos (injected kills) | 0.83 % | 1.2 % | 1.1 % |
| Page-cache refill after restarts (chaos read I/O) | 0 MiB | 0 MiB | 96 MiB |

memory.current exceeds the working set by the page cache, which the kernel reclaims; at 512 MiB the cache is squeezed to the
limit (memory.current 513 MiB) and PostgreSQL re-reads data after a restart. The three profiles perform alike under the same
load: this workload is CPU-bound on one core long before it is memory-bound; memory only decides how much cache survives.

### 9.2 Memory per process (anonymous RSS maximum, MiB; same load, 1024 profile; 768/512 within a few MiB except PostgreSQL)

| Role | Idle | Baseline | Stress |
|---|---|---|---|
| PostgreSQL backends and workers (anon) | 41 | 199 (768: 185, 512: 169) | 261 (768: 258, 512: 215) |
| PostgreSQL shared memory (shared_buffers touched) | 59 | 278 | up to the setting (192 / 128 / 96 MB) plus WAL buffers |
| API | 74 | 76 | 83 |
| Worker | 35 | 37 | 52 |
| Caddy (with `GOMEMLIMIT=64MiB`) | 11 | 20 | 38 |
| Supervisor (harness, replaces Docker's restart policy) | 8 | 9 | 11 |
| Cgroup working set (anon + shmem + kernel) | 177 | 343 | 526 |

Do not add per-process RSS to get a total (shared memory is counted in every PostgreSQL process); the cgroup row is the total.

### 9.3 Latency (client side through Caddy, 1024 profile, ms: p50 / p95 / p99; 768 and 512 within about 10 %)

| Group | Baseline (20 VUs, think 3 s, 11.6 req/s) | Burst (20 to 60 VUs) |
|---|---|---|
| feed | 9.0 / 26.7 / 38.3 | 17.3 / 101.7 / 172.1 |
| market read | 3.9 / 11.3 / 13.1 | 5.6 / 27.0 / 53.5 |
| stake | 17.8 / 24.3 / 32.1 | 21.6 / 86.1 / 168.0 |
| zero-stake forecast | 15.7 / 22.2 / 31.1 | 17.2 / 64.1 / 110.1 |
| comment | 11.1 / 14.9 / 16.9 | 11.9 / 46.0 / 111.6 |
| create market | 39.4 / 49.1 / 52.0 | 46.8 / 96.4 / 126.9 |
| challenge (create, quote, accept, propose, confirm) | 17.8 / 51.9 / 68.0 | 24.9 / 102.5 / 167.6 |
| resolution proposal | 20.3 / 25.8 / 49.1 | 21.4 / 42.3 / 188.9 |
| notifications and tasks | 6.9 / 15.6 / 20.7 | 8.7 / 40.6 / 72.2 |
| wallet | 5.8 / 11.4 / 12.2 | 8.6 / 31.8 / 57.0 |
| settlement read | 3.7 / 9.3 / 9.8 | 4.3 / 18.2 / 28.3 |
| static (index + assets) | 0.8 / 4.0 / 4.2 | 0.9 / 8.1 / 14.7 |

### 9.4 Stress and the knee (think 0.7 s per VU, 90 s per step; all values all-groups, ms)

| VUs | req/s | CPU | p50 / p95 / p99 (1024) | p95 (768) | p95 (512) | p50 / p95 / p99 (quota mode, 1024) |
|---|---|---|---|---|---|---|
| 20 | 45 | 41 % | 10 / 45 / 84 | 40 | 48 | 8 / 23 / 43 |
| 40 | 89 | 63 % | 11 / 69 / 132 | 64 | 65 | 8 / 85 / 281 |
| 60 | 124 | 90 % | 34 / 181 / 263 | 161 | 163 | 152 / 557 / 724 |
| 80 | 137 | 97 % | 133 / 342 / 457 | 366 | 327 | 391 / 860 / 1093 |
| 100 | 140 | 97 % | 281 / 541 / 664 | 560 | 568 | 547 / 1094 / 1327 |
| 120 | 138 | 97 % | 423 / 810 / 949 | 802 | 796 | 703 / 1400 / 1579 |

Zero errors at every step in every profile. **The knee on one core is between 40 and 60 VUs (about 90-125 requests/s)**: CPU
reaches 90 %, p95 passes 150 ms and then grows with the queue; throughput saturates at about 137-140 requests/s. By the
"p95 above 1 s" criterion the pinned core sustains more than 120 VUs; by CPU saturation the sustainable level is about 40-60 VUs.
The baseline load (the stated 10-20 active participants) uses 9 % of a core: roughly 6-10 times headroom before saturation.
Quota mode (CFS quota 1.0 across four cores) is worse under saturation: 3 736 of 5 420 periods throttled in stress (380 s
throttled), 396 in burst (36 s), p95 at 60 VUs 557 ms against 181 ms pinned, and a 1.4 s p95 at 120 VUs. A 1-vCPU VPS that is
time-shared with other apps behaves closer to the quota mode when its neighbours are busy.

### 9.5 Worker backlog and settlement

* Oldest due market or challenge (simulated seconds divided by 720 gives real seconds): baseline up to 3 600 s = 5 s; burst 5 s;
  stress up to 4 300 s = 6 s; due items at once: up to 23 markets and 8 challenges in stress. The scan interval is 5 s, so the
  backlog is the poll interval, not a throughput limit; no due item stayed behind at the end of any profile.
* Outbox pending 0 throughout; jobs due 0; no dead outbox rows; login e-mail codes were delivered in about 1 s (`auth_flow_total`).
* After drain: 0 markets or challenges stuck, ledger invariants (`violations`) empty, exactly one settlement per settled market,
  no negative member balance, in all three profiles, including after the chaos phase.

### 9.6 Storage growth (stress phase, 543 s, 1024 profile; other profiles within 2 %)

| | |
|---|---|
| Database size | 37 MB to 112 MB (+74 MB in 9 minutes under stress load; seed data included) |
| WAL generated | 145 MB in the stress phase, 70 MB in the chaos phase; WAL directory 151-168 MB (below `max_wal_size`) |
| Commits | about 147 000 in stress |
| Logs (bytes in the stress phase) | Caddy access log 56.6 MB, API 22.2 MB, worker 17.6 kB, PostgreSQL 0.4 kB: about 6.2 MB/min of logs at 112 req/s (about 55 kB per 100 requests); extrapolate from the baseline rate (about 1.5 MB per 5 minutes) for a real community |
| Deadlocks, temp files | 0, 0 |
| PostgreSQL connections (max) | 12 (10 at 512) of 30 / 30 / 25 |

The data volume reflects an accelerated, synthetic load; do not extrapolate database growth per month from it. Log volume per
request is the figure to use, and Caddy's access log dominates (it must rotate; Docker `local` logging caps it here).

### 9.7 Restart behaviour (kill -9 under 20-VU load; supervisor restarts after 1 s)

| Fault | Outage seen through Caddy | Restart | Correctness |
|---|---|---|---|
| API process | `/healthz` down 2.7-2.8 s in all profiles (restart 1.0-1.2 s plus start-up) | automatic | no errors beyond the window; sessions survive (keys are files) |
| Worker | invisible to clients (outbox and due items resume); supervisor restarted it in 1.0-1.5 s (re-exercised and confirmed in all profiles; the heartbeat table uses the test clock, so recovery is read from supervisor events) | automatic | backlog drained, no duplicate settlements |
| PostgreSQL kill -9 | `/readyz` 503 for 2.7-2.9 s; the API reconnected through its pool without a restart | restart 1.2-1.5 s then crash recovery | invariants ok afterwards |
| PostgreSQL clean stop (SIGINT) | 1.9 s in 1024/512; not observed by the 1 Hz probe in the 768 and quota runs (shorter than a probe interval) | restart 1.3-1.9 s | invariants ok |

Chaos-phase error rate 0.8-1.5 % of requests (connection errors during the windows), zero lost settlements. After a PostgreSQL
crash `pg_stat_database` counters reset (negative commit deltas in the chaos phase are an artefact of that).

### 9.8 Assessment against the candidate host (PRELIMINARY PROXY)

Candidate: 1 vCPU, 2 GiB RAM, 30 GB disk, other apps using about 650-700 MiB and intermittent CPU.

* **Memory.** The application's real working set for 10-20 active participants is about 340 MiB (baseline) and about 400 MiB
  in bursts to 60 VUs; sustained stress to 120 VUs peaks at 526 MiB. The 1024 and 768 MiB profiles show no pressure at all;
  768 MiB leaves 29 % headroom over the stress working set and 48 % over the burst. The 512 MiB profile survived with no OOM but
  its stress working set is 92 % of the limit, the page cache is squeezed to nothing (96 MiB re-read after a database restart)
  and it has no margin for the pieces this stack lacks (WAL archiving and backup sidecars, monitoring exporters, the gateway,
  the chain node client). **A 768 MiB budget fits the 2 GiB host**: 650-700 MiB for the other apps + 768 MiB leaves about 500 MiB
  for the OS and its own page cache. 512 MiB is workable only for a small community and without the missing sidecars.
* **CPU.** A single core runs the stated community at 9 % mean and 28 % mean in bursts (83 % over 5 s). Saturation needs about
  four to six times the burst concurrency. The main risk is not this stack alone but the other apps' intermittent CPU: under
  CFS quota the same load shows throttling and about three times the p95 at 60 VUs. Pin, nice or weight the stack, or accept
  latency spikes when a neighbour bursts.
* **Disk.** 30 GB is ample for the database, WAL (about 170 MB) and logs for months at community scale; the Caddy access log
  is the largest steady writer; keep rotation and the retention windows (web-server logs 14 days).
* **Recommendation (preliminary):** budget **768 MiB and 1 vCPU** for the Standalone application stack on the candidate host;
  1024 MiB is the comfortable choice if the host's other apps allow; do not go below 512 MiB. Re-measure with the real Standalone
  stack and the soak procedure (§8) before any commitment.

### 9.9 Caveats specific to these numbers

1. Proxy stack: current backend without gateway/chain, funded by test deposits; real Standalone cost (gateway, chain client,
   signing, reserve reports, backup/restic/exporter sidecars) is not included.
2. 720x clock: worker events per wall second are about 700 times higher than a real community of this size; per-request costs
   are unaffected. Worker memory and CPU are therefore an upper bound for this community size.
3. Development environment (see above); HTTP without TLS; one proxy hop; rate limits as production except logins.
4. The load generator runs from one address; the harness supervisor (8-11 MiB) and one superuser monitoring connection
   (about 5-10 MiB inside the PostgreSQL numbers) are inside the budget.
5. Single run per profile on a shared host (quiet, load 0.5); no repeat for variance. Differences below about 10 % between
   profiles are noise.
6. The 1 Hz probe can miss outages shorter than a second; the 24 h soak (section 8) is not run.
