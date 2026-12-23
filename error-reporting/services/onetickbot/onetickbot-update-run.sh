#!/usr/bin/env bash
# One pass of the OneTickBot update (OneTickBotUpdateService.py, installed as onetickbot_update.py).
# The tick script starts it under the routine's lock only when a step is owed.
set -uo pipefail

ID=onetickbot-update
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"
mkdir -p "$LOGS"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a

# Landing waits on CI and a Claude turn may run inside it, so the cap is wide.
timeout 14400 python3 /home/sunday/onetickbot-update/onetickbot_update.py > "$LOG" 2>&1
STATUS=$?

# A pass stopped by SIGHUP, SIGINT or SIGTERM (a reboot or a restart by hand) is logged, not
# reported: the next tick resumes it. Timeout (124) and SIGKILL (137, likely out of memory) report.
STOPPED=""
case "$STATUS" in
  129|130|143) STOPPED=$((STATUS - 128)) ;;
esac

if [ -n "$STOPPED" ]; then
  # Logged in both places a reader looks, so a quiet stop is still on record.
  printf '%s stopped by signal %s before it finished; the next tick resumes it\n' \
    "$(date -u +%H:%M:%S)" "$STOPPED" >> "$LOG"
  printf '%s  %s  not delivered: stopped by signal %s, resumable, next tick takes it\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$ID" "$STOPPED" >> "$LOGS/deliver.log"
else
  /home/sunday/bin/with-credential.py taylorurl-resend-api-key=RESEND_API_KEY \
    -- python3 /home/sunday/bin/routine-deliver.py "$ID" "$STATUS" "$LOG" 2>&1 \
    | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  $ID  |" >> "$LOGS/deliver.log"
fi

# The record keeps the real exit status whatever was done about it, so a reader
# can still see that the pass was signalled rather than that it ended well.
python3 - "$ID" "$STATUS" "$LOG" "$STOPPED" <<PY
import json, os, sys, time
routine, status, log, stopped = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
path = os.path.join(os.path.dirname(log), routine + ".status.json")
record = {"routine": routine, "exit": status, "at": time.time(),
          "log": os.path.basename(log)}
if stopped:
    record["stopped"] = int(stopped)
json.dump(record, open(path, "w"))
PY

ln -sfn "$LOG" "$LOGS/$ID-latest.log"
# A machine asleep for a day makes a run every fifteen minutes; a week of those
# is plenty to read back.
find "$LOGS" -maxdepth 1 -name "$ID-2*.log" -mtime +7 -delete
[ -n "$STOPPED" ] && exit 0
exit $STATUS
