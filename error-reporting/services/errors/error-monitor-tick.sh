#!/usr/bin/env bash
# Cron runs this every ten minutes. It starts an error-routine turn only when a ticket needs work,
# and the lock stops a new turn from starting while an hour-long one is still running.
set -uo pipefail

LOCK=$HOME/routine-logs/error-monitor.lock
mkdir -p $HOME/routine-logs

REPO=$(python3 -c "import json,os;print(json.load(open(os.path.expanduser('~/error-reporter/config.json'))).get('errors_repo',''))" 2>/dev/null)
[ -n "$REPO" ] || exit 0

# Wakes a turn for claimable tickets and, separately, for claims left by a run that died. Labels:
# auto-report, maintenance and tooling (a comma means OR); an unlabeled ticket is never seen here.
OPEN=$(gh issue list --repo "$REPO" --state open \
  --search 'label:auto-report,maintenance,tooling -label:unresolved -label:in-progress' \
  --limit 1 --json number --jq length 2>/dev/null)

# A turn is capped at an hour, so a claim older than 90 minutes belongs to no
# live run. Anything younger is left alone: a run mid-flight is not a dead one.
STALE_BEFORE=$(date -u -d '90 minutes ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)
if [ -n "$STALE_BEFORE" ]; then
  STALE=$(gh issue list --repo "$REPO" --state open \
    --search "label:auto-report,maintenance,tooling label:in-progress -label:unresolved updated:<$STALE_BEFORE" \
    --limit 1 --json number --jq length 2>/dev/null)
else
  STALE=0
fi

# Also wakes a turn for a parked auto-report or tooling ticket untouched for 12 hours, since its
# blocker may have cleared. in-progress is not excluded, so a re-check that died is picked up too.
RECHECK_BEFORE=$(date -u -d '12 hours ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)
if [ -n "$RECHECK_BEFORE" ]; then
  PARKED=$(gh issue list --repo "$REPO" --state open \
    --search "label:auto-report,tooling label:unresolved updated:<$RECHECK_BEFORE" \
    --limit 1 --json number --jq length 2>/dev/null)
else
  PARKED=0
fi

# Writes what this tick saw for the server feed, which proves the routine is alive on a quiet queue.
# Unanswered queries write nothing: a failed read is not an empty queue.
TICK=$HOME/routine-logs/error-monitor.tick.json
if [ -n "${OPEN:-}" ] && [ -n "${STALE:-}" ] && [ -n "${PARKED:-}" ]; then
  printf '{"at": %s, "open": %s, "stale": %s, "parked": %s}\n' "$(date -u +%s)" "$OPEN" "$STALE" "$PARKED" > "$TICK.tmp" \
    && mv "$TICK.tmp" "$TICK"
fi

[ "${OPEN:-0}" -gt 0 ] || [ "${STALE:-0}" -gt 0 ] || [ "${PARKED:-0}" -gt 0 ] || exit 0

exec flock -n -E 75 "$LOCK" $HOME/bin/error-monitor-run.sh
