#!/usr/bin/env python3
"""Counts chat sessions past the 4-hour budget with no step finished in an hour, on the Pi and, over ssh, both Macs.
Leaves a note per overdue session in NOTES, which the overdue-wrap hook in ~/.claude/hooks answers by telling it."""
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime

WORKING_SECONDS = 2 * 3600
BUDGET_SECONDS = 4 * 3600
STEP_SECONDS = 3600
LIST_SECONDS = 3600
MACS = [("Mac mini", "trenton-mini"), ("MacBook", "trenton-mac")]
NOTES = os.path.expanduser("~/.cache/session-overdue")
RETELL_SECONDS = 3600
PLAN = "mcp__ccd_turn__update_plan"  # the Claude app's task list
TASK_TOOLS = ("TodoWrite", "TaskCreate", "TaskUpdate", PLAN)
NOT_PROMPTS = ("<local-command", "<task-notification", "<bash-", "Caveat:")


def stamp(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def is_prompt(entry):
    # A compaction summary is written as a user message stamped with the time of the turn it
    # summarises, so counting it as a prompt dates the running turn back hours.
    if (entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain")
            or entry.get("isCompactSummary")):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return not content.startswith(NOT_PROMPTS)
    if isinstance(content, list):
        kinds = {part.get("type") for part in content if isinstance(part, dict)}
        return "text" in kinds and "tool_result" not in kinds
    return False


def plan_statuses(statuses, args):
    """The step statuses after one update_plan call: a new list, an advance, steps done or started."""
    steps = list(statuses)
    if isinstance(args.get("items"), list):
        steps = [item.get("status", "pending") for item in args["items"] if isinstance(item, dict)]
    if args.get("advance"):
        steps = ["completed" if status == "in_progress" else status for status in steps]
        if "pending" in steps:
            steps[steps.index("pending")] = "in_progress"
    for n in args.get("done") or []:
        if isinstance(n, (int, float)) and 1 <= int(n) <= len(steps):
            steps[int(n) - 1] = "completed"
    n = args.get("start")
    if isinstance(n, (int, float)) and 1 <= int(n) <= len(steps):
        steps[int(n) - 1] = "in_progress"
    return steps


def read_session(path, now):
    turn = last_step = last_seen = None
    ended = False
    todos = []
    created, finished = set(), set()
    with open(path, errors="replace") as handle:
        for line in handle:
            if '"user"' not in line and '"assistant"' not in line and not any(tool in line for tool in TASK_TOOLS):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            when = stamp(entry.get("timestamp"))
            if when is None:
                continue
            if entry.get("type") in ("user", "assistant"):
                last_seen = when
                ended = (entry.get("message") or {}).get("stop_reason") == "end_turn"
            if is_prompt(entry):
                turn = when if turn is None else max(turn, when)
                continue
            if entry.get("type") != "assistant":
                continue
            for part in (entry.get("message") or {}).get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "tool_use":
                    continue
                name, args = part.get("name"), part.get("input") or {}
                if name in ("TodoWrite", PLAN):
                    new = (plan_statuses(todos, args) if name == PLAN
                           else [item.get("status") for item in args.get("todos") or []])
                    if new.count("completed") > todos.count("completed"):
                        last_step = when
                    todos = new
                elif name == "TaskCreate":
                    created.add(part.get("id"))
                elif name == "TaskUpdate" and args.get("status") == "completed":
                    if args.get("taskId") not in finished:
                        last_step = when
                    finished.add(args.get("taskId"))
    # A hook can append a record to a finished session's file, so activity goes by its last message,
    # and a session waiting on its helpers writes nothing for a while, so the window is wide.
    if turn is None or ended or last_seen is None or now - last_seen > WORKING_SECONDS:
        return None
    total = len(todos) if todos else len(created)
    done = todos.count("completed") if todos else len(finished)
    turn_age = now - turn
    step_age = now - last_step if last_step and last_step >= turn else None
    overdue = turn_age > BUDGET_SECONDS and (step_age is None or step_age > STEP_SECONDS)
    return {
        "id": os.path.basename(path)[:-len(".jsonl")],
        "project": os.path.basename(os.path.dirname(path)),
        "session": os.path.basename(path)[:8],
        "turn_hours": round(turn_age / 3600, 1),
        "last_step_minutes": None if step_age is None else int(step_age / 60),
        "done": done,
        "total": total,
        "overdue": overdue,
    }


def local_sessions():
    now = time.time()
    found = []
    for path in glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl")):
        try:
            if now - os.path.getmtime(path) > WORKING_SECONDS:
                continue
            session = read_session(path, now)
        except OSError:
            continue
        if session and session["turn_hours"] * 3600 >= LIST_SECONDS:
            found.append(session)
    leave_notes(found, now)
    return found


def leave_notes(sessions, now):
    """Keeps one wrap-up note per overdue session and reads back what the hook did with it."""
    os.makedirs(NOTES, exist_ok=True)
    overdue = {session["id"]: session for session in sessions if session["overdue"]}
    for name in os.listdir(NOTES):
        if name not in overdue:
            try:
                os.remove(os.path.join(NOTES, name))
            except OSError:
                pass
    for session_id, session in overdue.items():
        path = os.path.join(NOTES, session_id)
        try:
            with open(path) as handle:
                note = handle.read().split()
        except OSError:
            note = []
        told = stamp(note[1]) if len(note) == 2 and note[0] == "told" else None
        if told is None or now - told > RETELL_SECONDS:
            with open(path, "w") as handle:
                handle.write("pending\n")
            told = None
        with open(path) as handle:
            session["note"] = handle.read().strip()
        session["told_minutes"] = None if told is None else int((now - told) / 60)


def remote_sessions(host):
    with open(os.path.abspath(__file__)) as source:
        result = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", host, "python3", "-", "--local"],
            stdin=source, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        return None
    return json.loads(result.stdout)


def describe(machine, session):
    step = ("no step finished this turn" if session["last_step_minutes"] is None
            else "last step finished %d min ago" % session["last_step_minutes"])
    wrap = ""
    if session["overdue"]:
        wrap = (", OVERDUE, wrap-up message waiting for its next tool call"
                if session.get("told_minutes") is None
                else ", OVERDUE, told to wrap up %d min ago" % session["told_minutes"])
    return "%s %s/%s: %.1f h into its turn, %d of %d steps done, %s%s" % (
        machine, session["project"], session["session"], session["turn_hours"],
        session["done"], session["total"], step, wrap)


def main():
    if "--local" in sys.argv:
        print(json.dumps(local_sessions()))
        return 0
    lines, overdue, asleep, told = [], [], [], 0
    machines = [("Pi", local_sessions())]
    for name, host in MACS:
        try:
            machines.append((name, remote_sessions(host)))
        except (subprocess.TimeoutExpired, ValueError, OSError):
            machines.append((name, None))
    for name, sessions in machines:
        if sessions is None:
            asleep.append(name)
            continue
        for session in sessions:
            lines.append(describe(name, session))
            if session["overdue"]:
                told += session.get("told_minutes") is not None
                overdue.append("%s %s/%s" % (name, session["project"], session["session"]))
    lines.append("overdue sessions: %d" % len(overdue))
    lines.append("overdue sessions told to wrap up: %d" % told)
    note = (" (%s asleep or off, so no session runs there)" % ", ".join(asleep)) if asleep else ""
    if overdue:
        lines.append("ROUTINE-STATUS: attention %d overdue chat sessions past the 4-hour budget "
                     "with no step finished in an hour, %d told to wrap up: %s%s"
                     % (len(overdue), told, "; ".join(overdue)[:600], note))
    else:
        lines.append("ROUTINE-STATUS: ok no overdue chat sessions%s" % note)
    text = "\n".join(lines) + "\n"
    log = os.path.expanduser("~/routine-logs/session-overdue-latest.log")
    with open(log, "w") as handle:
        handle.write(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
