#!/usr/bin/env bash
# Systems judge: one full pass a week, under flock. Cron tries hourly at :40 from Sunday 6 PM to Monday 9 PM,
# the pass starts at the first try the Mac answers, and every try that starts none ends as a skip. This
# script, not the Claude turn, decides from main whether the pass is ok.
set -uo pipefail

ID=systems-drawings-check
HOME_DIR=/home/sunday/systems-judge
PROMPT=$HOME_DIR/systems-judge.prompt.md
REPO=$HOME_DIR/intelligence
LOGS=/home/sunday/routine-logs
LOG="$LOGS/$ID-$(date -u +%Y%m%dT%H%M%SZ).log"
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
LIMIT=${ROUTINE_LIMIT:-5400}
# Days the page on claude.ai may stay behind main before it is reported.
BEHIND_DAYS=3
# Days a Mac-only entry may stay behind before it is reported: one weekly pass the Mac slept through.
MAC_DAYS=8
# Turns one week's pass may start, so a turn that keeps failing is not started at every try.
TRIES=3
# The code routine-run.py records as a skip, which is neither a run nor a clean one.
SKIP_EXIT=75
# Hours another session's pushed branch may cover a count before it is reported anyway.
COVER_HOURS=24

mkdir -p "$LOGS" "$HOME_DIR"
TODAY=$(date +%F)
# The Sunday the week's pass belongs to.
WEEK=$(date -d "$TODAY -$(date +%w) days" +%F)
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

# Setup the pass cannot run without stops it here: nothing after the failure can be judged.
attention() { echo "ROUTINE-STATUS: attention $1"; exit 0; }
# A fault found once the pass is done is gathered instead, so the one status line carries every
# one of them. Stopping at the first hid a rising missing-loop count behind any other fault.
FAULTS=()
fault() { FAULTS+=("$1"); }
# Every exit from here on reports what was gathered, so a pass that ends before its turn still says
# what it found instead of printing ok over it.
report() {
  if [ "${#FAULTS[@]}" -gt 0 ]; then
    SAID=$(printf '%s; ' "${FAULTS[@]}")
    echo "ROUTINE-STATUS: attention ${SAID%; }"
  else
    echo "ROUTINE-STATUS: ok"
  fi
  exit 0
}

# A try that starts no turn still reports what landing the earlier pull requests found.
idle() {
  echo "$1"
  [ "${#FAULTS[@]}" -eq 0 ] || report
  exit "$SKIP_EXIT"
}

[ -f "$PROMPT" ] || attention "no prompt at $PROMPT"
[ -d "$REPO/.git" ] || gh repo clone bradley-t-t/intelligence "$REPO" -- -q || attention "the repo could not be cloned"
cd "$REPO" || attention "$REPO could not be opened"
git fetch -q origin || attention "the repo could not be fetched"

# Every try lands what an earlier pass already proved, by SHIP.md steps 6 and 7, before its own turn:
# chart fixes that went green after the turn ended would sit off main for a week, their loop tickets open.
for PR in $(gh pr list --state open --json number,headRefName \
    --jq ".[] | select(.headRefName | startswith(\"chore/$ID-\")) | .number" 2>/dev/null); do
  STANDING=unread
  for TRY in 1 2 3; do
    STANDING=$(gh pr view "$PR" --json mergeable,statusCheckRollup --jq '
      if .mergeable == "CONFLICTING" then "unmergeable"
      elif [.statusCheckRollup[]? | select(.conclusion
        | IN("FAILURE", "CANCELLED", "TIMED_OUT", "STARTUP_FAILURE", "ACTION_REQUIRED"))] | length > 0 then "red"
      elif (.statusCheckRollup | length) == 0
        or ([.statusCheckRollup[] | select(.status != "COMPLETED")] | length > 0) then "running"
      elif .mergeable == "MERGEABLE" then "green"
      else "unknown" end' 2>/dev/null) || STANDING=unread
    # GitHub works out whether a branch still merges only when something asks, and the first ask
    # answers unknown, so a pull request nobody has opened since it was pushed needs a second one.
    [ "$STANDING" = unknown ] || break
    # Read once, every pull request older than the last pass looked like one still running.
    sleep 5
  done
  [ "$STANDING" = unknown ] && STANDING=running
  case $STANDING in
    green)
      # Until this lands, the loop tickets its proofs answer stay open behind it.
      SUBJECT=$(gh pr view "$PR" --json title --jq .title)
      if gh pr merge "$PR" --squash --delete-branch \
          --subject "$SUBJECT" --body "$(gh pr view "$PR" --json body --jq .body)"; then
        # The merge commit's own run is what says the release is live, and GitHub's trigger can lag
        # behind the merge, so the run is looked for a few times before it is called missing.
        SHA=$(gh pr view "$PR" --json mergeCommit --jq .mergeCommit.oid)
        RUN=
        for TRY in 1 2 3 4 5 6; do
          RUN=$(gh run list --commit "$SHA" --event push --json databaseId --jq '.[0].databaseId' 2>/dev/null)
          [ -n "$RUN" ] && break
          sleep 10
        done
        if [ -z "$RUN" ]; then
          fault "no run started on the merge of #$PR, so that chart fix is on main unproved"
        elif timeout 900 gh run watch "$RUN" --exit-status >/dev/null 2>&1; then
          echo "landed #$PR, which an earlier pass left green and unmerged"
        else
          fault "the run on the merge of #$PR was red"
        fi
      else
        fault "#$PR could not be merged although its checks were green"
      fi
      ;;
    red) fault "#$PR's checks are red, so the chart fix on it cannot land" ;;
    unmergeable) fault "#$PR cannot be merged as it stands, so the chart fix on it cannot land" ;;
    unread) fault "whether #$PR can land could not be read from GitHub" ;;
    # A pull request still running its checks is nobody's fault yet and is left for the next pass.
    *) echo "#$PR's checks are not finished, so it is left for the next pass" ;;
  esac
done
git fetch -q origin || attention "the repo could not be fetched after the earlier passes were landed"

# Holds the week of the last pass whose turn finished, and the turns this week's pass has started.
DONE=$HOME_DIR/weekly-pass
STARTED=$HOME_DIR/weekly-tries
# JUDGE_FORCE=1 starts a pass whatever the week holds.
if [ "${JUDGE_FORCE:-}" != 1 ]; then
  [ "$(cat "$DONE" 2>/dev/null)" != "$WEEK" ] || idle "this week's pass is done"
  TRIED=$(awk -v week="$WEEK" '$1 == week {print $2}' "$STARTED" 2>/dev/null)
  [ "${TRIED:-0}" -lt "$TRIES" ] || idle "this week's pass has already started $TRIES turns and none finished"
  # Many entries can be compared only with files on the Mac mini, so the pass waits for it until the last try.
  if [ "$(date +%w%H)" -lt 121 ] && ! timeout 40 ssh -o BatchMode=yes -o ConnectTimeout=15 trenton-mini true 2>/dev/null; then
    idle "the Mac mini does not answer; the next try asks again"
  fi
  echo "$WEEK $((${TRIED:-0} + 1))" > "$STARTED"
fi

BRANCH=chore/systems-drawings-check-$(date +%Y%m%d-%H%M)
git checkout -q -f -B "$BRANCH" origin/main || attention "no branch could be cut from main"
git clean -fdq
BASE=$(git rev-parse HEAD)

TURN_PROMPT="$LOGS/$ID.prompt"
echo "This is the full pass of the week: every step, for every entry." > "$TURN_PROMPT"
echo >> "$TURN_PROMPT"
cat "$PROMPT" >> "$TURN_PROMPT"

timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < <(printf '[SCHEDULED TASK systems-drawings-check]\n\n'; cat "$TURN_PROMPT") > "$LOG" 2>&1
TURN=$?
[ "$TURN" -eq 0 ] && echo "$WEEK" > "$DONE"
tail -c 1500 "$LOG"
ls -t "$LOGS/$ID"-2*.log 2>/dev/null | tail -n +15 | xargs -r rm -f

# The verdict is read from what reached main, so an edit that never landed counts as nothing.
git fetch -q origin && git checkout -q -f --detach origin/main || attention "main could not be read after the turn"
# The judge may change drawings, never the files it is judged by. Commits are attributed to their pull
# request, since other sessions repair these on main too; a commit with no pull request is reported.
GUARDED="error-reporting/services/systems error-reporting/constants/systems .github/workflows/systems.yml"
OWN=
UNEXPLAINED=
for SHA in $(git log --format=%H "$BASE..HEAD" -- $GUARDED); do
  FILES=$(git show --pretty=format: --name-only "$SHA" -- $GUARDED \
    | grep -vE '^error-reporting/services/systems/(systems\.json|lessons\.md|drawings/)' | paste -sd' ' -)
  [ -n "$FILES" ] || continue
  HEADS=$(gh api "repos/bradley-t-t/intelligence/commits/$SHA/pulls" --jq '.[].head.ref' 2>/dev/null) \
    || HEADS=$(gh api "repos/bradley-t-t/intelligence/commits/$SHA/pulls" --jq '.[].head.ref' 2>/dev/null) \
    || { UNEXPLAINED="$UNEXPLAINED ${SHA:0:7}(GitHub could not be read)"; continue; }
  if printf '%s\n' $HEADS | grep -q '^chore/systems-drawings-check-'; then
    OWN="$OWN $FILES"
  elif [ -z "$HEADS" ]; then
    UNEXPLAINED="$UNEXPLAINED ${SHA:0:7}(no pull request)"
  else
    echo "main moved under the run: ${SHA:0:7} changed $FILES on $(printf '%s' $HEADS)"
  fi
done
OWN=$(printf '%s\n' $OWN | sort -u | paste -sd' ' -)
UNEXPLAINED=$(printf '%s' "$UNEXPLAINED" | sed 's/^ //')
CHECK=$(python3 error-reporting/services/systems/SystemDrawingService.py check)
LINE=$(head -1 <<<"$CHECK")
echo "$LINE"
# Read the sync's receipt, not the ticket list: that list was once served from a replica seconds behind
# the write and can miss a ticket just opened.
RECEIPT=$HOME_DIR/loop-tickets.json
SYNC=$(python3 error-reporting/services/systems/LoopTicketService.py sync --receipt "$RECEIPT" 2>&1); SYNC_RC=$?
echo "$SYNC" | tail -1
GAP=$(python3 error-reporting/services/systems/LoopTicketService.py gap "$HOME_DIR/gap-history" --receipt "$RECEIPT" 2>&1); GAP_RC=$?
echo "$GAP"
# A chart edited during the run is left undated for a second reader. A Mac-only entry is late only past
# MAC_DAYS. Dates are read from main, not from what the turn said, so the turn cannot excuse itself.
LATE=$(python3 - "$TODAY" "$MAC_DAYS" <(git show "${BASE}:error-reporting/services/systems/systems.json") <<'PY'
import datetime, json, sys
sys.path.insert(0, "error-reporting/services/systems")
from SystemDrawingService import charts_and_dates
today, grace = datetime.date.fromisoformat(sys.argv[1]), int(sys.argv[2])
data = json.load(open("error-reporting/services/systems/systems.json"))
mac = {s["slug"] for s in data["systems"]
       if any(isinstance(f, str) and f.startswith("~") for f in s.get("files", []))}
before = charts_and_dates(json.load(open(sys.argv[3])))
here, waiting = [], []
for slug, (chart, date) in charts_and_dates(data).items():
    # A pass that runs past midnight dates its last charts the day after it began.
    if (date or "") >= sys.argv[1] or (slug in before and chart != before[slug][0]):
        continue
    if slug in mac:
        try:
            if (today - datetime.date.fromisoformat(date or "")).days <= grace:
                continue
        except ValueError:
            pass
        waiting.append(slug)
    else:
        here.append(slug)
print("now:", " ".join(sorted(here)))
print("mac:", " ".join(sorted(waiting)))
PY
)
OLD=$(sed -n 's/^now: *//p' <<<"$LATE")
MAC_OLD=$(sed -n 's/^mac: *//p' <<<"$LATE")
# An exemption is never set by the turn that checks it, so a pair kept apart during the run is reported.
APART=$(python3 - <(git show "${BASE}:error-reporting/services/systems/systems.json") <<'PY'
import json, sys
def apart(text):
    return {(s["slug"], other) for s in json.loads(text)["systems"] for other, _ in s.get("apart", [])}
now = apart(open("error-reporting/services/systems/systems.json").read())
print(" ".join(sorted("%s/%s" % pair for pair in now - apart(open(sys.argv[1]).read()))))
PY
)
# Lag is read from the page itself, not a file this run keeps: a kept file misses pages published
# between two passes.
if grep -q "unpublished: 1" <<<"$LINE"; then
  PUBLISHED=$(git log -1 --format=%ct -- error-reporting/services/systems/published.txt)
  AGE=$(( ($(date +%s) - ${PUBLISHED:-$(date +%s)}) / 86400 ))
else
  AGE=0
fi
# One function, so a branch tip is graded by the same rule as main.
bad_from_check() {
  grep -oE "(undrawn|unchecked|overcap|unworded|undefined|crossed|unlinked|unowned|stale): [1-9][0-9]*" \
    <<<"$(head -1 <<<"$1")" | paste -sd, -
}
BAD=$(bad_from_check "$CHECK")

# A count the judge was right not to fix is not the owner's to act on. A turn that finds another session
# holding the lines it would change has to stand down and land after it.
COVER=
# Standing down can get the judge graded attention for work it correctly deferred (retired entries held
# by the branch removing them), so the alarm asks the owner for what no one can do; a cover stops that.
if [ -n "$BAD" ]; then
  # Another session's pushed branch that already clears the count covers it for COVER_HOURS from its own
  # last commit: one that stops moving stops covering and the count is reported again; no state is kept.
  SINCE=$(( $(date +%s) - COVER_HOURS * 3600 ))
  for REF in $(git for-each-ref --format='%(refname:short) %(committerdate:unix)' refs/remotes/origin \
      | awk -v since="$SINCE" '$2 > since {print $1}'); do
    NAME=${REF#origin/}
    # The judge's own branches never cover: the one that sets an exemption is not the one that checks it,
    # and a turn could otherwise push its fix and grade itself ok without landing it.
    case $NAME in
      main | HEAD | chore/systems-drawings-check-* | repair/systems-drawings-check-*) continue ;;
    esac
    # A squash-merged branch keeps commits main cannot reach, so its pull request is what says it landed.
    git cherry origin/main "$REF" 2>/dev/null | grep -q '^+' || continue
    [ -z "$(gh pr list --state merged --head "$NAME" --json number --jq '.[].number' 2>/dev/null)" ] || continue
    git checkout -q -f --detach "$REF" 2>/dev/null || continue
    if [ -z "$(bad_from_check "$(python3 error-reporting/services/systems/SystemDrawingService.py check)")" ]; then
      COVER=$NAME
      break
    fi
  done
  git checkout -q -f --detach origin/main || attention "main could not be read after the branches were read"
  [ -z "$COVER" ] || echo "a pushed branch of another session already clears $BAD, so it is not reported: $COVER"
fi

[ "$TURN" -eq 0 ] || fault "the judge's turn ended with exit $TURN"
[ -n "$LINE" ] || fault "the check printed nothing"
[ -z "$OWN" ] || fault "the judge changed files it is judged by on main during its run: $OWN"
[ -z "$UNEXPLAINED" ] || fault "files the judge is judged by reached main during its run with no pull request to explain them: $UNEXPLAINED"
[ -z "$APART" ] || fault "systems were kept apart on main during the judge's run: $APART"
[ -z "$BAD" ] || [ -n "$COVER" ] || fault "main still counts $BAD"
[ -z "$OLD" ] || fault "not compared in this pass: $OLD"
[ -z "$MAC_OLD" ] || fault "more than $MAC_DAYS days since these were compared, and the Mac holds the files they are compared with, so it has to be awake between Sunday 6:40 PM and Monday 9:40 PM: $MAC_OLD"
[ "$SYNC_RC" -eq 0 ] || fault "the loop tickets could not be kept in step with the charts: $(tail -1 <<<"$SYNC")"
if [ "$GAP_RC" -ne 0 ]; then
  SAW=$(grep -E '^(standing|unticketed)' <<<"$GAP" | head -3 | paste -sd';' -)
  # The gap count can also end on an error without printing either line, and an empty fault would report
  # attention with nothing in it, so its last line stands in for what it would have said.
  fault "${SAW:-the gap count ended with $GAP_RC: $(tail -1 <<<"$GAP")}"
fi
[ "$AGE" -lt "$BEHIND_DAYS" ] || fault "the Systems Index page has been behind main for $AGE days; a /systems run on the Mac publishes it"
report
