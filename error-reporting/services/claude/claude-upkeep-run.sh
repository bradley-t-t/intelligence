#!/usr/bin/env bash
# Updates Claude Code at 1:50, 7:50, 13:50 and 19:50, then runs the sync, which sees that version,
# and counts chat sessions on the Pi and both Macs running past their time budget.
# Cron runs this under the id claude-sync, the id the sync reports under, so a problem shows once.
set -uo pipefail

LOGS=$HOME/routine-logs
BIN=$HOME/bin
PROBLEMS=()
FAILED=0

# Keeps each script's problem (its attention line this run, or a non-zero exit), or the "ok"
# printed below would be the last status line routine-run.py sees.
state() { echo "$(readlink -f "$1" 2>/dev/null) $({ wc -c < "$1"; } 2>/dev/null)"; }
step() {
  local what=$1 id=$2 rc line="" log before
  log="$LOGS/$id-latest.log"
  shift 2
  before=$(state "$log")
  "$@"
  rc=$?
  [ "$rc" -eq 0 ] || FAILED=1
  [ "$(state "$log")" != "$before" ] && line=$(grep -a '^ROUTINE-STATUS:' "$log" | tail -1)
  case "$line" in
    "ROUTINE-STATUS: attention"*) PROBLEMS+=("$what: ${line#ROUTINE-STATUS: attention }") ;;
    *) [ "$rc" -eq 0 ] || PROBLEMS+=("$what exited $rc") ;;
  esac
}

case "$(date +%-H)" in
  1|7|13|19) step "Claude Code update" claude-update "$BIN/claude-update-tick.sh" ;;
esac

step "Claude sync" claude-sync "$BIN/claude-sync-run.sh"
step "Overdue sessions" session-overdue /usr/bin/python3 "$BIN/session-overdue.py" > /dev/null
"$BIN/private-sync.sh" || PROBLEMS+=("the private folder did not reach the Mac mini")

if [ ${#PROBLEMS[@]} -eq 0 ]; then
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
echo "ROUTINE-STATUS: attention $(IFS=';'; echo "${PROBLEMS[*]}" | cut -c1-900)"
exit $FAILED
