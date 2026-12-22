#!/usr/bin/env bash
# The Systems Judge's daily ear: one turn rules on each new message the owner typed in a Claude chat and
# opens tickets for what a system should learn from it. This script, not the turn, counts the rulings.
set -uo pipefail

ID=owner-corrections
HOME_DIR=/home/sunday/systems-judge
PROMPT=$HOME_DIR/$ID.prompt.md
# Its own checkout, so it never moves the weekly pass's branch.
REPO=$HOME_DIR/corrections-checkout
WORK=$HOME_DIR/corrections-work
SERVICE=error-reporting/services/systems/CorrectionService.py
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-3600}
export CORRECTIONS_STATE=$HOME_DIR/corrections.jsonl
# The count proves every message was ruled on, not that a ruling is right, so the local model never makes them.
export LOCAL_FIRST=off

mkdir -p "$LOGS" "$WORK"
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")
attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
[ -d "$REPO/.git" ] || gh repo clone bradley-t-t/intelligence "$REPO" -- -q || attention "the repo could not be cloned"
cd "$REPO" || attention "$REPO could not be opened"
git fetch -q origin && git checkout -q -f --detach origin/main && git clean -fdq || attention "main could not be read"

rm -f "$WORK/messages.json" "$WORK/rulings.json"
GOT=$(python3 "$SERVICE" collect "$WORK") || attention "the owner's messages could not be read: $(tail -1 <<<"$GOT")"
echo "$GOT"
# The Mac mini never sleeps, so it not answering is a fault. A closed MacBook or PC is read the next day.
grep -q '^not read:.*Mac mini' <<<"$GOT" && MINI="the Mac mini's chats could not be read"
if grep -qx 'waiting: 0' <<<"$GOT"; then
  [ -z "${MINI:-}" ] || attention "$MINI"
  echo "ROUTINE-STATUS: ok"; exit 0
fi

timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < <(printf '[SCHEDULED TASK %s]\n\n' "$ID"; cat "$PROMPT"; printf '\nThe folder is %s\n' "$WORK") > "$LOG" 2>&1
TURN=$?
tail -c 1200 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +15 | xargs -r rm -f

git checkout -q -f --detach origin/main
COUNT=$(python3 "$SERVICE" check "$WORK") || attention "the rulings could not be counted"
echo "$COUNT"
[ "$TURN" -eq 0 ] || attention "the turn ended with exit $TURN; $(tail -1 <<<"$COUNT")"
FAULTS=$(grep '^fault: ' <<<"$COUNT" | sed 's/^fault: //' | paste -sd';' -)
[ -z "$FAULTS" ] || attention "$FAULTS"
grep -qx 'unruled: 0' <<<"$COUNT" || attention "messages were left with no ruling, $(tail -1 <<<"$COUNT")"
[ -z "${MINI:-}" ] || attention "$MINI"
echo "ROUTINE-STATUS: ok"
