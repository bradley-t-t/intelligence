#!/usr/bin/env bash
# Runs the sync, which also keeps Claude Code and the Claude app current, holds ~/.claude to the file conventions, and counts chat sessions on the Pi and both Macs running past their time budget.
# Cron runs this under the id claude-sync, the id the sync reports under, so a problem shows once.
set -uo pipefail

LOGS=$HOME/routine-logs
BIN=$HOME/bin
PROBLEMS=()
FAILED=0

# Keeps each script's problem, or the "ok" printed below would be the last status line routine-run.py sees.
# A log rewritten in place can keep its size, so state reads its target, its time to the nanosecond and its checksum.
state() { echo "$(readlink -f "$1" 2>/dev/null) $(stat -L -c %y "$1" 2>/dev/null) $({ cksum < "$1"; } 2>/dev/null)"; }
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

step "Claude sync" claude-sync "$BIN/claude-sync-run.sh"
# After the sync, so a file renamed on the Mac mini is already on a machine before its hooks move to the new name.
step "Claude folder conventions" claude-folder-conventions "$BIN/claude-folder-conventions-run.sh"
step "Overdue sessions" session-overdue /usr/bin/python3 "$BIN/session-overdue.py" > /dev/null
"$BIN/private-sync.sh"
PRIVATE=$?
case $PRIVATE in 0 | 2) ;; *) PROBLEMS+=("the private folder was not synced everywhere; claude-upkeep.log says why") ;; esac
# No file name here: this line goes on a ticket.
case $PRIVATE in 2 | 3) PROBLEMS+=("a private file was edited in two places, so both edits are held until they match, see ~/.local/state/private-sync/private-sync.log") ;; esac

if [ ${#PROBLEMS[@]} -eq 0 ]; then
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
echo "ROUTINE-STATUS: attention $(IFS=';'; echo "${PROBLEMS[*]}" | cut -c1-900)"
exit $FAILED
