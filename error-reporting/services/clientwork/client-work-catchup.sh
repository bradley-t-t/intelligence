#!/usr/bin/env bash
# Reruns client-work-run.sh under its lock when the Mac answers now and today's run did not take in its
# texts, because the Mac was not read or the Claude turn failed; sends nothing. At most MAX_RUNS a day, so
# a failing Mac read or turn costs at most that many more Claude turns.
set -uo pipefail

CWD=/home/sunday/client-work
LOGS=/home/sunday/routine-logs
STATE=$CWD/state.json
MAX_RUNS=2
TODAY=$(date +%F)

read_state() {   # prints: <last run date> <mac read in that run: 1|0> <catch-ups today>
  python3 - "$STATE" "$TODAY" <<'PY'
import datetime, json, sys
path, today = sys.argv[1:]
try:
    st = json.load(open(path))
except (OSError, ValueError):
    print("none 1 0"); sys.exit()
stamp = st.get("last_run", "")
try:
    start = datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
except ValueError:
    print("none 1 0"); sys.exit()
day = datetime.datetime.fromtimestamp(start).strftime("%Y-%m-%d")
read = 1 if (st.get("cursors") or {}).get("mac", 0) >= start - 60 else 0
runs = (st.get("catchup") or {}).get(today, 0)
print(day, read, runs)
PY
}

count_run() {
  python3 - "$STATE" "$TODAY" <<'PY'
import json, os, sys
path, today = sys.argv[1:]
st = json.load(open(path))
st["catchup"] = {today: (st.get("catchup") or {}).get(today, 0) + 1}
tmp = path + ".tmp"; json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, path)
PY
}

last_line() { grep -a '^ROUTINE-STATUS:' "$LOGS/client-work-latest.log" 2>/dev/null | tail -1; }

relay() { echo "ROUTINE-STATUS: attention client work catch-up: ${1#ROUTINE-STATUS: attention }"; }

read -r DAY READ RUNS < <(read_state)
if [ "$DAY" != "$TODAY" ]; then
  echo "today's client work run has not happened; the 6 AM business-reports run and its status cover it"
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
if [ "$READ" = 1 ]; then
  echo "today's client work run read the Mac; nothing to catch up"
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
if [ "$RUNS" -ge "$MAX_RUNS" ]; then
  LINE=$(last_line)
  # The same words as the pass that ran it, so one failure stays one complaint until the day ends.
  case "$LINE" in "ROUTINE-STATUS: attention"*) relay "$LINE"; exit 0 ;; esac
  echo "ROUTINE-STATUS: attention the Mac answered but $RUNS catch-up runs today still did not read its texts; see $LOGS/client-work-latest.log"
  exit 0
fi
if ! ssh -o BatchMode=yes -o ConnectTimeout=15 trenton-mini true 2>/dev/null; then
  echo "the Mac is still off; its texts are read on the first pass it answers"
  echo "ROUTINE-STATUS: ok"
  exit 0
fi

echo "the Mac answers and today's run did not take in its texts (the Mac was not read or the Claude turn failed); running client work again"
count_run
before=$(readlink -f "$LOGS/client-work-latest.log" 2>/dev/null)
flock -n "$LOGS/client-work.lock" /home/sunday/bin/client-work-run.sh
rc=$?
if [ "$rc" -eq 1 ] && [ "$(readlink -f "$LOGS/client-work-latest.log" 2>/dev/null)" = "$before" ]; then
  echo "another client work run holds the lock; the next pass looks again"
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
LINE=$(last_line)
read -r DAY READ RUNS < <(read_state)
case "$LINE" in
  "ROUTINE-STATUS: attention"*) relay "$LINE" ;;
  "") echo "ROUTINE-STATUS: attention client work catch-up exited $rc and wrote no status line" ;;
  *)
    if [ "$READ" = 1 ]; then
      echo "caught up: the Mac's texts are read and the new Client Work.pdf is on the Mac"
      echo "ROUTINE-STATUS: ok"
    else
      echo "ROUTINE-STATUS: attention client work catch-up ran but the Mac was not read; see $LOGS/client-work-latest.log"
    fi ;;
esac
exit 0
