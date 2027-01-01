"""Reads one machine's Claude sessions and prices them, and gathers all four machines' sessions on the Pi.

The other machines are sent this file's own source to run, so it imports nothing but the standard library."""
import glob
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
STATE = HOME + "/routine-usage"

PRICES = os.environ.get("USAGE_PRICES", STATE + "/prices.json")
MARK = re.compile(r"\[(SCHEDULED TASK|ROUTINE REPAIR) ([\w-]+)\]")
TASK = re.compile(r"<scheduled-task name=\"([\w-]+)\"")
# Folders whose sessions are the owner speaking to Sunday, whatever starts them.
VOICE = ("-home-sunday-voice-assistant-data",)
# Folders a quick-voice turn runs in; one there that no run explains is the owner speaking.
QUICK = ("-tmp",)
# Where the Claude app on a Mac keeps its own scheduled tasks, one file for each account signed in there.
APP_TASKS = HOME + "/Library/Application Support/Claude/claude-code-sessions/*/*/scheduled-tasks.json"
# Folders a `claude -p` sent over SSH by one of the owner's chat sessions starts in on a Mac or the PC: the
# login folder and the Mac's /tmp. No routine there starts in either, since theirs are scheduled tasks that
# carry a marker or run in folders of their own, so an unmarked turn in one was handed over by hand.
HANDED = (re.sub(r"[^A-Za-z0-9]", "-", HOME), "-private-tmp")
REMOTE = {"mac": ["ssh", "-o", "ConnectTimeout=20", "trenton-mac", "python3", "-", "scan"],
          "mini": ["ssh", "-o", "ConnectTimeout=20", "trenton-mini", "python3", "-", "scan"],
          "pc": ["ssh", "-o", "ConnectTimeout=20", "trentons-desktop", "python", "-", "scan"]}


def priced(usage, model, prices):
    """API dollars for one turn's tokens, or None when the model has no price. A turn on the PC's local
    model, any model not named claude-, costs no Claude usage."""
    if model and not model.startswith(("claude-", "<synthetic>")):
        return 0.0
    rate = prices.get(model) or prices.get(re.sub(r"-\d{8}$", "", model or "")) or prices.get("default")
    if not rate:
        return None
    made = usage.get("cache_creation") or {}
    hour = made.get("ephemeral_1h_input_tokens")
    five = made.get("ephemeral_5m_input_tokens")
    if hour is None and five is None:
        five, hour = usage.get("cache_creation_input_tokens") or 0, 0
    return ((usage.get("input_tokens") or 0) * rate["input"] + (usage.get("output_tokens") or 0) * rate["output"]
            + (usage.get("cache_read_input_tokens") or 0) * rate["cache_read"]
            + (five or 0) * rate["cache_write_5m"] + (hour or 0) * rate["cache_write_1h"]) / 1e6


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def read_session(path):
    """One transcript's turns, first prompt, entrypoint and recorded cost."""
    turns, first, entry, start, recorded = {}, None, None, None, None
    try:
        handle = open(path, errors="replace")
    except OSError:
        return None
    with handle:
        for line in handle:
            if '"cost-state"' in line:
                try:
                    recorded = json.loads(line).get("totalCostUSD")
                except ValueError:
                    pass
                continue
            if '"usage"' not in line and (first is not None or '"user"' not in line):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            entry = entry or row.get("entrypoint")
            start = start or row.get("timestamp")
            message = row.get("message") or {}
            if first is None and row.get("type") == "user":
                first = text_of(message.get("content"))[:600]
            if row.get("type") == "assistant" and message.get("usage") and row.get("timestamp"):
                turns[message.get("id") or row.get("uuid")] = (row["timestamp"], message.get("model"),
                                                              message["usage"])
    return {"turns": turns, "first": first or "", "entry": entry, "start": start, "recorded": recorded}


def scan(since, machine):
    """Every session on this machine with a turn since the epoch `since`: who started it and its cost by day."""
    prices = json.loads(PRICES_TEXT) if PRICES_TEXT else json.load(open(PRICES))
    root = os.path.join(HOME, ".claude", "projects")
    sessions = {}
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")) + glob.glob(
            os.path.join(root, "*", "*", "subagents", "*.jsonl")):
        try:
            if os.path.getmtime(path) < since:
                continue
        except OSError:
            continue
        found = read_session(path)
        if not found or not found["turns"]:
            continue
        parts = os.path.relpath(path, root).split(os.sep)
        # A helper's transcript belongs to the session that started it.
        key = parts[0] + "/" + (parts[1] if len(parts) > 2 else parts[1][:-len(".jsonl")])
        session = sessions.setdefault(key, {"folder": parts[0], "days": {}, "priced": 0.0, "recorded": None,
                                            "unpriced": [], "first": "", "entry": None, "start": None,
                                            "turns": 0, "models": set()})
        if len(parts) == 2:
            session.update(first=found["first"], entry=found["entry"], start=found["start"],
                           recorded=found["recorded"])
        for stamp, model, usage in found["turns"].values():
            session["models"].add(model)
            cost = priced(usage, model, prices)
            if cost is None:
                session["unpriced"].append(model)
                continue
            # Kept by the hour in UTC; the Pi turns hours into Chicago days, since Windows has no zone data.
            hour = stamp[:13]
            session["days"][hour] = session["days"].get(hour, 0.0) + cost
            session["priced"] += cost
            session["turns"] += 1
    out = []
    for key, s in sessions.items():
        mark, task = MARK.search(s["first"][:400]), TASK.search(s["first"][:400])
        if task:
            who, routine, repair = "routine", task.group(1), False
        elif mark:
            who, routine, repair = "routine", mark.group(2), mark.group(1) == "ROUTINE REPAIR"
        elif s["folder"] in VOICE or (s["entry"] or "").startswith(("cli", "claude-desktop", "claude-vscode")) or (
                machine != "pi" and s["folder"] in HANDED):
            who, routine, repair = "manual", None, False
        else:
            who, routine, repair = "unmarked", None, False
        out.append({"machine": machine, "folder": s["folder"], "who": who, "routine": routine, "repair": repair,
                    "start": s["start"], "days": s["days"], "priced": round(s["priced"], 6), "turns": s["turns"],
                    "recorded": s["recorded"], "first": s["first"][:300] if s["folder"] in QUICK else "",
                    "unpriced": sorted(set(m or "?" for m in s["unpriced"])),
                    "models": sorted(m for m in s["models"] if m)})
    return out


def app_tasks(since):
    """The id of every task the Claude app's own schedule on this machine has run since a day before `since`.
    That schedule is the only record of when such a task ran, and its last run is read rather than its switch,
    so a task paused today still accounts for what it spent yesterday."""
    floor = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since - 86400))
    ids = set()
    for path in glob.glob(APP_TASKS):
        # The app rewrites this file as it runs, so a read that lands mid-write is tried again.
        for _ in range(5):
            try:
                with open(path) as handle:
                    rows = json.load(handle).get("scheduledTasks") or []
                break
            except (OSError, ValueError):
                rows = []
                time.sleep(0.5)
        ids.update(row["id"] for row in rows if row.get("id") and (row.get("lastRunAt") or "") >= floor)
    return sorted(ids)


def gather(since):
    """All sessions from the four machines, the app tasks that ran on them, and the machines not read."""
    sessions, tasks, missing = scan(since, "pi"), set(app_tasks(since)), []
    source = open(os.path.abspath(__file__)).read()
    prices = open(PRICES).read()
    for machine, command in REMOTE.items():
        # The machine runs this same file, with the price table placed in it, and prints its sessions.
        head, _, tail = source.rpartition("PRICES_TEXT = " + '""')
        script = head + "PRICES_TEXT = %r" % prices + tail
        try:
            done = subprocess.run(command + [str(int(since))], input=script, capture_output=True, text=True,
                                  timeout=900)
            if done.returncode != 0:
                raise RuntimeError((done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[-1])
            # The scan names a Mac by its system alone, so the machine asked is the one recorded.
            read = json.loads(done.stdout)
            sessions += [dict(s, machine=machine) for s in read["sessions"]]
            tasks.update(read["tasks"])
        except Exception as error:  # noqa: BLE001  the other machines still count
            missing.append("%s (%s)" % (machine, str(error)[:120]))
    return sessions, tasks, missing


PRICES_TEXT = ""


def print_scan(since):
    """This machine's sessions since the epoch `since` and the app tasks it ran, printed as JSON."""
    machine = {"darwin": "mac", "win32": "pc"}.get(sys.platform, "pi")
    json.dump({"sessions": scan(float(since), machine), "tasks": app_tasks(float(since))}, sys.stdout)


if __name__ == "__main__":
    print_scan(sys.argv[2])
