#!/usr/bin/env bash
# Daily sales pipeline: collect, a keyless Claude turn, validate, stale, needs, report, cursors.
# Messages no one: a failure goes on the report's "Needs you" panel and the run still exits 0.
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
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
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
# A request to Sunday that names a lead becomes a pending answer too, so it reaches
# this run even when Sunday ran no tool. A failed scan keeps its cursor and is raised.
python3 /home/sunday/bin/pipeline-answer.py --from-speech >> "$LOG" 2>&1 || PROBLEMS+=("the scan of Sunday's speech log for the owner's answers failed")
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
  PROBLEMS+=("the collector produced nothing, so today's Supabase and Stripe changes weren't read; the leads below are from the last good run")
else
  ERRS=$(python3 -c 'import json,sys; e=json.load(open(sys.argv[1])).get("errors",{}); print("; ".join("%s: %s"%(k,str(v)[:160]) for k,v in e.items()))' "$RUN/digest.json")
  [ -n "$ERRS" ] && PROBLEMS+=("sources failed: $ERRS")

  # 2. the Claude turn
  {
    printf '[SCHEDULED TASK %s]\n\n' "$ID"
    printf 'PIPELINE_RUN=%s\nToday is %s.\n\n' "$RUN" "$(date '+%A, %B %-d, %Y')"
    cat "$PROMPT"
  } > "$LOGS/$ID.prompt"
  MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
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

# 4. what needs attention, written for the page (sends nothing)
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
  # An owner's answer counts as applied only once instructions_log names its file. One the turn
  # skipped stays pending for the next run and is raised, so an answer is never filed away unread.
  for f in $(python3 -c 'import json,sys; print(" ".join(i["file"] for i in json.load(open(sys.argv[1]))))' "$RUN/instructions.json"); do
    if python3 - "$PIPE/leads.json" "$f" <<'PY'
import json, sys
log = json.load(open(sys.argv[1])).get("instructions_log") or []
sys.exit(0 if any(sys.argv[2] in str(e.get("source", "")) for e in log if isinstance(e, dict)) else 1)
PY
    then
      mv -f "$PIPE/instructions/pending/$f" "$PIPE/instructions/done/$STAMP-$f" 2>/dev/null
    else
      PROBLEMS+=("the owner's answer $f was not applied, so it stays pending for the next run")
    fi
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
