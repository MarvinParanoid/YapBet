"""PID 1 of the benchmark stack container (PRELIMINARY PROXY harness; not production tooling).

Modes
  init   one-shot, run in an UNLIMITED sibling container: generate secrets, initdb, bootstrap, migrate, install the
         test clock, seed members/communities/funds, stop PostgreSQL cleanly. Not part of the measured budget.
  run    the measured stack: PostgreSQL, API (yapbet-api), worker (yapbet-worker) and Caddy (static demo/ + /api proxy)
         as children of this process inside ONE cgroup. A child that exits is restarted after 1 s (the equivalent of a
         Docker `restart: unless-stopped` policy). Child output is relayed to stdout and counted per process
         (/state/logbytes.json); start/exit events go to /state/events.jsonl.

This supervisor is the only harness code inside the measured cgroup (stdlib only, a few MiB); report it separately.
"""

from __future__ import annotations

import json
import os
import secrets
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path

PGDATA = os.environ.get("PGDATA", "/pgdata/data")
STATE = Path("/state")
SECRETS = STATE / "secrets"
OUTBOX = Path("/outbox")
SOCKET_DIR = "/var/run/postgresql"
YAP = 1_000_000

LOGIN_ROLES = ("yapbet_migrator", "yapbet_app_login", "yapbet_maintenance_login", "yapbet_gateway_login",
               "yapbet_readonly_login")


def env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def pg_settings() -> list[str]:
    """Conservative PostgreSQL settings for a small VPS (documented in docs/research/standalone-benchmark.md §3)."""
    s = {
        "listen_addresses": "*",
        "max_connections": env("BENCH_PG_MAX_CONNECTIONS", "30"),
        "shared_buffers": env("BENCH_PG_SHARED_BUFFERS", "192MB"),
        "effective_cache_size": env("BENCH_PG_EFFECTIVE_CACHE_SIZE", "512MB"),
        "work_mem": env("BENCH_PG_WORK_MEM", "4MB"),
        "maintenance_work_mem": env("BENCH_PG_MAINTENANCE_WORK_MEM", "48MB"),
        "max_wal_size": env("BENCH_PG_MAX_WAL_SIZE", "512MB"),
        "min_wal_size": "80MB",
        "checkpoint_timeout": "5min",
        "checkpoint_completion_target": "0.9",
        "wal_level": "replica",  # as deployment-and-operations.md §3 (archiving itself is NOT run here)
        "max_wal_senders": "0",
        "autovacuum_max_workers": "2",
        "max_parallel_workers_per_gather": "0",  # one vCPU: no parallel query
        "max_worker_processes": "4",
        "jit": "off",
        "timezone": "UTC",
        "log_timezone": "UTC",
        "log_min_duration_statement": "1000",
        "log_checkpoints": "on",
        "log_line_prefix": "%m-%p-",
        "synchronous_commit": "on",
        "fsync": "on",
        "full_page_writes": "on",
        "track_io_timing": "off",
        "unix_socket_directories": SOCKET_DIR,
    }
    return [a for k, v in s.items() for a in ("-c", f"{k}={v}")]


def rate_limit_override() -> str:
    """Every catalog limit multiplied by 1000 (same window): the load generator comes from ONE address and a few
    hundred members; the counters are still written, so the write cost stays."""
    code = (
        "from yapbet.platform.limits import CATALOG;"
        "import os;mode=os.environ.get('BENCH_RATE_LIMIT_MODE','login');"
        "print(','.join(f'{n}={r.count * 1000}/{int(r.window.total_seconds())}' for n, r in CATALOG.items() "
        "if mode=='all' or n.startswith(('login.','code_wrong.'))))"
    )
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()


def app_env(*, socket: bool) -> dict[str, str]:
    host = f"?host={SOCKET_DIR}" if socket else ""
    netloc = "localhost" if socket else "127.0.0.1:5432"

    def url(role: str) -> str:
        return f"postgresql://{role}@{netloc}/yapbet{host}"

    e = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_")}
    e.update({
        "YAPBET_ENVIRONMENT": "development",  # the test clock is installed (yb_now = clock_timestamp + offset)
        "YAPBET_LOG_LEVEL": env("BENCH_LOG_LEVEL", "INFO"),
        "YAPBET_SERVICE_VERSION": "bench",
        "YAPBET_APP_DATABASE_URL": url("yapbet_app_login"),
        "YAPBET_APP_DATABASE_PASSWORD_FILE": str(SECRETS / "yapbet_app_login.password"),
        "YAPBET_MAINTENANCE_DATABASE_URL": url("yapbet_maintenance_login"),
        "YAPBET_MAINTENANCE_DATABASE_PASSWORD_FILE": str(SECRETS / "yapbet_maintenance_login.password"),
        "YAPBET_MIGRATE_DATABASE_URL": url("yapbet_migrator"),
        "YAPBET_MIGRATE_DATABASE_PASSWORD_FILE": str(SECRETS / "yapbet_migrator.password"),
        "YAPBET_BOOTSTRAP_DATABASE_URL": f"postgresql://postgres@localhost/yapbet?host={SOCKET_DIR}",
        "YAPBET_BOOTSTRAP_SECRETS_DIR": str(SECRETS),
        "YAPBET_SESSION_KEY_FILE": str(SECRETS / "k_session.hex"),
        "YAPBET_MEMBER_ID_KEY_FILE": str(SECRETS / "k_member.hex"),
        "YAPBET_LOG_SIGNING_KEY_FILE": str(SECRETS / "log-signing.key"),
        "YAPBET_DEPOSIT_CODE_KEY_FILE": str(SECRETS / "k_deposit.keys"),
        "YAPBET_TERMS_VERSION": "2026-12",
        "YAPBET_MIN_AGE": "18",
        "YAPBET_OPERATOR_ID": "yapbet-bench",
        "YAPBET_APP_ORIGIN": "https://yapbet.test",
        "YAPBET_API_HOST": "127.0.0.1",
        "YAPBET_API_PORT": "8000",
        "YAPBET_TRUSTED_PROXIES": "127.0.0.1",
        "YAPBET_OUTBOX_SINK": "file",
        "YAPBET_OUTBOX_SINK_DIR": str(OUTBOX),
        # worker: due-job scan, chain steps effectively off (no gateway/chain in this stack), hourly-or-faster invariants
        "YAPBET_WORKER_POLL_SECONDS": env("BENCH_WORKER_POLL_SECONDS", "5"),
        "YAPBET_CHAIN_POLL_SECONDS": env("BENCH_CHAIN_POLL_SECONDS", "86400"),
        "YAPBET_INVARIANT_INTERVAL_SECONDS": env("BENCH_INVARIANT_INTERVAL_SECONDS", "300"),
        "MALLOC_ARENA_MAX": env("BENCH_MALLOC_ARENA_MAX", "2"),
        "PYTHONUNBUFFERED": "1",
        "PYTHONPATH": "/app/backend",
        "XDG_CONFIG_HOME": "/tmp/caddy-config",
        "XDG_DATA_HOME": "/tmp/caddy-data",
        "GOMEMLIMIT": env("BENCH_CADDY_GOMEMLIMIT", "64MiB"),
    })
    if env("BENCH_RATE_LIMIT_MODE", "login") != "none":
        e["YAPBET_RATE_LIMITS"] = rate_limit_override_cached()
    return e


_RL: list[str] = []


def rate_limit_override_cached() -> str:
    if not _RL:
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("YAPBET_")}
        try:
            _RL.append(rate_limit_override())
        finally:
            os.environ.update(saved)
        print("rate limits relaxed (x1000):", _RL[0].split(",")[:3], "...", flush=True)
    return _RL[0]


def sh(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, text=True, **kw)  # type: ignore[call-overload]


def as_user(user: str, cmd: list[str]) -> list[str]:
    return ["gosu", user, *cmd]


# --- init ------------------------------------------------------------------------------------------------------------------


def make_secrets() -> None:
    SECRETS.mkdir(parents=True, exist_ok=True)
    for role in LOGIN_ROLES:
        (SECRETS / f"{role}.password").write_text("pw-" + secrets.token_hex(16) + "\n")
    for name in ("k_session.hex", "k_member.hex"):
        (SECRETS / name).write_text(secrets.token_hex(32) + "\n")
    (SECRETS / "k_deposit.keys").write_text(f"v1:{secrets.token_hex(32)}\n")
    code = "from yapbet.evidence.log_signing import generate_key_file;import sys;from pathlib import Path;generate_key_file(Path(sys.argv[1]))"
    sh([sys.executable, "-c", code, str(SECRETS / "log-signing.key")])
    for p in SECRETS.iterdir():
        p.chmod(0o640)  # readable by the yapbet group; the directory is closed to others
    os.chown(SECRETS, 0, 10001)
    SECRETS.chmod(0o750)
    for p in SECRETS.iterdir():
        os.chown(p, 0, 10001)


def init() -> int:
    OUTBOX.mkdir(exist_ok=True)
    os.chown(OUTBOX, 10001, 10001)
    if (Path(PGDATA) / "PG_VERSION").exists():
        print("init: data directory already present; nothing to do")
        return 0
    make_secrets()
    Path(PGDATA).parent.mkdir(parents=True, exist_ok=True)
    os.chown(Path(PGDATA).parent, 999, 999)
    sh(as_user("postgres", ["initdb", "-D", PGDATA, "--data-checksums", "--encoding=UTF8", "--locale=C.UTF-8",
                            "--auth-local=trust", "--auth-host=scram-sha-256", "-U", "postgres"]))
    with open(Path(PGDATA) / "pg_hba.conf", "a") as f:
        f.write("host all all 0.0.0.0/0 scram-sha-256\n")  # docker-internal network only (nothing is published)
    sh(as_user("postgres", ["pg_ctl", "-D", PGDATA, "-w", "-o", " ".join(pg_settings()), "-l", "/tmp/init-pg.log", "start"]))
    try:
        admin = env("BENCH_PG_ADMIN_PASSWORD", "")
        psql = as_user("postgres", ["psql", "-h", SOCKET_DIR, "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-qAt"])
        sh([*psql, "-d", "postgres", "-c", "CREATE DATABASE yapbet"])
        if admin:
            sh([*psql, "-d", "postgres", "-c", f"ALTER ROLE postgres PASSWORD '{admin}'"])
        e = app_env(socket=True)
        sh(["yapbet-migrate", "bootstrap"], env=e)
        sh(["yapbet-migrate", "upgrade"], env=e)
        sh([sys.executable, "/app/bench/seed.py"], env=e)
    finally:
        sh(as_user("postgres", ["pg_ctl", "-D", PGDATA, "-w", "-m", "fast", "stop"]))
    print("init: done")
    return 0


# --- run -------------------------------------------------------------------------------------------------------------------


class Child:
    def __init__(self, name: str, cmd: list[str], env_: dict[str, str] | None = None, stop_signal: int = signal.SIGTERM):
        self.name, self.cmd, self.env, self.stop_signal = name, cmd, env_, stop_signal
        self.proc: subprocess.Popen[bytes] | None = None
        self.restart_at = 0.0
        self.bytes = 0
        self.lines = 0
        self.starts = 0
        self.buf = b""

    def spawn(self) -> None:
        self.proc = subprocess.Popen(self.cmd, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
        self.starts += 1
        event(self.name, "start", pid=self.proc.pid, n=self.starts)


def event(name: str, what: str, **extra: object) -> None:
    with open(STATE / "events.jsonl", "a") as f:
        f.write(json.dumps({"t": time.time(), "name": name, "event": what, **extra}) + "\n")


def run() -> int:
    OUTBOX.mkdir(exist_ok=True)
    e = app_env(socket=False)
    e_pg = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_")}
    api_env = {**e, "YAPBET_DB_POOL_MAX": env("BENCH_API_POOL_MAX", "8")}
    worker_env = {**e, "YAPBET_DB_POOL_MAX": env("BENCH_WORKER_POOL_MAX", "4")}
    web_env = {"PATH": os.environ["PATH"], "XDG_CONFIG_HOME": e["XDG_CONFIG_HOME"], "XDG_DATA_HOME": e["XDG_DATA_HOME"],
               "GOMEMLIMIT": e["GOMEMLIMIT"], "HOME": "/tmp"}
    pg = Child("postgres", as_user("postgres", ["postgres", "-D", PGDATA, *pg_settings()]), e_pg, signal.SIGINT)
    api = Child("api", as_user("yapbet", ["yapbet-api"]), api_env)
    worker = Child("worker", as_user("yapbet", ["yapbet-worker"]), worker_env)
    caddy = Child("caddy", as_user("yapbet", ["caddy", "run", "--config", "/app/bench/Caddyfile", "--adapter", "caddyfile"]), web_env)
    children = [pg, api, worker, caddy]
    sel = selectors.DefaultSelector()
    stopping = False

    def on_stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)

    def start(c: Child) -> None:
        c.spawn()
        assert c.proc is not None and c.proc.stdout is not None
        sel.register(c.proc.stdout, selectors.EVENT_READ, c)

    start(pg)
    for _ in range(300):  # wait for PostgreSQL before the processes that need it
        if subprocess.run(["pg_isready", "-q", "-h", "127.0.0.1"]).returncode == 0:
            break
        time.sleep(0.2)
    for c in (api, worker, caddy):
        start(c)
    last_flush = 0.0
    ready_written = False
    while not stopping:
        for key, _ in sel.select(timeout=0.5):
            c: Child = key.data
            chunk = os.read(key.fileobj.fileno(), 65536)  # type: ignore[union-attr]
            if not chunk:
                sel.unregister(key.fileobj)
                continue
            c.bytes += len(chunk)
            c.buf += chunk
            *lines, c.buf = c.buf.split(b"\n")
            c.lines += len(lines)
            for ln in lines:
                sys.stdout.buffer.write(b"[" + c.name.encode() + b"] " + ln + b"\n")
            sys.stdout.buffer.flush()
        now = time.time()
        for c in children:
            if c.proc is not None and c.proc.poll() is not None:
                event(c.name, "exit", code=c.proc.returncode, pid=c.proc.pid)
                c.proc = None
                c.restart_at = now + 1.0
            if c.proc is None and now >= c.restart_at and not stopping:
                start(c)
        if now - last_flush >= 5:
            last_flush = now
            tmp = STATE / "logbytes.json.tmp"
            tmp.write_text(json.dumps({c.name: {"bytes": c.bytes, "lines": c.lines, "starts": c.starts} for c in children}))
            tmp.replace(STATE / "logbytes.json")
            if not ready_written and all(c.proc is not None for c in children):
                (STATE / "ready").write_text(str(now))
                ready_written = True
    for c in reversed(children):
        if c.proc is not None:
            c.proc.send_signal(c.stop_signal)
    deadline = time.time() + 20
    for c in children:
        while c.proc is not None and c.proc.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if c.proc is not None and c.proc.poll() is None:
            c.proc.kill()
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    if mode == "init":
        sys.exit(init())
    if mode == "run":
        (STATE / "ready").unlink(missing_ok=True)
        sys.exit(run())
    sys.exit(f"unknown mode {mode}")
