#!/usr/bin/env bash
# Cron runs this every ten minutes. It starts an error-routine turn only when
# ErrorMonitorQueueService.py says one is due, and the lock lets one run at a time.
set -uo pipefail

LOCK=$HOME/routine-logs/error-monitor.lock
mkdir -p $HOME/routine-logs

REPO=$(python3 -c "import json,os;print(json.load(open(os.path.expanduser('~/error-reporter/config.json'))).get('errors_repo',''))" 2>/dev/null)
[ -n "$REPO" ] || exit 0

# A ticket ruled no defect is meant to be closed by the turn that ruled it. One left open with
# no-defect as its only label is read by no search below, and the verdict service keeps a ruling
# only from a closed ticket, so it is closed here.
for NUMBER in $(tickets issue list --repo "$REPO" --state open --search 'label:no-defect' --limit 50 \
    --json number,labels --jq '.[] | select([.labels[].name] == ["no-defect"]) | .number' 2>/dev/null); do
  tickets issue close "$NUMBER" --repo "$REPO" --reason "not planned" \
    --comment "Ruled no defect; closed." >/dev/null 2>>"$HOME/routine-logs/stalls.log"
done

# Counts the stalls and labels them (StallService.py), before the queue below is read.
STALLS=$($HOME/bin/stalls.py sync 2>>"$HOME/routine-logs/stalls.log")
[ -n "$STALLS" ] || STALLS=null

# Keeps the waiting list and closes what a script can prove, then says what this tick saw for the server feed,
# which proves the routine is alive on a quiet queue. A failed read writes nothing: it is not an empty queue.
QUEUE=$HOME/error-reporter/ErrorMonitorQueueService.py
TICK=$HOME/routine-logs/error-monitor.tick.json
SEEN=$(python3 "$QUEUE" sync 2>>"$HOME/routine-logs/stalls.log")
if [ -n "$SEEN" ]; then
  printf '%s, "stalls": %s}\n' "${SEEN%\}}" "$STALLS" > "$TICK.tmp" && mv "$TICK.tmp" "$TICK"
fi

DUE=$(python3 "$QUEUE" peek 2>>"$HOME/routine-logs/stalls.log")
[ -n "$DUE" ] || exit 0

# A stall is settled by judging that no route is left, which the local model is not trusted with.
case $DUE in *'"stalled": true'*) export LOCAL_FIRST=off ;; esac
exec flock -n -E 75 "$LOCK" $HOME/bin/error-monitor-run.sh
