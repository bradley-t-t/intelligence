#!/usr/bin/env bash
# Result reading: at 6 AM and 6 PM a Claude turn reads the results no script can judge, for Job Watch's result check.
# Around it a script counts whether missing loops still get built, and whether Systemizer's default systems still run on the
# Mac mini, so none of them is the one that says it works.
set -uo pipefail

ID=result-reading
HOME_DIR=/home/sunday/job-watch
READING=$HOME_DIR/$ID
PROMPT=$HOME_DIR/result-reader.prompt.md
WATCH=$HOME_DIR/job_watch.py
# routine-run.py brings this checkout to main before every run.
LOOPS=/home/sunday/routine-install/intelligence/error-reporting/services/systems/LoopTicketService.py
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-2400}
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

# The sync's receipt is read, not the ticket list, which can lag the write and miss a ticket just opened.
RECEIPT=$READING/loop-tickets.json
SYNC=$(python3 "$LOOPS" sync --receipt "$RECEIPT" 2>&1) \
  || fault "the loop tickets could not be kept in step with the charts: $(tail -1 <<<"$SYNC")"
tail -1 <<<"$SYNC"
if ! GAP=$(python3 "$LOOPS" gap "$HOME_DIR/loop-gap-history" --receipt "$RECEIPT" 2>&1); then
  SAW=$(grep -E '^(standing|unticketed)' <<<"$GAP" | head -3 | paste -sd';' -)
  # The count can also end on an error without printing either line, so its last line stands in.
  fault "${SAW:-the gap count failed: $(tail -1 <<<"$GAP")}"
fi
echo "$GAP"

# The Mac mini's own record of the default systems. A Mac mini that does not answer is for the machine watch to raise.
UPKEEP=$(ssh -o BatchMode=yes -o ConnectTimeout=15 trenton-mini \
  'cat ~/.local/share/systemizer/upkeep.json || echo "{\"folders\": {}}"' 2>/dev/null | python3 -c '
import json, sys, time
try:
    folders = json.load(sys.stdin)["folders"].values()
except (ValueError, KeyError):
    sys.exit()
kept = next((f for f in folders if "tick" in f and "index" in f), None)
if kept is None:
    print("no timer is set for them")
elif time.time() - kept["tick"] > 86400:
    print("their timer has not run for a day")
else:
    print("; ".join("%s: %s" % (name, str(job.get("said", "it keeps failing"))[:160])
                    for name, job in sorted(kept.get("jobs", {}).items()) if job.get("fails", 0) >= 3))
')
[ -z "$UPKEEP" ] || fault "Systemizer's default systems no longer run well on the Mac mini: $UPKEEP"

if [ "${#FAULTS[@]}" -gt 0 ]; then
  SAID=$(printf '%s; ' "${FAULTS[@]}")
  echo "ROUTINE-STATUS: attention ${SAID%; }"
else
  echo "ROUTINE-STATUS: ok"
fi
