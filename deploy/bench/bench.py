#!/usr/bin/env python3
"""Orchestrator of the 512 MiB alpha benchmark (host side, Python stdlib only). Adapted from the harness of the branch
experiment/standalone-benchmark, but run against the REAL deploy/compose.yaml stack (separate postgres/api/worker containers
at their lean limits 288/128/96 MiB, one pinned core) plus a co-hosting neighbour holding ~400 MiB on the same core.

    deploy/bench/bench.py --image yapbet-app:alpha512            # full run: about 50 minutes
    deploy/bench/bench.py --image yapbet-app:alpha512 --smoke    # a few minutes: harness check

Steps: provision (deploy/scripts/provision.sh: bootstrap --mode STANDALONE, upgrade, init-mode STANDALONE with the 10 000 YAP
cap) -> benchmark init (test clock, first operator, grant policy, CLI issuance: development environment only) -> up ->
neighbour -> idle sampling -> setup (real sign-ups, invitations, welcome grants) -> baseline / burst / recovery / chaos
(kill api, worker, postgres) -> drain -> verify + invariant-check --full -> backup + restore drill -> teardown.
Evidence (samples.csv, phases, loadgen JSON, monitor passes, summary.json) goes to --out (default under
~/Projects/YapBet-evidence/alpha-512/). Nothing is pushed; everything it creates is removed at the end.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy"
BENCH = DEPLOY / "bench"
CG = Path("/sys/fs/cgroup/system.slice")
SERVICES = ("postgres", "api", "worker", "neighbour")


def sh(cmd: list[str], env: dict[str, str] | None = None, check: bool = True, capture: bool = True, timeout: float | None = None) -> str:
    r = subprocess.run(cmd, env=env, check=False, text=True, capture_output=capture, timeout=timeout)
    if check and r.returncode:
        print(f"COMMAND FAILED ({r.returncode}): {' '.join(cmd)[:300]}\n{(r.stdout or '')[-1500:]}\n{(r.stderr or '')[-2500:]}", flush=True)
        raise subprocess.CalledProcessError(r.returncode, cmd)
    return (r.stdout or "") if capture else ""


def best_cores() -> list[int]:
    """Idle share per core over 3 s; the benchmark takes the quietest core for the stack and the next four for the load."""
    def snap() -> dict[int, tuple[int, int]]:
        out = {}
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("cpu") and line[3].isdigit():
                f = line.split()
                v = list(map(int, f[1:9]))
                out[int(f[0][3:])] = (v[3] + v[4], sum(v))
        return out
    a = snap(); time.sleep(3); b = snap()
    idle = {c: (b[c][0] - a[c][0]) / max(b[c][1] - a[c][1], 1) for c in a}
    return sorted(idle, key=lambda c: -idle[c])


class Bench:
    def __init__(self, a: argparse.Namespace) -> None:
        self.a = a
        self.out = Path(a.out).expanduser()
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / "loadgen").mkdir(exist_ok=True)
        self.work = self.out / "work"        # secrets, backups, audit heads: encrypted/throwaway, scrubbed at the end
        self.work.mkdir(exist_ok=True)
        self.t0 = time.time()
        self.events: list[dict] = []
        self.samples: list[dict] = []
        self.stop = threading.Event()
        self.cids: dict[str, str] = {}
        self.restarts: dict[str, int] = {}
        self.mon_runs: list[dict] = []
        self.log_fh = (self.out / "bench.log").open("a")

    # ------------------------------------------------------------------ helpers
    def log(self, msg: str) -> None:
        line = f"{datetime.now(timezone.utc):%H:%M:%S} {msg}"
        print(line, flush=True)
        self.log_fh.write(line + "\n"); self.log_fh.flush()

    def event(self, name: str, **kw: object) -> None:
        self.events.append({"t": time.time(), "event": name, **kw})
        self.log(f"event {name} {kw if kw else ''}")

    def compose(self, *args: str, check: bool = True, timeout: float | None = None) -> str:
        return sh(["docker", "compose", "-f", str(DEPLOY / "compose.yaml"), "-f", str(BENCH / "compose.bench.yaml"),
                   "--env-file", str(self.envf), *args], env=self.env, check=check, timeout=timeout)

    def admin(self, *args: str) -> str:
        return self.compose("--profile", "ops", "run", "--rm", "-T", "migrate", *args)

    def psql(self, sql: str) -> str:
        return self.compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "yapbet", "-X", "-At", "-c", sql).strip()

    # ------------------------------------------------------------------ prepare
    def prepare(self) -> None:
        a = self.a
        cores = best_cores()
        app_core = str(cores[0]); load = ",".join(str(c) for c in sorted(cores[1:5]))
        self.app_core = app_core
        w = self.work
        for d in ("secrets", "backups", "state", "audit-heads", "smtp", "outbox"):
            (w / d).mkdir(exist_ok=True)
        (w / "secrets").chmod(0o700)
        for n in ("smtp_username", "smtp_password"):
            p = w / "secrets" / n
            p.write_text(f"bench-{secrets.token_hex(6)}\n"); p.chmod(0o400)
        subnet = a.subnet
        env = {
            "COMPOSE_PROJECT_NAME": a.project, "YAPBET_DEPLOYMENT_MODE": "STANDALONE", "YAPBET_ISSUANCE_CAP": "10000000000",
            "SITE_ADDRESS": "http://:80", "YAPBET_APP_ORIGIN": "https://yapbet.test", "YAPBET_OPERATOR_ID": "yapbet-bench",
            "YAPBET_TERMS_VERSION": "alpha-1", "YAPBET_SMTP_HOST": "smtp.bench.invalid", "YAPBET_SMTP_PORT": "587",
            "YAPBET_SMTP_FROM": "no-reply@yapbet.test", "AUDIT_HEAD_HOST_DIR": str(w / "audit-heads"),
            "YAPBET_IMAGE": a.image, "YAPBET_SERVICE_VERSION": "bench-512", "APP_UID": str(os.getuid()), "APP_GID": str(os.getgid()),
            "APP_SUBNET": f"172.30.{subnet}.0/24", "APP_IP_RANGE": f"172.30.{subnet}.128/25", "API_PORT": str(a.port),
            "BACKUP_DIR": str(w / "backups"), "STATE_DIR": str(w / "state"), "SECRETS_DIR": str(w / "secrets"),
            "BACKUP_RETENTION_DAYS": "7", "BACKUP_KEEP_MIN": "3",
            "BENCH_CPUSET": app_core, "BENCH_LOAD_CPUSET": load, "BENCH_DIR": str(BENCH), "BENCH_REPO": str(REPO),
            "BENCH_RESULTS_DIR": str(self.out / "loadgen"), "BENCH_OUTBOX": str(w / "outbox"), "YAPBET_AUDIT_HEAD_INTERVAL_SECONDS": "86400",
        }
        self.envf = w / "env"
        rl = sh(["docker", "run", "--rm", "--network", "none", "-e", "YAPBET_ENVIRONMENT=development", a.image, "python", "-c",
                 "from yapbet.platform.limits import CATALOG;print(','.join(f'{n}={r.count*1000}/{int(r.window.total_seconds())}' for n,r in CATALOG.items()))"]).strip()
        env["BENCH_RATE_LIMITS"] = rl
        self.envf.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        self.env = {**os.environ, "ENV_FILE": str(self.envf), "COMPOSE_OVERRIDE": str(BENCH / "compose.bench.yaml"),
                    "SECRETS_DIR": str(w / "secrets"), "COMPOSE_PROJECT_NAME": a.project, "BACKUP_DIR": str(w / "backups"),
                    "STATE_DIR": str(w / "state")}
        os.environ.update({"ENV_FILE": self.env["ENV_FILE"]})
        self.identity = w / "backup.age.identity"
        sh([str(DEPLOY / "scripts/init-secrets.sh"), "--generate-backup-key", str(self.identity)], env=self.env)
        sh(["docker", "build", "-q", "-f", str(BENCH / "Dockerfile.loadgen"), "-t", "yapbet-bench-load:local", str(BENCH)])
        self.event("prepared", app_core=app_core, load_cores=load, image=a.image)
        (self.out / "host.json").write_text(json.dumps({
            "date": datetime.now(timezone.utc).isoformat(), "app_core": app_core, "load_cores": load,
            "loadavg": Path("/proc/loadavg").read_text().strip(), "kernel": os.uname().release,
            "docker": sh(["docker", "--version"]).strip(), "image": a.image,
            "image_size_mb": round(int(sh(["docker", "image", "inspect", "-f", "{{.Size}}", a.image]).strip()) / 2**20, 1),
            "cpu_model": next((l.split(":", 1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines() if l.startswith("model name")), ""),
        }, indent=1))

    # ------------------------------------------------------------------ provisioning
    def provision(self) -> None:
        t = time.time()
        sh([str(DEPLOY / "scripts/provision.sh")], env=self.env)
        self.event("provisioned", seconds=round(time.time() - t, 1))
        self.admin("python", "/bench/install_clock.py", "/clock/test_clock.sql")
        op = json.loads(self.admin("yapbet-admin", "create-staff", "--email", "op@bench.invalid", "--display-name", "Bench Operator",
                                   "--role", "OPERATOR").strip().splitlines()[-1])["user_id"]
        self.operator = op
        self.admin("yapbet-admin", "publish-grant-policy", "--operator", op)
        # non-production CLI issuance into the grant budget (the production path is the staff API: ALPHA-CHECKLIST)
        confirm = ["--confirm-amount", "4000000000"] if "--confirm-amount" in self.admin("yapbet-admin", "issue-internal-currency", "--help") else []
        self.admin("yapbet-admin", "issue-internal-currency", "--operator", op, "--amount", "4000000000", *confirm, "--reason",
                   "benchmark issuance of 4000 YAP for the welcome grants (non-production)")
        self.compose("up", "-d", "--wait", "postgres", "api", "worker", timeout=300)
        self.event("stack_up")

    # ------------------------------------------------------------------ sampling
    def cid_of(self, svc: str) -> str:
        return sh(["docker", "inspect", "-f", "{{.Id}}", f"{self.a.project}-{svc}-1"], check=False).strip()

    def cgroup(self, svc: str) -> Path:
        cid = self.cid_of(svc)
        self.cids[svc] = cid
        return CG / f"docker-{cid}.scope"

    @staticmethod
    def kv(p: Path) -> dict[str, int]:
        out = {}
        try:
            for line in p.read_text().splitlines():
                k, _, v = line.partition(" ")
                if v.strip().lstrip("-").isdigit():
                    out[k] = int(v)
        except OSError:
            pass
        return out

    def rss_by_comm(self, cg: Path) -> dict[str, int]:
        out: dict[str, int] = {}
        try:
            pids = (cg / "cgroup.procs").read_text().split()
        except OSError:
            return out
        for pid in pids:
            try:
                st = Path(f"/proc/{pid}/status").read_text()
                comm = next(l.split()[1] for l in st.splitlines() if l.startswith("Name:"))
                rss = next(int(l.split()[1]) for l in st.splitlines() if l.startswith("VmRSS:"))
                out[comm] = out.get(comm, 0) + rss * 1024
            except (OSError, StopIteration):
                continue
        return out

    def sampler(self) -> None:
        cgs = {s: self.cgroup(s) for s in SERVICES}
        rows = (self.out / "samples.csv").open("w", newline="")
        wr = None; n = 0
        while not self.stop.is_set():
            t = time.time()
            row: dict = {"t": round(t, 2)}
            for s, cg in list(cgs.items()):
                try:   # a restarted container gets a new cgroup: re-resolve on failure
                    if not cg.exists():
                        cgs[s] = cg = self.cgroup(s)
                    row[f"{s}_mem"] = int((cg / "memory.current").read_text())
                    row[f"{s}_peak"] = int((cg / "memory.peak").read_text())
                    ms = self.kv(cg / "memory.stat")
                    row[f"{s}_anon"], row[f"{s}_file"], row[f"{s}_shmem"] = ms.get("anon", 0), ms.get("file", 0), ms.get("shmem", 0)
                    row[f"{s}_cpu_us"] = self.kv(cg / "cpu.stat").get("usage_usec", 0)
                    row[f"{s}_oom"] = self.kv(cg / "memory.events").get("oom_kill", 0)
                    row[f"{s}_pids"] = int((cg / "pids.current").read_text())
                    if n % 5 == 0 and s != "neighbour":
                        row[f"{s}_rss_by_comm"] = json.dumps(self.rss_by_comm(cg))
                except (OSError, ValueError, subprocess.CalledProcessError):
                    pass
            try:
                ma = {l.split(":")[0]: int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines()[:5]}
                row["host_memavail_kb"] = ma.get("MemAvailable", 0)
            except OSError:
                pass
            if wr is None:
                cols = sorted(row)
                wr = csv.DictWriter(rows, fieldnames=cols + [f"{s}_rss_by_comm" for s in SERVICES if f"{s}_rss_by_comm" not in cols], extrasaction="ignore")
                wr.writeheader()
            wr.writerow(row); rows.flush(); self.samples.append(row); n += 1
            self.stop.wait(max(0.0, 2.0 - (time.time() - t)))
        rows.close()

    def monitor_loop(self, every: float) -> None:
        """The monitor timer's job, run like the systemd timer would (host side): records duration and exit status."""
        while not self.stop.wait(every):
            t = time.time()
            r = subprocess.run([str(DEPLOY / "monitor/monitor.sh")], env=self.env, capture_output=True, text=True)
            dur = time.time() - t
            st = self.work / "state/monitor-status.json"
            checks = {}
            try:
                checks = {k: v["level"] for k, v in json.loads(st.read_text())["checks"].items()}
            except (OSError, ValueError, KeyError):
                pass
            self.mon_runs.append({"t": t, "seconds": round(dur, 2), "exit": r.returncode, "checks": checks})

    # ------------------------------------------------------------------ load phases
    def loadgen(self, name: str, *extra: str, timeout: float = 4000) -> str:
        self.event(f"phase_start_{name}")
        out = self.compose("--profile", "tools", "run", "--rm", "-T", "loadgen", name, *extra, timeout=timeout)
        self.event(f"phase_end_{name}")
        self.log(out.strip().splitlines()[-1] if out.strip() else "")
        return out

    def ready(self, timeout: float = 120) -> float | None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.a.port}/readyz", timeout=2) as r:
                    if r.status == 200:
                        return time.time() - t0
            except Exception:
                pass
            time.sleep(0.5)
        return None

    def chaos(self, offsets: list[tuple[float, str]]) -> None:
        """Under load: SIGKILL the api, the worker and postgres (docker restart policy brings them back); times to recovery."""
        t_start = time.time()
        results = []
        for off, svc in offsets:
            while time.time() - t_start < off:
                time.sleep(0.5)
            cid = self.cid_of(svc)
            before = int(sh(["docker", "inspect", "-f", "{{.RestartCount}}", cid]).strip())
            pid = sh(["docker", "inspect", "-f", "{{.State.Pid}}", cid]).strip()
            tk = time.time()
            # SIGKILL of the container's main process from outside = a crash / OOM kill (the restart policy engages; a plain
            # `docker kill` counts as a manual stop and is NOT restarted)
            sh(["docker", "run", "--rm", "--pid", "host", "--cap-add", "KILL", "alpine", "kill", "-9", pid], check=False)
            self.event("kill", service=svc)
            rec = None
            for _ in range(240):
                time.sleep(1)
                try:
                    st = sh(["docker", "inspect", "-f", "{{.State.Health.Status}} {{.RestartCount}}", cid]).split()
                except subprocess.CalledProcessError:
                    continue
                if st[0] == "healthy" and int(st[1]) > before:
                    rec = time.time() - tk
                    break
            api_ready = self.ready(60) if svc != "api" else 0.0
            results.append({"service": svc, "container_healthy_after_s": None if rec is None else round(rec, 1),
                            "api_ready_again_after_s": None if rec is None else round((time.time() - tk), 1),
                            "restart_count_delta": int(sh(["docker", "inspect", "-f", "{{.RestartCount}}", cid]).strip()) - before})
            self.event("recovered", **results[-1])
        self.chaos_results = results

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        a = self.a
        self.prepare()
        try:
            self.provision()
            self.compose("--profile", "tools", "up", "-d", "neighbour")
            th = threading.Thread(target=self.sampler, daemon=True); th.start()
            time.sleep(3)
            mth = threading.Thread(target=self.monitor_loop, args=(a.monitor_every,), daemon=True); mth.start()
            self.event("idle_start"); time.sleep(a.idle); self.event("idle_end")
            self.loadgen("setup", "--users", str(a.users), "--communities", "2")
            if a.keep:   # debugging: leave the stack up (clean up with: docker compose ... down -v)
                return
            clock = ["--clock-step", "3600", "--clock-every", "5", "--users", str(a.users)]
            self.loadgen("baseline", "--stages", f"{a.baseline * 60}:{a.users}:4", *clock)
            self.loadgen("burst", "--stages", f"{a.burst * 60}:{a.users}:0.4", *clock)
            self.loadgen("recovery", "--stages", f"{a.recovery * 60}:{a.users}:4", *clock)
            ct = threading.Thread(target=self.chaos, args=([(60, "api"), (150, "worker"), (240, "postgres")],), daemon=True)
            ct.start()
            self.loadgen("chaos", "--stages", f"{a.chaos * 60}:{a.users}:3", *clock)
            ct.join(timeout=300)
            self.loadgen("drain", "--duration", "900", "--clock-step", "3600", "--clock-every", "5", "--users", str(a.users))
            self.loadgen("verify")
            self.final_checks()
        finally:
            self.stop.set()
            time.sleep(2)
            self.write_summary()
            if not a.keep:
                self.teardown()

    def final_checks(self) -> None:
        fin: dict = {}
        t = time.time()
        r = subprocess.run(["docker", "compose", "-f", str(DEPLOY / "compose.yaml"), "-f", str(BENCH / "compose.bench.yaml"),
                            "--env-file", str(self.envf), "--profile", "ops", "run", "--rm", "-T", "migrate", "yapbet-admin",
                            "invariant-check", "--full"], env=self.env, capture_output=True, text=True)
        fin["invariant_check_full"] = {"exit": r.returncode, "seconds": round(time.time() - t, 1), "output": (r.stdout + r.stderr)[-1500:]}
        fin["economy"] = self.psql("SELECT json_build_object('issued', (SELECT -sum(balance) FROM yapbet.ledger_account WHERE kind='ISSUANCE'), "
                                   "'grant_budget', (SELECT sum(balance) FROM yapbet.ledger_account WHERE kind='GRANT_BUDGET'), "
                                   "'members', (SELECT sum(balance) FROM yapbet.ledger_account WHERE kind='MEMBER'))")
        fin["db"] = self.psql("SELECT json_build_object('db_bytes', pg_database_size('yapbet'), 'wal_bytes', (SELECT sum(size) FROM pg_ls_waldir()), "
                              "'tables_top', (SELECT json_agg(x) FROM (SELECT relname, pg_total_relation_size(oid) AS b FROM pg_class "
                              "WHERE relkind='r' AND relnamespace='yapbet'::regnamespace ORDER BY 2 DESC LIMIT 8) x), "
                              "'audit_events', (SELECT count(*) FROM yapbet.audit_event), 'outbox', (SELECT count(*) FROM yapbet.outbox_message), "
                              "'postings', (SELECT count(*) FROM yapbet.posting), 'markets', (SELECT count(*) FROM yapbet.market), "
                              "'challenges', (SELECT count(*) FROM yapbet.challenge), 'predictions', (SELECT count(*) FROM yapbet.prediction), "
                              "'idempotency', (SELECT count(*) FROM yapbet.idempotency_record))")
        fin["pgdata_du_mb"] = self.compose("exec", "-T", "postgres", "du", "-sm", "/var/lib/postgresql").split()[0]
        fin["docker_system_df"] = sh(["docker", "system", "df", "-v", "--format", "{{json .}}"], check=False)[:6000]
        logs = {}
        for s in ("postgres", "api", "worker"):
            cid = self.cid_of(s)
            logs[s] = {"retained_bytes": len(sh(["docker", "logs", cid], check=False, capture=True)) if cid else 0,
                       "restart_count": int(sh(["docker", "inspect", "-f", "{{.RestartCount}}", cid]).strip()),
                       "oom_killed": sh(["docker", "inspect", "-f", "{{.State.OOMKilled}}", cid]).strip()}
        fin["logs"] = logs
        # error lines in application logs
        fin["app_error_lines"] = {s: sum(1 for l in sh(["docker", "logs", self.cid_of(s)], check=False).splitlines()
                                         if '"level": "ERROR"' in l or '"level":"ERROR"' in l) for s in ("api", "worker")}
        # backup + restore drill (the real scripts)
        t = time.time()
        b = subprocess.run([str(DEPLOY / "backup/backup.sh")], env=self.env, capture_output=True, text=True)
        fin["backup"] = {"exit": b.returncode, "seconds": round(time.time() - t, 1),
                         "bytes": sum(f.stat().st_size for f in (self.work / "backups").rglob("*") if f.is_file())}
        (self.out / "backup.log").write_text(b.stdout + b.stderr)
        t = time.time()
        d = subprocess.run([str(DEPLOY / "backup/restore-drill.sh"), "--identity", str(self.identity)], env=self.env, capture_output=True, text=True)
        (self.out / "drill.log").write_text(d.stdout + d.stderr)
        fin["restore_drill"] = {"exit": d.returncode, "seconds": round(time.time() - t, 1)}
        try:
            fin["drill_last"] = json.loads((self.work / "state/drill-last.json").read_text())
        except (OSError, ValueError):
            pass
        m = subprocess.run([str(DEPLOY / "monitor/monitor.sh")], env=self.env, capture_output=True, text=True)
        fin["monitor_final"] = {"exit": m.returncode, "out": (m.stdout + m.stderr)[-3000:]}
        self.final = fin
        (self.out / "final.json").write_text(json.dumps(fin, indent=1, default=str))
        self.log(f"final checks: invariant exit {r.returncode}, backup exit {b.returncode}, drill exit {d.returncode}")

    def write_summary(self) -> None:
        s = {"events": self.events, "chaos": getattr(self, "chaos_results", []), "monitor_runs": self.mon_runs,
             "total_seconds": round(time.time() - self.t0)}
        (self.out / "summary.json").write_text(json.dumps(s, indent=1, default=str))

    def teardown(self) -> None:
        self.log("teardown")
        try:
            self.compose("--profile", "tools", "--profile", "ops", "down", "-v", "--remove-orphans", check=False)
        except Exception as exc:  # noqa: BLE001
            self.log(f"teardown error {exc}")
        sh(["docker", "rmi", "-f", "yapbet-bench-load:local"], check=False)
        # keep logs/JSON as evidence; drop throwaway keys, identities and the (encrypted) backup data
        for d in ("secrets", "smtp", "audit-heads", "backups", "outbox"):
            shutil.rmtree(self.work / d, ignore_errors=True)
        for f in self.work.glob("*.identity"):
            f.unlink()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", default=str(Path.home() / "Projects/YapBet-evidence/alpha-512" / f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"))
    ap.add_argument("--project", default="yb512bench")
    ap.add_argument("--subnet", default="96")
    ap.add_argument("--port", type=int, default=18096)
    ap.add_argument("--users", type=int, default=16)
    ap.add_argument("--idle", type=float, default=120)
    ap.add_argument("--baseline", type=float, default=15, help="minutes")
    ap.add_argument("--burst", type=float, default=5)
    ap.add_argument("--recovery", type=float, default=8)
    ap.add_argument("--chaos", type=float, default=8)
    ap.add_argument("--monitor-every", type=float, default=300)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--keep", action="store_true", help="debug: stop after the setup phase and leave the stack running")
    a = ap.parse_args()
    if a.smoke:
        a.idle, a.baseline, a.burst, a.recovery, a.chaos, a.monitor_every = 20, 1.5, 1, 1, 4.5, 60
    Bench(a).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
