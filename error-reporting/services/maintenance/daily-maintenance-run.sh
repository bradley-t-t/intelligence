#!/usr/bin/env bash
# One daily-maintenance turn, run by cron at 03:00 Pi time (America/Chicago), a quiet hour.
# The safety marker is stamped in here, so no runner can start a turn without it.
set -uo pipefail

ID=daily-maintenance
PROMPT=/home/sunday/daily-maintenance/daily-maintenance.prompt.md
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"

mkdir -p "$LOGS"
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

if [ ! -f "$PROMPT" ]; then
  echo "$ID: no prompt at $PROMPT" | tee "$LOG"
  exit 1
fi

{
  printf '[SCHEDULED TASK %s]\n\n' "$ID"
  cat "$PROMPT"
} > "$LOGS/$ID.prompt"

# The model routines are judged by. Set here rather than on the machine, so an
# interactive session started by hand is unaffected by it.
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}

# The turn gets its deadline as ROUTINE_DEADLINE_EPOCH, so it can finish the release step before
# the timeout kills it. One constant sets both, so they can never disagree.
LIMIT=3600
export ROUTINE_LIMIT="$LIMIT"
export ROUTINE_DEADLINE_EPOCH=$(( $(date +%s) + LIMIT ))

timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < "$LOGS/$ID.prompt" > "$LOG" 2>&1
STATUS=$?

# Delivers without a terminal and emails the owner only when needed (rules in routine-deliver.py).
# The send key goes to that process only, never to the unattended turn; its result is logged.
/home/sunday/bin/with-credential.py taylorurl-resend-api-key=RESEND_API_KEY \
  -- python3 /home/sunday/bin/routine-deliver.py "$ID" "$STATUS" "$LOG" 2>&1 \
  | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  $ID  |" >> "$LOGS/deliver.log"

# A status record a health check can read: silence here looks the same as a clean night.
python3 - "$ID" "$STATUS" "$LOG" <<PY
import json, os, sys, time
routine, status, log = sys.argv[1], int(sys.argv[2]), sys.argv[3]
path = os.path.join(os.path.dirname(log), routine + ".status.json")
json.dump({"routine": routine, "exit": status, "at": time.time(),
           "log": os.path.basename(log)}, open(path, "w"))
PY

ln -sfn "$LOG" "$LOGS/$ID-latest.log"
exit $STATUS
