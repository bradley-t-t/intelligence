#!/usr/bin/env bash
# Systems cleanup: Systemizer's own `streamline` run, every night at 10:30 PM, under flock. It settles the hints about
# overlap between systems and proves the changes made for them. Nothing waiting starts no Claude turn, and this script,
# not the turn, says whether the run is ok.
set -uo pipefail

ID=systems-streamline
HOME_DIR=/home/sunday/systems-judge
# Its own checkout, so it never moves the judge's branch.
REPO=$HOME_DIR/streamline-checkout
SERVICE=error-reporting/services/systems/SystemDrawingService.py
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-3600}
# A change to a system is a judgment, so the local model never makes one.
export LOCAL_FIRST=off
# No owner is in this run, so Systemizer lets it neither quote a yes nor take an approval gate off.
export SYSTEMIZER_ALONE=1

mkdir -p "$LOGS" "$HOME_DIR"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")
attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }

[ -d "$REPO/.git" ] || gh repo clone bradley-t-t/intelligence "$REPO" -- -q || attention "the repo could not be cloned"
cd "$REPO" || attention "$REPO could not be opened"
git fetch -q origin && git checkout -q -f -B "chore/$ID-$(date +%Y%m%d-%H%M)" origin/main && git clean -fdq \
  || attention "no branch could be cut from main"

# Prints each hint with no answer by its id. A register that cannot be read must not pass for one with nothing waiting.
hints() {
  local said
  said=$(python3 "$SERVICE" hints 2>&1)
  grep -q '^hints: [0-9]*$' <<<"$said" || { tail -1 <<<"$said" >&2; return 1; }
  grep -v '^hints: ' <<<"$said" | cut -d' ' -f1 | sort
  return 0
}
BEFORE=$(hints) || attention "the hints could not be read"
ASKED=$(python3 "$SERVICE" streamline 2>"$HOME_DIR/$ID.err"); RC=$?
if [ "$RC" -ne 0 ]; then
  grep -qx 'Nothing waits.' "$HOME_DIR/$ID.err" || attention "what waits could not be read: $(tail -1 "$HOME_DIR/$ID.err")"
  echo "nothing waits"
  echo "ROUTINE-STATUS: ok"
  exit 0
fi

setpriv --pdeathsig TERM timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < <(printf '[SCHEDULED TASK %s]\n\n%s\n' "$ID" "$ASKED") > "$LOG" 2>&1
TURN=$?
tail -c 1500 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +15 | xargs -r rm -f

# The verdict is read from what reached main, so an answer that never landed counts as nothing.
git fetch -q origin && git checkout -q -f --detach origin/main || attention "main could not be read after the turn"
AFTER=$(hints) || attention "the hints could not be read after the turn"
LEFT=$(grep -c . <<<"$AFTER")
echo "hints waiting: $(grep -c . <<<"$BEFORE") before, $LEFT after"
[ "$TURN" -eq 0 ] || attention "the turn ended with exit $TURN"
OPEN=$(gh pr list --state open --json number,headRefName \
  --jq "[.[] | select(.headRefName | startswith(\"chore/$ID-\")) | \"#\(.number)\"] | join(\" \")") \
  || attention "the pull requests could not be read"
[ -z "$OPEN" ] || attention "its pull request did not land: $OPEN"
[ -z "$BEFORE" ] || [ -n "$(comm -23 <(echo "$BEFORE") <(echo "$AFTER"))" ] || attention "no hint was settled, and $LEFT wait"
echo "ROUTINE-STATUS: ok"
