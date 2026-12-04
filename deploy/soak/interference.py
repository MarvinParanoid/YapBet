#!/usr/bin/env python3
"""Co-hosting interference for the soak (D126): emulates the other apps on the candidate VPS.

Holds MEM_MIB of RESIDENT memory (touched pages, re-touched every minute so the kernel cannot treat them as cold) and
burns CPU intermittently: bursts of BURST_S seconds on BURST_THREADS threads at random intervals around PERIOD_S.
Everything is logged as JSON lines so the soak evidence shows what the neighbour did.  No network, no disk.

  env: MEM_MIB=680  PERIOD_S=300  BURST_S=45  BURST_THREADS=1  DURATION_S=0 (0 = until stopped)  SEED=1
"""

from __future__ import annotations

import json
import os
import random
import signal
import threading
import time

MEM_MIB = int(os.environ.get("MEM_MIB", "680"))
PERIOD_S = float(os.environ.get("PERIOD_S", "300"))
BURST_S = float(os.environ.get("BURST_S", "45"))
THREADS = int(os.environ.get("BURST_THREADS", "1"))
DURATION_S = float(os.environ.get("DURATION_S", "0"))
rng = random.Random(int(os.environ.get("SEED", "1")))
stop = threading.Event()


def log(**kw: object) -> None:
    print(json.dumps({"ts": round(time.time(), 1), **kw}), flush=True)


def burn(until: float) -> None:
    x = 0
    while time.monotonic() < until and not stop.is_set():
        for _ in range(20000):
            x = (x * 1103515245 + 12345) & 0xFFFFFFFF


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    chunks = [bytearray(1024 * 1024) for _ in range(MEM_MIB)]
    for c in chunks:
        c[::4096] = b"\x01" * len(c[::4096])  # touch every page
    log(event="memory_held", mib=MEM_MIB)
    start = time.monotonic()
    last_touch = start
    while not stop.is_set() and (DURATION_S == 0 or time.monotonic() - start < DURATION_S):
        wait = rng.uniform(0.5 * PERIOD_S, 1.5 * PERIOD_S)
        end_wait = time.monotonic() + wait
        while time.monotonic() < end_wait and not stop.is_set():
            time.sleep(1)
            if time.monotonic() - last_touch >= 60:
                for c in chunks:
                    c[::4096] = b"\x02" * len(c[::4096])
                last_touch = time.monotonic()
        if stop.is_set():
            break
        until = time.monotonic() + BURST_S
        log(event="cpu_burst_start", seconds=BURST_S, threads=THREADS)
        ts = [threading.Thread(target=burn, args=(until,)) for _ in range(THREADS)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        log(event="cpu_burst_end")
    log(event="stopped")


if __name__ == "__main__":
    main()
