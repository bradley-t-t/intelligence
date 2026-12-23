#!/usr/bin/env python3
"""Collects what the nightly routine review reads, and files its recap.

    routine_review.py collect <out.md>    gather a day of every routine here, writing nothing
    routine_review.py collect <out.md> --write   the same, and file the night's verdicts and state
    routine_review.py file-cloud          keep the cloud half's newest run, read as JSON from stdin
    routine_review.py cloud <out.md>      add the cloud half's newest run to the facts
    routine_review.py counted             print each routine the run ledger counts, one a line
    routine_review.py unrefiled           print the unjudgeable changes the turn did not file again, if any
    routine_review.py restated            print what the items the turn can clear itself still raise after it
    routine_review.py guard-take <dir>    copy the run ledger, ticket history and ticket records before the turn
    routine_review.py guard-check <dir>   after the turn, put back what it changed; prints one line when it did

collect gathers facts and, with --write, files what the night's run owes the next one: the verdicts
judge() reached, tonight's row in routine-history.jsonl, open-ages.json and lessons-waiting.json.
Without --write it touches none of those, so a run started by hand to read the facts cannot throw a
verdict away. Only routine-review-run.sh passes --write. No step here holds a key: the recap stays
on this Pi, in the run log and in history.md, which tomorrow's run reads. Nothing carries it to the
cloud half.
"""
import collections
import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
# routine_ledger.py is installed beside the other shared scripts.
sys.path.insert(0, HOME + "/bin")
LOGS = HOME + "/routine-logs"
# The review's own clone, which routine-review-run.sh keeps at origin/main. A checkout other sessions
# share can be mid-reclone or on another branch at the moment the facts are collected.
REPO = os.environ.get("ROUTINE_REVIEW_REPO", HOME + "/routine-review/intelligence")
ROUTINES = HOME + "/routine-review/routines.json"
HISTORY = HOME + "/routine-review/routine-history.jsonl"
CHANGES = HOME + "/routine-review/changes.jsonl"
REJECTED = HOME + "/routine-review/changes-rejected.log"
# How run.sh marks a CHANGES line it refused because no verdict could judge it.
UNJUDGED = "(no verdict can judge it) "
# Nights a change waits for its routine to run before it is printed as never judged.
JUDGED_FOR = 7
OPEN = HOME + "/routine-review/open.md"
CLOUD = HOME + "/routine-review/cloud.json"
# How the cloud half's recap says claude.ai refused its edits to scheduled tasks.
REFUSED = re.compile(r"none of my (fixes|changes|edits) went through|blocks any change|"
                     r"(fixes|changes|edits) (did not|didn't|could not|couldn't) go through|"
                     r"(refused|blocked) (my|the|its) (fixes|changes|edits)|approve it in a live conversation", re.I)
# How the cloud half's recap leaves a line for a live session: "Needs a live session: <what>", or the same
# for the owner. Each runs to the next such marker or the end of the recap.
LIVE_MARK = r"\bneeds? (?:a live (?:session|conversation)|the owner|you)\s*[:\u2014-]\s*"
LIVE = re.compile(LIVE_MARK + r"(.+?)(?=\s*" + LIVE_MARK + r"|\Z)", re.I | re.S)
# The most live-session lines raised from one recap, so a long recap cannot flood the status line.
LIVE_SHOWN = 5
# The most of a recap file-cloud keeps. A recap this long was cut here, and the slice leaves no marker,
# so the length itself is what raises it. Routine Watch sends the run's whole last message, which runs to
# about 15,000 characters, so the cap sits above that and a whole message is kept whole.
RECAP_KEPT = 16000
# How a recap says it was cut on its way to the Pi: the run log Routine Watch reads ends a long message
# with a bracketed marker saying the text was cut, naming what cut it or not - "[log cut short]",
# "[cut by the log]" as night 2026-12-14's did, "[message cut off by the harness]", "[truncated]" - or
# with a count of what it dropped, "… [+437 chars]" as night 2026-12-10's did.
# A line left for a live session past the cut can't be read, so the cut is raised.
CUT = re.compile(r"[\[(](?:log |message |text |recap )?"
                 r"(?:cut(?:\s+(?:short|off))?|truncated)"
                 r"(?:\s+(?:by|in|at)(?:\s+the)?\s+\w+)?[\])]"
                 r"|[\[(](?:\+\s*[\d,]+\s*(?:more\s+)?(?:chars?|characters?)"
                 r"|[\d,]+\s*(?:more\s+)?(?:chars?|characters?)\s+(?:more|cut|truncated|omitted))[\])]",
                 re.I)
AGES = HOME + "/routine-review/open-ages.json"
# LESSON: and STOP-LINE: lines not yet on main. Each stays listed until it lands or the review
# drops it (LESSON-DROPPED: <key> <why>, which run.sh files in DROPPED).
WAITING = HOME + "/routine-review/lessons-waiting.json"
DROPPED = HOME + "/routine-review/lessons-dropped.jsonl"
# Nights a lesson may wait before the run's status line raises it.
LESSON_NIGHTS = 3
LESSON_SHOWN = 30
# The Raise tonight sections the review can clear in the very run they are raised in: it drops a lesson with
# LESSON-DROPPED, lands one in its file, makes one a rule, and rewrites open.md. The facts are collected before
# the turn, so run.sh reads each of these again afterwards (restated) and puts what is left in their place.
# Each label is also the section's heading in the facts, so the two cannot drift apart.
WAITING_RAISE = "lessons waiting %d nights or more" % LESSON_NIGHTS
TWICE_RAISE = "lessons seen twice and still not a rule"
OPEN_RAISE = "open 7 nights or more"
RESTATED_RAISES = (WAITING_RAISE, TWICE_RAISE, OPEN_RAISE)
# Nights a line may sit in open.md before the run's status line raises it.
OPEN_NIGHTS = 7
# A lesson a run says it has seen again: in its words, by evidence from two dated runs joined with a semicolon,
# or by a count of two or more tickets, pull requests or times in its brackets. Seen twice, it should be a rule
# or a check and leave its file, so the review raises it until it does.
#
# The number of tickets a line cites is not one of these. A lesson from a single incident names that incident's
# pull request, the pull request that fixed it and the ticket it was reported under, so citing two or more is
# how a well-evidenced lesson reads on its first night, not a second sighting (2026-12-17: the ship lesson
# landed hours earlier in intelligence#3398 cites sunday#367 and sunday#368 for one incident and was raised as
# seen twice in the same run that wrote it; of the ten lines the count alone had flagged since 2026-12-01, six
# were one incident each). A real second sighting is counted instead, by the runs that report it: a lesson
# reported in two runs is raised while it waits for its file, and REPEATS holds the ones reported again after
# it reached main.
SEEN_TWICE = re.compile(r"\bseen (twice|again|in (two|a second) runs?)\b|\bthe second time\b|\bdue to become a rule\b|"
                        r"\d{4}-\d{2}-\d{2}[^;()]*;[^()]*\d{4}-\d{2}-\d{2}|"
                        r"\([^()]*\b([2-9]|\d{2,}|two|three|four|five|six|seven|eight|nine|ten|several)\s+"
                        r"(tickets|issues|pull requests|PRs|times)\b[^()]*\)", re.I)
# Where a kept lesson or stop line ends up, in each repository's main and on the Pi.
LESSON_HOMES = re.compile(r"(lessons\.md|\.prompt\.md|StopList\.md)$")
SUNDAY = os.environ.get("ROUTINE_REVIEW_SUNDAY_REPO", HOME + "/routine-review/sunday")
# A date in brackets, like a (since 2026-12-02) tag, is not part of what a line of open.md says.
# The titles of this script's facts sections, which a quoted recap must not be able to pass for.
FACTS_TITLES = re.compile(r"verdicts? on earlier changes|verdict:|repeats|lessons reported|open\.md|raise tonight|"
                          r"release system|runs of the last|status files|crontab|timers|cloud half|unread tonight", re.I)
DATE_TAG = re.compile(r"\s*\([^)]*\d{4}-\d{2}-\d{2}[^)]*\)")
NIGHTS = 60
# Every reading tonight's facts could not make. It goes in the facts under "Unread tonight", and the run
# script raises it in the run's status line, so a count that reads as unknown is told every night it does.
UNREAD = []
DAY = 86400
# What a run learned that a later run needs, one sentence a line, and stop-list proposals (design-upkeep).
LESSON = re.compile(r"^(LESSON|STOP-LINE):[ \t]*([^\s<].*)$", re.M)
# The counts a change record may name, each kept per routine per night in routine-history.jsonl.
COUNTS = ("failures", "attention", "missing", "tickets_opened", "runs", "usage")
# Each routine's Claude usage on the newest day Routine Usage counted, in cents (usage-count.py).
USAGE_DAILY = HOME + "/routine-usage/usage-daily.jsonl"
# One line a run of the local model's workers, kept by locust.py: questions about long text, and lists of edits.
LOCUST_RUNS = [HOME + "/Locust/asks.jsonl", HOME + "/Locust/history.jsonl"]
# The counts only the run ledger can give.
RUN_COUNTS = ["runs", "failures", "attention", "missing"]
# Each routine's results: how much of its goal was due and met over the day (routine_result.py beside this
# file). A trim, a change that should lower a routine's usage or runs, holds only while every night after it
# shows met equal to due, and a routine with no results count cannot have a trim held at all.
RESULTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routine_result.py")
TRIMS = (("usage", "down"), ("runs", "down"))
# How a run script names a step it runs a Claude turn for: `step "<label>" <id> ...`. The usage count names
# such a turn by its step id, so its usage is counted under the routine the run ledger knows.
STEP = re.compile(r'^\s*step\s+"[^"]*"\s+([A-Za-z0-9_.-]+)\s', re.M)
STAMPED = re.compile(r"(.+)-(\d{8}T\d{6}Z)\.log$")
# How far a ledger row's start may sit from the stamp in a log's name and still be the same run. A run script
# stamps its log from the same clock routine-run.py writes the row from, seconds apart at most, and no routine
# here fires twice inside this window, so the nearest row within it is that run's.
LEDGER_SLACK = 90
# The owner's private routines: checked here, never named off this machine.
PRIVATE = {"privacy-sweep"}
SYSTEM_TIMERS = {"apt-daily", "apt-daily-upgrade", "dpkg-db-backup", "e2scrub_all", "fstrim",
                 "logrotate", "man-db", "systemd-tmpfiles-clean"}


def sh(command, timeout=60):
    try:
        done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        return done.stdout.strip()
    except subprocess.TimeoutExpired:
        return ""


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


def one_line(value, cap):
    """Any value as one short line of plain text: no line breaks, no heading or fence characters."""
    return " ".join(str(value).replace("#", " ").replace("`", "'").split())[:cap]


def text_of(path):
    """A file's text with bad bytes replaced, or "" when it can't be read."""
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def records(path):
    """The JSON objects in a one-object-a-line file. A line that isn't one is skipped; the rest still count."""
    out = []
    for line in text_of(path).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


# Every write to the review's own state goes through write_lines and the one json.dump in collect,
# so this is the one switch that decides whether a run keeps what it worked out or leaves the
# files as it found them. Every subcommand but a read-only collect writes.
WRITING = True


def write_lines(path, lines):
    """Replace a file by rename, so a crash never leaves it half written. A read-only collect skips
    it and says which file it left, because a skipped write is a fact about the run."""
    if not WRITING:
        print("read-only: left %s as it is" % path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as handle:
        handle.writelines(lines)
    os.replace(path + ".tmp", path)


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


def lesson_key(name, line):
    return hashlib.sha1(("%s\t%s" % (name, " ".join(line.lower().split()))).encode()).hexdigest()[:8]


def lesson_words(text):
    return set(w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 4)


def lesson_homes():
    """The text of every lessons file, prompt and stop list on main of this repository and Sunday's, and every
    lessons.md kept on the Pi. A source that cannot be read goes in Unread tonight."""
    texts = []
    for repo in (REPO, SUNDAY):
        sh("git -C %s fetch -q origin" % repo, 120)
        names = [n for n in sh("git -C %s ls-tree -r --name-only origin/main" % repo).splitlines() if LESSON_HOMES.search(n)]
        if not names:
            UNREAD.append("lessons waiting: no lessons file could be read from main of %s" % repo)
        texts += [sh("git -C %s show 'origin/main:%s'" % (repo, n)) for n in names]
    texts += [text_of(path) for path in glob.glob(HOME + "/*/lessons.md")]
    return texts


def lesson_landed(line, homes):
    """Whether a lesson's words are in one of its homes. A stop line's kind must appear whole; a lesson must share
    half its long words, and at least four, with one line of a home, since the review may reword it."""
    if line.startswith("stop-list proposal: "):
        kind = line[len("stop-list proposal: "):].strip().lower()
        return bool(kind) and any(kind in text.lower() for text in homes)
    mine = lesson_words(line)
    need = max(4, (len(mine) + 1) // 2)
    return any(len(mine & lesson_words(row)) >= need for text in homes for row in text.splitlines())


def waiting_late(waiting):
    """The waiting lessons that have waited LESSON_NIGHTS nights or more, oldest first, as (nights, key, entry).
    Whatever is given has already had the dropped and the landed taken out of it."""
    late = []
    for key, entry in sorted(waiting.items(), key=lambda kv: (kv[1]["first"], kv[1]["seen"])):
        nights = (datetime.date.today() - datetime.date.fromisoformat(entry["first"])).days
        if nights >= LESSON_NIGHTS:
            late.append((nights, key, entry))
    return late


def waiting_raise(late):
    """The one line lessons waiting too long are raised in, and "" when none are. collect writes it into the
    facts and restated says it again after the turn, so both are worded here once."""
    if not late:
        return ""
    nights, key, entry = late[0]
    return "- %d lessons have waited %d nights or more to reach their file; the oldest, %d nights: %s %s: %s" % (
        len(late), LESSON_NIGHTS, nights, key, entry["routine"], entry["line"][:80])


def lessons_reported(put, lessons):
    """Every LESSON: and STOP-LINE: line not yet in its file, from the first night it was seen. The same line from one
    routine is one entry with a count. It leaves the list once its words are on main or the review drops it."""
    try:
        state = json.loads(text_of(WAITING) or "null")
    except ValueError:
        state = None
    if not isinstance(state, dict) or not isinstance(state.get("waiting"), dict):
        # The first night, or a lost file: every run log still kept is read, so no lesson in one is missed.
        UNREAD.append("lessons waiting: %s, so every kept run log was read again" % (
            "the list was unreadable" if os.path.exists(WAITING) else "no list yet"))
        state, lessons = {"waiting": {}, "done": {}}, runs(every=True)[1] + lessons
    waiting, done = state["waiting"], state.get("done") if isinstance(state.get("done"), dict) else {}
    repeats = state.get("repeats") if isinstance(state.get("repeats"), dict) else {}
    tonight = datetime.date.today().isoformat()
    for start, name, line in sorted(lessons):
        key = lesson_key(name, line)
        if key in done:
            # A lesson a later run reported again after it reached main is one the file did not stop, so it is
            # the second sighting lessons_seen_twice raises until the line becomes a rule or a check. A lesson
            # the review dropped stays dropped: dropping it was the judgement that no rule could hold it.
            if done[key].get("how") == "landed" and start.isoformat() > done[key].get("night", ""):
                again = repeats.setdefault(key, {"line": line[:400], "count": 1, "seen": done[key].get("night", "")})
                if start.isoformat() > again["seen"]:
                    again["count"], again["seen"] = again["count"] + 1, start.isoformat()
            continue
        entry = waiting.setdefault(key, {"routine": name, "line": line[:400], "first": tonight, "count": 0, "seen": ""})
        if start.isoformat() > entry["seen"]:
            entry["count"], entry["seen"] = entry["count"] + 1, start.isoformat()
    dropped = {row.get("key"): row for row in records(DROPPED)}
    homes = lesson_homes() if waiting else []
    landed, gone = [], []
    for key, entry in list(waiting.items()):
        if key in dropped:
            gone.append("%s %s: %s (why: %s)" % (key, entry["routine"], entry["line"][:80], one_line(dropped[key].get("why"), 120)))
            done[key] = {"night": tonight, "how": "dropped"}
        elif lesson_landed(entry["line"], homes):
            landed.append("%s %s: %s" % (key, entry["routine"], entry["line"][:80]))
            done[key] = {"night": tonight, "how": "landed"}
        else:
            continue
        del waiting[key]
    # Done keys only stop a line coming back; the newest 500 are plenty for that. Repeats are read by
    # lessons_seen_twice, which only needs the ones still in a lessons file, so the newest 200 are plenty.
    state["done"] = dict(sorted(done.items(), key=lambda kv: kv[1].get("night", ""))[-500:])
    state["repeats"] = dict(sorted(repeats.items(), key=lambda kv: kv[1].get("seen", ""))[-200:])
    write_lines(WAITING, [json.dumps(state, sort_keys=True) + "\n"])
    rows = sorted(waiting.items(), key=lambda kv: (kv[1]["first"], kv[1]["seen"]))
    put("\n## Lessons reported and waiting for their file: %d, %d reached main and %d dropped tonight\n" % (
        len(rows), len(landed), len(gone)))
    put("Each line stays here every night until its words are in its file on main, or you drop it with "
        "`LESSON-DROPPED: <key> <why>` on a line of its own in the recap.\n")
    late = waiting_late(waiting)
    for key, entry in rows[:LESSON_SHOWN]:
        nights = (datetime.date.today() - datetime.date.fromisoformat(entry["first"])).days
        put("- %s, %d nights, %s: %s%s" % (key, nights, entry["routine"], entry["line"][:200],
                                           " (%d times)" % entry["count"] if entry["count"] > 1 else ""))
    if len(rows) > LESSON_SHOWN:
        put("- and %d more, newer" % (len(rows) - LESSON_SHOWN))
    if not rows:
        put("- none")
    for heading, items in (("Reached main tonight", landed), ("Dropped tonight", gone)):
        if items:
            put("\n### %s\n" % heading)
            for item in items:
                put("- " + item)
    put("\n### Raise tonight: %s\n" % WAITING_RAISE)
    put(waiting_raise(late) or "- none")


def seen_twice(line, repeats=()):
    """True when a lesson was seen at least twice: its own line says so, or a run reported it again after it
    reached main, which lessons_reported records in REPEATS."""
    if SEEN_TWICE.search(line):
        return True
    return any(lesson_landed(said, [line]) for said in repeats)


def lesson_copies(sources):
    """Every path on the Pi that only copies a lessons file already read from a repository's main, worked out
    from those files' paths in the repository. `installed.tsv` names the path each installed lessons file is
    copied to, and a skill carries a copy of the lessons file kept in the repository directory of its own name
    at `~/.claude/skills/<name>/lessons.md`. A copy is read as a source nowhere, because nothing on the Pi keeps
    one current: a lesson main has already deleted as a rule comes back from a copy every night (2026-12-15:
    three of six lessons seen twice were lines the ship and systems lessons no longer hold, read from the skill
    copies of both, #3305)."""
    copies = set()
    installed = sh("git -C %s show 'origin/main:error-reporting/constants/routines/installed.tsv'" % REPO)
    for line in installed.splitlines():
        pair = line.split("\t")
        if len(pair) == 2 and pair[0].strip().endswith("lessons.md"):
            copies.add(pair[1].strip())
    for name in sources:
        copies.add("%s/.claude/skills/%s/lessons.md" % (HOME, os.path.basename(os.path.dirname(name))))
    return copies


def lesson_files():
    """Every lessons.md on main of this repository and Sunday's, and every lessons.md kept on the Pi that no
    repository's main holds the source of, as (where, text)."""
    found, sources = [], []
    for repo in (REPO, SUNDAY):
        tree = sh("git -C %s ls-tree -r --name-only origin/main" % repo).splitlines()
        if not tree:
            UNREAD.append("lessons seen twice: main of %s could not be read" % repo)
        names = [n for n in tree if n.endswith("lessons.md")]
        sources += names
        found += [("%s:%s" % (os.path.basename(repo), n), sh("git -C %s show 'origin/main:%s'" % (repo, n))) for n in names]
    copies = lesson_copies(sources)
    for path in sorted(glob.glob(HOME + "/*/lessons.md") + glob.glob(HOME + "/.claude/skills/*/lessons.md")):
        if path not in copies:
            found.append((path.replace(HOME, "~"), text_of(path)))
    return found


def lessons_seen_twice(put):
    """Every lesson seen twice that is still a lesson, not a rule: its own line says it was seen again, or a run
    reported it again after it reached main. It is raised every night until the line leaves its file as a rule
    or a check, or the review drops it with LESSON-DROPPED and its key."""
    dropped = {row.get("key") for row in records(DROPPED)}
    try:
        state = json.loads(text_of(WAITING) or "null")
    except ValueError:
        state = None
    said_again = [entry.get("line") or "" for entry in
                  ((state.get("repeats") if isinstance(state, dict) else None) or {}).values()
                  if isinstance(entry, dict) and entry.get("line")]
    # One lesson kept in several files is one lesson: the ship and systems lessons live in this repository and
    # are installed at ~/ship/lessons.md and downloaded into each skill, so a line reads as up to four. The
    # copies are grouped by their text, the first source read stands for them all, and a lesson whose key was
    # dropped under any one of its copies stays dropped, since every copy was keyed on its own file before.
    copies = collections.OrderedDict()
    for where, text in lesson_files():
        for line in text.splitlines():
            if line.startswith("- ") and seen_twice(line, said_again):
                said = " ".join(line[2:].split())
                group = copies.setdefault(said.lower(), {"keys": [], "where": where, "line": said})
                group["keys"].append(lesson_key(where, line[2:]))
    rows = [(group["keys"][0], group["where"], group["line"]) for group in copies.values()
            if not set(group["keys"]) & dropped]
    put("\n## Lessons seen twice and still not a rule: %d\n" % len(rows))
    put("Each one becomes a rule in its skill or prompt, or a check a script runs, and its line is deleted. "
        "One no rule or script could hold you drop with `LESSON-DROPPED: <key> <why>` on a line of its own in the recap.\n")
    for key, where, line in rows:
        put("- %s, %s: %s" % (key, where, line[:200]))
    if not rows:
        put("- none")
    put("\n### Raise tonight: %s\n" % TWICE_RAISE)
    if rows:
        key, where, line = rows[0]
        put("- %d lessons seen twice are still not a rule; the first: %s %s: %s" % (len(rows), key, where, line[:80]))
    else:
        put("- none")


def leftovers():
    """Files in ~/bin nothing names, and backup or temp files left around."""
    reach = sh("crontab -l") + "\n" + sh("cat /etc/systemd/system/*.service 2>/dev/null")
    sources = []
    for pattern in ("bin/*", "lib/*", "*/*.py", "*/*.sh", "*/*.md", "voice-assistant/*/*.py"):
        for path in glob.glob("%s/%s" % (HOME, pattern)):
            if os.path.isfile(path) and os.path.getsize(path) < 2_000_000 and "/privacy-sweep/" not in path:
                sources.append((path, open(path, errors="ignore").read()))
    unused = []
    for path in sorted(glob.glob(HOME + "/bin/*")):
        base = os.path.basename(path)
        if not os.path.isfile(path) or base in reach:
            continue
        stem = base.removesuffix(".py")
        if not any(p != path and (base in text or re.search(r"\bimport %s\b" % re.escape(stem), text))
                   for p, text in sources):
            unused.append(base)
    stale = [p for pattern in ("*/*.bak*", "bin/*.bak*", ".claude/*.bak*", ".claude.json.tmp.*", ".claude/*.tmp.*")
             for p in glob.glob("%s/%s" % (HOME, pattern))]
    return unused, stale


SHIP = HOME + "/ship"
SHARED = "TaylorURL/.github"
# The review's prompt gives each open ship issue two nights; one older than this has been read by both.
SHIP_WAIT_HOURS = 48
# A ship issue carrying any of these is already in a queue, or held by the approval gate, so it is not raised.
SHIP_HELD = {"tooling", "in-progress", "unresolved", "needs-approval"}
# These are read for the recap. The two release scripts' caps are also held at the door, by the
# installer's manifest check, which fails a pull request that pushes either file past its cap, so the
# same two figures are written in both places and move together. Each is what that script is plus a
# little room; 250 was a figure neither had ever been under, and a cap nothing was ever held to
# counted for nothing.
CAPS = [("SHIP.md lines", SHIP + "/SHIP.md", 90), ("lessons.md lessons", SHIP + "/lessons.md", 20),
        ("ship-watch.py lines", HOME + "/bin/ship-watch.py", 470),
        ("ship-janitor.py lines", SHIP + "/ship-janitor.py", 540)]
# GitHub refuses these as one query ("Resource limits for this query exceeded" or a 502), every
# time; asked a page at a time they work, so they are paginated and each page retried.
REPOS_A_PAGE = 10
PULLS_A_PAGE = 25
PAGES = 60
GRAPHQL_TRIES = 3
INVENTORY = """query($o: String!, $since: GitTimestamp!, $after: String) { repositoryOwner(login: $o) {
  repositories(first: %d, after: $after, isArchived: false, ownerAffiliations: OWNER) {
  pageInfo { hasNextPage endCursor } nodes { nameWithOwner
  develop: ref(qualifiedName: "refs/heads/develop") { name }
  ci: object(expression: "main:.github/workflows/ci.yml") { oid }
  main: object(expression: "main") { ... on Commit { history(since: $since, first: 30) { nodes { oid
    checkSuites(first: 3) { nodes { workflowRun { event } checkRuns(first: 1, filterBy: {checkName: "check",
      conclusions: [FAILURE], checkType: LATEST}) { nodes { annotations(first: 3) { nodes { title } } } } } } } } } } } } } }""" % REPOS_A_PAGE
PULLS = """query($q: String!, $after: String) { search(query: $q, type: ISSUE, first: %d, after: $after) {
  pageInfo { hasNextPage endCursor } nodes { ... on PullRequest { repository { nameWithOwner } number title
  createdAt mergedAt commits(last: 20) { nodes { commit { checkSuites(first: 5) { nodes { workflowRun { event }
  checkRuns(filterBy: {checkName: "check", conclusions: [FAILURE], checkType: ALL}) { totalCount } } } } } } } } } }""" % PULLS_A_PAGE
SHARED_TREE = """{ repository(owner: "TaylorURL", name: ".github") { object(expression: "main:ship") {
  ... on Tree { entries { object { ... on Blob { text } } } } } } }"""


def gh_reason(stderr):
    """Why gh refused, in one readable line: its GraphQL error repeated once per failed node is collapsed, and
    a long reason is cut at its end on a space, never at its start (the status line would begin mid-word)."""
    seen, parts = set(), []
    # gh puts its own name once in front of the whole message, so it is taken off before the repeats are
    # counted; the caller already says which reading failed.
    for part in re.split(r"(?<=\.)\s+", " ".join((stderr or "").split()).removeprefix("gh: ")):
        if part and part.lower() not in seen:
            seen.add(part.lower())
            parts.append(part)
    reason = " ".join(parts) or "gh gave no reason"
    if len(reason) <= 200:
        return reason
    head = reason[:197]
    return (head.rsplit(" ", 1)[0] if " " in head else head).rstrip(" ,.;:") + "..."


def gh_graphql(query, **values):
    """One query, asked up to GRAPHQL_TRIES times. GitHub's 502 for a costly page is usually not repeated,
    and every reading here only reads, so asking again cannot double anything."""
    args = ["gh", "api", "graphql", "-f", "query=" + query]
    for key, value in values.items():
        args += ["-f", "%s=%s" % (key, value)]
    reason = "gh was never run"
    for _ in range(GRAPHQL_TRIES):
        done = subprocess.run(args, capture_output=True, text=True, timeout=180)
        if not done.returncode:
            return json.loads(done.stdout)["data"]
        reason = gh_reason(done.stderr)
    raise RuntimeError("%s (asked %d times)" % (reason, GRAPHQL_TRIES))


def gh_pages(query, path, **values):
    """Every node of a paginated query, following `path` to the connection. Running out of pages raises rather
    than returning part: a short count reads as a real fall in the week's figures, a raise as unknown in Unread."""
    found, after = [], None
    for _ in range(PAGES):
        page = gh_graphql(query, **dict(values, **({"after": after} if after else {})))
        for key in path:
            page = page[key]
        found += [n for n in page["nodes"] if n]
        if not page["pageInfo"]["hasNextPage"]:
            return found
        after = page["pageInfo"]["endCursor"]
    raise RuntimeError("%s runs past %d pages, so the count would be short" % (".".join(path), PAGES))


def search_pulls(query):
    return gh_pages(PULLS, ("search",), q=query)


def reading(facts, key, read):
    """One reading; a failure leaves it None, which prints as unknown."""
    try:
        facts[key] = read()
    except Exception as error:  # noqa: BLE001  any failure is the same "unknown"
        facts[key] = None
        facts.setdefault("_why", []).append("%s: %s" % (key, str(error)[:150]))
        UNREAD.append("%s: %s" % (key, str(error)[:150]))


def jsonl(path):
    with open(path) as handle:
        return [json.loads(line) for line in handle if line.strip()]


def keep_nights(path, row, keep=NIGHTS):
    """Put tonight's row in a one-line-a-night file, newest `keep` nights, by rename. Returns the nights before."""
    past = [h for h in records(path) if isinstance(h.get("night"), str) and h["night"] != row["night"]]
    write_lines(path, [json.dumps(h) + "\n" for h in (past + [row])[-keep:]])
    return past


def tickets():
    """routine-repair tickets opened in the last day, by the routine named in each title."""
    repo = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    if not repo:
        raise RuntimeError("no tickets repository")
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", repo, "-l", "routine-repair", "--state", "all",
                       "--search", "updated:>=" + since[:10], "--limit", "200", "--json", "title,createdAt"],
                       capture_output=True, text=True, timeout=60, check=True).stdout)
    opened = collections.Counter()
    for issue in found:
        opened[issue["title"].split(":")[0]] += issue["createdAt"] >= since
    return opened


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


def change_key(change):
    """What makes two CHANGES lines the same change, so a change filed again is known for the same one. A pull
    request is its repository and number, a file its path, a crontab line the pair of lines; anything else is its
    `what` with a trailing note like "(refiled)" taken off."""
    kind = change.get("kind")
    if kind == "pr" and change.get("pr") is not None:
        return ("pr", str(change.get("repo")), str(change.get("pr")))
    if kind == "file" and change.get("path"):
        return ("file", str(change.get("path")))
    if kind == "crontab":
        return ("crontab", str(change.get("before")), str(change.get("after")))
    what = " ".join(str(change.get("what", "")).split())
    return ("what", re.sub(r"\s*\([^()]*\)$", "", what).strip().lower())


def unrefiled():
    """Print the changes no verdict can judge that tonight's turn has not filed again, in the words the facts raise
    them in, and nothing at all when it filed every one. The facts are collected before the turn, so the item they
    raise is always the state before it; run.sh asks this after the turn instead, because the review is the only
    thing that can file a change again, and an item it has already put right is not Trenton's to do. A reject whose
    line cannot be read back as a change counts as still open, so a doubt is raised and never swallowed."""
    nights = sorted({h["night"] for h in records(HISTORY) if isinstance(h.get("night"), str)})
    # The same window judge() reads the rejects over: the recap before tonight's onwards.
    last = nights[-2] if len(nights) > 1 else ""
    filed = {change_key(c) for c in records(CHANGES)}
    still = []
    for line in text_of(REJECTED).splitlines():
        night, _, said = line.partition("\t")
        if night < last or not said.startswith(UNJUDGED):
            continue
        item = said[len(UNJUDGED):]
        try:
            change = json.loads(item)
        except ValueError:
            change = None
        if not isinstance(change, dict) or change_key(change) not in filed:
            still.append(" ".join(item.split()))
    if still:
        print("%d changes last night named no routine the run ledger counts or no count it keeps, so none can be "
              "judged; file each again under a counted routine; the first: %s" % (len(still), still[0][:150]))


def raised_line(said, label):
    """The item a section raised, out of the lines it put, in its own words, and "" when it raised none. Fails
    when the section did not raise at all, so a reading that went wrong is never read as nothing to raise."""
    at = [i for i, line in enumerate(said) if line.strip() == "### Raise tonight: " + label]
    if not at:
        sys.exit("the %s section raised nothing that could be read" % label)
    item = said[at[0] + 1] if len(said) > at[0] + 1 else ""
    return "" if item.strip() in ("", "- none") else " ".join(item.split())


def restated():
    """Print what the Raise tonight items the review can clear itself still raise, now that the turn is over: the
    lessons waiting too long, the lessons seen twice and still not a rule, and the lines open.md has held too long.
    The facts are collected before the turn, so their wording of these three is always the state before it, and a
    turn that drops a lesson, lands one or rewrites open.md in the same run is raised for work it has already done
    (open.md, 3 nights; intelligence#3284). run.sh asks this afterwards instead and puts these lines in the facts'
    place, the way it already does for the changes no verdict can judge.

    Each item still standing prints as "<label>\t<item>", and a section with none left prints a bare "<label>\t",
    so run.sh knows which sections it may replace. This reads only: the state the next night counts from was
    written by collect before the turn and nothing here touches it. A reading that fails exits non-zero, and then
    run.sh leaves the facts' own item standing."""
    try:
        state = json.loads(text_of(WAITING) or "null")
    except ValueError:
        state = None
    if not isinstance(state, dict) or not isinstance(state.get("waiting"), dict):
        sys.exit("the lessons waiting list cannot be read")
    try:
        ages = json.loads(text_of(AGES) or "null")
    except ValueError:
        ages = None
    if not isinstance(ages, dict):
        sys.exit("the open.md nights cannot be read")
    dropped = {row.get("key") for row in records(DROPPED)}
    waiting = state["waiting"]
    # The same two ways a lesson leaves the list in collect: the review dropped it, or its words are on main now.
    homes = lesson_homes() if waiting else []
    left = {key: entry for key, entry in waiting.items()
            if key not in dropped and not lesson_landed(entry["line"], homes)}
    said = []
    lessons_seen_twice(said.append)
    items = {WAITING_RAISE: [waiting_raise(waiting_late(left))],
             TWICE_RAISE: [raised_line(said, TWICE_RAISE)],
             OPEN_RAISE: open_late(ages)}
    for label in RESTATED_RAISES:
        standing = [item for item in items[label] if item.strip()]
        print("\n".join("%s\t%s" % (label, item.strip().lstrip("- ").strip()) for item in standing)
              if standing else "%s\t" % label)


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


def night_counts(cron_found):
    """Tonight's line of routine-history.jsonl: each routine's counts, and which counts were unknown tonight.
    Runs, failures, attention and missing come from the run ledger only; a routine it doesn't cover gets none."""
    unknown = []
    try:
        opened = tickets()
    except Exception as error:  # noqa: BLE001  tickets unknown tonight; the run counts still go in
        opened = collections.Counter()
        unknown.append("tickets_opened")
        UNREAD.append("routine-repair tickets opened: %s" % str(error)[:150])
    try:
        counted = ledger_counts(cron_found)
        if counted is None:
            UNREAD.append("run counts from the ledger: it does not cover the whole day")
    except Exception as error:  # noqa: BLE001  no ledger, or it can't be read: tonight's run counts are unknown
        counted = None
        UNREAD.append("run counts from the ledger: %s" % str(error)[:150])
    if counted is None:
        counted = {}
        unknown += RUN_COUNTS
    routines = {}
    for name in sorted(set(counted) | set(opened)):
        found = counted.get(name)
        routines[name] = {"tickets_opened": opened[name]}
        if found is not None:
            routines[name].update({"runs": sum(found[o] for o in ("ok", "attention", "fail", "died")),
                                   "failures": sum(found[o] for o in ("attention", "fail", "died")),
                                   "attention": found["attention"], "missing": found["missing"]})
    try:
        spent = records(USAGE_DAILY)[-1]
        if (datetime.date.today() - datetime.date.fromisoformat(spent["day"])).days > 2:
            raise ValueError("the newest day counted is %s" % spent["day"])
        parent = steps(cron_found)
        for name, used in spent["routines"].items():
            found = routines.setdefault(parent.get(name, name), {"tickets_opened": 0})
            found["usage"] = found.get("usage", 0) + int(round(used["usd"] * 100))
    except Exception as error:  # noqa: BLE001  usage unknown tonight; the other counts still go in
        unknown.append("usage")
        UNREAD.append("Claude usage by routine (%s): %s" % (USAGE_DAILY, str(error)[:150]))
    for name, got in results().items():
        found = routines.setdefault(name, {"tickets_opened": 0})
        if "unknown" in got:
            found["results_unknown"] = got["unknown"]
        else:
            found.update({"results_met": got["met"], "results_due": got["due"], "results_missed": got["misses"]})
    row = {"night": datetime.date.today().isoformat(), "routines": routines, "unknown": unknown,
           "counted_by": "ledger"}
    # A change is judged on the 7 nights up to it and the 7 after it, so no older night is kept.
    return row, keep_nights(HISTORY, row, 2 * JUDGED_FOR + 1)


def steps(cron_found):
    """The routine the run ledger knows for each step a run script names, by step id."""
    found = {}
    for fields, command, name in cron_found:
        for path in re.findall(r"(/home/sunday/bin/\S+\.sh)", command):
            found.update({step: name for step in STEP.findall(text_of(path))})
    return found


def results_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("routine_result", RESULTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def results():
    """Tonight's results by routine. A count that cannot run leaves every routine's results unknown tonight."""
    try:
        return results_module().results()
    except Exception as error:  # noqa: BLE001  unknown results fail every trim waiting on tonight
        UNREAD.append("routine results (%s): %s" % (RESULTS, str(error)[:150]))
        return {}


def covered():
    """The routines that have a results count, or an empty set when routine_result.py cannot be read."""
    try:
        return set(results_module().COUNTS)
    except Exception:  # noqa: BLE001  read as none covered, so no trim can be held
        return set()


def results_short(name, rows, made, tonight):
    """Why a trim of this routine cannot hold, or "" while every night since it met its whole goal."""
    if name not in covered():
        return "no results count for %s in routine_result.py, so nothing proves the trim kept its results" % name
    last = datetime.date.fromisoformat(tonight)
    for gap in range(1, min(JUDGED_FOR, (last - made).days) + 1):
        night = (made + datetime.timedelta(days=gap)).isoformat()
        routines = (rows.get(night) or {}).get("routines")
        found = routines.get(name) if isinstance(routines, dict) else None
        if not isinstance(found, dict) or not isinstance(found.get("results_due"), int):
            why = found.get("results_unknown") if isinstance(found, dict) else None
            return "its results were not counted on %s%s" % (night, " (%s)" % why[:100] if why else "")
        if found.get("results_met") != found["results_due"]:
            return "it met %s of %d on %s: %s" % (found.get("results_met"), found["results_due"], night,
                                                  "; ".join(found.get("results_missed") or [])[:200])
    return ""


def value(row, name, count):
    """A routine's count on one night, or None if that count is unknown. Run counts are known only on a night
    the run ledger counted that routine; rows written from log files before it say nothing about runs."""
    if not isinstance(row, dict) or count in (row.get("unknown") if isinstance(row.get("unknown"), list) else ()):
        return None
    if count in RUN_COUNTS and row.get("counted_by") != "ledger":
        return None
    routines = row.get("routines")
    found = routines.get(name) if isinstance(routines, dict) else None
    if not isinstance(found, dict):
        return None if count in RUN_COUNTS else 0
    number = found.get(count, None if count in RUN_COUNTS else 0)
    return number if isinstance(number, int) else None


def verdict(change, rows, tonight, period):
    """(verdict, before, after) for one change, from the counts alone. Before is the count and runs over the 7
    nights up to the change; after is the same over the nights since, which must cover the routine's own period."""
    name, count, expect = change.get("routine"), change.get("count"), change.get("expect")
    if not isinstance(name, str) or not isinstance(count, str) or not isinstance(expect, str):
        return "no count: unreadable", None, None
    if count not in COUNTS or expect not in ("down", "up"):
        return "no count", None, None
    made = datetime.date.fromisoformat(change["night"])
    # A trim that cost a result undoes at once, whatever the counts say: doing less is not a saving.
    if (count, expect) in TRIMS:
        short = results_short(name, rows, made, tonight)
        if short:
            return "did not hold: " + short, None, None

    def window(first, last, which=count):
        # A night counts only when both the count and the runs are known for it.
        total = runs = nights = 0
        for night, row in rows.items():
            gap = (datetime.date.fromisoformat(night) - made).days
            if first <= gap <= last and value(row, name, which) is not None \
                    and value(row, name, "runs") is not None:
                total += value(row, name, which)
                runs += value(row, name, "runs") + (value(row, name, "missing") or 0)
                nights += 1
        return total, runs, nights
    before, after = window(1 - JUDGED_FOR, 0), window(1, JUDGED_FOR)
    if before[2] < JUDGED_FOR:
        return "no count: the run ledger counted %d of the 7 nights before" % before[2], None, None
    if expect == "down" and before[0] < 2:
        return "no count", before, None
    waited = (datetime.date.fromisoformat(tonight) - made).days
    if not after[1] or waited < min(JUDGED_FOR, max(1, -(-period // DAY))):
        return "not run yet", before, after
    if expect == "up":
        return ("held" if after[0] * before[2] > before[0] * after[2] else "did not hold"), before, after
    if count == "runs":
        # Runs are compared a night: a run always holds exactly one run, so that rate could never fall.
        return ("held" if after[0] * before[2] < before[0] * after[2] else "did not hold"), before, after
    if after[0] * before[1] >= before[0] * after[1]:
        return "did not hold", before, after
    if count == "usage":
        # Less usage is a saving only while the routine still does its work: one more failure a run undoes it.
        failed_before, failed_after = (window(1 - JUDGED_FOR, 0, "failures"), window(1, JUDGED_FOR, "failures"))
        if failed_after[0] * failed_before[1] > failed_before[0] * failed_after[1]:
            return "did not hold", before, after
    # Zero after is only telling once there have been as many runs as the routine used to need for one failure.
    if not after[0] and after[1] * before[0] < before[1]:
        return "not run yet", before, after
    return "held", before, after


def undo(change):
    """The exact undo a change record allows, or "cannot undo: raise it" when the record lacks it."""
    kind, old, new = change.get("kind"), change.get("before"), change.get("after")
    if kind == "crontab" and isinstance(old, str) and isinstance(new, str) and (old or new):
        if not old:
            return "remove only the crontab line `%s`" % new
        return "replace only the crontab line `%s` with `%s`" % (new, old) if new else \
            "put back only the crontab line `%s`" % old
    path, archive = change.get("path"), change.get("archive")
    if kind == "file" and isinstance(path, str) and isinstance(archive, str) and path and archive:
        return "restore `%s` from its archive copy `%s`, only what this change touched" % (path, archive)
    number, repo = change.get("pr"), change.get("repo")
    if kind == "pr" and (isinstance(number, int) or str(number).isdigit()) and isinstance(repo, str) and "/" in repo:
        return "revert pull request %s#%s" % (repo, number)
    return "cannot undo: raise it"


def night_of(text):
    """The date a night's text names, or None."""
    try:
        return datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def periods(cron_found):
    """Seconds between a routine's scheduled runs, by routine, where the ledger can work it out."""
    found, lib = {}, ledger()
    for fields, command, name in cron_found:
        try:
            found[name] = lib.period_seconds(fields)
        except Exception:  # noqa: BLE001  no ledger or an odd schedule: callers fall back to a fixed limit
            pass
    return found


def judge(put, tonight, past, every):
    """A verdict for each earlier change, from the counts. A judged change leaves changes.jsonl, so it is judged
    once; one still "not run yet" after 7 nights is printed once as "never judged". Only a change this review made
    is judged, which run.sh marks `by`: any other is work the owner asked for, and a verdict on it would undo his
    decision, as one did to the model every routine runs on (#3240)."""
    changes = records(CHANGES)
    rows = {h["night"]: h for h in past + [tonight] if night_of(h["night"])}
    today = datetime.date.fromisoformat(tonight["night"])
    put("\n## Verdicts on earlier changes, decided by the script from the counts\n")
    waiting, shown = [], 0
    for c in changes:
        if c.get("by") != "review":
            put("- %s: %s. Not a change this review made, so it is not judged and stays." % (
                one_line(c.get("routine", "?"), 60), one_line(c.get("what", "?"), 200)))
            shown += 1
            continue
        made = night_of(c.get("night")) if re.match(r"\d{4}-\d{2}-\d{2}$", str(c.get("night"))) else None
        if made and made >= today:
            waiting.append(c)
            continue
        # A malformed line of any shape is judged "no count: unreadable" once and dropped; the others go on.
        try:
            age = (today - made).days
            name = c.get("routine")
            said, before, after = verdict(c, rows, tonight["night"], (isinstance(name, str) and every.get(name)) or DAY)
            if said == "not run yet" and age >= JUDGED_FOR:
                said = "never judged"
            counts = ""
            if before:
                counts = " %s should go %s: %d in %d runs over the 7 nights before, %s." % (
                    c["count"], c["expect"], before[0], before[1],
                    "%d in %d runs since" % after[:2] if after else "nothing to compare")
            line = "- made %s, %s: %s.%s Verdict: %s.%s" % (
                c["night"], one_line(c.get("routine", "?"), 60), one_line(c.get("what", "?"), 200), counts, said,
                " Undo: " + undo(c) if said.startswith("did not hold") else "")
        except Exception:  # noqa: BLE001  one bad line never costs the others their verdicts
            said = "no count: unreadable"
            line = "- made %s, %s: %s. Verdict: %s." % (one_line(c.get("night", "?"), 10),
                                                      one_line(c.get("routine", "?"), 60),
                                                      one_line(c.get("what", "?"), 200), said)
        put(line)
        shown += 1
        if said == "not run yet":
            waiting.append(c)
    if not shown:
        put("- none waiting for a verdict")
    write_lines(CHANGES, [json.dumps(c) + "\n" for c in waiting])
    # Lines run.sh could not read from the recaps since the last collect, so no change drops out unseen.
    last = past[-1]["night"] if past else ""
    bad = [l.split("\t", 1)[-1] for l in text_of(REJECTED).splitlines() if l.split("\t", 1)[0] >= last]
    if bad:
        put("- %d CHANGES lines of the last recap could not be read (changes-rejected.log), first: %s" % (
            len(bad), bad[0][:150]))
    # A change refused at the door for naming no counted routine can never be judged or undone by a verdict.
    unjudged = [l for l in bad if l.startswith(UNJUDGED)]
    # A routine short of its goal is raised every night it is, trim or no trim, so a result lost to any cause
    # reaches the owner instead of waiting for a verdict.
    put("\n### Raise tonight: routines short of their goal\n")
    short = []
    for name, found in sorted((tonight.get("routines") or {}).items()):
        if "results_unknown" in found:
            short.append("%s: results could not be counted: %s" % (name, found["results_unknown"][:120]))
        elif isinstance(found.get("results_due"), int) and found.get("results_met") != found["results_due"]:
            short.append("%s met %s of %d of its goal: %s" % (name, found.get("results_met"), found["results_due"],
                                                            "; ".join(found.get("results_missed") or [])[:160]))
    put("\n".join("- " + s for s in short) if short else "- none")
    put("\n### Raise tonight: changes no verdict can judge\n")
    put("- %d changes last night named no routine the run ledger counts or no count it keeps, so none can be "
        "judged; file each again under a counted routine; the first: %s" % (
            len(unjudged), unjudged[0][len(UNJUDGED):][:150]) if unjudged else "- none")


def epoch(stamp):
    """Seconds since 1970 for an ISO time, or None when it isn't one."""
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def repeats(put, cron_found):
    """Routines with 3 or more failure episodes in 7 days, repairs reopened even once, and fixed tickets never closed."""
    times = lambda n: "1 time" if n == 1 else "%d times" % n  # noqa: E731
    put("\n## Repeats: failing again and again, or repairs that don't hold\n")
    found = []
    lib = ledger()
    try:
        rows = lib.read(time.time() - 7 * DAY)
        found += ["%s: %d failure episodes in 7 days" % (i, n) for n, i in
                  sorted(((lib.episodes(rows, i), i) for i in {r["id"] for r in rows}), reverse=True) if n >= 3]
    except Exception as error:  # noqa: BLE001  the rest of the night's facts still count
        found.append("failure episodes unknown: %s" % ("routine_ledger.py is not installed" if not lib
                                                        else str(error)[:150]))
        UNREAD.append("failure episodes: %s" % ("routine_ledger.py is not installed" if not lib else str(error)[:150]))
    week_ago = time.time() - 7 * DAY
    for h in records(LOGS + "/ticket-history.jsonl"):
        closed, reopened = epoch(h.get("closed_at")), h.get("reopened")
        if closed and closed >= week_ago and isinstance(reopened, int) and reopened >= 1 \
                and isinstance(h.get("routine"), str) and h["routine"] not in PRIVATE:
            found.append("%s: ticket #%s reopened %s before it closed" % (
                h.get("routine"), h.get("ticket"), times(reopened)))
    every = periods(cron_found)
    for path in sorted(glob.glob(LOGS + "/*.ticket.json")):
        name = os.path.basename(path)[:-len(".ticket.json")]
        try:
            kept = json.loads(text_of(path))
        except ValueError:
            continue
        if not isinstance(kept, dict) or name in PRIVATE:
            continue
        # One record per problem under "problems"; the older single-ticket shape is read as one
        # record.
        held = kept.get("problems")
        # Not named `records`: that would shadow the module function called above
        # (UnboundLocalError).
        problems = ([r for r in held.values() if isinstance(r, dict)] if isinstance(held, dict)
                    else [kept])
        # Fixed but not closed after 3 of its scheduled runs, or after 7 days, whichever comes first.
        limit = min(3 * every[name], 7 * DAY) if every.get(name) else 7 * DAY
        for one in problems:
            if not one.get("ticket"):
                continue
            if isinstance(one.get("reopened"), int) and one["reopened"] >= 1:
                found.append("%s: ticket #%s reopened %s, still open"
                             % (name, one.get("ticket"), times(one["reopened"])))
            fixed = epoch(one.get("fixed_at")) if one.get("fixed_at") else None
            if fixed and time.time() - fixed > limit:
                found.append("%s: ticket #%s fixed but never closed (fixed %.0f days ago)" % (
                    name, one.get("ticket"), (time.time() - fixed) / DAY))
    for line in found or ["none"]:
        put("- " + line)


def open_key(line):
    """A line of open.md and the key open-ages.json holds its first night under: its words, with any date tag off."""
    words = " ".join(DATE_TAG.sub("", line.lstrip("- ")).split())
    return hashlib.sha1(words.encode()).hexdigest()[:16], words


def open_raise(nights, words):
    """The one wording a line of open.md is listed and raised in."""
    return "- %d nights: %s" % (nights, words[:100])


def landed_since(first, words):
    """Up to 3 commits on main of either repository since `first` whose subject names what this line of
    open.md is about, newest first. A line quoting no failure count and asking for no remedy -- an
    observation, like "X is not confirmed" or "nothing retries Y" -- is falsified by nothing else in the
    facts, so it sits until a person is raised for a defect fixed days earlier (intelligence#3086: two such
    lines sat 8 nights past the fixes that landed on Dec 11 and Dec 12). The change that answers a line is
    the one thing that can retire it, so it is collected beside the line the night the line is raised."""
    label = " ".join(re.findall(r"\w+", words.split(":")[0].lower()))
    if len(label) < 5:
        return []
    found = []
    # From the midnight before the line's first night, spelled out: a bare date fills the time of day from
    # now, which hides a change that landed earlier today, and a line is often written the same day its fix
    # landed. The time is always given in full for the same reason.
    since = (first - datetime.timedelta(days=1)).isoformat() + "T00:00:00"
    for repo in (REPO, SUNDAY):
        log = sh("git -C %s log origin/main --no-merges --since=%s --pretty=%%h%%x1f%%s --max-count=300"
                 % (repo, since), 60)
        for record in log.splitlines():
            sha, _, subject = record.partition("\x1f")
            if sha and label in " ".join(re.findall(r"\w+", subject.lower())):
                found.append("  landed since: %s %s %s" % (os.path.basename(repo), sha, subject[:110]))
    return found[:3]


def open_late(ages):
    """The lines open.md holds now that have been open OPEN_NIGHTS nights or more, in the words they are raised in.
    A line with no night of its own is one the turn has just written, so tonight is its first."""
    tonight = datetime.date.today()
    late = []
    for line in text_of(OPEN).splitlines():
        if not line.strip():
            continue
        key, words = open_key(line)
        entry = ages.get(key) if isinstance(ages, dict) else None
        first = night_of(entry.get("first")) if isinstance(entry, dict) else None
        nights = (tonight - (first or tonight)).days
        if nights >= OPEN_NIGHTS:
            late.append(open_raise(nights, words))
    return late


def left_open(put):
    """open.md's line count and each line's age (open-ages.json). A removed line keeps its night for 7 more nights,
    and a new line sharing 60% of its words takes that night over, so rewording never resets an age."""
    lines = [l for l in text_of(OPEN).splitlines() if l.strip()]
    try:
        seen = json.loads(text_of(AGES) or "{}")
    except ValueError:
        seen = {}
    seen = {k: v for k, v in (seen.items() if isinstance(seen, dict) else ()) if isinstance(v, dict)
            and night_of(v.get("first")) and isinstance(v.get("words"), str)}
    tonight = datetime.date.today()
    current = {}
    for line in lines:
        key, words = open_key(line)
        current[key] = words
    gone = {k: v for k, v in seen.items() if k not in current
            and (tonight - (night_of(v.get("gone")) or tonight)).days <= JUDGED_FOR}
    tokens = lambda text: set(re.findall(r"\w+", text.lower()))  # noqa: E731
    ages, late = {}, []
    put("\n## open.md: %d lines, cap 40%s, %d taken out tonight\n" % (
        len(lines), " (OVER CAP)" if len(lines) > 40 else "", sum(1 for v in gone.values() if not v.get("gone"))))
    for key, words in current.items():
        first = night_of(seen[key]["first"]) if key in seen else tonight
        for entry in gone.values():
            # Measured against the shorter line, so a short line that gains a progress note keeps its night,
            # and both halves of a split line keep it. Three shared words at least, so "the vault" alone is not it.
            mine, theirs = tokens(words), tokens(entry["words"])
            shared = len(mine & theirs)
            if key not in seen and shared >= 3 and shared >= 0.6 * min(len(mine), len(theirs)):
                first = min(first, night_of(entry["first"]))
        first = min(first, tonight)
        ages[key] = {"first": first.isoformat(), "words": words}
        nights = (tonight - first).days
        put(open_raise(nights, words))
        if nights >= OPEN_NIGHTS:
            late.append((open_raise(nights, words), first, words))
    if not lines:
        put("- empty")
    for old, entry in gone.items():
        ages[old] = dict(entry, gone=entry.get("gone") or tonight.isoformat())
    write_lines(AGES, [json.dumps(ages, sort_keys=True) + "\n"])
    put("\n### Raise tonight: %s\n" % OPEN_RAISE)
    if not late:
        put("- none")
    for line, first, words in late:
        put(line)
        # Only for a line this old: it has outlived every other test the review makes, and the change that
        # answers it is the last thing that can take it out before a person is raised for work already done.
        for landed in landed_since(first, words):
            put(landed)


def release_system(put):
    """Counted facts about shipping for the last 7 days, and the nights before for a trend."""
    owners = json.loads(sh("python3 %s/bin/owner_config.py get github.owners" % HOME) or "[]")
    tickets = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    now = datetime.datetime.now(datetime.timezone.utc)
    since = (now - datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    users = " ".join("user:" + o for o in owners)
    f, lists = {}, {}

    def inventory():
        caller = sh("gh api repos/%s/contents/ship/caller.yml --jq .sha" % SHARED)
        if not caller:
            raise RuntimeError("the caller file could not be read")
        repos = []
        for owner in owners:
            repos += gh_pages(INVENTORY, ("repositoryOwner", "repositories"), o=owner, since=since)
        kinds = collections.Counter()
        for repo in repos:
            for commit in ((repo.get("main") or {}).get("history") or {}).get("nodes", []):
                for suite in commit["checkSuites"]["nodes"]:
                    if (suite.get("workflowRun") or {}).get("event") != "push":
                        continue
                    for check in suite["checkRuns"]["nodes"]:
                        titles = [a["title"] for a in check["annotations"]["nodes"] if (a["title"] or "").startswith("ship:")]
                        kinds[titles[0] if titles else "no ship: annotation"] += 1
        lists["develop"] = [r["nameWithOwner"] for r in repos if r["develop"]]
        lists["drifted"] = [r["nameWithOwner"] for r in repos if (r["ci"] or {}).get("oid") != caller]
        lists["kinds"] = dict(kinds)
        return repos
    reading(f, "repos", inventory)
    if f["repos"] is not None:
        f["develop"], f["drifted"] = len(lists["develop"]), len(lists["drifted"])
        f["failed_push"] = sum(lists["kinds"].values())
        f["smoke"], f["deploy"] = lists["kinds"].get("ship:smoke", 0), lists["kinds"].get("ship:deploy", 0)

    def pulls():
        found = search_pulls("is:pr base:main updated:>=%s %s" % (since[:10], users))
        merged = [p for p in found if p["mergedAt"] and p["mergedAt"] >= since]
        waits = sorted((datetime.datetime.fromisoformat(p["mergedAt"][:-1]) -
                        datetime.datetime.fromisoformat(p["createdAt"][:-1])).total_seconds() / 60 for p in merged)
        f["merged"] = len(merged)
        f["median_min"] = round(waits[len(waits) // 2]) if waits else 0
        f["reverts"] = sum(1 for p in merged if p["title"].startswith('Revert "'))
        f["red_checks"] = sum(s["checkRuns"]["totalCount"] for p in found for c in p["commits"]["nodes"]
                              for s in c["commit"]["checkSuites"]["nodes"]
                              if (s.get("workflowRun") or {}).get("event") == "pull_request")
    reading(f, "pulls", pulls)

    def open_pulls():
        day_ago = (now - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lists["open_old"] = ["%s#%d %s (opened %s)" % (p["repository"]["nameWithOwner"], p["number"], p["title"],
                             p["createdAt"][:10]) for p in search_pulls("is:pr is:open base:main " + users)
                             if p["createdAt"] < day_ago]
        return len(lists["open_old"])
    reading(f, "open_old", open_pulls)

    def watch():
        # The watch writes its file at its first action, so no file yet is a week with none.
        path = SHIP + "/watch.jsonl"
        acts = collections.Counter(a["action"] for a in (jsonl(path) if os.path.exists(path) else [])
                                   if a["at"] >= since)
        f.update({"reruns": acts["rerun"], "flakes": acts["flake"], "watch_reverts": acts["reverted"],
                  "tickets": acts["ticket"]})
    reading(f, "watch", watch)

    def janitor():
        night = json.load(open(SHIP + "/janitor.json"))
        f.update({"pushed": len(night["pushed"]), "swept": len(night["swept"]), "left": len(night["left"])})
        lists["janitor"] = "run %s; unreachable: %s" % (night["at"], ", ".join(night["unreachable"]) or "none")
    reading(f, "janitor", janitor)

    def issues():
        found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", tickets, "-l", "ship", "--state", "open",
                           "--json", "number,title,createdAt,labels"], capture_output=True, text=True, timeout=60,
                           check=True).stdout)
        lists["covered"], lists["raised"], still = [], [], []
        waited = (now - datetime.timedelta(hours=SHIP_WAIT_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for i in found:
            why = ship_issue_covered(tickets, i["number"])
            if why and close_covered(tickets, i["number"], why):
                lists["covered"].append("#%d %s: %s" % (i["number"], i["title"], why))
                continue
            still.append(i if not why else dict(i, title=i["title"] + " (covered, but the close failed)"))
            held = {label["name"] for label in i["labels"]} & SHIP_HELD
            if i["createdAt"] < waited and not held and raise_waiting(tickets, i["number"], i["createdAt"]):
                lists["raised"].append("#%d %s (opened %s)" % (i["number"], i["title"], i["createdAt"][:10]))
        f["ship_raised"] = len(lists["raised"])
        lists["issues"] = ["#%d %s" % (i["number"], i["title"]) for i in still]
        return len(still)
    reading(f, "ship_issues", issues)

    def sizes():
        out = []
        for label, path, cap in CAPS:
            lines = open(path).read().splitlines()
            out.append((label, sum(1 for l in lines if l.startswith("- ")) if "lessons" in label else len(lines), cap))
        tree = gh_graphql(SHARED_TREE)["repository"]["object"]["entries"]
        out.append(("%s ship/ lines" % SHARED, sum((e["object"] or {}).get("text", "").count("\n") for e in tree), 450))
        prompt = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "routine-review.prompt.md")).read()
        section = re.search(r"^## Release system\n(.*?)(?=^## |\Z)", prompt, re.M | re.S)
        out.append(("prompt's Release system lines", section.group(1).strip().count("\n") + 1, 40))
        return out
    reading(f, "sizes", sizes)

    keys = ["merged", "median_min", "red_checks", "failed_push", "smoke", "deploy", "reverts", "reruns", "flakes",
            "watch_reverts", "tickets", "open_old", "develop", "drifted", "pushed", "swept", "left", "ship_issues",
            "ship_raised"]
    today = dict({k: f.get(k) for k in keys}, night=datetime.date.today().isoformat())
    past = keep_nights(SHIP + "/history.jsonl", today)
    week = past[-7:][::-1]
    shown = lambda v: "unknown" if v is None else str(v)  # noqa: E731
    put("\n## Release system, last 7 days, counted from GitHub and this Pi\n")
    put("Each line: today, then the nights before, newest first (%s).\n" % (
        ", ".join(h["night"][5:] for h in week) or "no earlier nights yet"))
    for k in keys:
        put("- %s: **%s** | %s" % (k, shown(f.get(k)), ", ".join(shown(h.get(k)) for h in week) or "-"))
    put("\npushed_7d (rescued by the janitor, tonight and the 6 nights before): %s" % (
        "unknown" if f.get("pushed") is None else f["pushed"] + sum(h.get("pushed") or 0 for h in past[-6:])))
    put("\nFailed push runs on main by kind: %s" % (
        "unknown" if "kinds" not in lists else ", ".join("%s %d" % kv for kv in lists["kinds"].items()) or "none"))
    put("Janitor: %s" % lists.get("janitor", "unknown"))
    for title, key in (("Pull requests into main open over 24 hours", "open_old"), ("Repos with a develop branch",
                       "develop"), ("Repos whose ci.yml is not the caller file", "drifted"),
                       ("Open ship issues in " + tickets, "issues"),
                       ("Ship issues closed tonight because a landed change names them", "covered"),
                       ("Ship issues left open past their two nights, put in the Error Monitor's queue tonight",
                        "raised")):
        put("\n%s:\n%s" % (title, "\n".join("- " + x for x in lists[key]) or "- none" if key in lists else "- unknown"))
    put("\nSizes against caps:")
    for label, size, cap in f["sizes"] or []:
        put("- %s: %d of %d%s" % (label, size, cap, " (AT OR OVER CAP)" if size >= cap else ""))
    if f["sizes"] is None:
        put("- unknown")
    for why in f.get("_why", []):
        put("- could not read %s" % why)


def ship_issue_covered(tickets, number):
    """Why an open ship issue is already done, or None: the installed lessons.md names it, or a merged pull
    request that changed the release procedure names it. The review may not close tickets, so this does."""
    try:
        text = open(SHIP + "/lessons.md").read()
    except OSError:
        text = ""
    if any(int(n) == number and pre in ("", "ticket ", "intelligence#", tickets + "#", "#")
           for pre, n in re.findall(r"(ticket |[\w./-]*#)(\d+)", text)):
        return "a lesson in lessons.md names it"
    named = r"(?<!\w)(?:ticket |#)%d(?!\d)" % number
    for repo, root in ((tickets, "error-reporting/services/ship/"), (SHARED, "ship/")):
        found = json.loads(subprocess.run(["gh", "pr", "list", "-R", repo, "--state", "merged", "--limit", "20", "--search",
                                           '"ticket %d" in:body' % number, "--json", "url,body,files"],
                                          capture_output=True, text=True, timeout=60, check=True).stdout)
        for pr in found:
            if re.search(named, pr["body"]) and any(f["path"].startswith(root) for f in pr["files"]):
                return "%s changed the release procedure and names it" % pr["url"]
    return None


def raise_waiting(tickets, number, opened):
    """Labels a ship issue the review left open past its two nights `tooling`, so the Error Monitor works it.
    The label is what keeps it from being raised again; False leaves it for the next night to try."""
    if not WRITING:
        return False
    done = subprocess.run(["tickets", "issue", "edit", str(number), "-R", tickets, "--add-label", "tooling"],
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        return False
    subprocess.run(["tickets", "issue", "comment", str(number), "-R", tickets, "--body",
                    "Open since %s, past the two nights the nightly review has to turn a ship issue into a lesson, "
                    "a rule or a close, so the review's facts script put it in the Error Monitor's queue: fix what "
                    "it names where the problem gets in, or close it with the reason." % opened[:10]],
                   capture_output=True, text=True, timeout=60)
    return True


def close_covered(tickets, number, why):
    """Close a covered ship issue with the reason; False leaves it on the open list for the next night."""
    done = subprocess.run(["tickets", "issue", "close", str(number), "-R", tickets, "--comment",
                           "Closed by the nightly review's facts script: %s." % why],
                          capture_output=True, text=True, timeout=60)
    return done.returncode == 0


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


def locust_use(put):
    """What each routine handed to the local model's workers in the last 7 days, beside what it spent on Claude."""
    since = (datetime.datetime.now() - datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    used = {}
    for path in LOCUST_RUNS:
        for row in records(path):
            if row.get("for") and row.get("at", "") >= since:
                found = used.setdefault(row["for"], {"runs": 0, "off": 0, "tasks": 0, "through": 0, "back": 0, "chars": 0})
                found["runs"] += 1
                found["off"] += not row.get("tries") and not row.get("failed")
                found["tasks"] += row["tasks"] if row.get("tries") else 0
                found["through"] += row["through"]
                found["back"] += row["sent_back"]
                found["chars"] += row.get("chars") or 0
    spent = {}
    for day in records(USAGE_DAILY)[-7:]:
        for name, cost in day["routines"].items():
            if not cost.get("cloud"):
                spent[name] = spent.get(name, 0) + cost["usd"]
    put("\n## Work handed to the local model, last 7 days (ROUTINES.md of the locust skill)\n")
    for name in sorted(set(used) | set(spent), key=lambda n: -spent.get(n, 0)):
        found = used.get(name)
        put("- %s: %s; $%.2f on Claude" % (name, "nothing handed over" if not found else
            "%d runs, %d of %d tasks passed, %d sent back, %dk characters read for it, %d runs found the PC off" % (
                found["runs"], found["through"], found["tasks"], found["back"], found["chars"] // 1000, found["off"]),
            spent.get(name, 0)))


CUT_TITLE = "Local Model Swarm: worker reads cut short"
CUT_MAX, CUT_CLEAN_RUNS = 1, 5      # one cut read a day is a blip; a clean day needs this many reads to count


def cut_reads(put):
    """Reads the workers began and did not finish in the last day. The PC being off leaves its parts open, not
    failed, so a failed part means the model was up and the read was cut, and the routine paid Claude to read
    it instead. More than CUT_MAX opens or adds to one tooling ticket; a clean day of reads closes it."""
    since = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    rows = [r for r in records(LOCUST_RUNS[0]) if r.get("at", "") >= since]
    cut = [r for r in rows if r.get("failed")]
    why = collections.Counter()
    for r in cut:
        try:
            state = json.load(open(os.path.join(HOME, "Locust", r["run"], "state.json")))
        except (OSError, ValueError, KeyError):
            why["its run folder is gone"] += 1
            continue
        for part in state.values():
            if isinstance(part, dict) and part.get("status") == "failed":
                why[" ".join((part.get("why") or "no reason kept").split())[:120]] += 1
    put("\n## Worker reads cut short, last 24 hours\n")
    put("- %d of %d reads cut short%s" % (len(cut), len(rows), "".join(
        "\n  - %d parts: %s" % (n, w) for w, n in why.most_common(4))))
    repo = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", repo, "-l", "tooling", "--state", "open",
                                       "--limit", "1000", "--json", "number,title"], capture_output=True, text=True,
                                      timeout=60, check=True).stdout or "[]")
    have = next((i["number"] for i in found if i["title"] == CUT_TITLE), None)
    if not WRITING:
        return
    if len(cut) > CUT_MAX:
        body = ("%d of the %d reads handed to the local model's workers in the last day were cut short while the "
                "model was up, so each routine read that text on Claude instead. By routine: %s. Reasons, by parts: %s. "
                "Find why the model stops answering mid-read (the server, the part size or the tunnel) and fix it "
                "there, so a read handed over is a read done.") % (
            len(cut), len(rows), ", ".join("%s %d" % kv for kv in collections.Counter(
                r.get("for") or "a session" for r in cut).most_common()),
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


def section(put, title, read, *args):
    """One of the review loop's facts sections. A bad value of any type costs only this section, never the night."""
    try:
        read(put, *args)
    except Exception as error:  # noqa: BLE001  the rest of the night's facts still count
        put("\n## %s: could not be read (%s)\n" % (title, str(error)[:150]))
        UNREAD.append("%s: %s" % (title, str(error)[:150]))


def collect(out):
    now = datetime.datetime.now()
    cron_found = cron()
    units = timers()
    text = ["# The Pi's routines, %s" % now.strftime("%A %B %-d, %Y, %-I:%M %p"), ""]
    put = text.append
    put("## Crontab\n\n```\n%s\n```\n" % sh("crontab -l"))
    put("## Timers\n")
    for name, when, shown in units:
        put("- %s | %s| %s | last result %s, exit %s, started %s, ended %s" % (
            name, when, shown.get("Description"), shown.get("Result"), shown.get("ExecMainStatus"),
            shown.get("ExecMainStartTimestamp"), shown.get("ExecMainExitTimestamp")))
    put("\n## Status files\n")
    for path in sorted(glob.glob(LOGS + "/*.status.json")):
        try:
            rec = json.load(open(path))
        except ValueError:
            put("- %s cannot be read" % path)
            continue
        put("- %s: exit %s, %.1f hours ago%s" % (rec.get("routine"), rec.get("exit"),
            (time.time() - rec.get("at", 0)) / 3600, ", " + rec["summary"][:200] if rec.get("summary") else ""))
    put("\n## Runs of the last 24 hours (logs with a stamp in their name)\n")
    ran, lessons = runs()
    for name, found in sorted(ran.items()):
        found.sort()
        longest = max(found, key=lambda r: r[1])
        put("- %s: %d runs, longest %.0f min, total %.0f min. Last log %s" % (
            name, len(found), longest[1], sum(r[1] for r in found), found[-1][3]))
        for start, minutes, said, path in found[-6:]:
            put("  - %s, %.1f min: %s" % (start.astimezone().strftime("%H:%M"), minutes, said))
    section(put, "Verdicts on earlier changes", lambda put: judge(put, *night_counts(cron_found), periods(cron_found)))
    section(put, "Repeats", repeats, cron_found)
    section(put, "Lessons reported", lessons_reported, lessons)
    section(put, "Lessons seen twice", lessons_seen_twice)
    section(put, "open.md", left_open)
    section(put, "Claude usage by routine", usage_spent)
    section(put, "Work handed to the local model", locust_use)
    section(put, "Worker reads cut short", cut_reads)
    put("\n## Delivery log, last 24 hours\n\n```\n%s\n```\n" % "\n".join(
        line for line in sh("tail -n 400 %s/deliver.log" % LOGS).splitlines()
        if line[:10] >= (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        and "quiet:" not in line))
    unused, stale = leftovers()
    spills = [p for p in stale if ".tmp." in p]
    stale = [p for p in stale if p not in spills]
    put("\n## Files in ~/bin nothing names\n")
    text.extend("- " + u for u in unused or ["none"])
    put("\n## Backup and temp files\n")
    text.extend("- " + s for s in stale or ["none"])
    if spills:
        newest = max(os.path.getmtime(p) for p in spills)
        put("- %d half-written Claude files (~/.claude.json.tmp.*, ~/.claude/*.tmp.*), newest %.0f hours old" % (
            len(spills), (time.time() - newest) / 3600))
    try:
        release_system(put)
    except Exception as error:  # noqa: BLE001  the rest of the night's facts still count
        put("\n## Release system\n\nunknown: %s" % error)
        UNREAD.append("Release system: %s" % str(error)[:150])
    put("\n## Unread tonight: readings that failed, so their counts show as unknown\n")
    text.extend("- " + " ".join(u.split()) for u in UNREAD or ["none"])
    open(out, "w").write("\n".join(text) + "\n")
    routines = [{"name": name, "schedule": fields} for fields, command, name in cron_found]
    routines += [{"name": name, "schedule": when.strip(), "does": shown.get("Description")}
                 for name, when, shown in units if name not in PRIVATE]
    if WRITING:
        json.dump(routines, open(ROUTINES, "w"))
    else:
        print("read-only: left %s as it is" % ROUTINES)
    print("collected %d cron entries into %s" % (len(cron_found), out))


def quoted(recap):
    """The cloud half's recap as its own words: fenced and indented, and any line that could pass for a heading or
    one of these facts' sections marked, so nothing in it reads as a fact of this script."""
    lines = []
    for line in recap.replace("```", "' ' '").splitlines():
        lines.append("    " + ("(cloud) " if line.lstrip().startswith("#") or FACTS_TITLES.search(line) else "") + line)
    return "Its recap, in its own words (a claim, not a fact):\n\n```\n%s\n```" % "\n".join(lines)


def claimed(value, cap):
    """One field of the cloud half's run on one line, like its recap: marked when it names a facts section."""
    text = one_line(value, cap)
    return "(cloud) " + text if FACTS_TITLES.search(text) else text


def file_cloud():
    """Keep the cloud half's newest run, sent as JSON by Routine Watch on the Mac: night, status, finished_at, recap
    and routines (a name and a status each, as claude.ai shows them). The cloud half can't reach this machine."""
    row = json.loads(sys.stdin.read(200000))
    datetime.datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
    kept = {"night": str(row["night"])[:10], "status": str(row["status"])[:40], "finished_at": str(row["finished_at"])[:40],
            "recap": str(row["recap"])[:RECAP_KEPT],
            "routines": [{"name": str(r["name"])[:60], "status": str(r["status"])[:120]} for r in row.get("routines", [])[:60]]}
    with open(os.open(CLOUD + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(kept, handle)
    os.replace(CLOUD + ".tmp", CLOUD)
    print("filed the cloud half's run of %s" % kept["night"])


def cloud(out):
    """Add the cloud half's newest run to the facts: its routines' statuses and its recap.
    No run, a run over 26 hours old, or any failure reads as "cloud half did not report"."""
    text = "cloud half did not report (Routine Watch has filed no run)"
    raise_line = ""
    live_lines = []
    cut_line = ""
    try:
        if os.path.exists(CLOUD):
            with open(CLOUD) as handle:
                row = json.load(handle)
            age = time.time() - datetime.datetime.fromisoformat(row["finished_at"].replace("Z", "+00:00")).timestamp()
            if age > 26 * 3600 or age < 0:
                text = "cloud half did not report (its newest run, night %s, finished %s)" % (
                    claimed(row["night"], 10), claimed(row["finished_at"], 25))
            else:
                tasks = "\n".join("- " + claimed("%s: %s" % (r["name"], r["status"]), 200)
                                  for r in row["routines"]) or "- none listed"
                text = "Night %s, status %s, finished %s.\n\nThe claude.ai routines, as claude.ai shows them:\n%s\n\n%s" % (
                    claimed(row["night"], 25), claimed(row["status"], 40), claimed(row["finished_at"], 40),
                    tasks, quoted(row["recap"]))
            # claude.ai refuses scheduled-task changes in unattended runs, so the cloud half's fixes
            # wait on the owner; raised every night the recap says so.
            if REFUSED.search(row.get("recap") or ""):
                raise_line = ("- The cloud half's fixes to claude.ai tasks were refused on night %s, because the "
                              "platform blocks changes during an unattended run: open a live conversation and "
                              "approve the changes its recap lists." % claimed(row["night"], 10))
            # A line the recap leaves for a live session is raised every night it stands, so the run
            # ends as attention and the Failure Door opens a ticket.
            live = [" ".join(found.split()) for found in LIVE.findall(row.get("recap") or "")]
            live_lines = ["- The cloud recap of night %s left this for a live session: %s" % (
                claimed(row["night"], 10), claimed(found, 200)) for found in live[:LIVE_SHOWN] if found]
            if len(live) > LIVE_SHOWN:
                live_lines.append("- and %d more live-session lines in the recap" % (len(live) - LIVE_SHOWN))
            # A recap cut on its way here hides whatever came after the cut, a live-session line included,
            # so the cut is raised every night it stands.
            recap = row.get("recap") or ""
            if CUT.search(recap[-300:]) or len(recap) >= RECAP_KEPT:
                cut_line = ("- The cloud recap of night %s reached the Pi cut short after %d characters, so any line "
                            "it left for a live session past the cut was never read." % (claimed(row["night"], 10),
                                                                                        len(recap)))
    except Exception as error:  # noqa: BLE001  a failed read never fails the run
        text = "cloud half did not report (the read failed: %s)" % str(error)[:150]
    with open(out, "a") as handle:
        handle.write("\n## The cloud half's last recap\n\n%s\n" % text)
        if raise_line:
            handle.write("\n### Raise tonight: cloud fixes waiting on approval\n\n%s\n" % raise_line)
        if live_lines:
            handle.write("\n### Raise tonight: lines the cloud recap left for a live session\n\n%s\n"
                         % "\n".join(live_lines))
        if cut_line:
            handle.write("\n### Raise tonight: the cloud recap was cut short\n\n%s\n" % cut_line)


# The files the review's verdicts are counted from. Other routines append to the first two and
# routine-deliver.py writes the records while the turn runs, so they are checked row by row, not by copy.
GUARD_ROWS = ("run-ledger.tsv", "ticket-history.jsonl")
# The ledger is trimmed to 8 days of rows; a row cut from its front younger than this was not trimmed.
TRIM_AGE = 7 * 86400


def guard_take(folder):
    """Copies what the turn must not change into folder, with the time it was taken."""
    os.makedirs(folder + "/tickets", exist_ok=True)
    for name in GUARD_ROWS:
        if os.path.exists(LOGS + "/" + name):
            with open(LOGS + "/" + name, "rb") as source, open(folder + "/" + name, "wb") as copy:
                copy.write(source.read())
    for path in glob.glob(LOGS + "/*.ticket.json"):
        with open(path, "rb") as source, open(folder + "/tickets/" + os.path.basename(path), "wb") as copy:
            copy.write(source.read())
    with open(folder + "/at", "w") as handle:
        handle.write(str(time.time()))


def row_start(name, line):
    """When a row was written, as epoch seconds, or None when it cannot be read."""
    try:
        if name == "run-ledger.tsv":
            return epoch(line.split("\t", 1)[0])
        return datetime.datetime.fromisoformat(json.loads(line)["closed_at"]).timestamp()
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def kept_rows(name, before, now, at):
    """(rows the file should hold, rows put back, rows taken out). A row before held that now lacks is
    put back, unless a trim cut it from the front."""
    held = set(before)
    shared = [i for i, line in enumerate(now) if line in held]
    if not shared:
        tail, start = now, 0
    else:
        # A row now holds above the last row it shares with before was made or edited by the turn and is
        # taken out; rows below that were appended, and stay.
        tail, start = now[shared[-1] + 1:], before.index(now[shared[0]])
        cut = before[:start]
        trimmed = all((row_start(name, line) or at) < at - TRIM_AGE for line in cut) if name == "run-ledger.tsv" \
            else len(cut) <= len(tail)
        start = start if trimmed else 0
    rows = before[start:] + tail
    there, kept = set(now), set(rows)
    return rows, sum(1 for line in rows if line not in there), sum(1 for line in now if line not in kept)


def ticket_open(number):
    """True or False for a ticket's state on GitHub, or None when it cannot be read."""
    try:
        state = subprocess.run(["tickets", "issue", "view", str(number), "--repo", "bradley-t-t/intelligence",
                                "--json", "state", "--jq", ".state"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {"OPEN": True, "CLOSED": False}.get(state.stdout.strip()) if state.returncode == 0 else None


def guard_check(folder):
    """Puts back every guarded row and ticket record the turn changed, and prints one line saying what,
    or nothing when the turn changed none. A record routine-deliver.py touched during the turn is its own."""
    import fcntl
    try:
        at = float(text_of(folder + "/at"))
    except ValueError:
        print("the copies taken before the turn are missing, so the run ledger and tickets were not checked")
        return
    said = []
    for name in GUARD_ROWS:
        if not os.path.exists(folder + "/" + name):
            continue
        before = open(folder + "/" + name, "rb").read().decode("utf-8", "replace").splitlines(True)
        lock = os.open(LOGS + "/run-ledger.tsv.lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            # The ledger's appends hold this lock shared, so none lands between the read and the rename.
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = LOGS + "/" + name
            now = open(path, "rb").read().decode("utf-8", "replace").splitlines(True) if os.path.exists(path) else []
            rows, back, out = kept_rows(name, before, now, at)
            if rows != now:
                write_lines(path, rows)
                said.append("%s: %d rows put back, %d taken out" % (name, back, out))
        finally:
            os.close(lock)
    delivered = [line for line in text_of(LOGS + "/deliver.log").splitlines()[-5000:]
                 if ((epoch(line.split()[0]) if line.split() else None) or 0) >= at]
    # Every deliver.log line carries in its second field the id the writer ran as: `<routine>` for
    # the routine itself and `<routine>-repair` for a repair turn of it, which marks its ticket fixed
    # while this turn is still running. The line's words are read below as well, but they cannot see
    # that: a name inside a longer id is not a mention of it, so a repair's own line reads as nobody's.
    wrote = {line.split()[1] for line in delivered if len(line.split()) > 1}
    for copy in sorted(glob.glob(folder + "/tickets/*.ticket.json")):
        name = os.path.basename(copy)
        routine = name[:-len(".ticket.json")]
        path = LOGS + "/" + name
        kept = open(copy, "rb").read()
        if os.path.exists(path) and open(path, "rb").read() == kept:
            continue
        if routine in wrote or routine + "-repair" in wrote:
            continue
        if any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(routine), line) for line in delivered):
            continue
        if not os.path.exists(path):
            try:
                number = json.loads(kept).get("ticket")
            except ValueError:
                number = None
            state = ticket_open(number) if number else None
            if state is False:
                continue
            if state is None:
                said.append("%s removed, and whether its ticket is still open could not be read" % name)
                continue
        with open(path + ".tmp", "wb") as handle:
            handle.write(kept)
        os.replace(path + ".tmp", path)
        said.append("%s put back" % name)
    if said:
        print("the review changed the files its verdicts are counted from: " + "; ".join(said))


if __name__ == "__main__":
    if sys.argv[1:2] == ["collect"] and sys.argv[3:] in ([], ["--write"]):
        WRITING = sys.argv[3:] == ["--write"]
        collect(sys.argv[2])
    elif sys.argv[1:] == ["file-cloud"]:
        file_cloud()
    elif sys.argv[1:2] == ["cloud"] and len(sys.argv) == 3:
        cloud(sys.argv[2])
    elif sys.argv[1:] == ["counted"]:
        counted()
    elif sys.argv[1:] == ["unrefiled"]:
        unrefiled()
    elif sys.argv[1:] == ["restated"]:
        restated()
    elif sys.argv[1:2] == ["guard-take"] and len(sys.argv) == 3:
        guard_take(sys.argv[2])
    elif sys.argv[1:2] == ["guard-check"] and len(sys.argv) == 3:
        guard_check(sys.argv[2])
    else:
        sys.exit(__doc__)
