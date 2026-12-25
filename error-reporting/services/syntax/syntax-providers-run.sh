#!/usr/bin/env bash
# One run of the watch over the AI services Syntax talks to (SyntaxProviderService.py), started by cron each night.
set -uo pipefail

ID=syntax-providers
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
# The turns read a service's own words and decide a release, so they never go to the local model.
export LOCAL_FIRST=off

# Three rounds of turns, two builds each and the checks on GitHub fit in this.
timeout 21600 python3 /home/sunday/syntax-providers/syntax_providers.py > "$LOG" 2>&1
STATUS=$?
python3 /home/sunday/bin/routine-deliver.py "$ID" "$STATUS" "$LOG" >> "$LOGS/deliver.log" 2>&1
printf '{"routine": "%s", "exit": %d, "at": %d, "log": "%s"}\n' "$ID" "$STATUS" "$(date +%s)" "${LOG##*/}" > "$LOGS/$ID.status.json"
ln -sfn "$LOG" "$LOGS/$ID-latest.log"
exit "$STATUS"
