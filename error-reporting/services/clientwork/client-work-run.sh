#!/usr/bin/env bash
# Run the TaylorURL client work routine once.
#
# Installed at /home/sunday/bin/client-work-run.sh, with everything else in
# /home/sunday/client-work (requests.json is the source of truth), fired by cron:
#
#   0 6 * * *        /home/sunday/bin/routine-run.py business-reports -- /home/sunday/bin/business-reports-run.sh
#
# It has no cron line of its own any more: business-reports-run.sh runs it as its
# "client work" step, under that lock, and pipeline-run.sh after it.
#
# Steps, all logged to one file:
#   1. collect.py    pulls the evidence that work happened: GitHub commits and pull
#                    requests, the live sites, Claude Code sessions here, and Supabase
#                    client_sites; the Mac's texts, Claude sessions and checkouts only
#                    when the Mac is on (skipped, not failed, when it is off, and read
#                    from where they stopped the next run it is on). The one key
#                    reaches that one process only.
#   2. Claude turn   checks each open request against the evidence, applies the owner's
#                    instructions and overrides, and updates requests.json.
#                    No keys in its environment, nothing it can send with.
#   3. validate.py   puts back anything the owner's rules don't allow. Done needs proof.
#   4. needs.py      what needs the owner today (the client list to confirm, the oldest
#                    open work, clients whose texts can't be read), plus anything that failed.
#   5. build_report  Client Work.pdf, two pages (three only when open work overflows),
#                    into ~/Documents/Business on the Pi (the one copy, replaced in place),
#                    copied to the Mac's ~/Documents/Business when it is on. Nothing else
#                    on the Mac is written, and the Mac being off is not a problem.
#   6. cursors       committed only now, so a failed run is read again next time.
#
# This routine maintains the document and messages no one: not a client, and not
# the owner. It holds no mail key and does not call routine-deliver.py itself, but
# a bad run is not unreported: its attention line becomes business-reports' status,
# and that wrapper files a ticket and dispatches a repair turn. A failure is also
# written into the PDF's "Needs you" panel (as "Routine: ...") and this log, and
# the run still exits 0 so the next morning simply tries again. Do not add a
# second failure path here.
#
# --retry is accepted and does nothing: the document no longer waits on the Mac.
#
# The owner (or an agent acting for the owner) can leave instructions as text files in
# /home/sunday/client-work/instructions/pending/. The next run applies them and moves them to done/.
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
[ "${1:-}" = "--retry" ] && RETRY=1

mkdir -p "$LOGS" "$CWD/instructions/pending" "$CWD/instructions/done" "$CWD/backups"
set -a
[ -r /home/sunday/.claude/machine.env ] && . /home/sunday/.claude/machine.env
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
python3 - "$CWD/instructions/pending" "$RUN/instructions.json" <<'PY'
import json, os, sys
d, out = sys.argv[1], sys.argv[2]
items = [{"file": f, "text": open(os.path.join(d, f), errors="ignore").read()[:4000]} for f in sorted(os.listdir(d)) if not f.startswith(".")]
json.dump(items, open(out, "w"), indent=1)
PY

# 1. collect
say "collect"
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
  MODEL=${ROUTINE_MODEL:-claude-opus-5}
  LIMIT=3000
  export ROUTINE_LIMIT="$LIMIT"
  export ROUTINE_DEADLINE_EPOCH=$(( $(date +%s) + LIMIT ))
  export CLIENT_WORK_RUN="$RUN"
  say "claude turn"
  CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")
  ( cd "$CWD" && timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions < "$LOGS/$ID.prompt" ) > "$RUN/turn.log" 2>&1
  TURN=$?
  cat "$RUN/turn.log" | grep -v '^ROUTINE-STATUS:' >> "$LOG"
  TURNLINE=$(grep -E '^ROUTINE-STATUS:' "$RUN/turn.log" | tail -1)
  [ "$TURN" -ne 0 ] && PROBLEMS+=("Claude turn exited $TURN")
  case "$TURNLINE" in *attention*) PROBLEMS+=("${TURNLINE#ROUTINE-STATUS: attention }");; "") PROBLEMS+=("Claude turn printed no status line");; esac

  # 3. rules
  say "validate"
  python3 "$CWD/validate.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("requests.json was broken after the turn and was restored")
fi

# 4. what needs the owner, written for the page (sends nothing)
say "needs"
printf '%s\n' "${PROBLEMS[@]}" | sed 's/^sources failed: //' > "$RUN/problems.txt"
python3 "$CWD/needs.py" --run "$RUN" >> "$LOG" 2>&1 || PROBLEMS+=("needs.py failed; the document has no Needs you items")

# 5. the document
say "report"
if python3 "$CWD/build_report.py" --requests "$CWD/requests.json" --clients "$CWD/clients.json" \
     --needs "$RUN/needs.json" --out "$RUN/$DOC" >> "$LOG" 2>&1 \
   && PAGES=$(pdfinfo "$RUN/$DOC" | awk '/^Pages:/{print $2}') && [ "$PAGES" -ge 1 ] && [ "$PAGES" -le 3 ]; then
  deliver "$RUN" || PROBLEMS+=("could not save $DOC in ~/Documents/Business on the Pi")
else
  PROBLEMS+=("the document did not build as one to three pages")
fi

if [ -s "$RUN/digest.json" ]; then
  # 6. cursors
  python3 - "$CWD/state.json" "$RUN/cursors.json" "$STAMP" <<'PY'
import json, os, sys, time
sp, cp, stamp = sys.argv[1:]
st = json.load(open(sp)) if os.path.exists(sp) else {}
st.setdefault("cursors", {}).update(json.load(open(cp)) if os.path.exists(cp) else {})
st["last_run"] = stamp; st["last_run_at"] = time.time()
tmp = sp + ".tmp"; json.dump(st, open(tmp, "w"), indent=1); os.replace(tmp, sp)
PY
  for f in $(python3 -c 'import json,sys; print(" ".join(i["file"] for i in json.load(open(sys.argv[1]))))' "$RUN/instructions.json"); do
    mv -f "$CWD/instructions/pending/$f" "$CWD/instructions/done/$STAMP-$f" 2>/dev/null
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
