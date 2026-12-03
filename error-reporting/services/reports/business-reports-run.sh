#!/usr/bin/env bash
# Morning documents in turn (Client Work.pdf, then Pipeline Report.pdf); cron runs it at 6:00.
# The pipeline waits up to 15 minutes for its lock, which the intake holds briefly every 10 minutes.
set -uo pipefail

LOGS=$HOME/routine-logs
BIN=$HOME/bin
mkdir -p "$LOGS"
PROBLEMS=()
FAILED=0

# Runs one script and records its problem: its own attention line from this run, else a
# non-zero exit. Without this, routine-run.py would only see the final "ok".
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

step "client work" client-work flock -n "$LOGS/client-work.lock" "$BIN/client-work-run.sh"
step "pipeline" pipeline flock -w 900 "$LOGS/pipeline.lock" "$BIN/pipeline-run.sh"

if [ ${#PROBLEMS[@]} -eq 0 ]; then
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
echo "ROUTINE-STATUS: attention $(IFS=';'; echo "${PROBLEMS[*]}" | cut -c1-900)"
exit $FAILED
