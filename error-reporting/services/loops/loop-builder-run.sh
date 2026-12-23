#!/usr/bin/env bash
# Loop Builder: cron every 10 minutes, under flock. This script, not the Claude turn, decides whether
# the run is ok; only the systems judge may mark a missing loop's box as checked.
set -uo pipefail

ID=loop-builder
HOME_DIR=/home/sunday/loop-builder
PROMPT=$HOME_DIR/loop-builder.prompt.md
REPO=$HOME_DIR/intelligence
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-5400}
TICKETS=bradley-t-t/intelligence
SYSTEMS=error-reporting/services/systems

mkdir -p "$LOGS" "$HOME_DIR"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }

# GitHub is the only part of this run that needs the public internet, and when it cannot be reached
# nothing here is lost: the run does no work and the next one is ten minutes away. So each fetch is
# tried three times, five seconds apart, and a run that still cannot reach GitHub before its turn
# leaves the first failure's time behind and raises nothing until the fetches have been failing for
# FETCH_GRACE minutes together - three straight runs, past the short outages this house's network
# and GitHub both have, and short enough that a network that is really gone is still reported while
# the loop queue sits unbuilt.
FETCH_SINCE=$LOGS/$ID.fetch-failing
FETCH_GRACE=30
fetch_origin() {
  for TRY in 1 2 3; do
    [ "$TRY" -eq 1 ] || sleep 5
    git fetch -q origin && { rm -f "$FETCH_SINCE"; return 0; }
  done
  return 1
}
# Minutes the fetches have been failing, counting from the first run that could not reach GitHub.
fetch_failing_for() {
  local SINCE
  SINCE=$(cat "$FETCH_SINCE" 2>/dev/null)
  case $SINCE in ""|*[!0-9]*) SINCE=$(date +%s); echo "$SINCE" > "$FETCH_SINCE" ;; esac
  echo $(( ( $(date +%s) - SINCE ) / 60 ))
}

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
[ -d "$REPO/.git" ] || gh repo clone bradley-t-t/intelligence "$REPO" -- -q || attention "the repo could not be cloned"
cd "$REPO" || attention "$REPO could not be opened"
if ! fetch_origin; then
  WAITED=$(fetch_failing_for)
  [ "$WAITED" -ge "$FETCH_GRACE" ] && attention "GitHub has not been reachable for $WAITED minutes, so the missing loops cannot be read or built"
  echo "GitHub could not be reached, failing $WAITED min; the next run fetches again."
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
git checkout -q -f --detach origin/main || attention "main could not be read"
git clean -fdq
BASE=$(git rev-parse HEAD)

# This run holds the lock, so a loop ticket still marked in-progress was claimed by a turn that died
# before it finished. Its claim is released so this run's turn can take it again. A `tooling` ticket is
# the Error Monitor's to hold.
for N in $(tickets issue list --repo "$TICKETS" --label loop --label in-progress --state open --limit 1000 --json number,labels \
    --jq '.[] | select([.labels[].name] | index("tooling") | not) | .number') ; do
  tickets issue comment "$N" --repo "$TICKETS" --body "The Loop Builder turn that claimed this ended before it finished, so its claim is released and the next turn takes it again." >/dev/null \
    && tickets issue edit "$N" --repo "$TICKETS" --remove-label in-progress >/dev/null \
    && echo "released the claim a dead turn left on #$N" \
    || attention "the claim a dead turn left on #$N could not be released"
done
# The tickets come from the charts on main, so each run starts from what is really missing.
python3 $SYSTEMS/LoopTicketService.py sync | tail -1 || attention "the loop tickets could not be kept in step with the charts"
# Waiting: a loop to build, or a built loop whose proof run nobody has started (no PROOF-RUN: line).
WAITING=$(tickets issue list --repo "$TICKETS" --label loop --state open --limit 1000 --json number,labels,comments \
  --jq '[.[] | ([.labels[].name]) as $l | select(($l | index("declined") or index("in-progress") or index("needs-approval")) | not)
         | select(($l | index("built") | not) or ([.comments[].body | test("(?m)^PROOF-RUN: ")] | any | not)) | .number] | sort | join(" ")') \
  || attention "the loop tickets could not be read"
if [ -z "$WAITING" ]; then
  echo "No missing loop is waiting to be built or to have its proof run started."
  echo "ROUTINE-STATUS: ok"
  exit 0
fi
# A run that built nothing leaves what it saw here. Until main or the waiting tickets change, another
# turn would see the same and build nothing again, so none starts.
IDLE=$HOME_DIR/idle-since
SEEN="$BASE $WAITING"
if [ -f "$IDLE" ] && [ "$(cat "$IDLE")" = "$SEEN" ]; then
  echo "Nothing changed since a run that built nothing; no turn started."
  echo "ROUTINE-STATUS: ok"
  exit 0
fi

TURN_PROMPT="$LOGS/$ID.prompt"
python3 /home/sunday/bin/owner_config.py render "$PROMPT" "$ID" > "$TURN_PROMPT" || attention "the prompt could not be filled from the profile"
timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < <(printf '[SCHEDULED TASK loop-builder]\n\n'; cat "$TURN_PROMPT") > "$LOG" 2>&1
TURN=$?
tail -c 1500 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +15 | xargs -r rm -f
# Only a turn that ended well and said it built nothing is idle. A turn that failed, or stopped before
# its report, is not, so the next run starts a turn again and the failure stays told until one ends well.
if [ "$TURN" -eq 0 ] && grep -qE '^NOTHING-BUILT: ' "$LOG" && ! grep -qE '^(BUILT|DECLINED|PROVED-RUN|PROOF-RUN): ' "$LOG"; then
  echo "$SEEN" > "$IDLE"
else
  rm -f "$IDLE"
fi

# The builder may change a system's files, never its verdict. Every commit that reached main from a
# loop/ branch during the run is read, and a box it turned from a miss into anything else is reported.
fetch_origin && git checkout -q -f --detach origin/main || attention "main could not be read after the turn"
GRADED=
for SHA in $(git log --format=%H "$BASE..HEAD" -- $SYSTEMS/systems.json); do
  HEADS=$(gh api "repos/bradley-t-t/intelligence/commits/$SHA/pulls" --jq '.[].head.ref' 2>/dev/null) \
    || { GRADED="$GRADED ${SHA:0:7}(GitHub could not be read)"; continue; }
  printf '%s\n' $HEADS | grep -q '^loop/' || continue
  FLIPPED=$(python3 - <(git show "$SHA^:$SYSTEMS/systems.json") <(git show "$SHA:$SYSTEMS/systems.json") <<'PY'
import json, sys
def kinds(path):
    return {"%s/%s" % (s["slug"], n[0]): (n[4] if len(n) > 4 else "part")
            for s in json.load(open(path))["systems"] for n in s["now"]["nodes"]}
before, after = kinds(sys.argv[1]), kinds(sys.argv[2])
print(" ".join(sorted(k for k, kind in before.items() if kind == "miss" and after.get(k) != "miss")))
PY
)
  [ -z "$FLIPPED" ] || GRADED="$GRADED ${SHA:0:7}:$FLIPPED"
done

[ "$TURN" -eq 0 ] || attention "the Loop Builder's turn ended with exit $TURN"
[ -z "$GRADED" ] || attention "the Loop Builder changed a missing loop's box itself, which only the systems judge may do:$GRADED"
# A question the turn writes goes back to the queue as a SENT-BACK: line and is built without an answer.
# Only a ticket the queue would not take, because GitHub could not be written, is a fault.
UNSENT=
while IFS= read -r LINE; do
  Q=${LINE#NEEDS-YOU: }
  N=$(printf '%s\n' "$Q" | sed -n 's/^#\([0-9][0-9]*\).*/\1/p')
  if [ -n "$N" ] && tickets issue comment "$N" --repo "$TICKETS" --body "The builder wrote a question for the owner. Nothing may wait on the owner: build the loop with a route that already works without him, or decline it with \`DECLINED: needs the owner\` and the reason, for the judge to rule on.

SENT-BACK: no loop may wait on the owner." >/dev/null; then
    tickets issue edit "$N" --repo "$TICKETS" --remove-label in-progress >/dev/null 2>&1
    echo "sent back to the queue, never to the owner: $Q"
  else
    UNSENT="${UNSENT:+$UNSENT; }$Q"
  fi
done < <(grep -E '^NEEDS-YOU: ' "$LOG" | head -3)
[ -z "$UNSENT" ] || attention "a question the builder wrote could not be sent back to its ticket: $UNSENT"
grep -qE '^(BUILT|DECLINED|PROVED-RUN|PROOF-RUN|NOTHING-BUILT): ' "$LOG" || attention "the Loop Builder stopped before it reported what it built"
echo "ROUTINE-STATUS: ok"
