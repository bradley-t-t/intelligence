#!/usr/bin/env bash
# Repairs the routine that just reported attention, then mails what happened. routine-deliver.py
# starts it detached so its lock stays free; the EXIT trap mails on every path out, even early ones.
set -uo pipefail

# The turn runs unattended with permissions skipped, so it must never see the send key;
# report() gets a fresh copy outside the turn.
unset RESEND_API_KEY

PENDING=${1:-}
LOGS=$HOME/routine-logs
PROMPT=$HOME/routine-repair/routine-repair.prompt.md
DELIVER=$HOME/bin/routine-deliver.py
WITH=$HOME/bin/with-credential.py
MAIL_CRED=$(python3 "$HOME/bin/owner_config.py" get notify.mail_credential resend-api-key)

# 1 until the turn sets its own. Every early exit below is a repair that did not
# happen, and the report has to read that way rather than as a clean turn.
STATUS=1
ROUTINE=repair

report() {
  "$WITH" "$MAIL_CRED"=RESEND_API_KEY \
    -- python3 "$DELIVER" --report "$PENDING" "$STATUS" 2>&1 \
    | sed "s|^|$(date -u +%Y-%m-%dT%H:%M:%SZ)  $ROUTINE-repair  |" \
    >> "$LOGS/deliver.log"
}
trap report EXIT

if [ -z "$PENDING" ] || [ ! -r "$PENDING" ]; then
  echo "routine-repair: no pending record at '${PENDING:-}'" >&2
  exit 1
fi

# Read the record here, not as arguments, so dispatch and this script agree on one file.
eval "$(python3 - "$PENDING" <<'PY'
import json, shlex, sys
record = json.load(open(sys.argv[1]))
for key in ("routine", "reason", "log", "repair_log"):
    print("%s=%s" % (key.upper(), shlex.quote(str(record.get(key, "")))))
print("RAN_EXIT=%s" % shlex.quote(str(record.get("exit", ""))))
print("LIMIT=%s" % shlex.quote(str(record.get("limit", 3000))))
print("TICKET=%s" % shlex.quote(str(record.get("ticket") or "")))
PY
)"

[ -n "${ROUTINE:-}" ] || { echo "routine-repair: record names no routine" >&2; exit 1; }

set -a
[ -r $HOME/.claude/config/machine.env ] && . $HOME/.claude/config/machine.env
set +a
CLAUDE=$(command -v claude || echo "$HOME/.local/bin/claude")

if [ ! -f "$PROMPT" ]; then
  echo "routine-repair: no prompt at $PROMPT" >&2
  exit 1
fi

# One repair at a time. Dispatch already refuses a second, so a held lock means a stale record;
# the trap still reports it.
exec 9>"$LOGS/routine-repair.lock"
if ! flock -n 9; then
  echo "routine-repair: another repair holds the lock" >&2
  exit 1
fi

# The runner reads the report from this turn's output, so a CLAUDE.md draft check must not hold or
# shorten it as if it were a chat reply. This notice goes in front of the prompt to prevent that.
REPORT_IS_NOT_A_REPLY=$(cat <<'TXT'
[WHAT YOU PRINT IS A LOG, AND THE REPORT IN IT IS READ BY A SCRIPT. IT IS NOT A
REPLY TO A PERSON. Nobody is watching a screen at the other end of this turn.
The runner takes the report off your output exactly as you print it, reads the
REPAIR-STATUS line as the last line of all, and is the only thing that sends
anything to anybody. So the draft check a CLAUDE.md asks for does not apply
here: do not run one. It judges this report as a chat reply and asks for a few
dozen words where the shape below is required, and a turn that holds its report
for it reports nothing at all. Print the report in the shape this prompt gives,
and never hold it or its status line back because something judged it
unprompted.]
TXT
)

TURN="$LOGS/$ROUTINE-repair.prompt"
if ! python3 "$HOME/bin/owner_config.py" render "$PROMPT" routine-repair > "$LOGS/$ROUTINE-repair.prompt.body"; then
  echo "routine-repair: the prompt could not be filled from the profile" >&2
  exit 1
fi
{
  printf '[ROUTINE REPAIR %s]\n\n' "$ROUTINE"
  printf '%s\n\n' "$REPORT_IS_NOT_A_REPLY"
  cat "$LOGS/$ROUTINE-repair.prompt.body"
  printf '\n\n---\n\n# The run you are fixing\n\n'
  printf -- '- Routine: `%s`\n' "$ROUTINE"
  printf -- '- What it reported: %s\n' "$REASON"
  printf -- '- Exit status: `%s`\n' "$RAN_EXIT"
  printf -- '- Its log: `%s/%s`\n' "$LOGS" "$LOG"
  printf -- '- Its run script: `%s/bin/%s-run.sh`\n' "$HOME" "$ROUTINE"
  printf -- '- Your budget: %s seconds from now, and the runner stops you at it.\n' "$LIMIT"
  if [ -n "${TICKET:-}" ]; then
    TICKETS_REPO=$(python3 "$HOME/bin/owner_config.py" get github.tickets)
    printf -- '- Its ticket: `%s#%s`, opened for this failure before you started.\n\n' "$TICKETS_REPO" "$TICKET"
  else
    printf -- '- Its ticket: none was filed for this failure.\n\n'
  fi
  # Say why the block is empty (pruned log or none): an empty block sends the turn hunting for a
  # silent routine.
  if [ -s "$LOGS/$LOG" ]; then
    printf 'The tail of that log:\n\n```\n'
    tail -c 6000 "$LOGS/$LOG"
    printf '\n```\n'
  else
    printf -- '- Note: `%s/%s` is empty or no longer there, so there is no tail of it to show here. Read the routine'\''s own log, `%s/%s.log`, for the run that reported this.\n' \
      "$LOGS" "$LOG" "$LOGS" "$ROUTINE"
  fi
} > "$TURN"

# The strongest model: this turn edits, unattended, the plumbing every routine runs on.
MODEL=${ROUTINE_MODEL:-claude-opus-5-5}

# A routine's checkout holds its uncommitted work while it runs, and a repair turn once checked
# main out over the systems judge's edits, so the turn's git refuses to move a checkout outside
# ~/repair-work.
GUARD_DIR=$HOME/routine-repair/bin
[ -x "$GUARD_DIR/git" ] && export PATH="$GUARD_DIR:$PATH"

timeout "$LIMIT" "$CLAUDE" -p --model "$MODEL" --dangerously-skip-permissions \
  < "$TURN" > "$LOGS/$REPAIR_LOG" 2>&1
STATUS=$?

ln -sfn "$LOGS/$REPAIR_LOG" "$LOGS/$ROUTINE-repair-latest.log"
exit $STATUS
