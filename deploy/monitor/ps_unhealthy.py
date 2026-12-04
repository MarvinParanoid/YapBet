#!/usr/bin/env python3
"""Reads `docker compose ps --all --format json` lines on stdin; prints the services that are not running+healthy."""
import json
import sys

bad = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    c = json.loads(line)
    if c.get("Service") == "migrate":
        continue
    if not (c.get("State") == "running" and c.get("Health", "") in ("healthy", "")):
        bad.append("{}={}/{}".format(c.get("Service"), c.get("State"), c.get("Health") or "-"))
print(",".join(bad))
