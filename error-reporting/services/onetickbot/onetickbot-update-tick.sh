#!/usr/bin/env bash
# Cron runs this every three minutes. It starts a run only when RuneLite has a client for a new
# OSRS revision that main, the Mac or the PC lacks; the lock stops a second run during a long one.
set -uo pipefail
LOCK=/home/sunday/routine-logs/onetickbot-update.lock
mkdir -p /home/sunday/routine-logs
exec flock -n -E 75 "$LOCK" bash -c '
  python3 /home/sunday/onetickbot-update/onetickbot_update.py --tick \
    >> /home/sunday/routine-logs/onetickbot-update-tick.log 2>&1 || exit 0
  exec /home/sunday/bin/onetickbot-update-run.sh'
