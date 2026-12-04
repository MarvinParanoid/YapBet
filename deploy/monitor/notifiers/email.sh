#!/usr/bin/env bash
# E-mail through the host's sendmail-compatible MTA.  Needs ALERT_EMAIL_TO; the host must have an MTA (often it does not).
set -euo pipefail
: "${ALERT_EMAIL_TO:?set ALERT_EMAIL_TO}"
subject="[yapbet $ALERT_SEVERITY/$ALERT_STATE] $ALERT_CHECK on $ALERT_HOST"
if command -v sendmail >/dev/null; then
  printf 'To: %s\nSubject: %s\n\n%s\n' "$ALERT_EMAIL_TO" "$subject" "$ALERT_MESSAGE" | sendmail -t
elif command -v mail >/dev/null; then printf '%s\n' "$ALERT_MESSAGE" | mail -s "$subject" "$ALERT_EMAIL_TO"
else echo "email.sh: no sendmail or mail command" >&2; exit 1; fi
"$(dirname "$0")/log.sh"
