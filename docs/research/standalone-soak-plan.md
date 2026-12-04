# Standalone stack: benchmark and 24-hour soak plan (D126), preparation phase

Status: **plan only; nothing in it has been run on the real Standalone implementation.** It updates section 8 of
`docs/research/standalone-benchmark.md` (on the unmerged `experiment/standalone-benchmark` branch, in the
`YapBet-overnight` worktree: proxy measurements on the pre-Standalone backend) for the production stack in `deploy/`.
Nothing here needs a purchase: the recommended rig is a local KVM/QEMU VM. Binding: D126 (candidate host 1 vCPU / 2 GiB
RAM / 30 GB; application budget 768 MiB, 1024 MiB fallback; repeat benchmarks on the real Standalone implementation; one
24 h soak with co-hosting interference, restart recovery, settlement and reconciliation; raw evidence preserved outside
temporary storage), D120 (no gateway, chain or keys), D38/D39 open (the plan is provider-agnostic).

## 1. What waits for what

| Item | Needs | Status |
|---|---|---|
| Production Compose, memory limits (768/1024), backup, drill, monitor | nothing | in `deploy/` |
| Interference container (`deploy/soak/`), evidence layout, thresholds | nothing | here |
| Load generator against the **production** stack (real clock, TLS-less HTTP inside the VM, real login) | Stream B merged (mode record, STANDALONE funding/issuance path so members can be funded without the test factories), an e-mail path the generator can read without production mail (a test mail sink that is **not** the production `log` sink) | copy and adapt `tools/benchmark/loadgen/` and `bench.py` from `experiment/standalone-benchmark` (label the copy) |
| S1 run | all of the above | not started |
| Co-hosted real neighbours | owner's actual VPS and apps (D39) | optional second round |

## 2. Rig

1. A VM with **1 vCPU, 2 GiB RAM, 30 GB disk, no swap**, Debian stable, Docker, `chrony`; the same layout as the VPS.
   QEMU/KVM example: `-smp 1 -m 2048`, raw disk on SSD, `-cpu host`. The VM is the budget: do not apply container CPU limits.
2. Stack: `deploy/compose.yaml` unchanged, `YAPBET_ENVIRONMENT=production` (hence the real clock and strict secret checks),
   768 MiB profile first; the 1024 profile only if the 768 run fails on a memory criterion.
3. Neighbour: `docker compose -f compose.yaml -f soak/compose.interference.yaml up -d interference`: **680 MiB resident**
   (range 650-700 via `INTERFERENCE_MEM_MIB`) and a 45 s single-thread CPU burst every 150-450 s (`INTERFERENCE_*`), memory
   outside the 768 MiB application budget. 768 + 680 leaves about 600 MiB of 2 GiB for the kernel, page cache, sshd,
   docker, the sampler and the load generator: **the load generator runs on another machine** (or on the host with
   its own cores), never inside the VM; if it must, record its RSS as part of the budget.
4. Sidecars on, as in production: backup timer (run at hour 2 and hour 14 instead of 03:10), monitor timer (5 min),
   Caddy access log.
5. Sampler (host or VM, 1 Hz, written to disk): `/sys/fs/cgroup/**/docker-<id>.scope/{memory.current,memory.peak,memory.stat,memory.events,cpu.stat,io.stat}`
   per container, `/proc/meminfo`, `/proc/pressure/{memory,cpu,io}`, `vmstat`, per-process `RssAnon/RssFile/RssShmem`;
   once a minute `docker system df`, volume sizes, `pg_database_size`, WAL dir size; hourly the monitor status JSON.
   The benchmark's `bench.py` sampler is the starting point.

## 3. Workload (S1, real time, 24 h)

As section 8 of the benchmark document: 10 virtual users (think 20 s), diurnal factors (x3 two evening hours, x0.2 at night),
20 VUs for 10 minutes every 6 hours, markets closing within hours so creation, closure, resolution and settlement overlap the
whole day. Scale reference from the proxy run: 20 VUs at think 3 s cost 9 % of one core; the knee was 40-60 VUs. The 10-20
participant alpha is therefore far below the knee; the soak looks for slow failures (leaks, growth, neighbour interference),
not for peak capacity. A separate 1 h **stress ramp** (20 to 120 VUs, 90 s steps) is run once at the start under interference
to record the knee on the real stack.

## 4. Scheduled events (hour, action, expectation)

| Hour | Event | Expectation |
|---|---|---|
| 0 | start; all monitor checks OK except `offsite` (or point it at a local directory) | clean baseline |
| 2 | backup; **restore drill** into the scratch container (counts as part of the VM load, `--mem 384m`) | drill passes; record restore seconds and the peak memory pressure it causes on the neighbour and the stack |
| 6 | `kill -9` of api and worker containers' main processes | back healthy in 20 s; no lost acknowledged write |
| 9 | host memory squeeze: neighbour to 750 MiB for 10 min | no OOM kill of any application container; if the kernel kills the neighbour, record it |
| 12 | `kill -9` of postgres; later a clean `docker stop` and `start` | crash recovery < 60 s, API reconnects without restart, invariant check passes |
| 14 | backup + second drill | as hour 2 |
| 18 | stop and start the whole stack as a deploy does (`compose up -d`, same image) | healthy within 60 s |
| 20 | **settlement and reconciliation stress**: a burst of markets timed to settle together (20 predictors each), then `yapbet-admin invariant-check --full` | every market settled exactly once, zero invariant failures, no negative balance, oldest overdue item < 60 s |
| 24 | final invariant, final drill, final backup, storage projection | see thresholds |

"Reconciliation" in STANDALONE means the ledger invariants and the staff conservation view (SA-03); chain reconciliation
returns with BACKED mode.

## 5. Pass / fail (all must hold; one OOM kill of an application container is a fail)

Thresholds are those of benchmark section 8, restated for the shared-host case:

| Criterion | Pass |
|---|---|
| OOM | 0 application-container OOM kills (`memory.events`, `OOMKilled`); host `oom_kill` in `/proc/vmstat` unchanged |
| Application memory | sum of the four containers' working set (anon + shmem + kernel) maximum below 85 % of 768 MiB; no upward trend: linear fit after hour 2 grows less than 2 MiB/hour, end-of-day mean within 10 % of hour 2 |
| Host pressure | no swap in use (there is none); `memory.pressure` "full avg300" of the application containers below 1 % outside event windows; `pgmajfault` and read bytes of postgres not trending up |
| CPU | application mean below 35 % of the vCPU; 5-minute averages below 80 % except during neighbour bursts, where p95 latency criterion below still applies; no CPU steal accounted to the stack |
| Latency (client side) | per hour p95 below 500 ms reads / 1 s writes, p99 below 2 s, also **during** neighbour bursts; no hour above 1.5x the first-hour p95 |
| Errors | below 0.1 % per hour outside fault windows; zero 5xx caused by application bugs |
| Fault recovery | api 5 s, worker 10 s, postgres crash recovery 60 s; no lost acknowledged write; no duplicate settlement |
| Correctness | hourly and final invariant check zero failures; every deadline-passed market settled once; worker backlog (oldest overdue) below 60 s, below 2 min after a fault |
| Backup and drill | both backups complete; both drills pass; restore time recorded; backup CPU/IO does not push latency over the thresholds |
| Storage | 90-day linear projection of database + WAL + logs + backups below 40 % of the 30 GB disk (the neighbours are assumed to use the rest; record `df` on the real host before deciding); `pg_wal` below 1.25 x `max_wal_size`; Docker logs within caps |
| Monitor | the monitor shows no CRIT outside injected faults; every injected fault produced the expected alert within 10 minutes and resolved |
| Deploy | stack healthy within 60 s of `compose up -d` |

Decision: go / go with changes (state them) / no-go for the profile. A no-go on memory moves to the 1024 profile and repeats
the whole run, not just the failed hour.

## 6. Evidence (never /tmp)

Raw evidence goes to `~/Projects/YapBet-evidence/soak-<UTC date>/` (outside every repository and outside temporary storage);
the one-page result plus the hourly series CSV and the monitor/alert logs go to `docs/research/evidence/soak-<date>/` in the
repository once the run is accepted. Per run directory: `env` (without secrets), `host.txt` (kernel, Docker, VM definition,
`lscpu`, `free`), `samples-*.csv`, `loadgen/*.json`, `monitor-*.json`, `alerts.log`, `events.log` (what was injected and
when), `drill-*.json`, `invariant-*.json`, `result.md`. Keep checksums (`SHA256SUMS`) of the raw directory. Never put
secrets, age identities or backup files in evidence; `deploy/tests/` already scrubs them.

## 7. Related already-measured data

`standalone-benchmark.md` section 9 (pre-Standalone proxy, 768 MiB, one pinned core, no neighbour, development
environment): working set 337 MiB at baseline, 522 MiB at 120 VUs, CPU 9 % at 20 VUs, knee 40-60 VUs. Those figures are the
expectation the real stack is compared against, not evidence for the Standalone stack.
