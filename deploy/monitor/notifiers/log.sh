#!/usr/bin/env bash
# Default notifier: append to $STATE_DIR/alerts.log and syslog.  Always available; not a channel anyone is paged on.
STATE_DIR="${STATE_DIR:-/var/lib/yapbet-ops}"; mkdir -p "$STATE_DIR"
line="$(date -u +%Y-%m-%dT%H:%M:%SZ) [$ALERT_STATE] $ALERT_SEVERITY $ALERT_HOST $ALERT_CHECK: $ALERT_MESSAGE"
echo "$line" >> "$STATE_DIR/alerts.log"
command -v logger >/dev/null && logger -t yapbet-monitor -p daemon.warning -- "$line" || true
echo "$line" >&2
