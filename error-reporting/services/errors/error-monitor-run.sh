#!/usr/bin/env bash
# One error-routine turn. error-monitor-tick.sh starts it only when one is due.
# The safety marker and the output format are stamped in here, so no runner can leave them out.
set -uo pipefail

ID=error-monitor
PROMPT=$HOME/error-monitor/error-monitor.prompt.md
LOGS=$HOME/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"

mkdir -p "$LOGS"
set -a
[ -r $HOME/.claude/config/machine.env ] && . $HOME/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

if [ ! -f "$PROMPT" ]; then
  echo "$ID: no prompt at $PROMPT" | tee "$LOG"
  exit 1
fi

# The turn works these tickets and no others, so what one session can cost is settled before it starts.
if ! TAKEN=$(python3 "$HOME/error-reporter/ErrorMonitorQueueService.py" take 2>"$LOG"); then
  echo "$ID: the queue could not be read" | tee -a "$LOG"
  exit 1
fi
rm -f "$LOG"
[ -n "$TAKEN" ] || exit 0

# The turn cannot see its own clock, so both deadlines go in as UTC times it can check with date -u.
# The last ten minutes are kept back for reading claimed tickets back and printing the status line.
CAP=3600
# The local model's wait and try come first and have their own time (routine-run.py); Claude keeps this limit.
export ROUTINE_CLAUDE_SECONDS=$CAP
[ "${LOCAL_FIRST:-}" = off ] || CAP=$((CAP + ${LOCAL_FIRST_ROOM:-0}))
RESERVE=600
DEADLINE=$(date -u -d "+$CAP seconds" +%Y-%m-%dT%H:%M:%SZ)
RETURN_BY=$(date -u -d "+$((CAP - RESERVE)) seconds" +%Y-%m-%dT%H:%M:%SZ)

# The prompt as this owner's profile fills it in. A prompt that cannot be
# filled is not run half-filled.
if ! python3 "$HOME/bin/owner_config.py" render "$PROMPT" "$ID" > "$LOGS/$ID.prompt.body"; then
  echo "$ID: the prompt could not be filled from the profile" | tee "$LOG"
  exit 1
fi

# What the turn prints is a log. A script reads its last line and nothing else,
# so the contract is stamped in front of the prompt.
OUTPUT_IS_A_LOG=$(cat <<'TXT'
[WHAT YOU PRINT IS A LOG, NOT A REPLY TO A PERSON. Nobody is watching a screen
at the other end of this turn. Your output goes to a log file, and a script
reads its last line and nothing else. Do not format it as a chat reply: no bold
verdict, no labelled summary lines, no fenced blocks. Write plain prose, as much
of it as the run is worth, and finish with the ROUTINE-STATUS line this prompt
asks for as the very last thing you print. A run with no status line is read
here as a turn that died. Nothing here is a reply to a person either, so the
draft check a CLAUDE.md asks for does not apply to it: do not run one, and never
hold back this log or its status line because something judged it unprompted.]
TXT
)

{
  printf '[SCHEDULED TASK %s] [THIS TURN IS KILLED AT %s. EVERY WORKER RETURNS BY %s.]\n\n' \
    "$ID" "$DEADLINE" "$RETURN_BY"
  printf '[THE TICKETS OF THIS TURN, AND NO OTHERS: %s]\n\n' "$TAKEN"
  printf '%s\n\n' "$OUTPUT_IS_A_LOG"
  cat "$LOGS/$ID.prompt.body"
} > "$LOGS/$ID.prompt"

# Set here, not machine-wide, so a session started by hand is unaffected. This routine lands fixes
# on live sites, so it uses the strongest model.
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}

# Print mode kills background workers ten minutes after the main turn ends, which cut runs off
# mid-fix. Zero turns that off, so the timeout below is the only limit.
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0

timeout "$CAP" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < "$LOGS/$ID.prompt" > "$LOG" 2>&1
STATUS=$?

# Print mode writes its log only when the turn ends, so a turn the timeout kills leaves it empty.
# Then the transcript's last exchanges are appended; a log that has output is left alone.
if [ "$STATUS" -eq 124 ] && [ ! -s "$LOG" ]; then
  python3 $HOME/bin/routine-salvage.py "$LOG" "$CAP" >> "$LOG" 2>&1 \
    || echo "no transcript recovered" >> "$LOG"
fi

# Files a ticket only when needed (rules in routine-deliver.py); its result is logged.
python3 $HOME/bin/routine-deliver.py "$ID" "$STATUS" "$LOG" 2>&1 \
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
