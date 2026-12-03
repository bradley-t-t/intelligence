#!/usr/bin/env bash
# Run the TaylorURL sales pipeline routine once.
#
# Installed at /home/sunday/bin/pipeline-run.sh, with everything else in
# /home/sunday/pipeline (leads.json is the source of truth), fired by cron:
#
#   0 7 * * *     flock -n /home/sunday/routine-logs/pipeline.lock /home/sunday/bin/pipeline-run.sh
#
# Steps, all logged to one file:
#   1. collect.py    pulls Outlook mail (the Pi's own Claude with the Pi's ms365
#                    sign-in), Supabase, Stripe and the Pi's Claude transcripts.
#                    The two keys reach that one process only.
#   2. Claude turn   matches it to the leads and updates leads.json.
#                    No keys in its environment, nothing it can send with.
#   3. validate.py   puts back anything Trenton's rules don't allow.
#   3b. stale        pipelib.py stale: a lead with no recorded touch in 60 days is
#                    flagged under "Needs you" for Trenton to drop or keep, at most once
#                    in 14 days counted from a report that showed it; a suggestion whose
#                    first_seen is over 30 days old is marked expired. It never moves a lead. Skipped when the mail read failed.
#   4. needs.py      what needs Trenton today (due, overdue, replied, paid, expiring),
#                    plus anything that failed. No ready-to-send drafts.
#   5. build_report  Pipeline Report.pdf, two pages (more when the lead cards need
#                    them), into ~/Documents/Business on the Pi (the one copy, replaced
#                    in place), and copied to the Mac's ~/Documents/Business when it is on. The Mac being off is not a problem.
#                    "Needs you" on page 1, "Possible new leads" on page 2.
#   6. cursors       committed only now, so a failed run is read again next time.
#
# This routine maintains the document and messages no one: not a lead, and not
# Trenton. It holds no mail key and does not call routine-deliver.py, so a bad
# run files no ticket, dispatches no repair turn and sends no email. A failure
# is written into the PDF's "Needs you" panel (as "Routine: ...") and this log,
# and the run still exits 0 so the next morning simply tries again.
#
# Trenton (or an agent for him) can leave instructions as text files in
# /home/sunday/pipeline/instructions/pending/. The next run applies them and moves them to done/.
set -uo pipefail

ID=pipeline
PIPE=/home/sunday/pipeline
PROMPT=$PIPE/pipeline.prompt.md
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LOGS/$ID-$STAMP.log"
RUN="$PIPE/runs/$STAMP"
CRED=/home/sunday/bin/with-credential.py
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

mkdir -p "$LOGS" "$RUN" "$PIPE/instructions/pending" "$PIPE/instructions/done" "$PIPE/backups"
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
set +a

say() { printf '%s  %s\n' "$(date +%H:%M:%S)" "$*" >> "$LOG"; }
PROBLEMS=()

if [ ! -f "$PROMPT" ] || [ ! -f "$PIPE/leads.json" ]; then
  echo "$ID: missing $PROMPT or leads.json" | tee "$LOG"
  echo "ROUTINE-STATUS: attention pipeline files are missing from $PIPE" >> "$LOG"
  exit 1
fi

cp "$PIPE/leads.json" "$RUN/leads.before.json"
cp "$PIPE/leads.json" "$PIPE/backups/leads-$STAMP.json"
ls -1t "$PIPE"/backups/leads-*.json 2>/dev/null | tail -n +61 | xargs -r rm -f
python3 - "$PIPE/instructions/pending" "$RUN/instructions.json" <<'PY'
import json, os, sys
d, out = sys.argv[1], sys.argv[2]
items = [{"file": f, "text": open(os.path.join(d, f), errors="ignore").read()[:4000]} for f in sorted(os.listdir(d)) if not f.startswith(".")]
json.dump(items, open(out, "w"), indent=1)
PY

# 1. collect
say "collect"
timeout 2400 "$CRED" supabase-service-role-sunday=SUPABASE_SERVICE_ROLE_KEY stripe-restricted-readonly-taylorurl=STRIPE_API_KEY \
  -- python3 "$PIPE/collect.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("collect exited $?")
if [ ! -s "$RUN/digest.json" ]; then
  PROBLEMS+=("the collector produced nothing, so today's email and Supabase changes weren't read; the leads below are from the last good run")
else
  ERRS=$(python3 -c 'import json,sys; e=json.load(open(sys.argv[1])).get("errors",{}); print("; ".join("%s: %s"%(k,str(v)[:160]) for k,v in e.items()))' "$RUN/digest.json")
  [ -n "$ERRS" ] && PROBLEMS+=("sources failed: $ERRS")

  # 2. the Claude turn
  {
    printf '[SCHEDULED TASK %s]\n\n' "$ID"
    printf 'PIPELINE_RUN=%s\nToday is %s.\n\n' "$RUN" "$(date '+%A, %B %-d, %Y')"
    cat "$PROMPT"
  } > "$LOGS/$ID.prompt"
  MODEL=${ROUTINE_MODEL:-claude-opus-5}
  LIMIT=2400
  export ROUTINE_LIMIT="$LIMIT"
  export ROUTINE_DEADLINE_EPOCH=$(( $(date +%s) + LIMIT ))
  export PIPELINE_RUN="$RUN"
  say "claude turn"
  ( cd "$PIPE" && timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < "$LOGS/$ID.prompt" ) > "$RUN/turn.log" 2>&1
  TURN=$?
  cat "$RUN/turn.log" | grep -v '^ROUTINE-STATUS:' >> "$LOG"
  TURNLINE=$(grep -E '^ROUTINE-STATUS:' "$RUN/turn.log" | tail -1)
  [ "$TURN" -ne 0 ] && PROBLEMS+=("Claude turn exited $TURN")
  case "$TURNLINE" in *attention*) PROBLEMS+=("${TURNLINE#ROUTINE-STATUS: attention }");; "") PROBLEMS+=("Claude turn printed no status line");; esac

  # 3. rules
  say "validate"
  python3 "$PIPE/validate.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("leads.json was broken after the turn and was restored")
fi

# 3b. stale, by script after the turn and validate, so the turn never grades it.
#     Its own failure only skips this step.
say "stale"
STALE=$(python3 "$PIPE/pipelib.py" stale "$RUN" 2>&1)
if [ $? -ne 0 ]; then LAST=${STALE##*$'\n'}; PROBLEMS+=("${LAST#stale: }"); fi
printf '%s\n' "$STALE" >> "$LOG"

# 4. what needs him, written for the page (sends nothing)
say "needs"
printf '%s\n' "${PROBLEMS[@]}" | sed 's/^sources failed: //' > "$RUN/problems.txt"
python3 "$PIPE/needs.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("needs.py failed; the report has no Needs you items")

# 5. report
say "report"
SHOWN=0
  if python3 "$PIPE/build_report.py" --leads "$PIPE/leads.json" --needs "$RUN/needs.json" --out "$RUN/Pipeline Report.pdf" >> "$LOG" 2>&1 \
     && [ "$(pdfinfo "$RUN/Pipeline Report.pdf" | awk '/^Pages:/{print $2}')" -ge 2 ]; then
    if OUT=$(python3 "$PIPE/pipelib.py" publish "$RUN/Pipeline Report.pdf" "Pipeline Report.pdf" 2>&1); then
      [ -s "$RUN/needs.json" ] && SHOWN=1
    else
      PROBLEMS+=("could not save Pipeline Report.pdf in ~/Documents/Business on the Pi")
    fi
    say "$OUT"
  else
    PROBLEMS+=("report did not build")
  fi

if [ -s "$RUN/digest.json" ]; then
  # 6. cursors, and the stale flags' dates once the report that shows them built
  python3 - "$PIPE/state.json" "$RUN/cursors.json" "$STAMP" "$RUN/stale.json" "$SHOWN" <<'PY'
import json, os, sys, time
sp, cp, stamp, stp, shown = sys.argv[1:]
st = json.load(open(sp)) if os.path.exists(sp) else {}
st.pop("alerted", None)  # dead since 2026-11-04: nothing reads it
st.setdefault("cursors", {}).update(json.load(open(cp)) if os.path.exists(cp) else {})
st["last_run"] = stamp; st["last_run_at"] = time.time()
if shown == "1" and os.path.exists(stp):
    st["stale_listed"] = json.load(open(stp)).get("listed", {})
tmp = sp + ".tmp"; json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, sp)
PY
  for f in $(python3 -c 'import json,sys; print(" ".join(i["file"] for i in json.load(open(sys.argv[1]))))' "$RUN/instructions.json"); do
    mv -f "$PIPE/instructions/pending/$f" "$PIPE/instructions/done/$STAMP-$f" 2>/dev/null
  done
  find "$PIPE/runs" -mindepth 1 -maxdepth 1 -type d -mtime +45 -exec rm -rf {} + 2>/dev/null

fi

# The status line stays in the log for whoever reads it; nothing here acts on it.
if [ ${#PROBLEMS[@]} -eq 0 ]; then
  echo "ROUTINE-STATUS: ok" >> "$LOG"
else
  echo "ROUTINE-STATUS: attention $(IFS='; '; echo "${PROBLEMS[*]}" | cut -c1-600) (shown in the PDF; no email)" >> "$LOG"
fi
STATUS=0

python3 - "$ID" "$STATUS" "$LOG" <<PY
import json, os, sys, time
routine, status, log = sys.argv[1], int(sys.argv[2]), sys.argv[3]
path = os.path.join(os.path.dirname(log), routine + ".status.json")
json.dump({"routine": routine, "exit": status, "at": time.time(),
           "log": os.path.basename(log)}, open(path, "w"))
PY

ln -sfn "$LOG" "$LOGS/$ID-latest.log"
exit $STATUS
