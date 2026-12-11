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

# Also wakes a turn for a parked auto-report or tooling ticket whose re-check is due, since its blocker
# may have cleared. The first re-check comes 12 hours after the ticket was parked, and each re-check that
# finds it still blocked doubles the wait, up to a week: a blocker that held at 12, 24 and 48 hours is
# rarely gone by the next 12, and the same unchanged re-check had been run twice a day for a week.
# in-progress is not excluded, so a re-check that died is picked up too. The due list goes to a file the
# turn reads, so the turn re-checks exactly what woke it.
RECHECK_BEFORE=$(date -u -d '12 hours ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null)
if [ -n "$RECHECK_BEFORE" ]; then
  PARKED_JSON=$(gh issue list --repo "$REPO" --state open \
    --search "label:auto-report,tooling label:unresolved updated:<$RECHECK_BEFORE" \
    --limit 50 --json number,title,body,updatedAt,comments 2>/dev/null)
  # A parked ticket whose cause is a machine the device guard has retired has nothing to re-check: the
  # machine stays gone until the owner brings it back, so every twelve hours a worker is spent saying so
  # again. The machine's own hosts come from the uptime monitor's site list, where `device` ties a site to
  # a machine, so a machine retired later needs no change here. An unanswered query still writes nothing.
  PARKED=$(PARKED_JSON="$PARKED_JSON" python3 <<'READ_PARKED' 2>/dev/null
import json
import os
import time
from datetime import datetime
from urllib.parse import urlsplit

DUE_FILE = os.path.join(os.path.expanduser("~"), "routine-logs", "error-monitor.parked-due.json")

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


def blocked_in_a_row(ticket):
    """Still-blocked re-check conclusions since the ticket was last parked, newest first; claim notes skipped."""
    count = 0
    for comment in reversed(ticket.get("comments") or []):
        text = (comment.get("body") or "").lstrip().replace("*", "").lower()
        if text.startswith(("picked up", "re-checking")):
            continue
        if text.startswith("re-check:"):
            text = text[len("re-check:"):].lstrip()
        if not text.startswith("still blocked"):
            break
        count += 1
    return count


def waited(ticket):
    stamp = (ticket.get("updatedAt") or "").replace("Z", "+00:00")
    try:
        return (time.time() - datetime.fromisoformat(stamp).timestamp()) / 3600
    except ValueError:
        return 0


due = [t for t in json.loads(raw)
       if not any(g and g in ((t.get("title") or "") + " " + (t.get("body") or "")).lower() for g in gone)
       and waited(t) >= min(12 * 2 ** blocked_in_a_row(t), 168)]
with open(DUE_FILE + ".tmp", "w") as handle:
    json.dump({"at": int(time.time()), "due": sorted(t["number"] for t in due)}, handle)
os.replace(DUE_FILE + ".tmp", DUE_FILE)
print(len(due))
READ_PARKED
)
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
