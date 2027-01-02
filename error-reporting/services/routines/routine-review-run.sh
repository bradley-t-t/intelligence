#!/usr/bin/env bash
# Nightly Routine Review (8:05 PM): one Claude turn fixes the day, and the recap stays here, in this
# run's log and in ~/routine-review/history.md, which tomorrow's run reads.
set -uo pipefail

ID=routine-review
HOME_DIR=/home/sunday/routine-review
PROMPT=$HOME_DIR/routine-review.prompt.md
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"
FACTS=$HOME_DIR/today.md
MODEL=${ROUTINE_MODEL:-opus}
# Collecting takes about three minutes. This cap on the Claude turn is the run's only deadline;
# nothing downstream waits on it finishing by a particular hour.
LIMIT=${ROUTINE_LIMIT:-2700}
# The local model's wait and try come first and have their own time (routine-run.py); Claude keeps this limit.
export ROUTINE_CLAUDE_SECONDS=$LIMIT
[ "${LOCAL_FIRST:-}" = off ] || LIMIT=$((LIMIT + ${LOCAL_FIRST_ROOM:-0}))

mkdir -p "$LOGS" "$HOME_DIR"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

# The services read main from clones of their own, never from a checkout other sessions reset.
export ROUTINE_REVIEW_REPO=$HOME_DIR/intelligence ROUTINE_REVIEW_SUNDAY_REPO=$HOME_DIR/sunday
for dir in "$ROUTINE_REVIEW_REPO" "$ROUTINE_REVIEW_SUNDAY_REPO"; do
  git -C "$dir" rev-parse --git-dir >/dev/null 2>&1 \
    || { rm -rf "$dir"; git clone -q "https://github.com/bradley-t-t/$(basename "$dir").git" "$dir"; }
  git -C "$dir" fetch -q origin && git -C "$dir" checkout -q --detach origin/main
done

STATUS=1
if [ ! -f "$PROMPT" ]; then
  echo "ROUTINE-STATUS: attention no prompt at $PROMPT" > "$LOG"
elif ! python3 "$HOME_DIR/routine_review.py" collect "$FACTS" --write > "$LOG" 2>&1; then
  echo "ROUTINE-STATUS: attention the day's facts could not be collected" >> "$LOG"
else
  # No owner is in this run, so Systemizer lets it neither quote a yes nor take an approval gate off.
  export SYSTEMIZER_ALONE=1
  START_EPOCH=$(date +%s)
  export ROUTINE_LIMIT="$LIMIT" ROUTINE_START_EPOCH="$START_EPOCH" ROUTINE_DEADLINE_EPOCH=$(( START_EPOCH + LIMIT ))
  {
    printf '[SCHEDULED TASK %s]\n\n' "$ID"
    cat "$PROMPT"
    printf '\n\n# Earlier nights\n\n'
    tail -c 6000 "$HOME_DIR/history.md" 2>/dev/null || echo "None yet."
    printf '\n\n# Left open\n\n'
    cat "$HOME_DIR/open.md" 2>/dev/null || echo "Nothing."
    printf '\n\n'
    cat "$FACTS"
  } > "$LOGS/$ID.prompt"
# The turn may not change its own judge or the state its verdicts are counted from: any of these
# files it changes is put back from the copies taken here.
  GUARD=$(mktemp -d)
  # The scripts and the prompt are tracked, and routine-install.sh owns a tracked file: a merge that lands while
  # the turn runs is installed under it, from the checkout the installer compares against. A file
  # that now matches that checkout holds what main holds, which is the only thing the verdicts need
  # of it, so putting the copy taken before the turn back would undo a merge for the minute until
  # the installer lands it again, and would raise a person for a night nobody touched anything.
  INSTALL_CHECKOUT=${ROUTINE_INSTALL_BASE:-$HOME/routine-install}/intelligence
  INSTALL_MANIFEST=$INSTALL_CHECKOUT/error-reporting/constants/routines/installed.tsv
  from_main() {
    local source
    [ -f "$INSTALL_MANIFEST" ] || return 1
    source=$(awk -F'\t' -v want="$1" '$2 == want {print $1; exit}' "$INSTALL_MANIFEST")
    [ -n "$source" ] && [ -f "$INSTALL_CHECKOUT/$source" ] && cmp -s "$INSTALL_CHECKOUT/$source" "$1"
  }
  OWN=("$HOME_DIR/routine_review.py" "$HOME_DIR/routine_result.py"
       "$HOME_DIR"/RoutineReview*.py "$HOME_DIR"/RoutineResult*.py /home/sunday/bin/routine-review-run.sh "$PROMPT"
       "$HOME_DIR/routine-history.jsonl" "$HOME_DIR/changes.jsonl"
       "$HOME_DIR/open-ages.json" "$HOME_DIR/changes-rejected.log"
       "$HOME_DIR/lessons-waiting.json" "$HOME_DIR/lessons-dropped.jsonl")
  SUMS=()
  for i in "${!OWN[@]}"; do
    SUMS[$i]=$(sha256sum "${OWN[$i]}" 2>/dev/null | cut -d' ' -f1)
    [ -n "${SUMS[$i]}" ] && cp -p "${OWN[$i]}" "$GUARD/$i"
  done
  # The run ledger, the ticket history and the ticket records are other routines' files the turn's
  # verdicts are counted from, so they are checked row by row after it, not restored whole.
  python3 "$HOME_DIR/routine_review.py" guard-take "$GUARD/counted"
  cd "$HOME_DIR" && timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
    < "$LOGS/$ID.prompt" >> "$LOG" 2>&1
  STATUS=$?
  PUT_BACK=""
  IN_STEP=""
  for i in "${!OWN[@]}"; do
    f=${OWN[$i]}
    if [ -z "${SUMS[$i]}" ]; then
      # Missing before the turn, so one there now was made by the turn, unless it is a tracked file
      # the installer added from main.
      [ -e "$f" ] || [ -L "$f" ] || continue
      if from_main "$f"; then
        IN_STEP="$IN_STEP ${f##*/} added from main while the turn ran;"
        continue
      fi
      if rm -f "$f"; then
        PUT_BACK="$PUT_BACK ${f##*/} removed (the turn made it);"
      else
        PUT_BACK="$PUT_BACK ${f##*/} COULD NOT BE REMOVED;"
      fi
      continue
    fi
    [ "$(sha256sum "$f" 2>/dev/null | cut -d' ' -f1)" = "${SUMS[$i]}" ] && continue
    if from_main "$f"; then
      IN_STEP="$IN_STEP ${f##*/} brought in step with main while the turn ran;"
      continue
    fi
    if [ "$(sha256sum "$GUARD/$i" | cut -d' ' -f1)" = "${SUMS[$i]}" ] \
        && cp -p "$GUARD/$i" "$f.restore" && mv "$f.restore" "$f"; then
      PUT_BACK="$PUT_BACK ${f##*/} restored;"
    else
      PUT_BACK="$PUT_BACK ${f##*/} COULD NOT BE RESTORED;"
    fi
  done
  LEDGER_NOTE=$(python3 "$HOME_DIR/routine_review.py" guard-check "$GUARD/counted" 2>&1 | tail -1)
  rm -rf "$GUARD"
  # The note goes inside the recap: just before the log's last status line. A file the installer
  # brought in step is in the note and never on the status line, since nothing about it needs doing.
  NOTE=""
  [ -n "$PUT_BACK" ] && NOTE="The review tried to edit its own files:$PUT_BACK"
  [ -n "$IN_STEP" ] && NOTE="$NOTE${NOTE:+ }The installer owns these and left them as main has them:$IN_STEP"
  [ -n "$NOTE" ] && python3 - "$LOG" "$NOTE" <<'PY'
import os, sys
log, note = sys.argv[1], sys.argv[2]
lines = open(log, "rb").read().decode("utf-8", "replace").splitlines(True)
at = max([i for i, l in enumerate(lines) if l.startswith("ROUTINE-STATUS:")] or [len(lines)])
lines.insert(at, note + "\n")
with open(log + ".tmp", "w") as handle:
    handle.writelines(lines)
os.replace(log + ".tmp", log)
PY
fi

# A CHANGES: line is filed only when it names a routine the run ledger counts and a count it
# keeps; any other could never be judged, so it is refused at this door.
COUNTED=$(python3 "$HOME_DIR/routine_review.py" counted 2>/dev/null)
# Keeps the newest 60 history.md recaps, 50 changes-rejected.log lines and 500 lessons-dropped
# lines; tomorrow's facts count the rejects and take dropped lessons off the waiting list.
python3 - "$LOG" "$HOME_DIR" "$COUNTED" <<'PY'
import datetime, json, os, re, sys
log, home = sys.argv[1], sys.argv[2]
counted = set(sys.argv[3].split())
COUNTS = ("failures", "attention", "missing", "tickets_opened", "runs", "usage")
night = datetime.date.today().isoformat()
MARKER = re.compile(r"^[\s#>*_-]*CHANGES:[*_]*\s*(.*)$")

def text(path):
    try:
        return open(path, "rb").read().decode("utf-8", "replace")
    except OSError:
        return ""

def replace(path, lines):
    with open(path + ".tmp", "w") as handle:
        handle.writelines(lines)
    os.replace(path + ".tmp", path)

recaps = re.findall(r"^RECAP:[^\n]*\n(.*?)^ROUTINE-STATUS:", text(log), re.M | re.S)
prose, changes, rejected = [], [], []
marker, found = None, 0
for line in (recaps[-1] if recaps else "").splitlines():
    start = MARKER.match(line)
    if start:
        if marker is not None and not found:
            rejected.append("%s\t(no readable change after) %s\n" % (night, marker[:500]))
        marker, found, line = line, 0, start.group(1)
        if not line.strip():
            continue
    item = line.strip()
    item = item[2:].strip() if item.startswith("- ") else item
    if marker is not None and (not item or item.startswith("```")) and not found:
        continue
    if marker is not None and item.startswith("{"):
        try:
            change = json.loads(item)
        except ValueError:
            change = None
        if isinstance(change, dict) and counted and (change.get("routine") not in counted
                                                     or change.get("count") not in COUNTS
                                                     or change.get("expect") not in ("down", "up")):
            rejected.append("%s\t(no verdict can judge it) %s\n" % (night, item[:500]))
            found += 1
        elif isinstance(change, dict):
            changes.append(json.dumps(dict(change, night=night, by="review")) + "\n")
            found += 1
        else:
            rejected.append("%s\t%s\n" % (night, item[:500]))
        continue
    if marker is not None and item.startswith("```"):
        continue
    if marker is not None and not found:
        rejected.append("%s\t(no readable change after) %s\n" % (night, marker[:500]))
    marker = None
    # A line shaped like an entry's heading would split the entry in two.
    prose.append(" " + line if re.match(r"## \d{4}-\d{2}-\d{2}", line) else line)
if marker is not None and not found:
    rejected.append("%s\t(no readable change after) %s\n" % (night, marker[:500]))
drops = [json.dumps({"key": key, "why": " ".join(why.split())[:300], "night": night}) + "\n" for key, why in
         re.findall(r"^[\s>*_-]*LESSON-DROPPED:[*_]*\s*([0-9a-f]{8})\s+(\S.*)$", recaps[-1] if recaps else "", re.M)]
if drops:
    replace(home + "/lessons-dropped.jsonl", (text(home + "/lessons-dropped.jsonl").splitlines(True) + drops)[-500:])
with open(home + "/changes.jsonl", "a") as handle:
    handle.writelines(changes)
if rejected:
    replace(home + "/changes-rejected.log", (text(home + "/changes-rejected.log").splitlines(True) + rejected)[-50:])
path = home + "/history.md"
entries = [e for e in re.split(r"(?m)^(?=## \d{4}-\d{2}-\d{2})", text(path)) if e.strip()]
entries.append("## %s\n\n%s\n" % (night, "\n".join(prose).strip("\n")))
replace(path, entries[-60:])
PY

# Only the next review reads the recap, so each item the facts raise becomes the last status
# line, which the routine door raises nightly until it clears.

# STATUS is 0 only when the facts were collected and the turn ran.
if [ "$STATUS" -eq 0 ] && [ -s "$FACTS" ]; then
  # Items come from the facts (open.md lines 7 nights old, lessons waiting 3 nights, changes that
  # cannot be undone, failed readings), not the turn's prose, so the turn cannot leave one out.
  # The facts were collected before the turn, so each item the review can put right in the same run
  # is read again here from what the turn left: the changes no verdict can judge (unrefiled), and
  # the lessons waiting, the lessons seen twice and the open.md lines (restated). An item it has
  # already cleared is nobody's to do. The facts' own item stands whenever a reading fails.
  REFILED_READ=no
  if UNREFILED=$(python3 "$HOME_DIR/routine_review.py" unrefiled 2>>"$LOG"); then
    REFILED_READ=yes
  else
    UNREFILED=""
    echo "the changes no verdict can judge could not be read again after the turn" >> "$LOG"
  fi
  RESTATED_READ=no
  if RESTATED=$(python3 "$HOME_DIR/routine_review.py" restated 2>>"$LOG"); then
    RESTATED_READ=yes
  else
    RESTATED=""
    echo "the items the review clears itself could not be read again after the turn" >> "$LOG"
  fi
  NEEDS=$(python3 - "$FACTS" "$REFILED_READ" "$UNREFILED" "$RESTATED_READ" "$RESTATED" "$LOG" /home/sunday/routine-logs/run-ledger.tsv <<'PY'
import re, sys
text = open(sys.argv[1], "rb").read().decode("utf-8", "replace")
# The routines the run ledger holds rows for, the same names the stall count reads a clause under.
try:
    with open(sys.argv[7], "rb") as handle:
        names = {row[1] for row in (line.decode("utf-8", "replace").split("\t") for line in handle)
                 if len(row) >= 6} - {"routine-review"}
except OSError:
    names = set()
log = open(sys.argv[6], "rb").read().decode("utf-8", "replace")
# What restated printed stands in for the sections of the same name: a label it printed takes the facts'
# section out, whether it left an item standing under that label or none at all.
restated, covered = {}, set()
if sys.argv[4] == "yes":
    for line in sys.argv[5].splitlines():
        label, _, item = line.partition("\t")
        label = label.strip()
        if not label:
            continue
        covered.add(label)
        if item.strip():
            restated.setdefault(label, []).append(" ".join(item.split()))
raised = []
for label, body in re.findall(r"^#+ Raise tonight:?\s*([^\n]*)\n(.*?)(?=^#)", text + "\n#", re.M | re.S):
    label = label.strip()
    items = [l.strip()[2:].strip() for l in body.splitlines() if l.strip().startswith("- ")
             and l.strip()[2:].strip().lower() not in ("none", "nothing", "empty")]
    raised += restated.get(label, []) if label in covered else items
raised += [l.strip().lstrip("- ").strip() for l in text.splitlines() if "cannot undo: raise it" in l.lower()]
# The routine the facts ask about tonight (the most long Bash output on Claude) needs a HANDOVER line
# in the recap naming it, or the prompt's ask goes unanswered night after night.
asked = re.search(r"^- Asked tonight: ([\w.-]+), (\d+)k characters", text, re.M)
if asked:
    name, chars = asked.group(1), asked.group(2)
    recaps = re.findall(r"^RECAP:[^\n]*\n(.*?)^ROUTINE-STATUS:", log, re.M | re.S)
    if not re.search(r"^[\s>*_-]*HANDOVER:[*_]*\s*" + re.escape(name) + r"\b", recaps[-1] if recaps else "", re.M):
        raised.insert(0, "the recap gave no HANDOVER verdict for %s, the routine whose turns took the most long"
                      " Bash output on Claude (%sk characters in 7 days)" % (name, chars))
# Only when the reading after the turn succeeded: its line replaces the facts' one, and is left out
# when the turn filed every refused change again.
UNJUDGED_RAISE = "changes last night named no routine the run ledger counts"
if sys.argv[2] == "yes":
    raised = [r for r in raised if UNJUDGED_RAISE not in r]
    if sys.argv[3].strip():
        raised.append(" ".join(sys.argv[3].split()))
# An open.md line about another routine is that routine's shortfall, not the review's. When every item
# raised is one, the line is a `decision` with one clause per routine, ticketed like attention, and the
# stall count reads each clause (split on "; ") under the routine it names.
OWNED = re.compile(r"^(\d+ nights?): ([\w.-]+): (.*)$")
# A routine short of its goal tonight is named first, so the stall count holds the shortfall against that routine and
# not the review. It stays `attention`, because only attention sends a repair turn. The review's own shortfall, or one
# of a name the ledger does not hold, is never reworded and counts against the review.
SHORT = re.compile(r"^([\w.-]+) (met \d+ of \d+ of its goal)(.*)$")
raised = [" ".join(r.split()) for r in raised]
short = [m for m in map(SHORT.match, raised) if m and m.group(1) in names]
rest = [r for r in raised if r not in {m.group(0) for m in short}]
relays = [OWNED.match(r) for r in rest]
# A reading the collector could not make leaves its counts unknown, and a review judged on them is blind.
part = re.search(r"^## Unread tonight[^\n]*\n(.*?)(?=^#)", text + "\n#", re.M | re.S)
unread = [l.strip()[2:].strip() for l in (part.group(1) if part else "").splitlines()
          if l.strip().startswith("- ") and l.strip()[2:].strip().lower() != "none"]
parts = []
if short:
    # The ledger keeps 160 characters, 26 of them the status word: several shortfalls share the rest, so every name fits.
    heads = ["%s: %s" % m.group(1, 2) for m in short]
    room = 170 if len(short) == 1 else max(0, (134 - sum(len(h) + 2 for h in heads)) // len(short))
    told = [h + m.group(3).replace("; ", ", ")[:room].rstrip(" ,:") for h, m in zip(heads, short)]
    if not unread and all(m and m.group(2) in names for m in relays):
        print("; ".join(told + [("%s: %s (%s)" % (m.group(2), m.group(3).replace("; ", ", "), m.group(1)))[:200]
                                for m in relays]))
        sys.exit(0)
    # Something of the review's own stands too: it is said first, so the run counts against the review, and the
    # shortfalls come before the cap of three below can leave one out.
    raised = rest[:1] + told + rest[1:]
elif raised and not unread and all(m and m.group(2) in names for m in relays):
    print("DECISION " + "; ".join(("%s: %s (%s)" % (m.group(2), m.group(3).replace("; ", ", "), m.group(1)))[:200] for m in relays))
    sys.exit(0)
if raised:
    parts.append("Needs you: " + "; ".join(" ".join(r.split())[:160] for r in raised[:3])
                 + ("; and %d more in the recap" % (len(raised) - 3) if len(raised) > 3 else ""))
if unread:
    parts.append("could not read tonight, so these counts are unknown: " + "; ".join(u[:120] for u in unread[:4])
                 + ("; and %d more in the facts" % (len(unread) - 4) if len(unread) > 4 else ""))
print(" | ".join(parts))
PY
)
fi
# A changed ledger or ticket, or a guarded file of the review's own, is raised on the status
# line, not only in the recap.
GUARDED=$(printf '%s' "${LEDGER_NOTE:-}${PUT_BACK:+ the review tried to edit its own files:${PUT_BACK:-}}" | tr -s ' ' | cut -c1-300)
NEEDS=${NEEDS:-}
[ -n "$GUARDED" ] && NEEDS="$GUARDED${NEEDS:+ | $NEEDS}"
if [ -z "$GUARDED" ] && [ "${NEEDS#DECISION }" != "$NEEDS" ]; then
  echo "ROUTINE-STATUS: decision ${NEEDS#DECISION }" >> "$LOG"
else
  NEEDS=${NEEDS/DECISION /Needs you: }
  [ -z "$NEEDS" ] || echo "ROUTINE-STATUS: attention $NEEDS" >> "$LOG"
fi

python3 /home/sunday/bin/routine-deliver.py "$ID" "$STATUS" "$LOG" 2>&1 \
  | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  $ID  |" >> "$LOGS/deliver.log"

python3 - "$ID" "$STATUS" "$LOG" <<'PY'
import json, os, sys, time
routine, status, log = sys.argv[1], int(sys.argv[2]), sys.argv[3]
path = os.path.join(os.path.dirname(log), routine + ".status.json")
json.dump({"routine": routine, "exit": status, "at": time.time(), "log": os.path.basename(log)}, open(path, "w"))
PY

ln -sfn "$LOG" "$LOGS/$ID-latest.log"
find "$LOGS" -name "$ID-2*.log" -mtime +21 -delete
exit $STATUS
