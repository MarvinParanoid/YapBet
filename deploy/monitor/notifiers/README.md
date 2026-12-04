# Notifiers

`monitor.sh` calls `$MONITOR_NOTIFIER` (an executable; default `log.sh`) with the alert in the environment:

| variable | value |
|---|---|
| `ALERT_STATE` | `firing` or `resolved` |
| `ALERT_SEVERITY` | `WARN` or `CRIT` (the check's current level) |
| `ALERT_CHECK` | check name (`backup_fresh`, `invariant`, ...) |
| `ALERT_MESSAGE` | one-line detail (never contains secrets) |
| `ALERT_HOST` | host name |

The channel is an owner decision (OPS-D4). Shipped: `log.sh` (file + syslog, always works), `webhook.sh` (JSON POST to
`ALERT_WEBHOOK_URL`: ntfy, Slack-style, Matrix bridge, a generic endpoint), `email.sh` (local `sendmail`/`mail`; needs an
MTA, which the host may not have). Write your own by copying `log.sh`. A notifier that exits non-zero is logged and the
alert is retried at the next change/re-notify. The hosting provider's or an external dead-man's-switch service covers
"the whole host is down", which the host cannot report itself: set `HEARTBEAT_URL`.
