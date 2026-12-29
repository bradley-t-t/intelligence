#!/usr/bin/env bash
# Result reading: at 6 AM and 6 PM a Claude turn reads the results no script can judge, for Job Watch's result check.
set -uo pipefail

ID=result-reading
HOME_DIR=/home/sunday/job-watch
READING=$HOME_DIR/$ID
PROMPT=$HOME_DIR/result-reader.prompt.md
WATCH=$HOME_DIR/job_watch.py
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-opus}
# Done before 7 AM, when a work routine takes the work browser these readings use.
LIMIT=${ROUTINE_LIMIT:-3300}
# Results one pass reads: every one is read again within three days.
READS_A_PASS=10
# A reading weighs what it saw, so the local model never makes one.
export LOCAL_FIRST=off
# Print mode ends background work ten minutes after the main turn. Zero leaves LIMIT as the only limit.
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0

mkdir -p "$LOGS"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")
# Faults are gathered, so the one status line carries every one of them.
FAULTS=()
fault() { FAULTS+=("$1"); }

rm -rf "$READING" && mkdir -p -m 700 "$READING"
python3 "$WATCH" due "$READS_A_PASS" > "$READING/asked.json" || fault "the results due a reading could not be listed"
# Without setpriv a turn outlives a killed run and works in the folder the next run is using.
setpriv --pdeathsig TERM timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < <(printf '[SCHEDULED TASK %s]\n\n' "$ID"; cat "$PROMPT"; printf '\nThe folder is %s\n' "$READING") > "$LOG" 2>&1 \
  || echo "the reading turn ended early"
tail -c 1200 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +15 | xargs -r rm -f
TAKEN=$(python3 "$WATCH" take "$READING/verdicts.json" "$READING/asked.json") \
  || fault "no result was read: ${TAKEN:-nothing was taken}"
echo "$TAKEN"
# What the turn copied to look at, such as mail and chats, goes with the turn. Its verdicts are kept.
find "$READING" -mindepth 1 -maxdepth 1 ! -name asked.json ! -name verdicts.json -exec rm -rf {} +

if [ "${#FAULTS[@]}" -gt 0 ]; then
  SAID=$(printf '%s; ' "${FAULTS[@]}")
  echo "ROUTINE-STATUS: attention ${SAID%; }"
else
  echo "ROUTINE-STATUS: ok"
fi
