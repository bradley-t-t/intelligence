"""What each routine spent on Claude, and what the local model's workers did in its place."""
import collections
import datetime
import json
import os
import re
import subprocess
import time

import RoutineReviewStateService as review_state
from RoutineReviewStateService import HOME, USAGE_DAILY, records, sh, text_of

# One line a run of the local model's workers, kept by LocustService.py: questions about long text, and lists of edits.
LOCUST_RUNS = [HOME + "/Locust/asks.jsonl", HOME + "/Locust/history.jsonl"]
# Mac mini tasks run their own workers and keep the same two files there.
MAC_LOCUST_RUNS = "~/Locust/asks.jsonl ~/Locust/history.jsonl"
CUT_TITLE = "Local Model Swarm: worker reads cut short"
CUT_MAX, CUT_CLEAN_RUNS = 1, 5      # one cut read a day is a blip; a clean day needs this many reads to count
# The review's past recaps, one "## <night>" entry each. A routine given a HANDOVER verdict in the last
# VERDICT_NIGHTS nights is left out of tonight's ask, so the ask moves on to the next.
RECAPS = HOME + "/routine-review/history.md"
VERDICT_NIGHTS = 7
# A Mac task keeps its prompt on the Mac mini; the review reads it from there into this file.
MAC_PROMPT = "~/.claude/scheduled-tasks/%s/SKILL.md"
MAC_PROMPT_COPY = HOME + "/routine-review/handover-prompt.md"
# The ask goes to the routine whose turns took the most Bash output over LONG_READ characters, the size the locust
# hook hands to the workers; CUT_MARK is in every output the hook already cut down to its ends and their notes.
LONG_READ = 8000
CUT_MARK = "characters are not shown. All of it is in"
# A routine with no run in the run ledger for RAN_DAYS days has nothing left to change, so it is not asked.
LEDGER = HOME + "/routine-logs/run-ledger.tsv"
RAN_DAYS = 2


def recent_verdicts():
    """The routines a recap gave a HANDOVER verdict in the last VERDICT_NIGHTS nights, with the newest night."""
    since = (datetime.date.today() - datetime.timedelta(days=VERDICT_NIGHTS)).isoformat()
    given = {}
    for night, body in re.findall(r"(?m)^## (\d{4}-\d{2}-\d{2})[^\n]*\n(.*?)(?=^## \d{4}-\d{2}-\d{2}|\Z)",
                                  text_of(RECAPS), re.S):
        if night >= since:
            for name in re.findall(r"(?m)^[\s>*_-]*HANDOVER:[*_]*\s*([\w.-]+)", body):
                given[name] = max(night, given.get(name, ""))
    return given


def mac_prompt(name):
    """Copies a Mac task's prompt from the Mac mini into MAC_PROMPT_COPY; the copy's path, or None."""
    if not re.fullmatch(r"[\w.-]+", name):
        return None
    found = sh("ssh -o BatchMode=yes -o ConnectTimeout=10 trenton-mini 'cat %s' 2>/dev/null" % (MAC_PROMPT % name),
               timeout=30)
    if not found:
        return None
    with open(MAC_PROMPT_COPY, "w") as handle:
        handle.write(found + "\n")
    return MAC_PROMPT_COPY


def mac_locust_rows(files=MAC_LOCUST_RUNS):
    """The Mac mini's runs of the local model's workers; none when it does not answer."""
    found = sh("ssh -o BatchMode=yes -o ConnectTimeout=10 trenton-mini 'cat %s' 2>/dev/null" % files,
               timeout=30)
    rows = []
    for line in found.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def usage_spent(put):
    """The newest day Routine Usage counted: what routines spent, and the most costly first."""
    rows = records(USAGE_DAILY)
    put("\n## Claude usage by routine, from Routine Usage, most costly first\n")
    if not rows:
        put("- nothing counted yet")
        return
    day = rows[-1]
    week = rows[-7:]
    put("- %s: routines spent $%.2f of $%.2f in all (%s); not named to any routine $%.2f%s" % (
        day["day"], day["routines_total"], day["total"],
        "%.0f%%" % (100 * day["share"]) if day.get("share") is not None else "share unknown",
        day.get("unmatched", 0), "; machines not read: " + ", ".join(day["machines_missing"])
        if day.get("machines_missing") else ""))
    for name, used in sorted(day["routines"].items(), key=lambda kv: -kv[1]["usd"])[:15]:
        days = [r["routines"].get(name, {}).get("usd", 0) for r in week]
        put("  - %s: $%.2f in %d sessions, $%.2f on repair turns, $%.2f on runs that did not end ok; "
            "$%.2f a day over the last %d days" % (name, used["usd"], used["sessions"], used["repair_usd"],
                                                    used["failed_usd"], sum(days) / len(days), len(days)))
    for where, usd in (day.get("unmatched_by_folder") or {}).items():
        put("  - not named to a routine, %s: $%.2f" % (where, usd))


def long_reads(days=7):
    """Per routine, the Bash results over LONG_READ characters that reached its turns on this machine in the last
    `days` days, read from the transcripts: {routine: [(characters, command), ...]}, largest first. A session is
    named to a routine the way Routine Usage names it (UsageCountScanService's markers on its first prompt), and a
    helper's transcript belongs to the session that started it. A result the locust hook already cut down to its
    ends and the workers' notes is left out, since that one did not reach the turn whole."""
    import glob
    import sys
    for where in (HOME + "/bin", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "usage")):
        if where not in sys.path:
            sys.path.append(where)
    from UsageCountScanService import MARK, TASK
    from UsageCountScanService import text_of as content_text
    try:
        from routine_ledger import RENAMED
    except ImportError:
        RENAMED = {}
    since = time.time() - days * 86400
    stamp = datetime.datetime.fromtimestamp(since, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M")
    root = os.path.join(HOME, ".claude", "projects")
    named = {}

    def routine_of(path):
        if path not in named:
            named[path] = None
            try:
                with open(path, errors="replace") as handle:
                    for line in handle:
                        if '"user"' not in line:
                            continue
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue
                        if row.get("type") == "user":
                            first = content_text((row.get("message") or {}).get("content"))[:400]
                            found = TASK.search(first) or MARK.search(first)
                            if found:
                                name = found.group(found.lastindex)
                                named[path] = RENAMED.get(name, name)
                            break
            except OSError:
                pass
        return named[path]

    found = {}
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")) + glob.glob(
            os.path.join(root, "*", "*", "subagents", "*.jsonl")):
        try:
            if os.path.getmtime(path) < since:
                continue
        except OSError:
            continue
        parts = os.path.relpath(path, root).split(os.sep)
        owner = path if len(parts) == 2 else os.path.join(root, parts[0], parts[1] + ".jsonl")
        name = routine_of(owner)
        if not name:
            continue
        commands = {}
        try:
            handle = open(path, errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if '"tool_use"' in line and '"Bash"' in line:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    for part in (row.get("message") or {}).get("content") or []:
                        if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") == "Bash":
                            commands[part.get("id")] = (part.get("input") or {}).get("command", "")
                elif '"tool_result"' in line and len(line) > LONG_READ and commands:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if (row.get("timestamp") or "") < stamp:
                        continue
                    for part in (row.get("message") or {}).get("content") or []:
                        if not isinstance(part, dict) or part.get("tool_use_id") not in commands:
                            continue
                        text = content_text(part.get("content"))
                        if len(text) > LONG_READ and CUT_MARK not in text:
                            found.setdefault(name, []).append((len(text), commands[part["tool_use_id"]]))
    return {name: sorted(reads, reverse=True) for name, reads in found.items()}


def ran_lately(days=RAN_DAYS):
    """The routines with a run in the run ledger in the last `days` days, by the ledger's name and its first
    part, since a ledger row may carry the routine's name with a suffix."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")
    names = set()
    for line in text_of(LEDGER).splitlines():
        fields = line.split("\t")
        if len(fields) > 1 and fields[0] >= since:
            names.add(fields[1])
    return names


# Steps of a command that only set up the read (a folder change, a clock, git settings, a heading) name no file.
SETUP_STEP = re.compile(r"^(cd|date|echo|printf|export|git config|set|true|ls)\b")
FILE_TOKEN = re.compile(r"""(?<![\w=-])((?:~|\.{1,2})?/?[\w.@+-]+(?:/[\w.@*+-]+)*\.[A-Za-z]{1,6})(?![\w/])""")
# Run stamps in a path: dates, times, ids and worktree numbers, so one file read on many runs is one group.
RUN_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T_ ]\d{2}:?\d{2}(?::?\d{2})?)?|[0-9a-f]{8}-[0-9a-f-]{27}|"
                       r"(?<![A-Za-z])[0-9a-f]{12,}|\d{3,}")


def read_key(command):
    """The file a long read opens, home path spelled ~/ and run stamps put as *; where it names no file, the
    first two words of its first step that does more than set up."""
    folder, first = "", ""
    for step in re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", command.strip()):
        step = step.strip("() ")
        if not step:
            continue
        if step.startswith("cd "):
            folder = step[3:].strip().strip("'\"")
            continue
        if SETUP_STEP.match(step):
            continue
        first = first or " ".join(step.split()[:2])
        for token in FILE_TOKEN.findall(step.replace("'", " ").replace('"', " ")):
            if token.startswith("/dev/") or "://" in token or re.match(r"\.\w", token) or (
                    "/" not in token and re.search(
                    r"\.(com|app|net|io|org|dev|website)$", token)):
                continue
            if not token.startswith(("/", "~")) and folder:
                token = folder.rstrip("/") + "/" + token
            token = re.sub(r"^(/home/sunday|\$HOME)(?=/|$)", "~", token)
            token = re.sub(r"/\./", "/", token)
            return RUN_STAMP.sub("*", token)
    return RUN_STAMP.sub("*", first or " ".join(command.split()[:2]))


def read_groups(reads):
    """A routine's long reads grouped by read_key, most characters first: [(key, characters, reads, example)]."""
    groups = {}
    for chars, command in reads:
        group = groups.setdefault(read_key(command), [0, 0, command])
        group[0] += chars
        group[1] += 1
    return sorted(((k, c, n, e) for k, (c, n, e) in groups.items()), key=lambda g: -g[1])


def locust_use(put):
    """What each routine handed to the local model's workers in the last 7 days, and the one asked about tonight:
    the routine whose turns still took the most long Bash output on Claude, with its three largest groups of reads
    by the file they open (read_groups)."""
    since = (datetime.datetime.now() - datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    used = {}
    for row in [r for path in LOCUST_RUNS for r in records(path)] + mac_locust_rows():
        if row.get("for") and row.get("at", "") >= since:
            found = used.setdefault(row["for"], {"runs": 0, "off": 0, "tasks": 0, "through": 0, "back": 0, "chars": 0})
            found["runs"] += 1
            found["off"] += not row.get("tries") and not row.get("failed")
            found["tasks"] += row["tasks"] if row.get("tries") else 0
            found["through"] += row["through"]
            found["back"] += row["sent_back"]
            found["chars"] += row.get("chars") or 0
    reads = long_reads()
    lately = ran_lately()
    given, asked = recent_verdicts(), None
    put("\n## Work handed to the local model, last 7 days (ROUTINES.md of the locust skill)\n")
    put("Most long Bash output first: characters of Bash results over %d that reached each routine's turns on the "
        "brain in 7 days, from the transcripts, leaving out results the workers already took notes on.\n" % LONG_READ)
    for name in sorted(set(used) | set(reads), key=lambda n: -sum(c for c, _ in reads.get(n, []))):
        found, long = used.get(name), reads.get(name, [])
        said = "%dk characters in %d long Bash results on Claude" % (sum(c for c, _ in long) // 1000, len(long))
        if found:
            said += "; handed over %d runs, %d of %d tasks passed, %d sent back, %dk characters read for it, " \
                    "%d runs found the PC off or in use" % (found["runs"], found["through"], found["tasks"], found["back"],
                                                  found["chars"] // 1000, found["off"])
        if name in given:
            said += "; given a verdict on %s, not asked again" % given[name]
        elif not any(n == name or n.startswith(name + "-") for n in lately):
            said += "; no run in the ledger for %d days, not asked" % RAN_DAYS
        elif asked is None and long:
            asked = name
        put("- %s: %s" % (name, said))
    if not asked:
        put("- Asked tonight: none, no routine that ran lately and had no verdict kept long Bash output")
        return
    long = reads[asked]
    put("- Asked tonight: %s, %dk characters in %d long Bash results; its three largest:" % (
        asked, sum(c for c, _ in long) // 1000, len(long)))
    total = sum(c for c, _ in long) or 1
    for key, chars, count, command in read_groups(long)[:3]:
        put("  - %s: %dk characters in %d reads, %d%% of the total; for example `%s`" % (
            key, chars // 1000, count, round(100 * chars / total), " ".join(command.split())[:300].replace("`", "'")))
    copy = mac_prompt(asked)
    if copy:
        put("  - %s is a Mac task; its prompt, read from the Mac mini: %s" % (asked, copy))


def mac_run_states(runs):
    """The state.json of each named run folder on the Mac mini, by run; none when it does not answer."""
    runs = [r for r in runs if re.fullmatch(r"[\w.-]+", r or "")]
    if not runs:
        return {}
    script = ("import json,os,sys; h=os.path.expanduser('~/Locust'); out={}\n"
              "for r in sys.argv[1:]:\n"
              "    try: out[r]=json.load(open(os.path.join(h,r,'state.json')))\n"
              "    except Exception: pass\n"
              "print(json.dumps(out))")
    found = sh("ssh -o BatchMode=yes -o ConnectTimeout=10 trenton-mini python3 -c %s %s 2>/dev/null"
               % (sh_quote(sh_quote(script)), " ".join(runs)), timeout=30)
    try:
        return json.loads(found or "{}")
    except ValueError:
        return {}


def sh_quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def cut_reads(put):
    """Reads the workers began and did not finish in the last day. The PC being off leaves its parts open, not
    failed, so a failed part means the model was up and the read was cut, and the routine paid Claude to read
    it instead. More than CUT_MAX opens or adds to one tooling ticket; a clean day of reads closes it."""
    since = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    # The Mac mini's tasks hand reads to the same model and keep their own asks file there.
    mine = [r for r in records(LOCUST_RUNS[0]) if r.get("at", "") >= since]
    mac = [dict(r, mac=True) for r in mac_locust_rows("~/Locust/asks.jsonl") if r.get("at", "") >= since]
    rows = mine + mac
    cut = [r for r in rows if r.get("failed")]
    mac_states = mac_run_states([r.get("run") for r in cut if r.get("mac")])
    why = collections.Counter()
    for r in cut:
        try:
            state = (mac_states[r["run"]] if r.get("mac")
                     else json.load(open(os.path.join(HOME, "Locust", r["run"], "state.json"))))
        except (OSError, ValueError, KeyError):
            why["its run folder is gone"] += 1
            continue
        for part in state.values():
            if isinstance(part, dict) and part.get("status") == "failed":
                why[" ".join((part.get("why") or "no reason kept").split())[:120]] += 1
    put("\n## Worker reads cut short, last 24 hours\n")
    put("- %d of %d reads cut short, %d of %d on the Mac mini%s" % (
        len(cut), len(rows), len([r for r in cut if r.get("mac")]), len(mac), "".join(
        "\n  - %d parts: %s" % (n, w) for w, n in why.most_common(4))))
    repo = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", repo, "-l", "tooling", "--state", "open",
                                       "--limit", "1000", "--json", "number,title"], capture_output=True, text=True,
                                      timeout=60, check=True).stdout or "[]")
    have = next((i["number"] for i in found if i["title"] == CUT_TITLE), None)
    if not review_state.WRITING:
        return
    if len(cut) > CUT_MAX:
        body = ("%d of the %d reads handed to the local model's workers in the last day were cut short while the "
                "model was up, so each routine read that text on Claude instead. By routine: %s. Reasons, by parts: %s. "
                "Find why the model stops answering mid-read (the server, the part size or the tunnel) and fix it "
                "there, so a read handed over is a read done.") % (
            len(cut), len(rows), ", ".join("%s %d" % kv for kv in collections.Counter(
                (r.get("for") or "a session") + (" on the Mac mini" if r.get("mac") else "")
                for r in cut).most_common()),
            "; ".join("%d: %s" % (n, w) for w, n in why.most_common(4)))
        if have:
            subprocess.run(["tickets", "issue", "comment", str(have), "-R", repo, "--body", "Still happening. " + body],
                           capture_output=True, text=True, timeout=60, check=True)
        else:
            subprocess.run(["tickets", "issue", "create", "-R", repo, "--label", "tooling", "--title", CUT_TITLE,
                            "--body", body], capture_output=True, text=True, timeout=60, check=True)
        put("- raised in the tooling queue")
    elif have and not cut and len(rows) >= CUT_CLEAN_RUNS:
        subprocess.run(["tickets", "issue", "close", str(have), "-R", repo, "--comment",
                        "No read was cut short in the last day, out of %d, so this is closed." % len(rows)],
                       capture_output=True, text=True, timeout=60, check=True)
        put("- the open ticket was closed after a clean day")
