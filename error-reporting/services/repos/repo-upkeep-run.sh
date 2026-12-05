#!/usr/bin/env bash
# Hourly repo upkeep (cron at :30, under flock). snapshot.py exits 3 when nothing changed, so
# most hours cost no model turn; a change starts a turn for just the repos that changed.

set -uo pipefail

ID=repo-upkeep
HOME_DIR=/home/sunday/repo-upkeep
PROMPT=$HOME_DIR/repo-upkeep.prompt.md
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"
CHECK_LOG="$LOGS/$ID-check.log"
MAIL_CRED=$(python3 /home/sunday/bin/mtoa_config.py get notify.mail_credential resend-api-key)

mkdir -p "$LOGS"
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

write_status() {
  python3 - "$ID" "$1" "$2" "${3:-}" <<'PY'
import json, os, sys, time
routine, status, log, summary = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
path = os.path.join(os.path.dirname(log), routine + ".status.json")
rec = {"routine": routine, "exit": status, "at": time.time(), "log": os.path.basename(log)}
if summary:
    rec["summary"] = summary
json.dump(rec, open(path, "w"))
PY
}

deliver() {
  /home/sunday/bin/with-credential.py "$MAIL_CRED"=RESEND_API_KEY \
    -- python3 /home/sunday/bin/routine-deliver.py "$ID" "$1" "$2" 2>&1 \
    | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  $ID  |" >> "$LOGS/deliver.log"
}

# A helper that fails (automerge-unblock.py or verify-reported.py, each exiting 1) is named here,
# and every run that has one ends on a ROUTINE-STATUS attention line, so the routine wrapper files
# a ticket and the next run with both helpers clean closes it.
HELPERS_FAILED=
helper_failed() { HELPERS_FAILED="${HELPERS_FAILED:+$HELPERS_FAILED; }$1"; }

# The standing count: every branch holding work main lacks with no pull request, and every
# reported red check, raised on every run until it lands, goes or turns green, quiet hours too.
# unlanded.py also takes settled lines out of the reported files and records them in settled.tsv.
UNLANDED=
FINDINGS=
count_unlanded() {
  UNLANDED=$(python3 "$HOME_DIR/unlanded.py" 2>&1) || helper_failed "unlanded.py"
  [ -n "$UNLANDED" ] && echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  $(head -1 <<<"$UNLANDED")" >> "$CHECK_LOG"
  FINDINGS=$(sed -n 's/^ATTENTION: //p' <<<"$UNLANDED" | tail -1)
}

# One status line for the run: what actually went wrong this run - the turn's own attention
# reason (when $1 is its log), or a helper that failed - and the standing count only when
# nothing did.
#
# The count never gets glued onto a real failure. It is two dozen words that never change and
# never clear while a branch waits, so a reason carrying it stops naming the run: routine-
# deliver.py's alike() then reads every repo upkeep attention as one complaint, and once a
# repair has handed this backlog back, a failed helper, a turn that died or a dead gh gets no
# repair turn at all for the whole 168-hour hand-back window. Checked both ways against the
# live alike(): with the count appended, all eight of its failure reasons match the backlog;
# bare, none of them does. The count is printed in the log above either way, so the ticket and
# the email still carry it - what it must not do is take a breakage's name off the complaint.
# The verb says who the line is for. `attention` is something the machine should be fixing: a
# helper that failed, a turn that died, a check it could not get past, and it starts a repair
# agent. `decision` is a run whose own work is done and whose one remaining item is the owner's
# alone - a pull request to approve, a branch only a working copy elsewhere can clear, the
# standing count of unlanded branches - and it is emailed and ticketed the same but starts no
# agent, because an agent cannot decide any of it. Every repo upkeep repair from 1 to 5 December
# but one was dispatched for one of those and handed the same words back an hour later.
helper_status() {
  local why= verb=attention said=
  if [ -n "${1:-}" ]; then
    if grep -q '^ROUTINE-STATUS:' "$1"; then
      said=$(sed -n 's/^ROUTINE-STATUS: *//p' "$1" | tail -1)
      case "$said" in
        attention*) why=$(sed 's/^attention *//' <<<"$said") ;;
        decision*) why=$(sed 's/^decision *//' <<<"$said"); verb=decision ;;
      esac
    else
      # A turn that printed no status line of its own: say that, rather than let the backlog
      # below stand in for it and hide a turn that died mid-work.
      why="the turn stopped before it printed a status line"
    fi
  fi
  # A helper that failed is the machine's own, whatever the turn said, so the line goes back to
  # attention and a repair agent gets it.
  [ -n "$HELPERS_FAILED" ] && { why="${why:+$why; }a repo upkeep helper failed: $HELPERS_FAILED"; verb=attention; }
  # Only the standing count stands: branches to land, open a pull request for or delete are the
  # owner's to work through, and no agent may delete unmerged work on anybody's behalf.
  [ -z "$why" ] && { why="$FINDINGS"; [ -n "$FINDINGS" ] && verb=decision; }
  [ -n "$HELPERS_FAILED$FINDINGS" ] && echo "ROUTINE-STATUS: $verb $why"
}

# First, unstick the machine's own PRs, whose CI runs GitHub parks. Runs every hour; a failure
# here leaves the PR where it was and makes the run's status attention.
UNBLOCK=$(python3 "$HOME_DIR/automerge-unblock.py" 2>&1) || helper_failed "automerge-unblock.py"
if [ -n "$UNBLOCK" ]; then
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  $UNBLOCK" >> "$CHECK_LOG"
fi

# The cheap half. One line a run in the check log, so a quiet hour is still on
# record without a log file of its own.
CHECK_OUT=$(python3 "$HOME_DIR/snapshot.py" check 2>&1)
CHECK=$?

# Keeps a line for each GitHub answer snapshot.py had to retry, so a worsening GitHub shows up
# in the check log before it fails a run.
RETRIED=$(grep '^retry: gh ' <<<"$CHECK_OUT" | sed 's/^retry: //' | paste -sd';' -)
if [ -n "$RETRIED" ]; then
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  github retried: $RETRIED" >> "$CHECK_LOG"
fi
if [ $CHECK -eq 3 ]; then
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  no changes" >> "$CHECK_LOG"
  count_unlanded
  if [ -n "$HELPERS_FAILED$FINDINGS" ]; then
    { echo "$UNBLOCK"; echo "$UNLANDED" | grep -v '^ATTENTION: '; helper_status; } > "$LOG"
    deliver 0 "$LOG"
    write_status 0 "$LOG"
    ln -sfn "$LOG" "$LOGS/$ID-latest.log"
    exit 0
  fi
  rm -f "$LOGS/$ID.deliver.json"
  write_status 0 "$CHECK_LOG"
  exit 0
fi
if [ $CHECK -ne 0 ]; then
  { echo "$CHECK_OUT"; grep -q '^ROUTINE-STATUS:' <<<"$CHECK_OUT" ||
      echo "ROUTINE-STATUS: attention the repo change check failed (exit $CHECK)"; } > "$LOG"
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  check failed ($CHECK), see $(basename "$LOG")" >> "$CHECK_LOG"
  deliver "$CHECK" "$LOG"
  write_status "$CHECK" "$LOG"
  ln -sfn "$LOG" "$LOGS/$ID-latest.log"
  exit "$CHECK"
fi
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  changes: $(python3 -c 'import json;print(", ".join(json.load(open("'"$HOME_DIR"'/changes.json"))["repos"]))')" >> "$CHECK_LOG"

if [ ! -f "$PROMPT" ]; then
  echo "ROUTINE-STATUS: attention no prompt at $PROMPT" | tee "$LOG"
  deliver 1 "$LOG"; write_status 1 "$LOG"; exit 1
fi

{
  printf '[SCHEDULED TASK %s]\n\n' "$ID"
  cat "$PROMPT"
  printf '\n\n## Changed since the last check\n\n```json\n'
  cat "$HOME_DIR/changes.json"
  printf '\n```\n'
} > "$LOGS/$ID.prompt"

MODEL=${ROUTINE_MODEL:-claude-opus-5}
LIMIT=3600
START_EPOCH=$(date +%s)
export ROUTINE_LIMIT="$LIMIT"
export ROUTINE_START_EPOCH="$START_EPOCH"
export ROUTINE_DEADLINE_EPOCH=$(( START_EPOCH + LIMIT ))

# The reported PRs as they stood before the turn, so verify-reported.py can tell which lines
# this turn added.
BEFORE="$LOGS/$ID.reported-prs.before"
cp -f "$HOME_DIR/reported-prs.md" "$BEFORE" 2>/dev/null || : > "$BEFORE"

cd "$HOME_DIR" && timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < "$LOGS/$ID.prompt" > "$LOG" 2>&1
STATUS=$?

# Saves the live state of this turn's repos so its own pushes don't wake the next hour. A turn
# with no status line leaves them pending, retried after six hours, not hourly.
NAMES=$(python3 -c 'import json;print(" ".join(json.load(open("'"$HOME_DIR"'/changes.json"))["repos"]))')
if [ $STATUS -eq 0 ] && grep -q '^ROUTINE-STATUS:' "$LOG"; then
  # shellcheck disable=SC2086
  python3 "$HOME_DIR/snapshot.py" commit $NAMES >> "$LOGS/$ID-check.log" 2>&1
else
  python3 "$HOME_DIR/snapshot.py" failed 6 >> "$LOGS/$ID-check.log" 2>&1
fi

# Removes lines for PRs that merged or closed during the turn, and corrects this turn's report.
# Never fails the run: on a gh outage the file stays as the turn wrote it.
VERIFY=$(python3 "$HOME_DIR/verify-reported.py" --file "$HOME_DIR/reported-prs.md" \
  --before "$BEFORE" --log "$LOG" --since "$START_EPOCH" 2>&1) || helper_failed "verify-reported.py"
if [ -n "$VERIFY" ]; then
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ)  $VERIFY" >> "$CHECK_LOG"
fi
count_unlanded
[ -n "$UNLANDED" ] && grep -v '^ATTENTION: ' <<<"$UNLANDED" >> "$LOG"
# Last in the log, so it is the status line both deliver and the wrapper read.
helper_status "$LOG" >> "$LOG"

# Emails the owner only when the turn failed or asked for attention. The change summary goes
# in the status file so a reader need not parse the log.
deliver "$STATUS" "$LOG"
SUMMARY=$(python3 - "$LOG" <<'PY'
import re, sys
text = open(sys.argv[1], errors="ignore").read()
body = re.split(r"^ROUTINE-STATUS:", text, flags=re.M)[0].strip().split("\n\n")
print(" ".join(body[-1].split())[:600] if body and body[-1] else "")
PY
)
write_status "$STATUS" "$LOG" "$SUMMARY"
ln -sfn "$LOG" "$LOGS/$ID-latest.log"
find "$LOGS" -name "$ID-2*.log" -mtime +14 -delete
exit $STATUS
