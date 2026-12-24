"""The live checks: each asks a host about one entry of offbox.json now, by a probe or by reading the
Claude app's scheduled tasks."""
import json
import re

from RoutineOffboxHostService import carried, said

# Read on the host by an "account" entry, and printed as one JSON line: the account and organisation
# the Claude app is signed in to, and every scheduled task registered under any of them. The app
# fires only the signed-in account's tasks, so a task written under another account is listed,
# enabled, and never runs: on 2026-12-10 the app changed account, Routine Watch stayed registered
# under the old one, missed its 12:30 pass, and the six routines it writes notes for were all the Pi
# heard about it, 30 hours later. The cron comes back with each task because registered and enabled
# is not the whole of a task being right: it also has to be set to run when it is meant to.
# Judging is done on this machine; this only gathers.
APP_TASK_READER = """
import json, glob, os, time
base = os.path.expanduser("~/Library/Application Support/Claude/claude-code-sessions")
cfg = os.path.expanduser("~/Library/Application Support/Claude/config.json")
out = {"account": "", "org": "", "tasks": []}
try:
    live = json.load(open(cfg))
    out["account"] = live.get("lastKnownAccountUuid") or ""
    out["org"] = live.get("lastActiveOrgUuid") or ""
except Exception as problem:
    out["error"] = "the signed-in account could not be read (%s)" % problem
for path in glob.glob(os.path.join(base, "*", "*", "scheduled-tasks.json")):
    parts = path.split(os.sep)
    held = None
    for attempt in range(5):
        try:
            held = json.load(open(path))
            break
        except Exception:
            time.sleep(0.5)
    if held is None:
        out.setdefault("unreadable", []).append(os.sep.join(parts[-3:]))
        continue
    rows = held.get("scheduledTasks") if isinstance(held, dict) else held
    if not isinstance(rows, list):
        continue
    for row in rows:
        if isinstance(row, dict) and row.get("id"):
            out["tasks"].append({"account": parts[-3], "org": parts[-2], "id": row["id"],
                                 "enabled": bool(row.get("enabled")),
                                 "cron": row.get("cronExpression") or ""})
print(json.dumps(out))
"""


# How a detail names tasks switched off under the signed-in account, so a run that cannot reach the
# host reads the last word the same way.
SWITCHED_OFF = "switched off on purpose:"


def switched_off(detail):
    """True when an app-task detail says only that tasks were switched off, which is the owner's call."""
    return (detail or "").startswith(SWITCHED_OFF)


def probe(entry):
    """(verdict, detail) for one probe: "ok", "no" when the host answered and the check did not
    match, or "unreachable" when ssh never carried the command there and so nothing is known."""
    done, why = carried(entry["host"], entry["command"])
    if done is None:
        return "unreachable", "could not be checked (%s)" % why
    if re.search(entry["expect"], done.stdout):
        return "ok", ""
    return "no", "not running (%s)" % said(done)


def app_tasks(entry):
    """(verdict, detail) for the Claude app's scheduled tasks on a host: "ok" when every task the
    entry names is registered and enabled under the account the app is signed in to and on the
    schedule the entry's `crons` gives it, "no" naming the ones that are not, "off" when all are
    registered and on schedule but some are switched off, or "unreachable" when
    nothing came back. This is the door the 30-hour silence came through: a task registered under an
    account the app has left is quietly never run, and until this check the only sign of it was its
    notes going missing a day later."""
    done, why = carried(entry["host"], "python3 -I -", feed=APP_TASK_READER)
    if done is None:
        return "unreachable", "could not be checked (%s)" % why
    try:
        state = json.loads((done.stdout.strip().splitlines() or [""])[-1])
    except ValueError:
        return "unreachable", "could not be checked (no task list came back: %s)" % said(done)
    if state.get("error"):
        return "no", state["error"]
    # The app rewrites its task file whenever a task changes, and a read that lands mid-write gets
    # half a file. Skipping it silently read as no tasks at all: on 2026-12-22 the 4:35 PM pass
    # caught the file at the second it was rewritten and reported all four tasks unregistered, while
    # the same read a minute later found every one registered, on and on schedule. A file that will
    # not parse after the reader's retries proves nothing about what is in it, so it is counted like
    # a connection that did not carry, and a file that stays unreadable for UNMADE_RUNS runs is
    # still reported.
    if state.get("unreadable"):
        return "unreachable", ("could not be checked (the task list would not parse: %s)"
                               % ", ".join(state["unreadable"]))
    live = (state.get("account") or "", state.get("org") or "")
    if not live[0] or not live[1]:
        return "no", "the app names no signed-in account"
    # A task registered under the signed-in account and switched off was switched off on purpose: on
    # 2026-12-24 the SRM tasks were paused for Christmas Eve, to stay off until the owner turns them
    # back on, and this check called it broken and sent a repair turn after it every hour. No repair
    # can know when they should come back, so that is the owner's call; a task missing from the
    # signed-in account, the 2026-12-10 failure, is still a problem.
    mine = [task for task in state["tasks"] if (task["account"], task["org"]) == live]
    missing = [want for want in entry["tasks"] if not any(task["id"] == want for task in mine)]
    off = [want for want in entry["tasks"] if want not in missing
           and not any(task["enabled"] for task in mine if task["id"] == want)]
    if missing:
        return "no", ("not registered under the signed-in account %s: %s%s"
                      % (live[0][:8], ", ".join(missing),
                         "; %s %s" % (SWITCHED_OFF, ", ".join(off)) if off else ""))
    # A task set to run at the wrong time is as quiet as one that is not registered at all, and the
    # entry's `crons` is what it is meant to be set to. On 2026-12-17 Schedule Screenshots was
    # registered, enabled and set to fire once, at 4:45 PM. That run was cut short by a network
    # error, nothing was scheduled to pick it up, and a workday's schedules reached the plants only
    # because the task was run by hand at 6:45 PM. The 5:45 and 6:45 passes were added that evening
    # and live in the app's own store, which no repo holds: the account the app left on 2026-12-10
    # still carries a copy of the task on the old 4:45-only line, so restoring it, or an edit, takes
    # the retries away again with nothing to show for it until another workday ends with no
    # schedules out. Holding the line here catches that within the hour instead.
    wrong = []
    for want, cron in sorted((entry.get("crons") or {}).items()):
        on = [task["cron"] for task in state["tasks"]
              if task["id"] == want and (task["account"], task["org"]) == live]
        if on and on[0] != cron:
            wrong.append("%s is on %s, not %s" % (want, on[0] or "no schedule", cron))
    if wrong:
        return "no", "registered on the wrong schedule: " + "; ".join(wrong)
    if off:
        return "off", ("%s %s; turn them back on in the Claude app when they should run again"
                       % (SWITCHED_OFF, ", ".join(off)))
    return "ok", ""
