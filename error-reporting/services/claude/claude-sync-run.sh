#!/usr/bin/env bash
# Hourly check, with no model turn, that the Mac and PC match and the PC still takes a prompt.
# Its last line is the status line; a problem it can't fix goes through routine-deliver.py.
set -uo pipefail

ID=claude-sync
LOGS="$HOME/routine-logs"
MAIL_CRED=$(python3 "$HOME/bin/owner_config.py" get notify.mail_credential resend-api-key)
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"
mkdir -p "$LOGS"

timeout 1500 python3 "$HOME/claude-sync/claude_sync.py" > "$LOG" 2>&1
STATUS=$?
grep -q '^ROUTINE-STATUS:' "$LOG" || echo "ROUTINE-STATUS: attention the sync check stopped before it finished (exit $STATUS)" >> "$LOG"

# The status line decides: a finding exits 0. A non-zero exit means the check broke, and it is
# delivered even if no status line was written.
if [ $STATUS -ne 0 ] || grep -q '^ROUTINE-STATUS: attention' "$LOG"; then
  "$HOME/bin/with-credential.py" "$MAIL_CRED"=RESEND_API_KEY \
    -- python3 "$HOME/bin/routine-deliver.py" "$ID" "$STATUS" "$LOG" 2>&1 \
    | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  $ID  |" >> "$LOGS/deliver.log"
else
  # What routine-deliver.py does for a clean run: clear the hold, so the next real
  # problem is not mistaken for a repeat of an older one.
  rm -f "$LOGS/$ID.deliver.json"
fi

python3 - "$ID" "$STATUS" "$LOG" <<'PY'
import json, os, sys, time
routine, status, log = sys.argv[1], int(sys.argv[2]), sys.argv[3]
summary = ""
for line in open(log, errors="ignore"):
    if line.startswith("summary: "):
        summary = line[len("summary: "):].strip()
path = os.path.join(os.path.dirname(log), routine + ".status.json")
rec = {"routine": routine, "exit": status, "at": time.time(), "log": os.path.basename(log)}
if summary:
    rec["summary"] = summary
json.dump(rec, open(path, "w"))
PY

ln -sfn "$LOG" "$LOGS/$ID-latest.log"
# Hourly runs add up; two weeks of them is plenty.
find "$LOGS" -name "$ID-2*.log" -mtime +14 -delete
exit $STATUS
