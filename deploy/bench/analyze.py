#!/usr/bin/env python3
"""Summarise a bench.py run directory into the numbers of the benchmark report (markdown on stdout).  analyze.py RUN_DIR"""

import csv
import json
import sys
from pathlib import Path

run = Path(sys.argv[1])
MiB = 2**20
summ = json.loads((run / "summary.json").read_text())
ev = {e["event"]: e["t"] for e in summ["events"]}
rows = list(csv.DictReader((run / "samples.csv").open()))
for r in rows:
    for k, v in list(r.items()):
        try:
            r[k] = float(v)
        except (TypeError, ValueError):
            pass


def window(a: str, b: str) -> list[dict]:
    t0, t1 = ev.get(a, 0), ev.get(b, 1e18)
    return [r for r in rows if t0 <= r["t"] <= t1]


def mem_stats(rs: list[dict], s: str) -> tuple[float, float]:
    v = [r[f"{s}_mem"] / MiB for r in rs if f"{s}_mem" in r and isinstance(r[f"{s}_mem"], float)]
    return (sum(v) / len(v), max(v)) if v else (0.0, 0.0)


def cpu_frac(rs: list[dict], s: str) -> float:
    v = [(r["t"], r[f"{s}_cpu_us"]) for r in rs if isinstance(r.get(f"{s}_cpu_us"), float)]
    return (v[-1][1] - v[0][1]) / 1e6 / (v[-1][0] - v[0][0]) if len(v) > 1 and v[-1][0] > v[0][0] else 0.0


print("## Memory (MiB, cgroup memory.current incl. page cache) and CPU (share of the one pinned core)\n")
print("| container | limit | idle mean | peak (whole run) | peak anon | CPU baseline | CPU burst | OOM kills |")
print("|---|---|---|---|---|---|---|---|")
lim = {"postgres": 288, "api": 128, "worker": 96, "neighbour": 440}
idle = window("idle_start", "idle_end"); base = window("phase_start_baseline", "phase_end_baseline"); burst = window("phase_start_burst", "phase_end_burst")
for s in ("postgres", "api", "worker", "neighbour"):
    peak = max((r.get(f"{s}_peak", 0) for r in rows if isinstance(r.get(f"{s}_peak"), float)), default=0) / MiB
    anon = max((r.get(f"{s}_anon", 0) for r in rows if isinstance(r.get(f"{s}_anon"), float)), default=0) / MiB
    oom = max((r.get(f"{s}_oom", 0) for r in rows if isinstance(r.get(f"{s}_oom"), float)), default=0)
    print(f"| {s} | {lim[s]} | {mem_stats(idle, s)[0]:.0f} | {peak:.0f} | {anon:.0f} | {cpu_frac(base, s)*100:.0f}% | {cpu_frac(burst, s)*100:.0f}% | {int(oom)} |")
tot = [sum(r.get(f"{s}_mem", 0) for s in ("postgres", "api", "worker")) / MiB for r in rows]
print(f"\nApp total (postgres+api+worker) memory.current: idle mean {sum(tot[:len(idle)])/max(len(idle),1):.0f}, max {max(tot):.0f} of 512 MiB.")
ma = [r["host_memavail_kb"] / 1024 for r in rows if isinstance(r.get("host_memavail_kb"), float)]
print(f"Host MemAvailable (this 31 GiB test host, not the VPS): min {min(ma):.0f} MiB.\n")

print("## Latency and errors per phase (all requests of the phase, ms)\n")
print("| phase | requests | rps | errors | error rate | p50 | p95 | p99 | read p95 | write p95 |")
print("|---|---|---|---|---|---|---|---|---|---|")
for ph in ("baseline", "burst", "recovery", "chaos"):
    f = run / "loadgen" / f"{ph}.json"
    if not f.exists():
        continue
    d = json.loads(f.read_text())
    st = list(d["per_stage"].values())[0] if d["per_stage"] else {}
    rd = [v["p95"] for g, v in d["groups"].items() if not g.startswith(("write", "challenge", "resolution", "auth", "community"))]
    wr = [v["p95"] for g, v in d["groups"].items() if g.startswith("write")]
    print(f"| {ph} | {d['requests']} | {d['rps']} | {d['errors']} | {d['error_rate']*100:.2f}% | {st.get('p50')} | {st.get('p95')} | {st.get('p99')} | {max(rd or [0])} | {max(wr or [0])} |")
print("\nErrors by status (non-2xx counted as errors):")
for ph in ("baseline", "burst", "recovery", "chaos"):
    f = run / "loadgen" / f"{ph}.json"
    if f.exists():
        d = json.loads(f.read_text())
        agg: dict[str, int] = {}
        for g, v in d["groups"].items():
            for k, c in v["status"].items():
                if not k.startswith("2") and (k not in ()):
                    agg[k] = agg.get(k, 0) + c
        print(f"- {ph}: errors {d['errors']}, refused-by-design {d['refused']}; non-2xx: {agg}")

print("\n## Worker backlog, database and WAL growth\n")
mon = []
for ph in ("baseline", "burst", "recovery", "chaos", "drain"):
    f = run / "loadgen" / f"{ph}.json"
    if f.exists():
        mon += json.loads(f.read_text()).get("monitor", [])
mon.sort(key=lambda r: r["t"])
due = [max(float(r["markets_due"][0][1]), float(r["challenges_due"][0][1])) for r in mon if "markets_due" in r and r["markets_due"] and r["challenges_due"]]
print(f"Oldest overdue market/challenge (simulated seconds, test clock 720x): max {max(due or [0]):.0f}")
dbs = [r["db"][0] for r in mon if r.get("db")]
if dbs:
    print(f"DB size {float(dbs[0][0])/MiB:.1f} -> {float(dbs[-1][0])/MiB:.1f} MiB; pg_wal {float(min(d[1] for d in dbs))/MiB:.0f}..{float(max(d[1] for d in dbs))/MiB:.0f} MiB; connections max {max(int(d[3]) for d in dbs)}; deadlocks {dbs[-1][5]}")
pr = []
for ph in ("baseline", "burst", "recovery", "chaos"):
    f = run / "loadgen" / f"{ph}.json"
    if f.exists():
        pr += json.loads(f.read_text()).get("probes", [])
if pr:
    bad = sum(1 for p in pr if p.get("readyz") != 200)
    print(f"/readyz probes (1 Hz): {len(pr)}, not-200: {bad}; max latency {max(p['readyz_ms'] for p in pr):.0f} ms")

print("\n## Restart recovery (chaos phase)\n")
for c in summ.get("chaos", []):
    print(f"- {c}")
v = run / "loadgen" / "verify.json"
if v.exists():
    print("\n## Settlement correctness\n```\n" + json.dumps(json.loads(v.read_text()), indent=1)[:1800] + "\n```")
fj = run / "final.json"
if fj.exists():
    f = json.loads(fj.read_text())
    print("\n## Final checks\n")
    print("- invariant-check --full:", f["invariant_check_full"]["exit"], f["invariant_check_full"]["seconds"], "s")
    print("- backup:", f["backup"], "restore drill:", f["restore_drill"], f.get("drill_last", {}).get("seconds"))
    print("- economy:", f.get("economy"))
    print("- db:", f.get("db", "")[:1200])
    print("- pgdata du (MiB):", f.get("pgdata_du_mb"), "logs:", f.get("logs"), "app ERROR lines:", f.get("app_error_lines"))
mr = summ.get("monitor_runs", [])
if mr:
    print(f"\nMonitor passes: {len(mr)}, seconds mean {sum(m['seconds'] for m in mr)/len(mr):.1f} max {max(m['seconds'] for m in mr):.1f}")
    worst = {}
    for m in mr:
        for k, l in m["checks"].items():
            if l != "OK":
                worst[k] = worst.get(k, set()) | {l}
    print("non-OK checks seen:", {k: sorted(v) for k, v in worst.items()})
