#!/usr/bin/env bash
# Run by business-reports-run.sh and client-work-catchup.sh; it messages no one and sends no mail.
# Problems go only in its ROUTINE-STATUS line, which both callers relay: add no second failure path.
set -uo pipefail

ID=client-work
CWD=/home/sunday/client-work
PROMPT=$CWD/client-work.prompt.md
LOGS=/home/sunday/routine-logs
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
TODAY=$(date +%F)
LOG="$LOGS/$ID-$STAMP.log"
RUN="$CWD/runs/$STAMP"
CRED=/home/sunday/bin/with-credential.py
DOC="Client Work.pdf"
RETRY=0
CURSORS=""
# --retry stops after the input check and exits 0 without a run.
[ "${1:-}" = "--retry" ] && RETRY=1

mkdir -p "$LOGS" "$CWD/instructions/pending" "$CWD/instructions/done" "$CWD/backups"
set -a
[ -r /home/sunday/.claude/config/machine.env ] && . /home/sunday/.claude/config/machine.env
set +a

say() { printf '%s  %s\n' "$(date +%H:%M:%S)" "$*" >> "$LOG"; }
PROBLEMS=()

if [ ! -f "$PROMPT" ] || [ ! -f "$CWD/requests.json" ] || [ ! -f "$CWD/clients.json" ]; then
  echo "$ID: missing $PROMPT, requests.json or clients.json" | tee "$LOG"
  echo "ROUTINE-STATUS: attention client work files are missing from $CWD" >> "$LOG"
  exit 1
fi

deliver() {   # deliver <run dir>: the Pi copy, then the Mac's if it is on
  local r="$1"
  local out
  out=$(python3 /home/sunday/pipeline/pipelib.py publish "$r/$DOC" "$DOC" 2>&1) || { say "$out"; return 1; }
  say "$out"
  python3 - "$CWD/state.json" "$TODAY" "$(basename "$r")" <<'PY'
import json, os, sys, time
sp, day, run = sys.argv[1:]
st = json.load(open(sp)) if os.path.exists(sp) else {}
st["last_delivered"] = day; st["last_delivered_run"] = run; st["last_delivered_at"] = time.time()
tmp = sp + ".tmp"; json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, sp)
PY
}

if [ "$RETRY" = 1 ]; then
  exit 0
fi

mkdir -p "$RUN"
cp "$CWD/requests.json" "$RUN/requests.before.json"
cp "$CWD/requests.json" "$CWD/backups/requests-$STAMP.json"
cp "$CWD/clients.json" "$CWD/backups/clients-$STAMP.json"
ls -1t "$CWD"/backups/requests-*.json 2>/dev/null | tail -n +61 | xargs -r rm -f
ls -1t "$CWD"/backups/clients-*.json 2>/dev/null | tail -n +61 | xargs -r rm -f
# Text files in instructions/pending are the owner's instructions for the turn; step 6 moves them
# to done/.
python3 - "$CWD/instructions/pending" "$RUN/instructions.json" <<'PY'
import json, os, sys
d, out = sys.argv[1], sys.argv[2]
items = [{"file": f, "text": open(os.path.join(d, f), errors="ignore").read()[:4000]} for f in sorted(os.listdir(d)) if not f.startswith(".")]
json.dump(items, open(out, "w"), indent=1)
PY

# 1. collect
say "collect"
# The Supabase key reaches this one process only, never the Claude turn.
timeout 2400 "$CRED" supabase-service-role-sunday=SUPABASE_SERVICE_ROLE_KEY \
  -- python3 "$CWD/collect.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("collect exited $?")
if [ ! -s "$RUN/digest.json" ]; then
  PROBLEMS+=("the collector produced nothing, so today's commits and sites weren't read; the list below is from the last good run")
else
  ERRS=$(python3 -c 'import json,sys; e=json.load(open(sys.argv[1])).get("errors",{}); print("; ".join("%s: %s"%(k,str(v)[:160]) for k,v in e.items()))' "$RUN/digest.json")
  [ -n "$ERRS" ] && PROBLEMS+=("sources failed: $ERRS")

  # 2. the Claude turn
  {
    printf '[SCHEDULED TASK %s]\n\n' "$ID"
    printf 'CLIENT_WORK_RUN=%s\nToday is %s.\n\n' "$RUN" "$(date '+%A, %B %-d, %Y')"
    cat "$PROMPT"
  } > "$LOGS/$ID.prompt"
  MODEL=${ROUTINE_MODEL:-claude-opus-5-5}
  LIMIT=3000
  export ROUTINE_LIMIT="$LIMIT"
  export ROUTINE_DEADLINE_EPOCH=$(( $(date +%s) + LIMIT ))
  export CLIENT_WORK_RUN="$RUN"
  # A local-model try closes this run on "ok" without re-auditing anything: on Dec 17 it closed the
  # turn in 270 seconds and the client work met 29 of 45, every miss a request not re-audited. The
  # re-audits are the run's job, so it goes to Claude straight away.
  export LOCAL_FIRST=off
  say "claude turn"
  # The turn runs with permissions skipped and inherits machine.env: never export a mail or service
  # key into this environment.
  CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")
  ( cd "$CWD" && timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < "$LOGS/$ID.prompt" ) > "$RUN/turn.log" 2>&1
  TURN=$?
  cat "$RUN/turn.log" | grep -v '^ROUTINE-STATUS:' >> "$LOG"
  TURNLINE=$(grep -E '^ROUTINE-STATUS:' "$RUN/turn.log" | tail -1)
  [ "$TURN" -ne 0 ] && PROBLEMS+=("Claude turn exited $TURN")
  case "$TURNLINE" in *attention*) PROBLEMS+=("${TURNLINE#ROUTINE-STATUS: attention }");; "") PROBLEMS+=("Claude turn printed no status line");; esac

  # 3. rules: validate.py corrects what the owner's rules don't allow; Done needs evidence
  say "validate"
  if ! python3 "$CWD/validate.py" --run "$RUN" >> "$LOG" 2>&1; then
    PROBLEMS+=("requests.json was broken after the turn and was restored")
  elif [ "$TURN" -eq 0 ] && [[ "$TURNLINE" == "ROUTINE-STATUS: ok"* ]]; then
    CURSORS="$RUN/cursors.json"
  fi
fi

# 4. what needs the owner, written for the page (sends nothing)
say "needs"
printf '%s\n' "${PROBLEMS[@]}" | sed 's/^sources failed: //' > "$RUN/problems.txt"
python3 "$CWD/needs.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("needs.py failed; the document has no Needs you items")

# 5. the document
say "report"
# Three different things end this step, and each says which, because the problem reaches the review
# only as this line: a build that crashed is read in the traceback above it, a document that cannot be
# measured in the file, and a page count in the count. One message for all three sent the review after a
# page count that was never the problem (2026-12-04: build_report.py raised AttributeError on R.HAIR and
# wrote no document at all, and the cause went unread for eight nights).
if ! python3 "$CWD/build_report.py" --requests "$CWD/requests.json" --clients "$CWD/clients.json" \
       --needs "$RUN/needs.json" --out "$RUN/$DOC" >> "$LOG" 2>&1; then
  PROBLEMS+=("build_report.py failed and wrote no $DOC; its error is at the end of the run log")
elif ! PAGES=$(pdfinfo "$RUN/$DOC" 2>>"$LOG" | awk '/^Pages:/{print $2}') || [ -z "$PAGES" ]; then
  PROBLEMS+=("$DOC was built but its page count could not be read")
elif [ "$PAGES" -lt 1 ] || [ "$PAGES" -gt 3 ]; then
  PROBLEMS+=("the document built as $PAGES pages, not one to three")
else
  deliver "$RUN" || PROBLEMS+=("could not save $DOC in ~/Documents/Business on the Pi")
fi

if [ -s "$RUN/digest.json" ]; then
  # 6. cursors, saved last: a run that stops before this step reads the same items again next time
  python3 - "$CWD/state.json" "$CURSORS" "$STAMP" <<'PY'
import json, os, sys, time
sp, cp, stamp = sys.argv[1:]
st = json.load(open(sp)) if os.path.exists(sp) else {}
st.setdefault("cursors", {}).update(json.load(open(cp)) if os.path.exists(cp) else {})
st["last_run"] = stamp; st["last_run_at"] = time.time()
tmp = sp + ".tmp"; json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, sp)
PY
  for f in $(python3 -c 'import json,sys; print(" ".join(i["file"] for i in json.load(open(sys.argv[1]))))' "$RUN/instructions.json"); do
    if python3 - "$CWD/requests.json" "$f" <<'PY'
import json, sys
log = json.load(open(sys.argv[1])).get("instructions_log") or []
sys.exit(0 if any(sys.argv[2] in str(e.get("source", "")) for e in log if isinstance(e, dict)) else 1)
PY
    then
      mv -f "$CWD/instructions/pending/$f" "$CWD/instructions/done/$STAMP-$f" 2>/dev/null
    else
      PROBLEMS+=("the owner's instruction $f was not applied, so it stays pending for the next run")
    fi
  done
  find "$CWD/runs" -mindepth 1 -maxdepth 1 -type d -mtime +45 -exec rm -rf {} + 2>/dev/null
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
