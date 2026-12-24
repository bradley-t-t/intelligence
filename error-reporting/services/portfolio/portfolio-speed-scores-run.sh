#!/usr/bin/env bash
# One portfolio-speed-scores turn, run by cron at 03:00 Pi time (America/Chicago), a quiet hour.
# The safety marker is stamped in here, so no runner can start a turn without it.
set -uo pipefail

ID=portfolio-speed-scores
PROMPT=/home/sunday/portfolio-speed-scores/portfolio-speed-scores.prompt.md
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"

mkdir -p "$LOGS"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

if [ ! -f "$PROMPT" ]; then
  echo "$ID: no prompt at $PROMPT" | tee "$LOG"
  exit 1
fi

# The output style and the draft check are written for chat replies, and a turn that answers
# one turns its last message into a recap with no status line in it, which the runner reads as a
# turn that died (2026-12-12). So the contract is stamped in front of the prompt.
OUTPUT_IS_A_LOG=$(cat <<'TXT'
[WHAT YOU PRINT IS A LOG, NOT A REPLY TO A PERSON. Nobody is watching a screen
at the other end of this turn. Only your final message reaches the log, and a
script reads its last line and nothing else. Do not format it as a chat reply
and do not put it in your own voice: write the summary this prompt asks for as
plain prose in that final message, never through a command, and finish with the
ROUTINE-STATUS line as the very last thing you print. A run with no status line
is read here as a turn that died. Nothing here is a reply to a person either, so
the draft check a CLAUDE.md asks for does not apply to it: do not run one, and
never hold back this log or its status line because something judged it
unprompted.]
TXT
)

{
  printf '[SCHEDULED TASK %s]\n\n%s\n\n' "$ID" "$OUTPUT_IS_A_LOG"
  cat "$PROMPT"
} > "$LOGS/$ID.prompt"

# The model routines are judged by. Set here rather than on the machine, so an
# interactive session started by hand is unaffected by it.
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}

# A local-model try closes this run on "ok" without measuring anything: on Dec 15 and 16 it
# printed scores it never read and the run met 0 of 83 readings. The run's whole job is the
# readings, so it goes to Claude straight away.
export LOCAL_FIRST=off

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
