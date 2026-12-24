"""Which routines run on this Pi, and what the run ledger and the run logs recorded for each of them."""
import collections
import datetime
import glob
import os
import re
import sys
import time

from RoutineReviewStateService import DAY, HOME, LOGS, PRIVATE, sh, text_of

# routine_ledger.py is installed beside the other shared scripts.
sys.path.insert(0, HOME + "/bin")

# What a run learned that a later run needs, one sentence a line, and stop-list proposals (design-upkeep).
LESSON = re.compile(r"^(LESSON|STOP-LINE):[ \t]*([^\s<].*)$", re.M)
# How a run script names a step it runs a Claude turn for: `step "<label>" <id> ...`. The usage count names
# such a turn by its step id, so its usage is counted under the routine the run ledger knows.
STEP = re.compile(r'^\s*step\s+"[^"]*"\s+([A-Za-z0-9_.-]+)\s', re.M)
STAMPED = re.compile(r"(.+)-(\d{8}T\d{6}Z)\.log$")
# How far a ledger row's start may sit from the stamp in a log's name and still be the same run. A run script
# stamps its log from the same clock routine-run.py writes the row from, seconds apart at most, and no routine
# here fires twice inside this window, so the nearest row within it is that run's.
LEDGER_SLACK = 90
SYSTEM_TIMERS = {"apt-daily", "apt-daily-upgrade", "dpkg-db-backup", "e2scrub_all", "fstrim",
                 "logrotate", "man-db", "systemd-tmpfiles-clean"}


def ledger():
    """The shared routine_ledger module, or None when it is missing or broken, so the facts still get collected."""
    try:
        import routine_ledger
    except Exception:  # noqa: BLE001  a broken install reads the same as a missing one
        return None
    return routine_ledger


def cron():
    """(schedule, command, routine) for every crontab line: the shared parser's, or this file's own without it."""
    lib = ledger()
    if lib:
        try:
            return [(fields, command, lib.name_of(command)) for fields, command in lib.cron_lines()]
        except Exception:  # noqa: BLE001  fall back to the parser below
            pass
    out = []
    for line in sh("crontab -l").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and not re.match(r"^\w+=", line):
            command = " ".join(line.split()[5:])
            out.append((" ".join(line.split()[:5]), command, own_name_of(command)))
    return out


def units():
    """(unit file, ExecStart command, routine) for every routine a systemd unit starts through routine-run.py.
    A timer job is wrapped like a crontab line, so the run ledger counts its runs and a verdict can judge it."""
    out = []
    for path in sorted(glob.glob("/etc/systemd/system/*.service")):
        try:
            with open(path, encoding="utf-8", errors="replace") as unit:
                text = unit.read()
        except OSError:  # a unit this user cannot read never costs the others their verdicts
            continue
        for command in re.findall(r"^\s*ExecStart\s*=\s*(.+)$", text, re.M):
            command = command.strip()
            name = re.search(r"routine-run\.py\s+([\w.-]+)\s+--(?:\s|$)", command)
            if name:
                out.append((path, command, name.group(1)))
    return out


def own_name_of(command):
    """The routine a cron command is: its routine-run.py id, its lock's name, or its script's."""
    run = re.search(r"routine-run\.py\s+([\w.-]+)\s+--(?:\s|$)", command)
    if run:
        return run.group(1)
    lock = re.search(r"routine-logs/([\w-]+)\.lock", command)
    for folder, script in re.findall(r"([\w.-]+)/([\w.-]+)\.(?:sh|py)\b", command):
        if script == "with-credential":
            continue
        # A script kept in its routine's own folder has a name that only means
        # something next to the folder's.
        name = re.sub(r"-(run|tick)$", "", script)
        return name if folder == "bin" or name.replace("_", "-") == folder else folder + " " + name
    return lock.group(1) if lock else command[:40]


def timers():
    out = []
    listed = ""
    for wait in (0, 15, 30):
        # A busy minute can make systemd miss its 25 second answer.
        time.sleep(wait)
        listed = sh("systemctl list-unit-files --type=timer --state=enabled --no-legend --plain")
        if listed:
            break
    for unit in listed.splitlines():
        name = unit.split()[0].removesuffix(".timer")
        if name in SYSTEM_TIMERS:
            continue
        shown = dict(line.split("=", 1) for line in sh(
            "systemctl show %s.service -p Description,Result,ExecMainStatus,ExecMainStartTimestamp,ExecMainExitTimestamp"
            % name).splitlines() if "=" in line)
        when = sh("systemctl cat %s.timer | grep -E '^On' | tr '\\n' ' '" % name)
        out.append((name, when, shown))
    return out


def ledger_rows_by_routine():
    """Every run the ledger still holds, by routine. It is trimmed to 8 days, so that is the reach; empty when
    it cannot be read, so the facts still get collected."""
    lib = ledger()
    if not lib:
        return {}
    found = collections.defaultdict(list)
    try:
        for row in lib.read():
            found[row["id"]].append(row)
    except Exception:  # noqa: BLE001  an unreadable ledger reads the same as a missing one
        return {}
    return found


def ledger_said(rows, start):
    """What the run ledger recorded for the run that started at start, or None when it holds no such run."""
    near = [row for row in rows if abs(row["start"] - start) <= LEDGER_SLACK]
    if not near:
        return None
    row = min(near, key=lambda r: abs(r["start"] - start))
    said = "no status line in the turn log; the run ledger recorded %s" % row["outcome"]
    reason = " ".join(row.get("reason", "").split())
    return ("%s: %s" % (said, reason))[:200] if reason else said[:200]


def runs(every=False):
    """Every stamped run log of the last day (every one kept, with every): start, minutes, last status line. Also
    each LESSON: and STOP-LINE: line in them. A run script that prints its status line to its own stdout rather
    than into the turn log leaves that log without one (loop-builder and systems-drawings-check do, and a quiet
    error-monitor tick exits before there is a turn at all), so the outcome it actually delivered is read from
    the run ledger instead of being reported as a missing status line."""
    found, lessons = collections.defaultdict(list), []
    recorded = ledger_rows_by_routine()
    for path in glob.glob(LOGS + "/*.log"):
        match = STAMPED.match(os.path.basename(path))
        if not match or os.path.islink(path) or (not every and time.time() - os.path.getmtime(path) > DAY):
            continue
        start = datetime.datetime.strptime(match.group(2), "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
        text = open(path, errors="ignore").read()
        said = re.findall(r"^(?:ROUTINE|REPAIR)-STATUS:.*", text, re.M)
        minutes = max(0, (os.path.getmtime(path) - start.timestamp()) / 60)
        # The run wrapper's and the watchdog's logs belong to the routine they ran or watched.
        name = re.sub(r"-(run|watchdog)$", "", match.group(1))
        # `line` below is the lesson comprehension's own; this one is named apart from it.
        last_said = said[-1][:200] if said else (
            ledger_said(recorded.get(name, []), start.timestamp()) or "no status line")
        found[name].append((start, minutes, last_said, path))
        lessons += [(start, name, ("stop-list proposal: " if kind == "STOP-LINE" else "") + " ".join(line.split()))
                    for kind, line in LESSON.findall(text) if name not in PRIVATE]
    return found, lessons


def steps(cron_found):
    """The routine the run ledger knows for each step a run script names, by step id."""
    found = {}
    for fields, command, name in cron_found:
        for path in re.findall(r"(/home/sunday/bin/\S+\.sh)", command):
            found.update({step: name for step in STEP.findall(text_of(path))})
    return found


def periods(cron_found):
    """Seconds between a routine's scheduled runs, by routine, where the ledger can work it out."""
    found, lib = {}, ledger()
    for fields, command, name in cron_found:
        try:
            found[name] = lib.period_seconds(fields)
        except Exception:  # noqa: BLE001  no ledger or an odd schedule: callers fall back to a fixed limit
            pass
    return found


def ledger_counts(cron_found):
    """Each wrapped routine's outcomes over the last day from the run ledger, or None if it can't count the whole
    day. Log files can't stand in: a routine whose ok runs leave no log would look failed and get a good fix undone."""
    lib = ledger()
    rows = lib.read(0.0)
    # The ledger starts at the crontab cutover. A day it only partly covers is not counted.
    if not rows or min(r["start"] for r in rows) > time.time() - DAY:
        return None
    # Only a wrapped line puts every run, ok ones too, in the ledger. A bare routine's rows are its failures alone.
    counted = {name: collections.Counter() for fields, command, name in cron_found if lib.wrapped(command)}
    # A timer job goes through routine-run.py too, so the ledger holds every run of it.
    counted.update({name: collections.Counter() for path, command, name in units() if name not in counted})
    for r in rows:
        if r["start"] >= time.time() - DAY and r["id"] in counted:
            counted[r["id"]][r["outcome"]] += 1
    return counted


def counted():
    """Print every routine the run ledger counts every run of: wrapped crontab lines and units using routine-run.py.
    run.sh files a change only when it names one, since no verdict can judge any other. Fails when it cannot tell."""
    lib = ledger()
    if not lib:
        sys.exit("routine_ledger.py is not installed")
    names = sorted({name for fields, command, name in cron() if lib.wrapped(command)}
                   | {name for path, command, name in units()})
    if not names:
        sys.exit("no crontab line and no systemd unit runs a wrapped routine")
    print("\n".join(names))
