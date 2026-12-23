#!/usr/bin/env python3
"""Counts overdue chat sessions on the Pi, the Mac mini and the MacBook.

A session is working when its transcript in ~/.claude/projects holds a message from the last 2 hours
and its last message is not the reply that ends a turn.
Its turn started at the owner's last prompt. It is overdue when that turn has run past the
4-hour budget and no step on its task list was finished in the last hour. Every working session
older than an hour is listed with how far it has got. The count wanted is 0.

Run with no arguments on the Pi: it reads the Pi itself and the two Macs over ssh, by sending
this same file to their python3 with --local. A Mac that does not answer is asleep or off, and
a sleeping machine runs no session, so it is named in the status line but not counted as a
problem. Writes ~/routine-logs/session-overdue-latest.log and prints the same lines.
"""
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
TASK_TOOLS = ("TodoWrite", "TaskCreate", "TaskUpdate")
NOT_PROMPTS = ("<local-command", "<task-notification", "<bash-", "Caveat:")


def stamp(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def is_prompt(entry):
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return not content.startswith(NOT_PROMPTS)
    if isinstance(content, list):
        kinds = {part.get("type") for part in content if isinstance(part, dict)}
        return "text" in kinds and "tool_result" not in kinds
    return False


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
                turn = when
                continue
            if entry.get("type") != "assistant":
                continue
            for part in (entry.get("message") or {}).get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "tool_use":
                    continue
                name, args = part.get("name"), part.get("input") or {}
                if name == "TodoWrite":
                    new = [item.get("status") for item in args.get("todos") or []]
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
    return found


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
    return "%s %s/%s: %.1f h into its turn, %d of %d steps done, %s%s" % (
        machine, session["project"], session["session"], session["turn_hours"],
        session["done"], session["total"], step, ", OVERDUE" if session["overdue"] else "")


def main():
    if "--local" in sys.argv:
        print(json.dumps(local_sessions()))
        return 0
    lines, overdue, asleep = [], [], []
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
                overdue.append("%s %s/%s" % (name, session["project"], session["session"]))
    lines.append("overdue sessions: %d" % len(overdue))
    note = (" (%s asleep or off, so no session runs there)" % ", ".join(asleep)) if asleep else ""
    if overdue:
        lines.append("ROUTINE-STATUS: attention %d overdue chat sessions past the 4-hour budget "
                     "with no step finished in an hour: %s%s" % (len(overdue), "; ".join(overdue)[:600], note))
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
