#!/usr/bin/env bash
# JSON POST to $ALERT_WEBHOOK_URL (set in .env): {"state","severity","check","message","host","text"}; "text" is a ready
# one-liner for Slack/Mattermost-style endpoints.  ALERT_WEBHOOK_PLAIN=1 sends the one-liner as the plain body (ntfy).
set -euo pipefail
: "${ALERT_WEBHOOK_URL:?set ALERT_WEBHOOK_URL}"
export TEXT="[$ALERT_STATE] $ALERT_SEVERITY $ALERT_HOST $ALERT_CHECK: $ALERT_MESSAGE"
if [[ "${ALERT_WEBHOOK_PLAIN:-0}" == 1 ]]; then
  curl -fsS -m 15 -H "Title: yapbet $ALERT_CHECK" -d "$TEXT" "$ALERT_WEBHOOK_URL" >/dev/null
else
  body="$(python3 -c 'import json,os;e=os.environ;print(json.dumps({"state":e["ALERT_STATE"],"severity":e["ALERT_SEVERITY"],"check":e["ALERT_CHECK"],"message":e["ALERT_MESSAGE"],"host":e["ALERT_HOST"],"text":e["TEXT"]}))')"
  curl -fsS -m 15 -H 'Content-Type: application/json' -d "$body" "$ALERT_WEBHOOK_URL" >/dev/null
fi
"$(dirname "$0")/log.sh"
