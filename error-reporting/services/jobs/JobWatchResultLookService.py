"""How Job Watch looks at a system's real result: facts read from outside the system, for the rules to judge."""
import datetime
import glob
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

import RoutineOffboxHostService as hosts
from JobWatchConfig import NOW
from JobWatchFunctionLookService import functions
from JobWatchReadService import Unreadable, gh, management_token, sql
from JobWatchTextUtility import when
from TicketRecheckService import waiting_from

# Repositories under the owner's organisations that belong to someone else, by the one personal repos list in the
# conventions skill, which Repo Upkeep reads too. The old name is read where the hourly sync has not brought the new one.
sys.path.insert(0, os.path.join(os.path.expanduser("~"), ".claude", "skills", "conventions"))
try:
    from PersonalReposService import not_his  # noqa: E402
except ModuleNotFoundError:
    from personal_repos import not_his  # noqa: E402

MINI, MACBOOK, PC = "trenton-mini", "trenton-mac", "trentons-desktop"
# The computers that are never meant to be off. The MacBook sleeps, so its silence is left out, not raised.
ALWAYS_ON = (MINI, PC)
PYTHON = {MINI: "/opt/homebrew/bin/python3 -", MACBOOK: "/usr/bin/env python3 -", PC: "python -"}
LEDGER = os.path.expanduser("~/routine-logs/run-ledger.tsv")
REGISTER = os.path.expanduser("~/routine-install/intelligence/error-reporting/services/systems/systems.json")

SCREEN = r"""
import json, re, subprocess
def sh(*a): return subprocess.run(a, capture_output=True, text=True, timeout=30).stdout
JXA = '''ObjC.import('CoreGraphics');
JSON.stringify((ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(17, 0))) || []).map(w =>
  [w.kCGWindowOwnerPID, w.kCGWindowOwnerName, w.kCGWindowLayer, w.kCGWindowBounds.Width, w.kCGWindowBounds.Height]))'''
seen = json.loads(sh("/usr/bin/osascript", "-l", "JavaScript", "-e", JXA))
PROMPTS = {"UserNotificationCenter", "SecurityAgent", "CoreLocationAgent", "CoreServicesUIAgent", "universalAccessAuthWarn"}
WORK = re.compile(r"/\.claude/|/claude-\d|--remote-debugging-port|/Simulator\.app/|--headless")
def seconds(clock):
    days, _, rest = clock.rpartition("-"); total = 0
    for part in rest.split(":"): total = total * 60 + float(part)
    return total + int(days or 0) * 86400
windows = {}
for pid, app, layer, wide, high in seen:
    if layer == 0 and wide >= 60 and high >= 60 and app not in PROMPTS and pid not in windows:
        row = sh("/bin/ps", "-p", str(pid), "-o", "etime=,%cpu=,args=").split(None, 2)
        if len(row) == 3:
            windows[pid] = {"app": app, "age": seconds(row[0]), "cpu": float(row[1]), "work": bool(WORK.search(row[2]))}
print(json.dumps({
    "locked": '"IOConsoleLocked" = Yes' in sh("/usr/sbin/ioreg", "-n", "Root", "-d1"),
    "idle": int(re.search(r'"HIDIdleTime" = (\d+)', sh("/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4")).group(1)) / 1e9,
    "prompts": [w[1] for w in seen if w[1] in PROMPTS], "windows": list(windows.values())}))
"""

SETUP = r"""
import glob, hashlib, json, os, shutil
home = os.path.expanduser("~")
def files(*patterns):
    held = {}
    for path in glob.glob(os.path.join(home, ".claude", *patterns)):
        text = open(path, encoding="utf-8").read().replace("\r\n", "\n")
        held[os.path.basename(path)] = [hashlib.sha256(text.encode()).hexdigest()[:12], os.path.getmtime(path)]
    return held
disk = shutil.disk_usage(home)
print(json.dumps({"the reply style": files("output-styles", "*.md"), "the finish check": files("hooks", "FinishLoop*.py"),
                  "the memory notes": files("memory-notes", "*.md"), "free": round(100 * disk.free / disk.total)}))
"""
# The Mac mini is where these files are edited, and the hourly sync carries an edit to the others at ten to the hour.
# A file the Mac mini changed since that sync has not reached them yet, so it is left out of every machine's mark.
SYNCED_WITHIN = 4500

SKILLS = r"""
import glob, hashlib, json, os
print(json.dumps({os.path.basename(os.path.dirname(path)): [text.count(b"\n"), hashlib.sha256(text).hexdigest()[:12],
                                                              os.path.getmtime(path)]
                  for path in glob.glob(os.path.expanduser("~/.claude/skills/*/SKILL.md")) for text in [open(path, "rb").read()]}))
"""
# What the Claude account hands the Mac mini. The copy is switched off there and still kept up to date. The app keeps
# it in a folder named sunday, or sunday~g2 and so on after it moves it, so the newest of those is read.
ACCOUNT = r"""
import glob, hashlib, json, os
held = glob.glob(os.path.expanduser("~/.claude/plugins/synced/*/sunday")) + \
    glob.glob(os.path.expanduser("~/.claude/plugins/synced/*/sunday~*"))
held = [path for path in held if os.path.isdir(path)]
newest = max(held, key=os.path.getmtime) if held else "missing"
done = os.path.join(os.path.dirname(newest), ".last-complete-round")
print(json.dumps({"round": os.path.getmtime(done) if os.path.exists(done) else 0,
                  "skills": {os.path.basename(os.path.dirname(path)): [text.count(b"\n"), hashlib.sha256(text).hexdigest()[:12]]
                             for path in glob.glob(os.path.join(newest, "skills", "*", "SKILL.md"))
                             for text in [open(path, "rb").read()]}}))
"""
# The app fetches the account's copy in rounds of its own, which have come anywhere from minutes to three hours after a
# new commit was named. Until a round has finished since then, the account copy is not judged, for up to this long.
ROUND_WITHIN = 21600
CHECKOUT = os.path.expanduser("~/routine-install/intelligence")


# A call the app says was stopped while running raised no prompt, and a run that archives its own chat ends that call itself.
PROMPTS = r"""
import datetime, glob, json, os, re, time
HOURS, WAITED = %d, %d
def moment(text): return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
def hosts(given): return sorted(set(re.findall(r"https?://([^/\s\"'\\\\]+)", json.dumps(given))))
since, calls, seen, found = time.time() - HOURS * 3600, {}, set(), []
for chat in glob.glob(os.path.join(os.path.expanduser("~"), ".claude", "projects", "**", "*.jsonl"), recursive=True):
    if os.path.getmtime(chat) < since: continue
    for line in open(chat, encoding="utf-8", errors="replace"):
        if '"tool_use"' not in line and "declined opening" not in line and "want to proceed" not in line: continue
        try: row = json.loads(line)
        except ValueError: continue
        content = (row.get("message") or {}).get("content")
        for part in content if isinstance(content, list) and row.get("timestamp") else []:
            if not isinstance(part, dict): continue
            if part.get("type") == "tool_use": calls[part["id"]] = (row["timestamp"], part["name"], part.get("input") or {})
            key = part.get("tool_use_id")
            if part.get("type") != "tool_result" or key not in calls or key in seen: continue
            at, tool, given = calls[key]
            said, waited = json.dumps(part.get("content")), moment(row["timestamp"]) - moment(at)
            site = tool.startswith("mcp__Claude_Browser__") and "The user declined opening " in said
            turned = part.get("is_error") and "The tool use was rejected" in said[:200] and "No permission prompt was involved" not in said
            if tool.endswith("__archive_session") or not (site or turned) or waited < WAITED or moment(row["timestamp"]) < since: continue
            seen.add(key)
            found.append({"tool": tool, "opens": " ".join(hosts(given)[:3]) if "rowser" in tool else "", "waited": waited, "at": at[:16]})
print(json.dumps(found))
"""


def on(host, script):
    """What a script prints when a computer runs it, or None when a computer that may sleep does not answer."""
    done, why = hosts.carried(host, PYTHON[host], script)
    if done is None:
        if host in ALWAYS_ON:
            raise Unreadable("%s: %s" % (host, why))
        return None
    if done.returncode:
        raise Unreadable("%s: %s" % (host, hosts.said(done)))
    return json.loads(done.stdout.strip().splitlines()[-1])


def screen(_):
    return on(MINI, SCREEN)


def machines():
    here = subprocess.run(["python3", "-"], input=SETUP, capture_output=True, text=True, timeout=30)
    held = {"the Pi": json.loads(here.stdout), "the Mac mini": on(MINI, SETUP), "the PC": on(PC, SETUP),
            "the MacBook": on(MACBOOK, SETUP)}
    return {name: facts for name, facts in held.items() if facts}


def mark(held, leave):
    """One fingerprint of a machine's files in a part, leaving out the files named in leave."""
    text = "".join(name + held[name][0] for name in sorted(held) if name not in leave)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def setup(_):
    held = machines()
    alike = {}
    for part in held["the Pi"]:
        if part == "free":
            continue
        leave = {name for name, (_, edited) in held["the Mac mini"][part].items() if time.time() - edited < SYNCED_WITHIN}
        alike[part] = {name: mark(facts[part], leave) for name, facts in held.items()}
    return dict(alike, **skills())


def skills():
    """The skills as the Mac mini, this repository's public copy, the Claude account and Systemizer hold them. The two copies
    leave out clients' names, which never changes how many lines a skill has, so they are compared by that."""
    mini, public = on(MINI, SKILLS), {}
    for path in glob.glob(os.path.join(CHECKOUT, ".skills", "*", "SKILL.txt")):
        with open(path, "rb") as handle:
            public[os.path.basename(os.path.dirname(path))] = [handle.read().count(b"\n")]
    held = {"the Mac mini": mini, "GitHub": public}
    if account_judged(account := on(MINI, ACCOUNT)):
        held["the Claude account"] = account["skills"]
    # A skill the Mac mini changed since the hourly copy has not reached GitHub or the account yet.
    leave = {skill for skill, facts in mini.items() if time.time() - facts[2] < SYNCED_WITHIN}
    out = {"the copies of the skills": {name: " ".join("%s:%d" % (skill, facts[0]) for skill, facts in sorted(had.items())
                                                       if skill not in leave) for name, had in held.items()}}
    with open(os.path.join(CHECKOUT, "error-reporting/services/systems/engine.txt")) as handle:
        pin = handle.read().strip()
    for name in ("system", "systems"):
        done = subprocess.run(["gh", "api", "repos/bradley-t-t/systemizer/contents/.skills/%s/SKILL.txt?ref=%s" % (name, pin),
                               "-H", "Accept: application/vnd.github.raw"], capture_output=True, timeout=60)
        if done.returncode:
            raise Unreadable("Systemizer's %s skill: %s" % (name, done.stderr.decode()[:200]))
        out["the /%s skill" % name] = {"the Mac mini": (mini.get(name) or [0, "missing"])[1],
                                       "Systemizer": hashlib.sha256(done.stdout).hexdigest()[:12]}
    return out


def account_judged(account):
    """Whether the app has finished a round since main named the commit the account loads, or should have by now."""
    with open(os.path.join(CHECKOUT, ".claude-plugin/marketplace.json")) as handle:
        pinned = json.load(handle)["plugins"][0]["source"]["sha"]
    date = gh("api", "repos/bradley-t-t/intelligence/commits/%s" % pinned)["commit"]["committer"]["date"]
    named = datetime.datetime.fromisoformat(date.replace("Z", "+00:00")).timestamp()
    return account["round"] > named or time.time() - named > ROUND_WITHIN


def space(conf):
    return {"percent free on %s" % name: [facts["free"], conf["least"]] for name, facts in machines().items()}


def file_age(conf):
    """Seconds since a file's own record of when it was made."""
    with open(os.path.expanduser(conf["file"])) as handle:
        return {conf["what"]: [int(time.time() - json.load(handle)[conf["field"]]), conf["most"]]}


def failed_runs(conf):
    """Routines whose newest finished run failed and that nothing has put right since."""
    newest = {}
    with open(LEDGER) as handle:
        for line in handle:
            part = line.rstrip("\n").split("\t")
            if len(part) > 2 and part[2] in ("ok", "attention", "fail"):
                newest[part[1]] = part
    return ["%s has failed since %s with no good run" % (name, part[0]) for name, part in sorted(newest.items())
            if part[2] == "fail" and hours(part[0]) > conf["hours"]]


def hours(stamp):
    return (NOW - when(stamp)).total_seconds() / 3600


def waiting_tickets(conf):
    """Tickets in the working lanes that nobody has taken up since they were opened, or sent back once finished."""
    held = gh("issue", "list", "--state", "open", "-L", "1000", "--json", "number,title,labels,createdAt")
    out = []
    for one in held:
        names = {label["name"] for label in one["labels"]}
        most = conf["hours" if "auto-report" in names else "night_hours"]
        if not names & set(conf["lanes"]) or names & set(conf["taken"]) or hours(one["createdAt"]) <= most:
            continue
        said = gh("issue", "view", str(one["number"]), "--json", "comments")["comments"]
        since = waiting_from(one["createdAt"], [(c["createdAt"], c["body"] or "") for c in said])
        if hours(since) > most:
            out.append("#%d has waited %d hours%s: %s" % (one["number"], hours(since), "" if since == one["createdAt"]
                                                          else " since it came back", one["title"][:90]))
    return out


def pull_requests(conf):
    """Pull requests that have sat open, a person's or a bot's as asked."""
    found = json.loads(subprocess.run(
        ["gh", "search", "prs", "--state", "open", "--limit", "100", "--json", "repository,number,createdAt,author"]
        + [word for owner in conf["owners"] for word in ("--owner", owner)],
        capture_output=True, text=True, timeout=60, check=True).stdout)
    return ["%s#%d has been open %d days" % (one["repository"]["nameWithOwner"], one["number"], hours(one["createdAt"]) // 24)
            for one in found if ("[bot]" in one["author"]["login"]) == conf["bots"]
            and hours(one["createdAt"]) > conf["days"] * 24 and not not_his(one["repository"]["nameWithOwner"])]


def deployed(conf):
    """Hours the newest change to a repo's main has waited without being what runs."""
    with open(os.path.expanduser(conf["installed"])) as handle:
        installed = handle.read().strip()
    ahead = json.loads(subprocess.run(["gh", "api", "repos/%s/compare/%s...main" % (conf["repo"], installed)],
                                      capture_output=True, text=True, timeout=60, check=True).stdout)
    oldest = ahead["commits"][0]["commit"]["committer"]["date"] if ahead["commits"] else None
    return {conf["what"]: [round(hours(oldest), 1) if oldest else 0, conf["most"]]}


def chart_dates(conf):
    """Days since each chart was last compared with the real thing."""
    with open(REGISTER) as handle:
        held = json.load(handle)["systems"]
    oldest = min(held, key=lambda one: one.get("checked") or "")
    days = (datetime.date.today() - datetime.date.fromisoformat(oldest.get("checked") or "2026-01-01")).days
    return {"days since the chart of %s was compared with the real files" % oldest["name"]: [days, conf["most"]]}


def prompts_declined(conf):
    """Calls of the last day that sat on a permission prompt and came back declined or rejected, on each Mac."""
    found = []
    for name, host in (("the Mac mini", MINI), ("the MacBook", MACBOOK)):
        for call in on(host, PROMPTS % (conf["hours"], conf["waited"])) or []:
            found.append("%s: %s waited %d seconds on a prompt and was declined at %s"
                         % (name, call["opens"] or call["tool"], call["waited"], call["at"]))
    return sorted(found)


def rules_size(conf):
    notes = os.path.expanduser("~/.claude/memory-notes")
    with open(os.path.expanduser("~/.claude/CLAUDE.md")) as handle:
        lines = len(handle.read().splitlines())
    return {"lines in the rules": [lines, conf["lines"]],
            "memory notes": [len([n for n in os.listdir(notes) if n.endswith(".md") and n != "MEMORY.md"]), conf["notes"]]}


def reaches(conf):
    """Whether another computer can open a connection to this one, asked from that computer."""
    done, why = hosts.carried(MINI, conf["command"])
    if done is None:
        raise Unreadable("%s: %s" % (MINI, why))
    return [] if re.search(conf["expect"], done.stdout) else ["%s: %s" % (conf["what"], hosts.said(done))]


def transcripts(conf):
    """Chats on the Mac mini that went quiet long enough ago to be searchable and are not."""
    script = ("import glob, json, os, time\n"
              "print(json.dumps({os.path.basename(p)[:-6]: os.path.getmtime(p) for p in glob.glob(os.path.expanduser("
              "'~/.claude/projects/*/*.jsonl')) if %d < time.time() - os.path.getmtime(p) < 86400}))" % conf["minutes_ago"])
    chats = on(MINI, script)
    index = sqlite3.connect("file:%s?mode=ro" % os.path.expanduser(conf["index"]), uri=True)
    held = dict(index.execute("select id, mtime from sessions"))
    index.close()
    behind = [name for name, at in chats.items() if at - (held.get(name) or 0) > conf["behind"]]
    return {"chats of the last day on the Mac mini not searchable yet": [len(behind), conf["most"]]}


def database(conf):
    """A count asked of a live database: the query answers one row whose `found` is the measure."""
    rows = sql(management_token(), conf["project"], conf["query"])
    return {conf["what"]: [float(rows[0]["found"] or 0), conf["limit"]]}


LOOKS = {look.__name__: look for look in (
    screen, setup, space, file_age, failed_runs, waiting_tickets, pull_requests, deployed, chart_dates, rules_size,
    prompts_declined, reaches, transcripts, database, functions)}
