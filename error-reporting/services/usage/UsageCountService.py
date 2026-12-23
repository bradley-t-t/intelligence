#!/usr/bin/env python3
"""Counts each day's Claude usage on the Pi, both Macs and the PC, and how much of it routines spent.

    usage-count.py               count the last DAYS days and write usage-daily.jsonl and latest.json
    usage-count.py scan <since>  print this machine's sessions since an epoch, as JSON (run on each machine)
    usage-count.py cloud         file the claude.ai task runs Routine Watch read, as JSON on stdin
    usage-count.py meter         read the weekly limit again, keep it in latest.json and print the page's fields

Usage is priced from each turn's tokens at the API prices in prices.json, a stand-in for the plan's limit.
A session is a routine's when its prompt names one (`[SCHEDULED TASK <id>]`, `[ROUTINE REPAIR <id>]` or
`<scheduled-task name="<id>"`), or, for an unmarked `claude -p` session on the Pi, when it started inside
a run in the run ledger. The marker is a claim: a system is asked to own that spending only for an id these
machines really schedule, since a turn testing the routine plumbing by hand carries a marker as well. A
session typed or spoken by the owner is manual. claude.ai cloud runs leave no
transcript on these machines, so Routine Watch files each run it reads (its start, status and, where it
read the run's log, its turns), and each is priced as its turns times what a routine turn cost on these
machines over the counted days: an estimate, kept apart as `cloud_usd`. A run whose log was not read takes
its task's median turns. Prints one ROUTINE-STATUS line; exits 0."""
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.expanduser("~/lib"))
import owner_config  # noqa: E402  the owner's names and settings

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = HOME + "/routine-usage"
DAILY = STATE + "/usage-daily.jsonl"
LATEST = STATE + "/latest.json"
PRICES = os.environ.get("USAGE_PRICES", STATE + "/prices.json")
# The register of systems, read fresh each run so a system added today owns its routines today. It is read
# from the checkout routine-install.sh keeps reset hard to origin/main as each routine starts, which is the
# same file on disk, no more than ROUTINE_INSTALL_FETCH_EVERY seconds old, and cannot disagree with the
# routine files this machine is running. GitHub is the fallback, for a machine with no checkout yet.
SYSTEMS_FILE = (os.environ.get("ROUTINE_INSTALL_BASE", HOME + "/routine-install")
                + "/intelligence/error-reporting/services/systems/systems.json")
REGISTER = "error-reporting/services/systems/systems.json"
SYSTEMS = ["gh", "api", "repos/bradley-t-t/intelligence/contents/error-reporting/services/systems/systems.json",
           "-H", "Accept: application/vnd.github.raw"]
LEDGER = HOME + "/routine-logs/run-ledger.tsv"
# claude.ai task runs as Routine Watch filed them, one a line, kept KEEP days.
CLOUD = STATE + "/cloud-runs.jsonl"
# One line per routine turn from the local-first `claude` (RoutineLocalFirstService.py): whether the PC's local
# model did it, handed it to Claude, or did not answer.
LOCAL_FIRST = STATE + "/local-first.jsonl"
# A local-first line older than this is no reading of the local model now: no routine turn has tried since.
LOCAL_STALE_HOURS = 6
# The run ledger's id for Routine Watch, the daily Mac pass that files the cloud runs.
WATCH = "mac-routine-watch"
# Only Routine Watch passes this recent are read when judging whether its filing step still works.
CLOUD_STALE_HOURS = 48
# This many of its passes going by with no filing of their own is the filing step broken.
CLOUD_UNFILED_PASSES = 2
# When the filing step ran, one line a filing, so a pass that had nothing to file still shows that it ran.
CLOUD_FILED = STATE + "/cloud-filed.jsonl"
# A pass files its runs and writes its ledger line a little later, and either order is possible, so a filing
# this long before a pass's ledger line, or this long after it, is that pass's own filing. A pass is a day
# apart from the next, so neither reach can borrow a neighbour's filing.
CLOUD_PASS_HOURS = 6
CLOUD_FILE_GRACE_MINUTES = 30
# Two ledger lines this close together are one pass noted twice, not two passes.
CLOUD_PASS_GAP_MINUTES = 15
# A claude.ai task's ledger id to the system whose own task it is. Several entries name these tasks in words,
# so the words cannot pick the owner. An id not here falls back to owners() and is raised when nobody owns it.
CLOUD_SYSTEMS = {"morning-reports": "srm-reports", "nightly-routine-review": "nightly-review",
                 "srm-email-manager": "srm-email-manager"}
ZONE = "America/Chicago"
# One short turn whose stream carries the plan's weekly limit as Claude Code reads it. The marker makes its
# cost this routine's own.
METER = ["-p", "[SCHEDULED TASK usage-count] Reply with the word ok.", "--model", "haiku",
         "--output-format", "stream-json", "--verbose"]
# Each run recounts this many finished days, so a day a machine was asleep for is filled in later.
DAYS = 3
# usage-daily.jsonl keeps one line a day for this many days.
KEEP = 30
# Recorded cost against priced cost, across the sessions that have both, may differ by this much before
# prices.json is called out of date.
PRICE_SLACK = 0.25
# A session that started this long after its run's start or end still counts as that run's.
RUN_SLACK = 30
# A folder whose newest session carries no marker is named once its unmarked usage over the counted days
# reaches this, so a scratch worktree one orchestration ran in is not called an unmarked routine.
UNMARKED_USD = 5.00
# A quick-voice prompt sent this many times in the counted days is a test or a loop, not the owner.
REPEATED = 12
# Usage under routine ids nothing schedules is named once a day's worth of it reaches this. A turn testing
# the routine plumbing by hand carries a routine's marker and costs cents; a routine that has really lost its
# schedule keeps spending. The money is counted and kept in the day's `stray` either way.
STRAY_USD = 5.00
MARK = re.compile(r"\[(SCHEDULED TASK|ROUTINE REPAIR) ([\w-]+)\]")
TASK = re.compile(r"<scheduled-task name=\"([\w-]+)\"")
# Folders whose sessions are the owner speaking to Sunday, whatever starts them.
VOICE = ("-home-sunday-voice-assistant-data",)
# Folders a quick-voice turn runs in; one there that no run explains is the owner speaking.
QUICK = ("-tmp",)
REMOTE = {"mac": ["ssh", "-o", "ConnectTimeout=20", "trenton-mac", "python3", "-", "scan"],
          "mini": ["ssh", "-o", "ConnectTimeout=20", "trenton-mini", "python3", "-", "scan"],
          "pc": ["ssh", "-o", "ConnectTimeout=20", "trentons-desktop", "python", "-", "scan"]}
# Each machine's Local Model Swarm ledgers (asks.jsonl for reads, history.jsonl for task runs), one JSON line per
# hand-over with how many pieces went to the local model (`tasks`) and how many it finished (`through`), stamped
# in the machine's own time, which is Chicago on all four.
SWARM = {"pi": None,
         "mac": ["ssh", "-o", "ConnectTimeout=20", "trenton-mac", "cat ~/Locust/asks.jsonl ~/Locust/history.jsonl 2>/dev/null; true"],
         "mini": ["ssh", "-o", "ConnectTimeout=20", "trenton-mini", "cat ~/Locust/asks.jsonl ~/Locust/history.jsonl 2>/dev/null; true"],
         "pc": ["ssh", "-o", "ConnectTimeout=20", "trentons-desktop",
                r"type %USERPROFILE%\Locust\asks.jsonl %USERPROFILE%\Locust\history.jsonl 2>nul & exit /b 0"]}
# The newest day's share of handed-over work the local model finished is called falling when it sits this far
# under the mean of the seven days before it, on at least SHARE_MIN_HANDED pieces handed over that day.
SHARE_DROP, SHARE_MIN_HANDED = 0.15, 5


def local_day(stamp):
    """The calendar day in Chicago of an ISO time."""
    from zoneinfo import ZoneInfo
    when = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return when.astimezone(ZoneInfo(ZONE)).date().isoformat()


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
        elif s["folder"] in VOICE or (s["entry"] or "").startswith(("cli", "claude-desktop", "claude-vscode")):
            who, routine, repair = "manual", None, False
        else:
            who, routine, repair = "unmarked", None, False
        out.append({"machine": machine, "folder": s["folder"], "who": who, "routine": routine, "repair": repair,
                    "start": s["start"], "days": s["days"], "priced": round(s["priced"], 6), "turns": s["turns"],
                    "recorded": s["recorded"], "first": s["first"][:300] if s["folder"] in QUICK else "",
                    "unpriced": sorted(set(m or "?" for m in s["unpriced"])),
                    "models": sorted(m for m in s["models"] if m)})
    return out


def ledger_runs(since):
    """(start epoch, end epoch, routine, outcome) of every run since an epoch, shortest first."""
    runs = []
    try:
        lines = open(LEDGER, errors="replace").read().splitlines()
    except OSError:
        return runs
    for line in lines:
        fields = line.split("\t")
        if len(fields) < 5:
            continue
        try:
            start = datetime.datetime.fromisoformat(fields[0].replace("Z", "+00:00")).timestamp()
            seconds = float(fields[4])
        except ValueError:
            continue
        if start + seconds >= since and seconds >= 1:
            runs.append((start, start + seconds, fields[1], fields[2]))
    runs.sort(key=lambda r: r[1] - r[0])
    return runs


def run_of(session, runs):
    """The shortest run of a marked Pi session's own routine that it started inside, as (routine, outcome).
    An unmarked session is not guessed at: many routines run at once, so the time alone names the wrong one."""
    if not session.get("start") or not session.get("routine"):
        return None
    at = datetime.datetime.fromisoformat(session["start"].replace("Z", "+00:00")).timestamp()
    for start, end, routine, outcome in runs:
        if start - RUN_SLACK <= at <= end + RUN_SLACK:
            if routine == session["routine"] or routine.startswith(session["routine"] + "-"):
                return routine, outcome
    return None


def owners():
    """Each routine or task id, mapped to the system whose entry names it: its crontab id, its timer, its
    scheduled task, its slug, or a crontab id it begins (a repair turn names `client-work`, the crontab
    `client-work-catchup`). Read from the install checkout, and from GitHub only when that holds no
    register, so a routine is never called unowned against a register older than the one on this disk."""
    entries = []
    try:
        with open(SYSTEMS_FILE) as handle:
            entries = json.loads(owner_config.overlay_text(handle.read(), REGISTER)).get("systems", [])
    except (OSError, ValueError):
        entries = []
    if not entries:
        done = subprocess.run(SYSTEMS, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise RuntimeError("systems.json could not be read from %s or from GitHub: %s"
                               % (SYSTEMS_FILE, done.stderr.strip()[:150]))
        entries = json.loads(owner_config.overlay_text(done.stdout, REGISTER)).get("systems", [])
    named = {}
    for entry in entries:
        for item in entry.get("files", []):
            text = item if isinstance(item, str) else json.dumps(item)
            for job in (re.findall(r"pi:crontab ([\w-]+)", text) + re.findall(r"scheduled-tasks/([\w-]+)", text)
                        + re.findall(r"pi:/etc/systemd/system/([\w-]+)\.(?:timer|service)", text)):
                named.setdefault(job, entry["slug"])
    slugs = {entry["slug"] for entry in entries}
    # A task a system names in words, such as "the Mac's scheduled task Routine Watch".
    worded = [(re.sub(r"[^a-z0-9]+", "-", " ".join(f for f in entry.get("files", []) if isinstance(f, str)).lower()),
               entry["slug"]) for entry in entries]

    class Owner(dict):
        def get(self, routine, default=None):
            if not routine:
                return default
            if routine in named:
                return named[routine]
            if routine in slugs:
                return routine
            for job, slug in sorted(named.items()):
                if job.startswith(routine + "-"):
                    return slug
            for words, slug in worded:
                if re.search(r"(^|-)%s(-|$)" % re.escape(routine), words):
                    return slug
            # The watchdog's id for a Mac or PC agent puts the machine first (`mac-sunday-live` for
            # com.sunday.live), which no entry names; the rest of it names the agent, and counts only
            # when exactly one entry names it.
            bare = re.sub(r"^(mac|mini|pc)-", "", routine)
            if bare != routine:
                hits = {slug for words, slug in worded if re.search(r"(^|-)%s(-|$)" % re.escape(bare), words)}
                if len(hits) == 1:
                    return hits.pop()
            return default
    return Owner()


def jobs_here(since):
    """Every routine id these machines really run: the Pi's crontab jobs and the timers the owner installed,
    every id the run ledger holds a run for, which is how the Mac's and the PC's agents reach this machine,
    and every claude.ai task Routine Watch has filed. A `[SCHEDULED TASK <id>]` marker in a prompt is a claim
    and not proof, since a turn testing the routine plumbing by hand carries one too."""
    jobs = set()
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
        for line in done.stdout.splitlines():
            if not line.lstrip().startswith("#"):
                jobs.update(re.findall(r"routine-run\.py ([\w-]+)", line))
    except (OSError, subprocess.SubprocessError):
        pass
    jobs.update(os.path.basename(unit)[:-len(".timer")] for unit in glob.glob("/etc/systemd/system/*.timer"))
    try:
        for line in open(LEDGER, errors="replace"):
            fields = line.split("\t")
            if len(fields) >= 5:
                jobs.add(fields[1])
    except OSError:
        pass
    try:
        for raw in open(CLOUD):
            jobs.add(json.loads(raw).get("task") or "")
    except (OSError, ValueError):
        pass
    # The watchdog's id for an off-box agent puts the machine first (`mac-routine-watch`), while the marker
    # its own prompt carries is the bare name.
    jobs.update(re.sub(r"^(mac|mini|pc)-", "", job) for job in list(jobs))
    return jobs - {""}


def runs_here(routine, jobs):
    """Whether a marker id names a routine these machines run. A job's id can be longer than the marker, as
    `pipeline` runs from the crontab line `pipeline-intake` and a `client-work` repair turn from
    `client-work-catchup`, or shorter, as the Mac's `srm-schedule-screenshots-saturday` is one day of
    `srm-schedule-screenshots`."""
    if not routine:
        return False
    if routine in jobs:
        return True
    return any(job.startswith(routine + "-") or routine.startswith(job + "-") for job in jobs)


def gather(since):
    """All sessions from the four machines, and the machines that could not be read."""
    sessions, missing = scan(since, "pi"), []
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
            sessions += [dict(s, machine=machine) for s in json.loads(done.stdout)]
        except Exception as error:  # noqa: BLE001  the other machines still count
            missing.append("%s (%s)" % (machine, str(error)[:120]))
    return sessions, missing


def count():
    os.makedirs(STATE, exist_ok=True)
    from zoneinfo import ZoneInfo
    today = datetime.datetime.now(ZoneInfo(ZONE)).date()
    days = [(today - datetime.timedelta(days=n)).isoformat() for n in range(DAYS, 0, -1)]
    since = datetime.datetime.combine(datetime.date.fromisoformat(days[0]), datetime.time(),
                                      ZoneInfo(ZONE)).timestamp()
    sessions, missing = gather(since)
    runs = ledger_runs(since - 86400)
    owner = owners()
    jobs = jobs_here(since)
    lines = {}
    for day in days:
        lines[day] = {"day": day, "total": 0.0, "routines_total": 0.0, "manual": 0.0, "unmatched": 0.0,
                      "unmatched_by_folder": {}, "routines": {}, "machines_missing": [m.split(" ")[0] for m in missing],
                      "cloud_usd": 0.0, "cloud_runs": 0,
                      "local_first": {"local": 0, "handed_over": 0, "unavailable": 0, "why": {}}}
    repeats = {}
    for s in sessions:
        if s["folder"] in QUICK:
            repeats[s["first"][:300]] = repeats.get(s["first"][:300], 0) + 1
    priced_sum = recorded_sum = 0.0
    unpriced, folders = set(), {}
    for s in sessions:
        unpriced.update(s["unpriced"])
        if s["recorded"] and s["priced"] and not s["unpriced"]:
            priced_sum, recorded_sum = priced_sum + s["priced"], recorded_sum + s["recorded"]
        outcome = None
        # A quick-voice turn is the owner speaking, unless the same words came many times that day.
        if s["who"] == "unmarked" and s["machine"] == "pi" and s["folder"] in QUICK:
            s["who"] = "repeated" if repeats.get(s["first"][:300], 0) >= REPEATED else "manual"
        where = "%s %s" % (s["machine"], s["folder"])
        # An id nothing schedules is not a routine, whatever its prompt claims, so no system owns its
        # spending and the word matching in owners() must not hand it one: `trial` is not the tiretracker
        # trial warnings because a test turn called itself that.
        scheduled = runs_here(s["routine"], jobs)
        # Whether a folder's prompt still needs marking is read from its newest session alone. A finished
        # day's transcripts cannot be marked after the fact, so a run marked this morning clears the folder
        # at once instead of it being named again for every day still being recounted. `on` holds the days
        # its unmarked sessions started: a routine runs again and again, a worktree runs once. A quick-voice
        # folder is left out, since a spoken prompt sent many times has no prompt file to mark.
        if s["folder"] not in QUICK:
            folder = folders.setdefault(where, {"newest": "", "marked": True, "usd": 0.0, "on": set()})
            if s["who"] in ("unmarked", "repeated"):
                folder["usd"] += sum(s["days"].values())
                folder["on"].add((s["start"] or "")[:10])
            if s["start"] and s["start"] > folder["newest"]:
                folder["newest"], folder["marked"] = s["start"], s["who"] not in ("unmarked", "repeated")
        if s["machine"] == "pi" and s["who"] == "routine":
            matched = run_of(s, runs)
            if matched:
                outcome = matched[1]
        for hour, cost in s["days"].items():
            line = lines.get(local_day(hour + ":00:00Z"))
            if not line:
                continue
            line["total"] += cost
            if s["who"] == "manual":
                line["manual"] += cost
                continue
            if s["who"] in ("unmarked", "repeated"):
                line["unmatched"] += cost
                line["unmatched_by_folder"][where] = line["unmatched_by_folder"].get(where, 0.0) + cost
                line["routines_total"] += cost
                continue
            line["routines_total"] += cost
            r = line["routines"].setdefault(s["routine"], {
                "usd": 0.0, "sessions": 0, "repair_usd": 0.0, "failed_usd": 0.0, "scheduled": scheduled,
                "system": owner.get(s["routine"]) if scheduled else None})
            r["usd"] += cost
            r["sessions"] += 1
            if s["repair"]:
                r["repair_usd"] += cost
            if outcome and outcome not in ("ok", "skip"):
                r["failed_usd"] += cost
    cloud_problems = add_cloud(lines, sessions, owner)
    add_local_first(lines)
    swarm_missing = add_local_share(lines)
    old = {}
    try:
        for raw in open(DAILY):
            row = json.loads(raw)
            old[row["day"]] = row
    except (OSError, ValueError):
        pass
    for day, line in lines.items():
        line["cloud_usd"] = round(line["cloud_usd"], 2)
        line["share"] = round(line["routines_total"] / line["total"], 4) if line["total"] else None
        systems = {}
        for routine, r in line["routines"].items():
            for key in ("usd", "repair_usd", "failed_usd"):
                r[key] = round(r[key], 2)
            if r["system"]:
                systems[r["system"]] = systems.get(r["system"], 0.0) + r["usd"]
        line["systems"] = {slug: {"usd": round(usd, 2), "share": round(usd / line["total"], 4)}
                           for slug, usd in systems.items() if line["total"]}
        line["unmatched_by_folder"] = {k: round(v, 2) for k, v in sorted(
            line["unmatched_by_folder"].items(), key=lambda kv: -kv[1])[:10] if v >= 0.01}
        # A routine these machines run that no system entry names is a gap in the register at any price.
        # An id nothing schedules is a different thing, since there is no system to name it: it is kept
        # apart in `stray` and raised on its cost alone.
        line["unowned"] = sorted(r for r, v in line["routines"].items()
                                 if not v["system"] and v["usd"] >= 0.01 and v.get("scheduled", True))
        line["stray"] = {r: v["usd"] for r, v in sorted(line["routines"].items())
                         if not v.get("scheduled", True) and v["usd"] >= 0.01}
        for key in ("total", "routines_total", "manual", "unmatched"):
            line[key] = round(line[key], 2)
        kept = old.get(day)
        # The swarm count is kept apart: a recount that read more machines' ledgers than the kept line wins.
        if kept and kept.get("local_share") and len(line["local_share"]["missing"]) > len(
                kept["local_share"].get("missing", [])):
            line["local_share"] = kept["local_share"]
        # A recount that read fewer machines than the line already kept leaves that line alone.
        if not kept or len(line["machines_missing"]) <= len(kept.get("machines_missing", [])):
            old[day] = line
    rows = [old[d] for d in sorted(old)][-KEEP:]
    with open(DAILY + ".tmp", "w") as handle:
        handle.write("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    os.replace(DAILY + ".tmp", DAILY)
    latest = dict(old[days[-1]], counted_at=datetime.datetime.now(ZoneInfo(ZONE)).isoformat(timespec="minutes"),
                  week_share=week_share(rows), limit_week=limit_week(rows))
    with open(LATEST + ".tmp", "w") as handle:
        json.dump(latest, handle, sort_keys=True)
    os.replace(LATEST + ".tmp", LATEST)
    problems = []
    # A machine missed now is only a gap when no run has read it for the oldest counted day either:
    # a recount keeps the fuller line, so a Mac asleep at this run but read earlier lost nothing, and
    # a newer day is recounted on the next runs. The oldest day is this run's last chance, so a
    # machine none of these runs could read for it is usage lost for good.
    # A MacBook that stayed closed through every one of those runs had no sessions to count.
    gaps = set(old.get(days[0], {}).get("machines_missing", [])) - {"mac"}
    unread = [m for m in missing if m.split(" ")[0] in gaps]
    unread += sorted(m for m in gaps if m not in {u.split(" ")[0] for u in missing})
    if unread:
        problems.append("could not read " + ", ".join(unread))
    if recorded_sum and abs(priced_sum / recorded_sum - 1) > PRICE_SLACK:
        problems.append("prices.json is off: priced $%.2f against $%.2f recorded" % (priced_sum, recorded_sum))
    if unpriced:
        problems.append("no price for " + ", ".join(sorted(unpriced)))
    problems += cloud_problems
    falling = share_falling(rows)
    if falling:
        problems.append(falling)
    # A machine's swarm ledger unread is raised only when it was unread for the oldest counted day too.
    swarm_gaps = set(old.get(days[0], {}).get("local_share", {}).get("missing", [])) - {"mac"}
    unread_swarm = [m for m in swarm_missing if m.split(" ")[0] in swarm_gaps]
    if unread_swarm:
        problems.append("could not read the local model's ledger on " + ", ".join(unread_swarm))
    if not latest["limit_week"]:
        problems.append("could not read the plan's weekly limit from Claude Code")
    # Routine turns run on Claude whenever the PC's local model does not answer, which is usage it was there
    # to save. That is raised while it is still not answering, when switching the PC back on saves the turns
    # still to come, and the day's count of missed turns rides along with it. A spell that has already ended
    # is in the day's spending, where the share figures carry it, and no run can recover it.
    down = local_model_down()
    if down:
        since, running = down
        problems.append("the local model has not answered since %s, so %d routine turns have run on Claude; "
                        "%d did on the counted day" % (
                            since, running, latest.get("local_first", {}).get("unavailable", 0)))
    unmarked = sorted((where for where, f in folders.items()
                       if not f["marked"] and f["usd"] >= UNMARKED_USD and len(f["on"]) > 1),
                      key=lambda where: -folders[where]["usd"])
    if unmarked:
        problems.append("$%.2f of routine usage names no routine; mark its prompt with [SCHEDULED TASK <id>]: %s" % (
            sum(folders[where]["usd"] for where in unmarked), ", ".join(unmarked[:3])))
    if latest["unowned"]:
        problems.append("routines no system names: " + ", ".join(latest["unowned"]))
    stray = latest.get("stray") or {}
    if sum(stray.values()) >= STRAY_USD:
        problems.append("$%.2f under routine ids nothing schedules, so either a test turn borrowed a "
                        "routine's marker or a routine has lost its schedule: %s" % (
                            sum(stray.values()), ", ".join(sorted(stray))))
    # A routine still pinned to a model prices.json marks as replaced spends more for the same work.
    # Graded on each routine's newest session, and only one started after the move in superseded_at,
    # so a routine already moved, or one that has not run since the move, is not called behind.
    table = json.load(open(PRICES))
    newer, moved = table.get("superseded", {}), table.get("superseded_at", {})
    newest = {}
    for s in sessions:
        if s["who"] == "routine" and s["start"] and s["start"] > newest.get(s["routine"], {}).get("start", ""):
            newest[s["routine"]] = s
    behind = sorted("%s (%s)" % (r, m) for r, s in newest.items() if (s["start"] or "") >= days[-1]
                    for m in s.get("models", []) if m in newer and (s["start"] or "") >= moved.get(m, ""))
    if behind:
        problems.append("routines on a replaced model, move them to its successor in superseded: " + ", ".join(behind))
    share = "%.0f%%" % (100 * latest["share"]) if latest["share"] is not None else "unknown"
    said = "%s: routines spent $%.2f of $%.2f (%s)" % (days[-1], latest["routines_total"], latest["total"], share)
    ls = latest.get("local_share") or {}
    if ls.get("handed"):
        said += ", the local model finished %d of %d pieces handed to it" % (ls["local"], ls["handed"])
    if latest["limit_week"]:
        said += ", %.0f%% of the weekly limit" % latest["limit_week"]["routines"]
    print("ROUTINE-STATUS: %s" % ("attention %s; %s" % (said, "; ".join(problems)) if problems else "ok " + said))


def add_local_first(lines):
    """Each day's local-first turns: how many the local model did, handed to Claude, or missed, and why."""
    try:
        rows = [json.loads(raw) for raw in open(LOCAL_FIRST) if raw.strip()]
    except (OSError, ValueError):
        return
    for row in rows:
        line = lines.get(local_day(row.get("at") or "1970-01-01T00:00:00Z"))
        if not line or row.get("outcome") not in line["local_first"]:
            continue
        line["local_first"][row["outcome"]] += 1
        r = line["routines"].setdefault(row.get("routine") or "unknown", {
            "usd": 0.0, "sessions": 0, "repair_usd": 0.0, "failed_usd": 0.0, "system": None})
        r[row["outcome"]] = r.get(row["outcome"], 0) + 1
        if row["outcome"] == "handed_over":
            why = re.sub(r":.*", "", row.get("why") or "")
            line["local_first"]["why"][why] = line["local_first"]["why"].get(why, 0) + 1


def add_local_share(lines):
    """Each day's hand-overs to the Local Model Swarm on all four machines: pieces handed over, pieces the local
    model finished, its share, per machine, and the machines that could not be read."""
    seen, missing = {}, []
    for machine, command in SWARM.items():
        try:
            if command is None:
                text = "".join(open(os.path.join(HOME, "Locust", name)).read()
                               for name in ("asks.jsonl", "history.jsonl")
                               if os.path.exists(os.path.join(HOME, "Locust", name)))
            else:
                done = subprocess.run(command, capture_output=True, text=True, timeout=60)
                if done.returncode != 0:
                    raise RuntimeError((done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[-1])
                text = done.stdout
        except Exception as error:  # noqa: BLE001  the other machines still count
            missing.append("%s (%s)" % (machine, str(error)[:120]))
            continue
        for raw in text.splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict) or not row.get("run") or not isinstance(row.get("tasks"), int):
                continue
            # A run is written once on finishing, so the same run id read twice is one hand-over.
            seen[(machine, row["run"])] = (str(row.get("at") or "")[:10], row["tasks"], int(row.get("through") or 0))
    for line in lines.values():
        line["local_share"] = {"handed": 0, "local": 0, "share": None, "machines": {},
                               "missing": [m.split(" ")[0] for m in missing]}
    for (machine, _), (day, tasks, through) in seen.items():
        line = lines.get(day)
        if not line:
            continue
        ls = line["local_share"]
        ls["handed"] += tasks
        ls["local"] += through
        m = ls["machines"].setdefault(machine, {"handed": 0, "local": 0})
        m["handed"] += tasks
        m["local"] += through
    for line in lines.values():
        ls = line["local_share"]
        ls["share"] = round(ls["local"] / ls["handed"], 4) if ls["handed"] else None
    return missing


def share_falling(rows):
    """A sentence when the newest day's local share sits SHARE_DROP under the mean of the seven days before it."""
    days = [r for r in rows if (r.get("local_share") or {}).get("share") is not None]
    if len(days) < 2:
        return None
    newest, before = days[-1], days[-8:-1]
    mean = sum(r["local_share"]["share"] for r in before) / len(before)
    ls = newest["local_share"]
    if ls["handed"] >= SHARE_MIN_HANDED and ls["share"] < mean - SHARE_DROP:
        return "the local model finished %.0f%% of the %d pieces handed to it on %s, down from %.0f%% the week " \
               "before, so Claude took back work the PC was meant to do" % (
                   100 * ls["share"], ls["handed"], newest["day"], 100 * mean)
    return None


def local_model_down():
    """(when the local model stopped answering, how many routine turns have run on Claude since) while it is
    still not answering, or None. An outage takes every turn that tries, so it is the unbroken run of lines
    the local model did not answer at the end of the local-first ledger, and it is a reading of the model now
    only while a routine turn has tried inside LOCAL_STALE_HOURS."""
    from zoneinfo import ZoneInfo
    try:
        rows = [json.loads(raw) for raw in open(LOCAL_FIRST) if raw.strip()]
    except (OSError, ValueError):
        return None
    rows = [r for r in rows if isinstance(r, dict) and r.get("at") and r.get("outcome")]
    if not rows or rows[-1]["outcome"] != "unavailable":
        return None
    when = []
    for row in reversed(rows):
        if row["outcome"] != "unavailable":
            break
        try:
            when.append(datetime.datetime.fromisoformat(str(row["at"]).replace("Z", "+00:00")))
        except ValueError:
            return None
    if (datetime.datetime.now(datetime.timezone.utc) - when[0]).total_seconds() > LOCAL_STALE_HOURS * 3600:
        return None
    since = when[-1].astimezone(ZoneInfo(ZONE)).strftime("%b %d %I:%M %p").replace(" 0", " ")
    return since, len(when)


def cloud_runs():
    """Every claude.ai task run filed so far, by run id."""
    runs = {}
    try:
        for raw in open(CLOUD):
            row = json.loads(raw)
            runs[row["run"]] = row
    except (OSError, ValueError, KeyError):
        pass
    return runs


def filings():
    """When the filing step ran, from its own record, and from the stamps the runs themselves carry for the
    passes that filed before that record was kept."""
    at = set()
    for path, field in ((CLOUD_FILED, "at"), (CLOUD, "filed_at")):
        try:
            handle = open(path)
        except OSError:
            continue
        with handle:
            for raw in handle:
                try:
                    at.add(datetime.datetime.fromisoformat(
                        str((json.loads(raw) or {}).get(field)).replace("Z", "+00:00")))
                except (ValueError, TypeError, AttributeError):
                    continue
    return sorted(a for a in at if a.tzinfo)


def file_cloud():
    """Store the claude.ai task runs Routine Watch read, sent as {"runs": [{"task", "run", "start", "status",
    "turns"}]} on stdin. A run filed again replaces its earlier line, so turns read later fill it in."""
    sent = json.load(sys.stdin).get("runs") or []
    runs = cloud_runs()
    now = datetime.datetime.now(datetime.timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    taken = 0
    for run in sent:
        if not isinstance(run, dict) or not run.get("run") or not run.get("task") or not run.get("start"):
            continue
        try:
            datetime.datetime.fromisoformat(str(run["start"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        turns = run.get("turns")
        turns = int(turns) if isinstance(turns, (int, float)) or str(turns).isdigit() else None
        kept = runs.get(run["run"], {})
        runs[run["run"]] = {"task": str(run["task"]), "run": str(run["run"]), "start": str(run["start"]),
                            "status": str(run.get("status") or kept.get("status") or ""),
                            "turns": turns if turns is not None else kept.get("turns"), "filed_at": stamp}
        taken += 1
    cut = (now - datetime.timedelta(days=KEEP)).isoformat()
    rows = sorted((r for r in runs.values() if r["start"].replace("Z", "+00:00") >= cut), key=lambda r: r["start"])
    os.makedirs(STATE, exist_ok=True)
    with open(CLOUD + ".tmp", "w") as handle:
        handle.write("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    os.replace(CLOUD + ".tmp", CLOUD)
    marks = []
    try:
        with open(CLOUD_FILED) as handle:
            for raw in handle:
                try:
                    mark = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(mark, dict) and str(mark.get("at") or "") >= cut:
                    marks.append(mark)
    except OSError:
        pass
    marks.append({"at": stamp, "runs": taken})
    with open(CLOUD_FILED + ".tmp", "w") as handle:
        handle.write("".join(json.dumps(m, sort_keys=True) + "\n" for m in marks))
    os.replace(CLOUD_FILED + ".tmp", CLOUD_FILED)
    print("filed %d cloud runs; %d kept" % (taken, len(rows)))


def watch_passes(since):
    """When Routine Watch, which files the claude.ai task runs, finished each pass since an epoch. A pass
    that wrote its ledger line twice counts once."""
    at = []
    try:
        for line in open(LEDGER, errors="replace"):
            fields = line.split("\t")
            if len(fields) < 3 or fields[1] != WATCH:
                continue
            try:
                stamp = datetime.datetime.fromisoformat(fields[0].replace("Z", "+00:00"))
            except ValueError:
                continue
            if stamp.timestamp() >= since:
                at.append(stamp)
    except OSError:
        pass
    gap = datetime.timedelta(minutes=CLOUD_PASS_GAP_MINUTES)
    passes = []
    for stamp in sorted(at):
        if not passes or stamp - passes[-1] >= gap:
            passes.append(stamp)
    return passes


def add_cloud(lines, sessions, owner):
    """Add each counted day's claude.ai task runs to its line, priced at a routine turn's cost on these
    machines, and return what keeps the cloud count from being whole."""
    from zoneinfo import ZoneInfo
    problems = []
    runs = cloud_runs()
    now = datetime.datetime.now(datetime.timezone.utc)
    # Routine Watch files these runs during its pass and writes its ledger line seconds later, so each pass
    # is judged on whether a filing of its own falls inside it, and never on whether the newest filing is
    # older than the newest ledger line, which is true of every healthy pass and of a broken step alike.
    # CLOUD_UNFILED_PASSES passes with no filing of their own is the filing step broken, because by then
    # it has had its chance. Routine Watch going silent altogether is the offbox watcher's to raise, so
    # that is not repeated here.
    when = filings()
    early = datetime.timedelta(hours=CLOUD_PASS_HOURS)
    late = datetime.timedelta(minutes=CLOUD_FILE_GRACE_MINUTES)
    unfiled = [at for at in watch_passes(now.timestamp() - CLOUD_STALE_HOURS * 3600)
               if not any(at - early <= f <= at + late for f in when)]
    if len(unfiled) >= CLOUD_UNFILED_PASSES:
        problems.append("%d Routine Watch passes since %s filed no claude.ai task runs, so what those tasks "
                        "spend is uncounted" % (len(unfiled), unfiled[0].astimezone(
                            ZoneInfo(ZONE)).strftime("%b %d %I:%M %p").replace(" 0", " ")))
    spent = sum(s["priced"] for s in sessions if s["who"] == "routine" and s.get("turns"))
    turns = sum(s["turns"] for s in sessions if s["who"] == "routine" and s.get("turns"))
    if not turns:
        return problems + ["no routine turns counted, so claude.ai task runs cannot be priced"]
    rate = spent / turns
    known = {}
    for run in runs.values():
        if run.get("turns"):
            known.setdefault(run["task"], []).append(run["turns"])
    unknown = set()
    for run in runs.values():
        line = lines.get(local_day(run["start"]))
        if not line:
            continue
        seen = sorted(known.get(run["task"], []))
        used = run.get("turns") or (seen[len(seen) // 2] if seen else None)
        if not used:
            unknown.add(run["task"])
            continue
        cost = used * rate
        line["total"] += cost
        line["routines_total"] += cost
        line["cloud_usd"] += cost
        line["cloud_runs"] += 1
        r = line["routines"].setdefault(run["task"], {
            "usd": 0.0, "sessions": 0, "repair_usd": 0.0, "failed_usd": 0.0, "cloud": True,
            "system": CLOUD_SYSTEMS.get(run["task"]) or owner.get(run["task"])})
        r["usd"] += cost
        r["sessions"] += 1
        if run.get("status") and run["status"] not in ("ok", "success", "succeeded", "completed"):
            r["failed_usd"] += cost
    if unknown:
        problems.append("claude.ai task runs with no turns read yet, left uncounted: " + ", ".join(sorted(unknown)))
    return problems


def week_share(rows):
    """Routines' share of the last 7 counted days together."""
    week = rows[-7:]
    total = sum(r["total"] for r in week)
    return round(sum(r["routines_total"] for r in week) / total, 4) if total else None


def limit_week(rows):
    """How much of the plan's weekly limit is used, and routines' part of it: the limit used times routines'
    share of the counted spending since the limit's week began. Usage on claude.ai outside these machines and
    cloud tasks counts against the limit but not in the spending, so routines' part reads a little high."""
    from zoneinfo import ZoneInfo
    claude = shutil.which("claude") or HOME + "/.local/bin/claude"
    try:
        out = subprocess.run([claude] + METER, capture_output=True, text=True, timeout=180, cwd=STATE).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    window = None
    for raw in out.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "rate_limit_event":
            found = ((event.get("rate_limit_info") or {}).get("unifiedWindows") or {}).get("seven_day") or {}
            if isinstance(found.get("utilization"), (int, float)) and found.get("resetsAt"):
                window = found
    if not window:
        return None
    zone = ZoneInfo(ZONE)
    # Counted days are whole days, so the week starts on the day nearest its real start, held back to the
    # newest counted day. Only finished days are counted, so a week that began after midday on the newest of
    # them rounds forward to a day no run has counted yet, and every counted day falls outside the week: the
    # limit was read and would then be dropped for the whole of that week, reported as a limit that could not
    # be read. Routines' share moves little day to day, so taking it from the newest counted day holds.
    since = datetime.datetime.fromtimestamp(window["resetsAt"] - 7 * 86400 + 43200, zone).date().isoformat()
    if rows:
        since = min(since, rows[-1]["day"])
    week = [r for r in rows if r["day"] >= since]
    total = sum(r["total"] for r in week)
    if not total:
        return None
    share = sum(r["routines_total"] for r in week) / total
    return {"used": round(100 * window["utilization"], 1), "routines": round(100 * window["utilization"] * share, 1),
            "share": round(share, 4), "since": since,
            "resets": datetime.datetime.fromtimestamp(window["resetsAt"], zone).isoformat(timespec="minutes")}


# What the Systems Index keeps in usage/latest, as `meter` prints it.
PAGE_FIELDS = ("day", "total", "routines_total", "share", "counted_at", "metered_at", "limit_week",
               "local_share")


def meter():
    """Read the plan's weekly limit again against the days already counted, so the Systems Index can show it
    fresher than the daily count. latest.json keeps the new figure; the page's fields are printed as JSON,
    with `error` set when the limit could not be read and the last figure kept."""
    from zoneinfo import ZoneInfo
    try:
        latest = json.load(open(LATEST))
        rows = [json.loads(raw) for raw in open(DAILY) if raw.strip()]
    except (OSError, ValueError) as e:
        print(json.dumps({"error": "no count to meter against: %s" % e}))
        return 1
    window = limit_week(rows)
    if window:
        latest["limit_week"] = window
        latest["metered_at"] = datetime.datetime.now(ZoneInfo(ZONE)).isoformat(timespec="minutes")
        with open(LATEST + ".tmp", "w") as handle:
            json.dump(latest, handle, sort_keys=True)
        os.replace(LATEST + ".tmp", LATEST)
    out = {k: latest.get(k) for k in PAGE_FIELDS}
    if not window:
        out["error"] = "could not read the plan's weekly limit from Claude Code"
    print(json.dumps(out, sort_keys=True))
    return 0 if window else 1


PRICES_TEXT = ""

if __name__ == "__main__":
    if sys.argv[1:2] == ["cloud"]:
        file_cloud()
    elif sys.argv[1:2] == ["meter"]:
        sys.exit(meter())
    elif sys.argv[1:2] == ["scan"]:
        machine = {"darwin": "mac", "win32": "pc"}.get(sys.platform, "pi")
        json.dump(scan(float(sys.argv[2]), machine), sys.stdout)
    else:
        count()
