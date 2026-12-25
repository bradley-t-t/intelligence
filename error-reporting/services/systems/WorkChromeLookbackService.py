#!/usr/bin/env python3
"""Work Chrome look-back. Reads the past week of Claude chats on every computer for a tool call that ran and
that the work Chrome hook (`~/.claude/hooks/WorkInWorkChromeService.py`) should have stopped: a work site opened
anywhere but Claude in Chrome on the work desktop, Microsoft Teams opened or searched, or another site opened
in the work desktop's Chrome. It keeps one `tooling` ticket while any are found, for the Error Monitor to
find how each got past the hook and close that way.

  WorkChromeLookbackService.py [--dry]   prints "slips: N"; exits 1 when a computer that never sleeps or the
                                          ticket queue could not be read

The rules are read from the hook on each computer, never copied here, so the hook and this check cannot drift
apart, and a computer without the hook is a slip of its own. A call a PreToolUse hook refused did not run and
is not counted. A ticket closes after a week with no slip, and a slip from before it closed is not counted again."""
import datetime
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from CorrectionService import MACHINES, REPO  # noqa: E402

DAYS = 7
SHOWN = 15  # slips one ticket lists
ALWAYS_ON = ("Pi", "Mac mini")
TAG = "(work-chrome-slip)"
COMPUTERS = (("Pi", None, "python3 -"),) + MACHINES

# Runs on each computer and prints {"hook": bool, "slips": [...]}.
EXTRACT = r'''
import glob, importlib.util, io, json, os, re, sys, time
from urllib.parse import urlsplit
since = time.time() - %d * 86400
floor = time.strftime("%%Y-%%m-%%dT%%H:%%M:%%S", time.gmtime(since))
path = os.path.join(os.path.expanduser("~"), ".claude", "hooks", "WorkInWorkChromeService.py")
if not os.path.isfile(path):
    sys.stdout.write(json.dumps({"hook": False, "slips": []}))
    sys.exit(0)
spec = importlib.util.spec_from_file_location("work_door", path)
door = importlib.util.module_from_spec(spec)
real, sys.stdin = sys.stdin, io.StringIO("{}")
try:
    spec.loader.exec_module(door)
except SystemExit:
    pass
sys.stdin = real
WANTED = re.compile(door.WORK.pattern + "|" + door.TEAMS.pattern + "|" + door.CHROME + r"|__teams_|chat_message_search|deviceId", re.I)
REFUSED = re.compile(r'"is_error":\s*true')
BROWSER = re.compile(r"^mcp__(Claude_Browser|chrome-devtools|Control_Chrome)__|^WebFetch$")
FETCH = re.compile(r"\b(curl|wget|xdg-open|Start-Process|Invoke-WebRequest|iwr|Invoke-RestMethod|irm)\b|\bopen\s+(-a\s+\S+\s+)?['\"]?https?://|urlopen\(|requests\.(get|post)\(")
URL = re.compile(r"https?://[^\s'\"<>|;)]+")
def host(url):
    return urlsplit(url if "://" in url else "https://" + url).hostname or ""
def addresses(name, given):
    """The addresses a call opens: a browser tool's url, or the URLs a shell command fetches."""
    if name.startswith(door.CHROME):
        return door.opened(name, given)
    if BROWSER.search(name):
        return [str(given["url"])] if given.get("url") else []
    if name in ("Bash", "PowerShell"):
        command = str(given.get("command", ""))
        if hasattr(door, "shell_hosts"):  # the hook's own reading of what a command opens
            return door.shell_hosts(command)
        return URL.findall(command) if FETCH.search(command) else []
    return []
slips, seen = [], set()
for chat in glob.glob(os.path.join(os.path.expanduser("~"), ".claude", "projects", "**", "*.jsonl"), recursive=True):
    if os.path.getmtime(chat) < since:
        continue
    calls, refused, platform, using = [], set(), {}, ""
    with open(chat, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not WANTED.search(line) and not (REFUSED.search(line) and "PreToolUse" in line):
                continue
            # The hook's own reading of which browser is in use, line by line, as it stood at each call.
            for found in door.LISTED.finditer(line):
                platform[found[1]] = found[2]
                if re.search(r'inUse\\*":\s*true', found[0]):
                    using = found[1]
            picked = door.PICKED.search(line)
            using = picked[1] if picked else using
            try:
                row = json.loads(line)
            except ValueError:
                continue
            content = (row.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result" and b.get("is_error") and "PreToolUse" in json.dumps(b.get("content")):
                    refused.add(b.get("tool_use_id"))
                elif b.get("type") == "tool_use" and row.get("timestamp", "") >= floor:
                    calls.append((row["timestamp"], b, platform.get(using, "").lower() or None))
    # Only a browser the record names counts: one it never names may be this computer's own Chrome.
    for at, b, away in calls:
        if b.get("id") in refused or b.get("id") in seen:
            continue
        name, given = str(b.get("name", "")), b.get("input") or {}
        urls, kind = addresses(name, given), ""
        if door.TEAMS_TOOL.search(name) or any(door.TEAMS.search(host(u)) for u in urls):
            kind = "Microsoft Teams was opened or searched"
        elif not name.startswith(door.CHROME) and any(door.is_work(u) for u in urls):
            kind = "a work site was opened outside Claude in Chrome"
        elif name.startswith(door.CHROME) and away not in (None, "windows") and any(door.is_work(u) for u in urls):
            kind = "a work site was opened in a Chrome that is not the work desktop's"
        elif name.startswith(door.CHROME) and away == "windows" and not all(door.is_work(u) for u in urls):
            kind = "another site was opened in the work desktop's Chrome"
        if kind:
            seen.add(b.get("id"))
            slips.append({"at": at, "kind": kind, "tool": name, "session": os.path.basename(chat)[:-6]})
sys.stdout.buffer.write(json.dumps({"hook": True, "slips": slips}).encode())
'''


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def gather():
    """(every slip found, the computers without the hook, the computers that did not answer)."""
    found, bare, away = [], [], []
    for label, host, python in COMPUTERS:
        command = python.split() if host is None else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                                                       host, python]
        try:
            run = subprocess.run(command, input=(EXTRACT % DAYS).encode(), capture_output=True, timeout=300)
            got = json.loads(run.stdout.decode("utf-8", "replace")) if run.returncode == 0 else None
        except (subprocess.SubprocessError, OSError, ValueError):
            got = None
        if not isinstance(got, dict):
            away.append(label)
            continue
        if not got.get("hook"):
            bare.append(label)
        for slip in got.get("slips") or []:
            slip["machine"] = label
            found.append(slip)
    return sorted(found, key=lambda s: s["at"]), bare, away


def tickets(*args):
    run = subprocess.run(["tickets", "issue", *args, "-R", REPO], capture_output=True, text=True, timeout=120)
    if run.returncode:
        raise OSError("tickets issue %s: %s" % (args[0], run.stderr.strip()[-200:]))
    return run.stdout


def body_for(slips, bare, last):
    lines = ["- %s, %s, session `%s`, `%s`: %s" % (s["at"][:16].replace("T", " ") + " UTC", s["machine"],
                                                   s["session"], s["tool"], s["kind"]) for s in slips[-SHOWN:]]
    lines += ["- %s: `~/.claude/hooks/WorkInWorkChromeService.py` is not there, so nothing stops a work site "
              "being opened on it" % label for label in bare]
    held = ("\n\nTicket #%d was closed for the same cause and a slip came back, so that fix did not hold." % last
            ) if last else ""
    return ("A tool call ran that the Work Chrome Door should have stopped, %d time(s):\n\n%s\n\nFor each, read "
            "the call in its session's transcript on that computer, find how it got past "
            "`~/.claude/hooks/WorkInWorkChromeService.py` (a tool or form the hook does not read, the hook missing "
            "from that computer or its settings line, or a session started without hooks), and close that way "
            "through `/systems` Change on `work-chrome-door`, with the same hook on every computer.%s\n\nThe check "
            "runs every evening (`error-reporting/services/systems/WorkChromeLookbackService.py`). It closes "
            "this ticket after a week with no slip, and once it is closed counts only slips from after that.\n"
            % (len(slips) + len(bare), "\n".join(lines), held))


def main():
    dry, faults = "--dry" in sys.argv[1:], []
    slips, bare, away = gather()
    if away:
        print("chats not read: " + ", ".join(away))
    faults += ["the %s's chats could not be read for work sites" % label for label in away if label in ALWAYS_ON]
    standing, closed = 0, (None, 0)
    try:
        for issue in json.loads(tickets("list", "--state", "all", "--label", "tooling", "-L", "1000", "--json",
                                        "number,title,state,closedAt")):
            if TAG not in issue["title"]:
                continue
            if issue["state"] == "OPEN":
                standing = issue["number"]
            elif issue.get("closedAt") and (closed[0] is None or moment(issue["closedAt"]) > closed[0]):
                closed = (moment(issue["closedAt"]), issue["number"])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("fault: the ticket queue could not be read for work sites: %s" % error)
        return 1
    fresh = [s for s in slips if closed[0] is None or moment(s["at"]) > closed[0]]
    for s in fresh:
        print("%s %s %s: %s" % (s["at"][:16], s["machine"], s["tool"], s["kind"]))
    for label in bare:
        print("%s: the work Chrome hook is missing" % label)
    if (fresh or bare) and not standing and not dry:
        try:
            print("filed " + tickets("create", "--label", "tooling", "--title",
                                     "A work site got past the Work Chrome Door " + TAG, "--body",
                                     body_for(fresh, bare, closed[1])).strip())
        except (OSError, subprocess.SubprocessError) as error:
            faults.append("no ticket could be opened for the work site slips: %s" % error)
    elif standing and not fresh and not bare and not away and not dry:
        try:
            tickets("close", str(standing), "--comment", "No work site has got past the hook for a week, so this "
                    "is closed.")
            print("closed #%d" % standing)
        except (OSError, subprocess.SubprocessError) as error:
            faults.append("ticket #%d could not be closed: %s" % (standing, error))
    print("slips: %d" % (len(fresh) + len(bare)))
    for fault in faults:
        print("fault: " + fault)
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
