#!/usr/bin/env bash
# Weekly memory prune (cron from Sunday evening, hourly until it is done, through routine-run.py).
# The notes live on the Mac: MemoryPruneService.py pulls copies, a Claude turn prunes the copies,
# and the service checks the result and sends back only files nobody changed on the Mac meanwhile.
set -uo pipefail

ID=memory-prune
HOME_DIR=/home/sunday/memory-prune
PROMPT=$HOME_DIR/memory-prune.prompt.md
SERVICE=$HOME_DIR/memory_prune.py
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-2700}

mkdir -p "$LOGS" "$HOME_DIR"
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
DUE=$(python3 "$SERVICE" due) || attention "whether a prune is due could not be read"
if [ "$DUE" = done ]; then echo "done this week"; echo "ROUTINE-STATUS: ok"; exit 0; fi
if ! python3 "$SERVICE" pull; then
  [ "$DUE" = late ] && attention "no prune in over 9 days, because the Mac has not answered"
  echo "the Mac does not answer; the next hour tries again"; echo "ROUTINE-STATUS: ok"; exit 0
fi
cd "$HOME_DIR/work" || attention "the copies could not be opened"
timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < "$PROMPT" > "$LOG" 2>&1
TURN=$?
tail -c 1200 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +9 | xargs -r rm -f
[ "$TURN" -eq 0 ] || attention "the prune's turn ended with exit $TURN, so nothing was sent to the Mac"
python3 "$SERVICE" push || attention "the pruned notes were not all sent to the Mac; the lines above say which"
# A folder the prune could not bring under its cap is raised, not only written in its log.
OVER=$(python3 "$SERVICE" over) || attention "whether the notes are under their caps could not be read"
[ -z "$OVER" ] || attention "notes still over their cap after the prune: $(echo "$OVER" | paste -sd ';' - | sed 's/;/; /g')"
echo "ROUTINE-STATUS: ok"
