#!/usr/bin/env bash
# Counts ~/.claude on every computer against the file conventions. claude-upkeep-run.sh runs it each hour and reads its log.
set -uo pipefail

LOG=$HOME/routine-logs/claude-folder-conventions-latest.log
timeout 900 python3 "$HOME/claude-sync/ClaudeFolderCountService.py" > "$LOG" 2>&1
STATUS=$?
grep -q '^ROUTINE-STATUS:' "$LOG" || echo "ROUTINE-STATUS: attention the count of the Claude folders stopped before it finished (exit $STATUS)" >> "$LOG"
exit $STATUS
