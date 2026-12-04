#!/usr/bin/env bash
# Reports a repair whose runner died (reboot, kill, never started), then starts the next queued
# repair: a failure that came in while another repair ran. Cron runs it every 5 minutes.
# Neither step needs a credential to look, so the usual case, nothing pending, never opens the vault.
set -uo pipefail

LOGS=$HOME/routine-logs
DELIVER=$HOME/bin/routine-deliver.py
WITH=$HOME/bin/with-credential.py

if python3 "$DELIVER" --overdue "$LOGS" >/dev/null 2>&1; then
  MAIL_CRED=$(python3 "$HOME/bin/mtoa_config.py" get notify.mail_credential resend-api-key)
  "$WITH" "$MAIL_CRED"=RESEND_API_KEY \
    -- python3 "$DELIVER" --sweep "$LOGS" 2>&1 \
    | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  repair-sweep  |" >> "$LOGS/deliver.log"
fi

# After the sweep, so a dead repair's slot is free. The repair it starts gets the mail key
# from its own runner, never from here.
python3 "$DELIVER" --drain "$LOGS" 2>&1 \
  | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  repair-queue  |" >> "$LOGS/deliver.log"
CODE=${PIPESTATUS[0]}
# routine-deliver.py closes this routine's own ticket only on a run whose log it reads as ok, and
# that takes a status line: without one a single sweep failure would leave a ticket open for good.
[ "$CODE" -eq 0 ] && echo "ROUTINE-STATUS: ok swept any repair whose runner is gone and started the next one queued"
exit "$CODE"
