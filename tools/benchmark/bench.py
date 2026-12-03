#!/usr/bin/env python3
"""Orchestrator of the PRELIMINARY PROXY resource benchmark (host side, Python stdlib only).

    tools/benchmark/bench.py --profiles 1024,768,512            # the full measured run (about 35 min per profile)
    tools/benchmark/bench.py --smoke                            # seconds-scale harness check, one profile

For every profile (MiB of memory for the WHOLE application stack, 1 vCPU) it: builds the images once, starts the
sibling ``init`` container (initdb, migrate, seed; unmeasured) and the limited ``stack`` container, samples the
container's cgroup (memory.current/peak/stat, cpu.stat, memory.events, io.stat, pids) and per-role process RSS once
per second, runs the load phases through the ``loadgen`` container (outside the limit), injects faults, verifies
settlement correctness and writes ``<out>/<profile>/{samples.csv,phases.json,summary.json,summary.md}`` plus the
loadgen's per-phase JSON. See docs/research/standalone-benchmark.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMPOSE = HERE / "compose.yaml"
CGROUP_ROOT = Path("/sys/fs/cgroup")
ROLES = ("postgres", "api", "worker", "caddy", "supervisor")

# PostgreSQL / pool settings per profile (documented in docs/research/standalone-benchmark.md section 3)
PROFILES = {
    1024: dict(BENCH_PG_SHARED_BUFFERS="192MB", BENCH_PG_EFFECTIVE_CACHE_SIZE="512MB", BENCH_PG_WORK_MEM="4MB",
               BENCH_PG_MAINTENANCE_WORK_MEM="48MB", BENCH_PG_MAX_CONNECTIONS="30", BENCH_PG_MAX_WAL_SIZE="512MB",
               BENCH_API_POOL_MAX="8", BENCH_WORKER_POOL_MAX="4"),
    768: dict(BENCH_PG_SHARED_BUFFERS="128MB", BENCH_PG_EFFECTIVE_CACHE_SIZE="320MB", BENCH_PG_WORK_MEM="4MB",
              BENCH_PG_MAINTENANCE_WORK_MEM="32MB", BENCH_PG_MAX_CONNECTIONS="30", BENCH_PG_MAX_WAL_SIZE="384MB",
              BENCH_API_POOL_MAX="8", BENCH_WORKER_POOL_MAX="4"),
    512: dict(BENCH_PG_SHARED_BUFFERS="96MB", BENCH_PG_EFFECTIVE_CACHE_SIZE="192MB", BENCH_PG_WORK_MEM="2MB",
              BENCH_PG_MAINTENANCE_WORK_MEM="24MB", BENCH_PG_MAX_CONNECTIONS="25", BENCH_PG_MAX_WAL_SIZE="256MB",
              BENCH_API_POOL_MAX="6", BENCH_WORKER_POOL_MAX="3"),
}


def sh(cmd: list[str], env: dict[str, str] | None = None, check: bool = True, capture: bool = False) -> str:
    r = subprocess.run(cmd, env=env, check=check, text=True, capture_output=capture)
    return r.stdout if capture else ""


class Run:
    def __init__(self, args: argparse.Namespace, mem: int, outdir: Path, port: int) -> None:
        self.args, self.mem, self.out, self.port = args, mem, outdir, port
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "loadgen").mkdir(exist_ok=True)
        self.env = {**os.environ, **PROFILES[mem], "BENCH_PROJECT": f"ybbench{mem}", "BENCH_MEM": f"{mem}m",
                    "BENCH_CPUS": "1.0", "BENCH_PORT": str(port), "BENCH_RESULTS_DIR": str(self.out / "loadgen"),
                    "BENCH_PG_ADMIN_PASSWORD": secrets.token_hex(12), "HOST_UID": str(os.getuid()),
                    "HOST_GID": str(os.getgid()), "BENCH_CPUSET": args.app_cpuset if args.cpu_mode == "pin" else args.quota_cpuset,
                    "BENCH_LOAD_CPUSET": args.load_cpuset, "BENCH_USERS": str(args.users)}
        self.cid = ""
        self.cg: Path | None = None
        self.samples: list[dict[str, float]] = []
        self.phases: list[dict[str, object]] = []
        self.stop = threading.Event()
        self.events: list[dict[str, object]] = []

    # --- docker ---------------------------------------------------------------------------------------------------------
    def compose(self, *a: str, check: bool = True, capture: bool = False) -> str:
        return sh(["docker", "compose", "-f", str(COMPOSE), *a], env=self.env, check=check, capture=capture)

    def up(self) -> None:
        self.compose("up", "-d", "--no-build", "stack")
        self.cid = sh(["docker", "inspect", "-f", "{{.Id}}", f"ybbench{self.mem}-stack-1"], capture=True).strip()
        self.cg = CGROUP_ROOT / "system.slice" / f"docker-{self.cid}.scope"
        if not self.cg.exists():
            raise SystemExit(f"cgroup not found: {self.cg} (cgroup v2 with the systemd driver is required)")
        for _ in range(240):
            if self.http("/readyz")[0] == 200:
                return
            time.sleep(1)
        raise SystemExit("stack did not become ready")

    def http(self, path: str, timeout: float = 2.0) -> tuple[int, float]:
        t0 = time.time()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=timeout) as r:
                r.read()
                return r.status, time.time() - t0
        except urllib.error.HTTPError as e:
            return e.code, time.time() - t0
        except Exception:
            return 0, time.time() - t0

    def down(self) -> None:
        self.compose("--profile", "tools", "down", "-v", "--remove-orphans", check=False)

    def chaos(self, what: str) -> float:
        out = sh(["docker", "exec", f"ybbench{self.mem}-stack-1", "python", "/app/bench/chaos.py", what], capture=True)
        t = float(out.strip().splitlines()[-1])
        self.events.append({"t": t, "event": what})
        return t

    # --- sampler --------------------------------------------------------------------------------------------------------
    def read_kv(self, name: str) -> dict[str, int]:
        out: dict[str, int] = {}
        try:
            for line in (self.cg / name).read_text().splitlines():  # type: ignore[operator]
                k, _, v = line.partition(" ")
                if v.strip().lstrip("-").isdigit():
                    out[k] = int(v)
        except OSError:
            pass
        return out

    def sample_once(self) -> dict[str, float]:
        cg = self.cg
        assert cg is not None
        s: dict[str, float] = {"t": time.time()}
        try:
            s["mem_current"] = int((cg / "memory.current").read_text())
            s["mem_peak"] = int((cg / "memory.peak").read_text())
            s["pids"] = int((cg / "pids.current").read_text())
        except (OSError, ValueError):
            return s
        st = self.read_kv("memory.stat")
        for k in ("anon", "file", "shmem", "kernel", "slab_reclaimable", "slab_unreclaimable", "file_dirty", "pgmajfault"):
            s["ms_" + k] = st.get(k, 0)
        cpu = self.read_kv("cpu.stat")
        for k in ("usage_usec", "user_usec", "system_usec", "nr_periods", "nr_throttled", "throttled_usec"):
            s["cpu_" + k] = cpu.get(k, 0)
        for k, v in self.read_kv("memory.events").items():
            s["ev_" + k] = v
        rb = wb = 0
        try:
            for line in (cg / "io.stat").read_text().splitlines():
                for part in line.split()[1:]:
                    if part.startswith("rbytes="):
                        rb += int(part[7:])
                    elif part.startswith("wbytes="):
                        wb += int(part[7:])
        except OSError:
            pass
        s["io_rbytes"], s["io_wbytes"] = rb, wb
        agg: dict[str, float] = {}
        try:
            pids = (cg / "cgroup.procs").read_text().split()
        except OSError:
            pids = []
        for pid in pids:
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                role = ("supervisor" if "supervisor.py" in cmd else "api" if "yapbet-api" in cmd else
                        "worker" if "yapbet-worker" in cmd else "caddy" if "caddy" in cmd else
                        "postgres" if "postgres" in cmd else "other")
                for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                    for key, col in (("RssAnon:", "anon"), ("RssFile:", "file"), ("RssShmem:", "shmem")):
                        if line.startswith(key):
                            agg[f"{role}_{col}"] = agg.get(f"{role}_{col}", 0) + int(line.split()[1]) * 1024
                agg[f"{role}_procs"] = agg.get(f"{role}_procs", 0) + 1
            except OSError:
                continue
        s.update(agg)
        return s

    def sampler(self) -> None:
        while not self.stop.is_set():
            t0 = time.time()
            self.samples.append(self.sample_once())
            self.stop.wait(max(0.0, 1.0 - (time.time() - t0)))

    # --- phases ---------------------------------------------------------------------------------------------------------
    def phase(self, name: str, fn) -> None:  # type: ignore[no-untyped-def]
        t0 = time.time()
        print(f"[{self.mem}] phase {name} ...", flush=True)
        extra = fn() or {}
        self.phases.append({"name": name, "t_start": t0, "t_end": time.time(), **extra})

    def loadgen(self, name: str, *args: str) -> dict[str, object]:
        cmd = ["run", "--rm", "-T", "--no-deps", "loadgen", name, *args]
        r = subprocess.run(["docker", "compose", "-f", str(COMPOSE), *cmd], env=self.env, text=True, capture_output=True)
        print(r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "(no output)", flush=True)
        if r.returncode not in (0, 1):
            print(r.stderr[-2000:], file=sys.stderr)
        f = self.out / "loadgen" / f"{name}.json"
        return {"loadgen_file": f.name, "loadgen_rc": r.returncode}

    def idle(self, seconds: float):  # type: ignore[no-untyped-def]
        return lambda: time.sleep(seconds)

    def chaos_plan(self, total: float):  # type: ignore[no-untyped-def]
        scale = total / 260.0
        plan = [(30, "api"), (70, "worker"), (120, "postgres-kill9"), (190, "postgres-int")]

        def run() -> dict[str, object]:
            t0 = time.time()
            done = []
            for at, what in plan:
                time.sleep(max(0.0, t0 + at * scale + 2 - time.time()))  # +2 s: loadgen container start-up
                done.append({"event": what, "t_signal": self.chaos(what)})
            return {"signals": done}

        return run

    def execute(self) -> None:
        a = self.args
        k = a.scale
        sampler = threading.Thread(target=self.sampler, daemon=True)
        self.up()
        sampler.start()
        self.phase("idle", self.idle(60 * k))
        self.phase("login", lambda: self.loadgen("login", "--users", str(a.users), "--clock-step", "0"))
        self.phase("baseline", lambda: self.loadgen("baseline", "--users", str(a.users),
                                                    "--stages", f"{300 * k}:20:3"))
        burst = ",".join(f"{d * k}:{v}:{t}" for d, v, t in
                         ((60, 20, 3), (30, 60, 0.7), (60, 20, 3), (30, 60, 0.7), (60, 20, 3)))
        self.phase("burst", lambda: self.loadgen("burst", "--users", str(a.users), "--stages", burst))
        stress = ",".join(f"{90 * k}:{v}:0.7" for v in (20, 40, 60, 80, 100, 120))
        self.phase("stress", lambda: self.loadgen("stress", "--users", str(a.users), "--stages", stress))

        def chaos() -> dict[str, object]:
            th = threading.Thread(target=lambda: self.chaos_plan(260 * k)())
            th.start()
            r = self.loadgen("chaos", "--users", str(a.users), "--stages", f"{260 * k}:20:3")
            th.join()
            return r

        self.phase("chaos", chaos)
        self.phase("drain", lambda: self.loadgen("drain", "--users", str(a.users), "--duration", str(900 * k), "--clock-step", "7200", "--clock-every", "2"))
        self.phase("verify", lambda: self.loadgen("verify"))
        self.phase("idle_after", self.idle(30 * k))
        self.stop.set()
        sampler.join(timeout=5)
        self.finish()

    # --- results --------------------------------------------------------------------------------------------------------
    def finish(self) -> None:
        inspect = json.loads(sh(["docker", "inspect", self.cid], capture=True))[0]["State"]
        final = {"OOMKilled": inspect.get("OOMKilled"), "ExitCode": inspect.get("ExitCode"), "Status": inspect.get("Status"),
                 "RestartCount": inspect.get("RestartCount")}
        try:
            ev = sh(["docker", "exec", f"ybbench{self.mem}-stack-1", "cat", "/state/events.jsonl"], capture=True)
            events = [json.loads(x) for x in ev.splitlines() if x.strip()]
        except Exception:
            events = []
        for p in self.phases:
            if p["name"] == "chaos":
                p["signals"] = [{"event": e["event"], "t_signal": e["t"]} for e in self.events]
        keys = sorted({k for s in self.samples for k in s})
        with open(self.out / "samples.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(self.samples)
        (self.out / "phases.json").write_text(json.dumps({"phases": self.phases, "chaos": self.events,
                                                          "supervisor_events": events, "final": final,
                                                          "profile": self.mem, "env": {k: v for k, v in self.env.items()
                                                                                       if k.startswith("BENCH_") and "PASSWORD" not in k}}, indent=1))
        EVENTS[:] = events
        summary = summarize(self.samples, self.phases, self.out / "loadgen")
        summary["final"] = final
        (self.out / "summary.json").write_text(json.dumps(summary, indent=1))
        (self.out / "summary.md").write_text(render(self.mem, summary))


def window(samples: list[dict[str, float]], t0: float, t1: float) -> list[dict[str, float]]:
    return [s for s in samples if t0 <= s["t"] <= t1 and "mem_current" in s]


def stats(rows: list[dict[str, float]]) -> dict[str, float]:
    if len(rows) < 2:
        return {}
    a, b = rows[0], rows[-1]
    dt = max(b["t"] - a["t"], 1e-9)
    mib = 1 << 20
    out = {
        "seconds": round(dt, 1),
        "mem_current_mean_mib": round(sum(r["mem_current"] for r in rows) / len(rows) / mib, 1),
        "mem_current_max_mib": round(max(r["mem_current"] for r in rows) / mib, 1),
        "working_set_max_mib": round(max(r["ms_anon"] + r["ms_shmem"] + r.get("ms_kernel", 0) for r in rows) / mib, 1),
        "anon_max_mib": round(max(r["ms_anon"] for r in rows) / mib, 1),
        "file_cache_max_mib": round(max(r["ms_file"] for r in rows) / mib, 1),
        "mem_peak_so_far_mib": round(b["mem_peak"] / mib, 1),
        "cpu_pct_of_1core_mean": round((b["cpu_usage_usec"] - a["cpu_usage_usec"]) / dt / 1e4, 1),
        "cpu_user_pct": round((b["cpu_user_usec"] - a["cpu_user_usec"]) / dt / 1e4, 1),
        "cpu_sys_pct": round((b["cpu_system_usec"] - a["cpu_system_usec"]) / dt / 1e4, 1),
        "nr_throttled": b["cpu_nr_throttled"] - a["cpu_nr_throttled"],
        "nr_periods": b["cpu_nr_periods"] - a["cpu_nr_periods"],
        "throttled_ms": round((b["cpu_throttled_usec"] - a["cpu_throttled_usec"]) / 1000, 1),
        "io_read_mib": round((b["io_rbytes"] - a["io_rbytes"]) / mib, 1),
        "io_write_mib": round((b["io_wbytes"] - a["io_wbytes"]) / mib, 1),
        "pids_max": max(r.get("pids", 0) for r in rows),
        "oom_events": b.get("ev_oom", 0) - a.get("ev_oom", 0),
        "oom_kill_events": b.get("ev_oom_kill", 0) - a.get("ev_oom_kill", 0),
    }
    # busiest 1 s CPU (window of 5 samples smoothing)
    peak = 0.0
    for i in range(len(rows) - 5):
        peak = max(peak, (rows[i + 5]["cpu_usage_usec"] - rows[i]["cpu_usage_usec"]) / max(rows[i + 5]["t"] - rows[i]["t"], 1e-9) / 1e4)
    out["cpu_pct_peak_5s"] = round(peak, 1)
    for role in ROLES:
        out[f"{role}_anon_max_mib"] = round(max(r.get(f"{role}_anon", 0) for r in rows) / mib, 1)
        out[f"{role}_rss_total_max_mib"] = round(max(r.get(f"{role}_anon", 0) + r.get(f"{role}_file", 0) + r.get(f"{role}_shmem", 0) for r in rows) / mib, 1)
    out["postgres_shmem_max_mib"] = round(max(r.get("postgres_shmem", 0) for r in rows) / mib, 1)
    out["postgres_procs_max"] = max(r.get("postgres_procs", 0) for r in rows)
    return out


def summarize(samples: list[dict[str, float]], phases: list[dict[str, object]], lgdir: Path) -> dict[str, object]:
    out: dict[str, object] = {"phases": {}, "total": stats([s for s in samples if "mem_current" in s])}
    for p in phases:
        name = str(p["name"])
        t0, t1 = float(p["t_start"]), float(p["t_end"])  # type: ignore[arg-type]
        entry: dict[str, object] = {"resources": stats(window(samples, t0, t1))}
        lf = lgdir / f"{name}.json"
        if lf.exists():
            lg = json.loads(lf.read_text())
            entry["load"] = {k: lg.get(k) for k in ("requests", "errors", "refused", "error_rate", "rps", "groups", "created", "drain")}
            mon = lg.get("monitor", [])
            entry["backlog"] = backlog(mon)
            entry["storage"] = storage(mon)
            if name == "stress" or name == "burst":
                entry["stages"] = []
                for st in lg.get("stages", []):
                    rs = stats(window(samples, st["t_start"], st["t_end"]))
                    ps = lg.get("per_stage", {}).get(str(st["stage"]), {})
                    entry["stages"].append({**{k: st[k] for k in ("stage", "vus", "think_s")}, "load": ps, "resources": rs})  # type: ignore[union-attr]
            if name == "chaos":
                entry["recovery"] = recovery(lg, p.get("signals", []))  # type: ignore[arg-type]
        out["phases"][name] = entry  # type: ignore[index]
    vf = lgdir / "verify.json"
    if vf.exists():
        out["verify"] = json.loads(vf.read_text())
    return out


def backlog(mon: list[dict[str, object]]) -> dict[str, object]:
    md, ma, cd, ca, ob, jd = 0, 0.0, 0, 0.0, 0, 0
    for r in mon:
        try:
            md = max(md, int(r["markets_due"][0][0])); ma = max(ma, float(r["markets_due"][0][1]))  # type: ignore[index]
            cd = max(cd, int(r["challenges_due"][0][0])); ca = max(ca, float(r["challenges_due"][0][1]))  # type: ignore[index]
            ob = max(ob, int(r["outbox_pending"][0][0])); jd = max(jd, int(r["jobs_due"][0][0]))  # type: ignore[index]
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return {"markets_due_max": md, "markets_oldest_due_age_sim_s_max": round(ma, 1), "challenges_due_max": cd,
            "challenges_oldest_due_age_sim_s_max": round(ca, 1), "outbox_pending_max": ob, "jobs_due_max": jd}


def storage(mon: list[dict[str, object]]) -> dict[str, object]:
    pts = [r for r in mon if "db" in r]
    if not pts:
        return {}
    f = [float(x) for x in pts[0]["db"][0]]  # type: ignore[index]
    l = [float(x) for x in pts[-1]["db"][0]]  # type: ignore[index]
    lb = [r.get("logbytes") for r in pts if r.get("logbytes")]
    out: dict[str, object] = {"db_bytes_start": int(f[0]), "db_bytes_end": int(l[0]), "wal_dir_bytes_end": int(l[1]),
                              "wal_generated_bytes": int(l[2] - f[2]), "xact_commit": int(l[4] - f[4]),
                              "deadlocks": int(l[5] - f[5]), "temp_bytes": int(l[6] - f[6]),
                              "pg_connections_max": max(int(r["db"][0][3]) for r in pts)}  # type: ignore[index]
    if len(lb) >= 2:
        out["log_bytes_by_process_delta"] = {k: lb[-1][k]["bytes"] - lb[0].get(k, {"bytes": 0})["bytes"] for k in lb[-1]}  # type: ignore[index]
    return out


EVENTS: list[dict[str, object]] = []


def recovery(lg: dict[str, object], signals: list[dict[str, object]]) -> dict[str, object]:
    probes = lg.get("probes", [])
    mon = lg.get("monitor", [])
    out: dict[str, object] = {}
    for s in signals:
        t, ev = float(s["t_signal"]), str(s["event"])  # type: ignore[arg-type]
        res: dict[str, object] = {}
        if ev.startswith("postgres"):
            first_bad = next((p["t"] for p in probes if p["t"] >= t and p.get("readyz") != 200), None)  # type: ignore[index]
            ok = next((p["t"] for p in probes if first_bad and p["t"] > first_bad and p.get("readyz") == 200), None)  # type: ignore[index]
            res["readyz_outage_s"] = round(ok - t, 1) if ok else None
        elif ev == "api":
            ok = next((p["t"] for p in probes if p["t"] >= t + 0.2 and p.get("healthz") == 200), None)  # type: ignore[index]
            bad = next((p["t"] for p in probes if p["t"] >= t and p.get("healthz") != 200), None)  # type: ignore[index]
            ok2 = next((p["t"] for p in probes if bad and p["t"] > bad and p.get("healthz") == 200), None)  # type: ignore[index]
            res["healthz_outage_s"] = round(ok2 - t, 1) if ok2 else None
            res["healthz_seen_down"] = bad is not None
        elif ev == "worker":
            res["note"] = "see supervisor_restart_s (worker_heartbeat uses the test clock, so it is not compared)"
        name = {"api": "api", "worker": "worker"}.get(ev, "postgres")
        st = next((e["t"] for e in EVENTS if e["name"] == name and e["event"] == "start" and e["t"] > t), None)
        res["supervisor_restart_s"] = round(st - t, 1) if st else None
        out[ev] = res
    return out


def render(mem: int, s: dict[str, object]) -> str:
    L = [f"# Profile 1 vCPU / {mem} MiB - PRELIMINARY PROXY measurements (not production readiness)", ""]
    L.append("| phase | s | mem cur mean/max MiB | working set max | CPU% mean/peak5s | throttled | req | rps | err% | oom |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for name, e in s["phases"].items():  # type: ignore[union-attr]
        r, ld = e.get("resources", {}), e.get("load", {}) or {}
        if not r:
            continue
        L.append(f"| {name} | {r['seconds']} | {r['mem_current_mean_mib']}/{r['mem_current_max_mib']} | {r['working_set_max_mib']} | "
                 f"{r['cpu_pct_of_1core_mean']}/{r['cpu_pct_peak_5s']} | {r['nr_throttled']} | {ld.get('requests', '')} | "
                 f"{ld.get('rps', '')} | {round(100 * ld['error_rate'], 2) if ld.get('error_rate') is not None else ''} | {r['oom_kill_events']} |")
    L += ["", "```json", json.dumps({"verify": s.get("verify"), "final": s.get("final")}, indent=1, default=str), "```"]
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profiles", default="1024,768,512", help="comma-separated MiB values")
    ap.add_argument("--out", default="", help="results directory (default tools/benchmark/results/<UTC timestamp>)")
    ap.add_argument("--cpu-mode", choices=("pin", "quota"), default="pin",
                    help="pin: one dedicated host core (+ quota 1.0); quota: CFS quota 1.0 across --quota-cpuset")
    ap.add_argument("--app-cpuset", default="15", help="host core(s) of the stack in pin mode")
    ap.add_argument("--quota-cpuset", default="12-15", help="cores the stack may use in quota mode")
    ap.add_argument("--load-cpuset", default="8-11", help="cores of the load generator container")
    ap.add_argument("--users", type=int, default=120)
    ap.add_argument("--scale", type=float, default=1.0, help="multiply all phase durations (0.1 = a smoke run)")
    ap.add_argument("--smoke", action="store_true", help="shorthand: --profiles 1024 --scale 0.08 --users 40")
    ap.add_argument("--skip-build", action="store_true")
    a = ap.parse_args()
    if a.smoke:
        a.profiles, a.scale, a.users = "1024", 0.08, 40
    out = Path(a.out) if a.out else HERE / "results" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    env = {**os.environ, "BENCH_PROJECT": "ybbenchbuild", "BENCH_PG_ADMIN_PASSWORD": "x"}
    if not a.skip_build:
        print("building images (build tools are not part of the measured budget) ...", flush=True)
        sh(["nice", "-n", "10", "docker", "compose", "-f", str(COMPOSE), "--profile", "tools", "build"], env=env)
    for i, mem in enumerate(int(x) for x in a.profiles.split(",")):
        run = Run(a, mem, out / f"{mem}MiB", 18080 + i)
        try:
            run.execute()
        finally:
            run.stop.set()
            run.down()
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
