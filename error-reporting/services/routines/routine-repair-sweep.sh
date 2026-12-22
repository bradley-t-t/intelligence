#!/usr/bin/env bash
# Reports a repair whose runner died, then starts the next queued repair; cron, every 5 min.
# Needs no credential to look, so the usual idle run never opens the vault.
set -uo pipefail

LOGS=$HOME/routine-logs
DELIVER=$HOME/bin/routine-deliver.py
WITH=$HOME/bin/with-credential.py

if python3 "$DELIVER" --overdue "$LOGS" >/dev/null 2>&1; then
  MAIL_CRED=$(python3 "$HOME/bin/owner_config.py" get notify.mail_credential resend-api-key)
  "$WITH" "$MAIL_CRED"=RESEND_API_KEY \
    -- python3 "$DELIVER" --sweep "$LOGS" 2>&1 \
    | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  repair-sweep  |" >> "$LOGS/deliver.log"
fi

# After the sweep, so a dead repair's slot is free. The repair it starts gets the mail key
# from its own runner, never from here.
python3 "$DELIVER" --drain "$LOGS" 2>&1 \
  | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  repair-queue  |" >> "$LOGS/deliver.log"
CODE=${PIPESTATUS[0]}

# Once an hour: an open repair ticket no record holds is closed by no clean run, so it is taken
# back here. A read that has gone on failing for hours fails the sweep, so its own ticket says so;
# a GitHub outage of a few minutes answers 2 and the next sweep asks again, because the pass runs
# hourly and nothing is lost by taking a ticket back an hour later.
python3 "$DELIVER" --untracked "$LOGS" 2>&1 \
  | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  repair-untracked  |" >> "$LOGS/deliver.log"
UNTRACKED=${PIPESTATUS[0]}
if [ "$UNTRACKED" -eq 1 ]; then
  echo "ROUTINE-STATUS: attention the open repair tickets have not been readable from GitHub for hours, so one with no record can stay open"
  exit 1
fi
# routine-deliver.py closes this routine's own ticket only on a run whose log it reads as ok, and
# that takes a status line: without one a single sweep failure would leave a ticket open for good.
if [ "$CODE" -eq 0 ]; then
  if [ "$UNTRACKED" -eq 2 ]; then
    echo "ROUTINE-STATUS: ok swept any repair whose runner is gone and started the next one queued; GitHub did not answer the ticket read, which the next sweep asks again"
  else
    echo "ROUTINE-STATUS: ok swept any repair whose runner is gone, started the next one queued and tracked every open ticket"
  fi
fi
exit "$CODE"
