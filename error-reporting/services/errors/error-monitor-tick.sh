#!/usr/bin/env bash
# Cron runs this every ten minutes. It starts an error-routine turn only when a ticket needs work,
# and the lock stops a new turn from starting while one is still running.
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

# Wakes a turn for claimable tickets and, separately, for claims left by a run that died. Labels:
# auto-report, maintenance and tooling (a comma means OR); an unlabeled ticket is never seen here.
OPEN=$(tickets issue list --repo "$REPO" --state open \
  --search 'label:auto-report,maintenance,tooling -label:unresolved -label:in-progress' \
  --limit 1 --json number --jq length 2>/dev/null)

# The lock lets one turn run at a time, so a claim older than 90 minutes belongs to no
# live run. Anything younger is left alone: a run mid-flight is not a dead one.
STALE_BEFORE=$(date -u -d '90 minutes ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)
if [ -n "$STALE_BEFORE" ]; then
  STALE=$(tickets issue list --repo "$REPO" --state open \
    --search "label:auto-report,maintenance,tooling label:in-progress -label:unresolved updated:<$STALE_BEFORE" \
    --limit 1 --json number --jq length 2>/dev/null)
else
  STALE=0
fi

# Counts the stalls and labels them (StallService.py). A stalled ticket leaves the 12-hour re-check and
# wakes one turn that tries every route; an alert the owner has not answered is looked at once a week.
STALLS=$($HOME/bin/stalls.py sync 2>>"$HOME/routine-logs/stalls.log")
[ -n "$STALLS" ] || STALLS=null
WEEK_AGO=$(date -u -d '7 days ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)
STALLED=$(tickets issue list --repo "$REPO" --state open --search 'label:stalled -label:in-progress' \
  --limit 1 --json number --jq length 2>/dev/null)
STALLED_DEAD=$(tickets issue list --repo "$REPO" --state open \
  --search "label:stalled label:in-progress updated:<${STALE_BEFORE:-1970-01-01T00:00:00Z}" --limit 1 --json number --jq length 2>/dev/null)
ALERTS=$(tickets issue list --repo "$REPO" --state open \
  --search "label:exhausted updated:<${WEEK_AGO:-1970-01-01T00:00:00Z}" --limit 1 --json number --jq length 2>/dev/null)

# Also wakes a turn for a parked auto-report or tooling ticket whose next check is due, since its blocker
# may have cleared or its proof may be ready (TicketRecheckService.py). A re-check that died is picked up too.
PARKED_JSON=$(python3 $HOME/error-reporter/TicketRecheckService.py 2>>"$HOME/routine-logs/stalls.log")
# A ticket about a retired machine has nothing to re-check until the machine returns. Its hosts come
# from the uptime monitor's site list, where "device" ties a site to a machine.
PARKED=$(PARKED_JSON="$PARKED_JSON" python3 <<'READ_PARKED' 2>/dev/null
import json
import os
from urllib.parse import urlsplit

raw = os.environ.get("PARKED_JSON") or ""
if not raw.strip():
    raise SystemExit(1)


def read(*parts):
    try:
        with open(os.path.join(os.path.expanduser("~"), *parts)) as handle:
            return json.load(handle) or {}
    except (OSError, ValueError, TypeError):
        return {}


retired = {name for name, entry in (read("device-guard", "state.json").get("devices") or {}).items()
           if isinstance(entry, dict) and entry.get("retired")}
gone = [name.lower() for name in retired]
gone += [urlsplit(site.get("url") or "").netloc.lower()
         for site in (read("uptime-monitor", "config.json").get("sites") or [])
         if site.get("device") in retired]
due = [t for t in json.loads(raw)
       if not any(g and g in ((t.get("title") or "") + " " + (t.get("body") or "")).lower() for g in gone)]
print(len(due))
READ_PARKED
)

# Writes what this tick saw for the server feed, which proves the routine is alive on a quiet queue.
# Unanswered queries write nothing: a failed read is not an empty queue.
TICK=$HOME/routine-logs/error-monitor.tick.json
if [ -n "${OPEN:-}" ] && [ -n "${STALE:-}" ] && [ -n "${PARKED:-}" ] && [ -n "${STALLED:-}" ]; then
  printf '{"at": %s, "open": %s, "stale": %s, "parked": %s, "stalled": %s, "stalls": %s}\n' \
    "$(date -u +%s)" "$OPEN" "$STALE" "$PARKED" "$STALLED" "$STALLS" > "$TICK.tmp" \
    && mv "$TICK.tmp" "$TICK"
fi

# Switched off on 2026-12-27 at the owner's word, until it is fixed. Tickets are still filed and counted above,
# but no turn starts. Only the owner's word sets this back to on: no review, repair or result look may, however
# many tickets wait.
ERROR_MONITOR=off
[ "$ERROR_MONITOR" = on ] || exit 0

[ "${OPEN:-0}" -gt 0 ] || [ "${STALE:-0}" -gt 0 ] || [ "${PARKED:-0}" -gt 0 ] \
  || [ "${STALLED:-0}" -gt 0 ] || [ "${STALLED_DEAD:-0}" -gt 0 ] || [ "${ALERTS:-0}" -gt 0 ] || exit 0

# A stall is settled by judging that no route is left, which the local model is not trusted with.
if [ "${STALLED:-0}" -gt 0 ] || [ "${STALLED_DEAD:-0}" -gt 0 ] || [ "${ALERTS:-0}" -gt 0 ]; then
  export LOCAL_FIRST=off
fi
exec flock -n -E 75 "$LOCK" $HOME/bin/error-monitor-run.sh
