#!/usr/bin/env bash
# The notes live on the Mac mini: the turn prunes copies, and a folder with a file changed there meanwhile
# is not sent back.
set -uo pipefail

ID=memory-prune
HOME_DIR=/home/sunday/memory-prune
PROMPT=$HOME_DIR/memory-prune.prompt.md
SERVICE=$HOME_DIR/memory_prune.py
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-2700}
# The local model's wait and try come first and have their own time (routine-run.py); Claude keeps this limit.
export ROUTINE_CLAUDE_SECONDS=$LIMIT
[ "${LOCAL_FIRST:-}" = off ] || LIMIT=$((LIMIT + ${LOCAL_FIRST_ROOM:-0}))

mkdir -p "$LOGS" "$HOME_DIR"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
# CLAUDE.md is counted on every run, a done week included, and raised at the end of the run.
LONG=$(python3 "$SERVICE" rules) || attention "CLAUDE.md's lines could not be counted"
rules_over() { [ -z "$LONG" ] || attention "$(echo "$LONG" | paste -sd ';' - | sed 's/;/; /g')"; }
DUE=$(python3 "$SERVICE" due) || attention "whether a prune is due could not be read"
if ! python3 "$SERVICE" pull; then
  # The off-Pi watch already raises a Mac mini that stops answering, so it is not raised twice.
  echo "the Mac mini does not answer; the next hour tries again"; rules_over; echo "ROUTINE-STATUS: ok"; exit 0
fi
# A done week still prunes when a note added since has put a folder over its cap: the cap holds every day,
# not only on the weekly window.
if [ "$DUE" = done ]; then
  OVER=$(python3 "$SERVICE" over) || attention "whether the notes are under their caps could not be read"
  if [ -z "$OVER" ]; then echo "done this week, every folder under its cap"; rules_over; echo "ROUTINE-STATUS: ok"; exit 0; fi
  echo "done this week, but $(echo "$OVER" | paste -sd ';' - | sed 's/;/; /g'), so it prunes again"
fi
cd "$HOME_DIR/work" || attention "the copies could not be opened"
timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < <(printf '[SCHEDULED TASK memory-prune]\n\n'; cat "$PROMPT") > "$LOG" 2>&1
TURN=$?
tail -c 1200 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +9 | xargs -r rm -f
[ "$TURN" -eq 0 ] || attention "the prune's turn ended with exit $TURN, so nothing was sent to the Mac mini"
python3 "$SERVICE" push || attention "the pruned notes were not all sent to the Mac mini; the lines above say which"
# A folder the prune could not bring under its cap is raised, not only written in its log.
OVER=$(python3 "$SERVICE" over) || attention "whether the notes are under their caps could not be read"
[ -z "$OVER" ] || attention "notes still over their cap after the prune: $(echo "$OVER" | paste -sd ';' - | sed 's/;/; /g')${LONG:+; $(echo "$LONG" | paste -sd ';' - | sed 's/;/; /g')}"
rules_over
echo "ROUTINE-STATUS: ok"
