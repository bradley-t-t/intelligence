#!/usr/bin/env bash
# Cron runs this every three minutes. It starts a run only when RuneLite has a client for a new
# OSRS revision that main, the Mac or the PC lacks, or when the hourly look at the jar each machine
# really has is due; the lock stops a second run during a long one.
# The tick exits 0 when a pass is owed and 3 when nothing is. Any other exit is a crash: its tail
# goes into a run log with a ROUTINE-STATUS line, linked as the latest log, and the tick exits with
# it, so routine-run.py files a ticket and closes it on the next clean tick.
set -uo pipefail
LOCK=/home/sunday/routine-logs/onetickbot-update.lock
mkdir -p /home/sunday/routine-logs
exec flock -n -E 75 "$LOCK" bash -c '
  LOGS=/home/sunday/routine-logs
  TICK_LOG=$LOGS/onetickbot-update-tick.log
  MARK=$(stat -c %s "$TICK_LOG" 2>/dev/null || echo 0)
  python3 /home/sunday/onetickbot-update/onetickbot_update.py --tick >> "$TICK_LOG" 2>&1
  CODE=$?
  [ $CODE -eq 0 ] && exec /home/sunday/bin/onetickbot-update-run.sh
  [ $CODE -eq 3 ] && exit 0
  LOG=$LOGS/onetickbot-update-$(date -u +%Y%m%dT%H%M%SZ).log
  { tail -c "+$((MARK + 1))" "$TICK_LOG" | tail -n 20
    echo "ROUTINE-STATUS: attention the OneTickBot tick crashed (exit $CODE), so no update pass can start"
  } > "$LOG"
  ln -sfn "$LOG" "$LOGS/onetickbot-update-latest.log"
  exit $CODE'
