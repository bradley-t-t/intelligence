#!/usr/bin/env bash
# Reports a repair whose runner died (reboot, kill, never started). Cron runs it every 5 minutes.
# The overdue check needs no credential, so the usual case, nothing pending, never opens the vault.
set -uo pipefail

LOGS=$HOME/routine-logs
DELIVER=$HOME/bin/routine-deliver.py
WITH=$HOME/bin/with-credential.py
MAIL_CRED=$(python3 "$HOME/bin/mtoa_config.py" get notify.mail_credential resend-api-key)

python3 "$DELIVER" --overdue "$LOGS" >/dev/null 2>&1 || exit 0

"$WITH" "$MAIL_CRED"=RESEND_API_KEY \
  -- python3 "$DELIVER" --sweep "$LOGS" 2>&1 \
  | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  repair-sweep  |" >> "$LOGS/deliver.log"
