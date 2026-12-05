#!/usr/bin/env bash
# Loop Builder (cron every 10 minutes, under flock, through routine-run.py): while a missing loop waits,
# a Claude turn builds the worst two on the system charts, a group of gaps with one cause counting as
# one, or declines one not worth its cost for the systems judge to rule on. The next run starts within
# ten minutes of it ending. No turn starts when no loop waits, or when neither main nor the waiting
# tickets changed since a run that built nothing. This script, not the turn, decides whether the run is
# ok, and it reports a builder that draws its own loop as a check: only the systems judge, after a run
# proves the loop, may do that. A run whose own work is done and whose one remaining item is an act
# only the owner can carry out ends on `decision`, not `attention`: it is emailed and ticketed the
# same, and it starts no repair agent, because nothing an agent may edit stands in its way.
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
# The owner's own act, not a fault: the same email and ticket, and no repair turn sent after it.
decision() { echo "ROUTINE-STATUS: decision $1"; exit 0; }

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
[ -d "$REPO/.git" ] || gh repo clone bradley-t-t/intelligence "$REPO" -- -q || attention "the repo could not be cloned"
cd "$REPO" || attention "$REPO could not be opened"
git fetch -q origin || attention "the repo could not be fetched"
git checkout -q -f --detach origin/main || attention "main could not be read"
git clean -fdq
BASE=$(git rev-parse HEAD)

# The tickets come from the charts on main, so each run starts from what is really missing.
python3 $SYSTEMS/LoopTicketService.py sync | tail -1 || attention "the loop tickets could not be kept in step with the charts"
WAITING=$(gh issue list --repo "$TICKETS" --label loop --state open --limit 1000 --json number,labels \
  --jq '[.[] | select([.labels[].name] | (index("needs-owner") or index("built") or index("declined") or index("in-progress")) | not) | .number] | sort | join(" ")') \
  || attention "the loop tickets could not be read"
if [ -z "$WAITING" ]; then
  echo "No missing loop is waiting to be built."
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
if grep -qE '^(BUILT|DECLINED): ' "$LOG"; then rm -f "$IDLE"; else echo "$SEEN" > "$IDLE"; fi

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
# Only an act the owner alone can carry out stops a build, and the turn names which of the five it is.
# A question naming none is a choice the builder handed back: its ticket goes to the queue with a
# SENT-BACK: line, which the prompt tells the next turn to build, and nothing reaches the owner,
# because a question with no act behind it only leaves the gap open. A ticket already sent back once
# is reported anyway, so a real block cannot be bounced forever, and so is one the queue would not
# take.
ACTS='sign-in|payment|device|money|client'
NEEDS=
# A need the owner alone can act on, and a choice the queue has already refused once, are the
# owner's to make: the run ends on `decision`, which sends no repair agent. A need that reached the
# owner because GitHub could not be read or written, or because the question named no ticket, is a
# fault an agent can work on, so one of those on the line keeps the run on `attention`.
FAULT=
add_need() { NEEDS="${NEEDS:+$NEEDS;}$1"; }
while IFS= read -r LINE; do
  Q=${LINE#NEEDS-YOU: }
  if printf '%s\n' "$Q" | grep -qE "^#[0-9]+ ($ACTS): "; then
    add_need "$(printf '%s\n' "$Q" | sed -E "s/^(#[0-9]+) ($ACTS): /\1 /")"
    continue
  fi
  N=$(printf '%s\n' "$Q" | sed -n 's/^#\([0-9][0-9]*\).*/\1/p')
  SENT=$(gh issue view "${N:-0}" --repo "$TICKETS" --json comments \
    --jq '[.comments[] | select(.body | test("SENT-BACK: "))] | length' 2>/dev/null || echo unknown)
  if [ -z "$N" ] || [ "$SENT" != 0 ]; then
    echo "a question with no owner-only act that the queue will not take, so it goes to the owner: $Q"
    if [ -z "$N" ] || [ "$SENT" = unknown ]; then FAULT=1; fi
    add_need "$Q"
  elif gh issue comment "$N" --repo "$TICKETS" --body "The run script read this as a question the builder could have answered itself: it names no act only the owner can carry out (a sign-in, a payment, a device in his hands, moving money, a promise to a client). Take the option that already runs on this machine, build the smallest loop on it, and say here what you chose, what you turned down and that one line changes it later.

SENT-BACK: this choice is the builder's own to make, not the owner's." >/dev/null \
      && gh issue edit "$N" --repo "$TICKETS" --remove-label needs-owner >/dev/null; then
    echo "sent back to the queue, no owner-only act named: $Q"
  else
    echo "the ticket could not be sent back, so it goes to the owner: $Q"
    FAULT=1
    add_need "$Q"
  fi
done < <(grep -E '^NEEDS-YOU: ' "$LOG" | head -3)
if [ -n "$NEEDS" ]; then
  if [ -n "$FAULT" ]; then
    attention "Needs you: $NEEDS"
  else
    decision "Needs you: $NEEDS"
  fi
fi
grep -qE '^(BUILT|DECLINED|NOTHING-BUILT): ' "$LOG" || attention "the Loop Builder stopped before it reported what it built"
echo "ROUTINE-STATUS: ok"
