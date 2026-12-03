"""Fault injection inside the stack container (``docker exec``): chaos.py api|worker|caddy|postgres-kill9|postgres-int.
Prints the epoch time of the signal. Stdlib only."""

import os
import signal
import sys
import time

TARGETS = {"api": ("yapbet-api", signal.SIGKILL), "worker": ("yapbet-worker", signal.SIGKILL),
           "caddy": ("caddy run", signal.SIGKILL)}


def find(pattern: str) -> int | None:
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode()
        except OSError:
            continue
        if pattern in cmd and "chaos.py" not in cmd:
            return int(pid)
    return None


what = sys.argv[1]
if what.startswith("postgres"):
    pid = int(open("/pgdata/data/postmaster.pid").readline())
    sig = signal.SIGKILL if what == "postgres-kill9" else signal.SIGINT
else:
    pattern, sig = TARGETS[what]
    pid = find(pattern)
    if pid is None:
        sys.exit(f"no process for {what}")
t = time.time()
os.kill(pid, sig)
print(t)
