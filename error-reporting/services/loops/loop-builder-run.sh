#!/usr/bin/env bash
# Loop Builder (cron every 10 minutes, under flock, through routine-run.py): while a missing loop waits,
# a Claude turn builds the worst two on the system charts, a group of gaps with one cause counting as
# one, or declines one not worth its cost for the systems judge to rule on. The next run starts within
# ten minutes of it ending. No turn starts when no loop waits, or when neither main nor the waiting
# tickets changed since a run that built nothing. This script, not the turn, decides whether the run is
# ok, and it reports a builder that draws its own loop as a check: only the systems judge, after a run
# proves the loop, may do that. When nothing waits to be built, the turn starts the proof run of each
# built loop that has none yet, so a fix is proven within the hour rather than at its next schedule.
# Nothing here ever asks the owner anything: a question the turn writes goes back to the queue.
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
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
[ -d "$REPO/.git" ] || gh repo clone bradley-t-t/intelligence "$REPO" -- -q || attention "the repo could not be cloned"
cd "$REPO" || attention "$REPO could not be opened"
git fetch -q origin || attention "the repo could not be fetched"
git checkout -q -f --detach origin/main || attention "main could not be read"
git clean -fdq
BASE=$(git rev-parse HEAD)

# The tickets come from the charts on main, so each run starts from what is really missing.
python3 $SYSTEMS/LoopTicketService.py sync | tail -1 || attention "the loop tickets could not be kept in step with the charts"
# Waiting: a loop to build, or a built loop whose proof run nobody has started (no PROOF-RUN: line).
WAITING=$(gh issue list --repo "$TICKETS" --label loop --state open --limit 1000 --json number,labels,comments \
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
python3 /home/sunday/bin/mtoa_config.py render "$PROMPT" "$ID" > "$TURN_PROMPT" || attention "the prompt could not be filled from the profile"
timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < "$TURN_PROMPT" > "$LOG" 2>&1
TURN=$?
tail -c 1500 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +15 | xargs -r rm -f
if grep -qE '^(BUILT|DECLINED|PROVED-RUN|PROOF-RUN): ' "$LOG"; then rm -f "$IDLE"; else echo "$SEEN" > "$IDLE"; fi

# The builder may change a system's files, never its verdict. Every commit that reached main from a
# loop/ branch during the run is read, and a box it turned from a miss into anything else is reported.
git fetch -q origin && git checkout -q -f --detach origin/main || attention "main could not be read after the turn"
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
# Nothing waits on the owner. A question the turn writes anyway goes back to the queue with a
# SENT-BACK: line, which the prompt tells the next turn to build without him, and never reaches him.
# Only a ticket the queue would not take, because GitHub could not be written, is a fault.
UNSENT=
while IFS= read -r LINE; do
  Q=${LINE#NEEDS-YOU: }
  N=$(printf '%s\n' "$Q" | sed -n 's/^#\([0-9][0-9]*\).*/\1/p')
  if [ -n "$N" ] && gh issue comment "$N" --repo "$TICKETS" --body "The builder wrote a question for the owner. Nothing may wait on the owner: build the loop with a route that already works without him, or decline it with \`DECLINED: needs the owner\` and the reason, for the judge to rule on.

SENT-BACK: no loop may wait on the owner." >/dev/null; then
    gh issue edit "$N" --repo "$TICKETS" --remove-label in-progress >/dev/null 2>&1
    echo "sent back to the queue, never to the owner: $Q"
  else
    UNSENT="${UNSENT:+$UNSENT; }$Q"
  fi
done < <(grep -E '^NEEDS-YOU: ' "$LOG" | head -3)
[ -z "$UNSENT" ] || attention "a question the builder wrote could not be sent back to its ticket: $UNSENT"
grep -qE '^(BUILT|DECLINED|PROVED-RUN|PROOF-RUN|NOTHING-BUILT): ' "$LOG" || attention "the Loop Builder stopped before it reported what it built"
echo "ROUTINE-STATUS: ok"
