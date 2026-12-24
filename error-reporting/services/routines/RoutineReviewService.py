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
import datetime
import glob
import json
import os
import re
import sys
import time

from RoutineReviewCloudService import cloud, file_cloud
from RoutineReviewCountService import night_counts
from RoutineReviewGuardService import guard_check, guard_take
from RoutineReviewLedgerService import counted, cron, ledger, periods, runs, timers
from RoutineReviewLessonService import (
    DROPPED, TWICE_RAISE, WAITING, WAITING_RAISE, lesson_homes, lesson_landed, lessons_reported, lessons_seen_twice,
    waiting_late, waiting_raise,
)
from RoutineReviewOpenService import AGES, OPEN_RAISE, left_open, open_late
from RoutineReviewReleaseService import release_system
import RoutineReviewStateService as review_state
from RoutineReviewStateService import DAY, HOME, LOGS, PRIVATE, REPO, UNREAD, epoch, records, sh, text_of
from RoutineReviewUsageService import cut_reads, locust_use, usage_spent
from RoutineReviewVerdictService import judge, unrefiled

ROUTINES = HOME + "/routine-review/routines.json"
# The Raise tonight sections the review can clear in the very run they are raised in: it drops a lesson with
# LESSON-DROPPED, lands one in its file, makes one a rule, and rewrites open.md. The facts are collected before
# the turn, so run.sh reads each of these again afterwards (restated) and puts what is left in their place.
# Each label is also the section's heading in the facts, so the two cannot drift apart.
RESTATED_RAISES = (WAITING_RAISE, TWICE_RAISE, OPEN_RAISE)


def leftovers():
    """Files in ~/bin that nothing names or imports and installed.tsv does not list, and backup or temp files left around."""
    reach = sh("crontab -l") + "\n" + sh("cat /etc/systemd/system/*.service 2>/dev/null")
    sources = []
    for pattern in ("bin/*", "lib/*", "*/*.py", "*/*.sh", "*/*.md", "voice-assistant/*/*.py"):
        for path in glob.glob("%s/%s" % (HOME, pattern)):
            if os.path.isfile(path) and os.path.getsize(path) < 2_000_000 and "/privacy-sweep/" not in path:
                sources.append((path, open(path, errors="ignore").read()))
    rows = sh("git -C %s show 'origin/main:error-reporting/constants/routines/installed.tsv'" % REPO).splitlines()
    installed = {line.split("\t")[-1].strip() for line in rows if not line.startswith("#")}
    unused = []
    for path in sorted(glob.glob(HOME + "/bin/*")):
        base = os.path.basename(path)
        if not os.path.isfile(path) or base in reach or path in installed:
            continue
        stem = base.removesuffix(".py")
        # A part is named by its module, never its file: `import X`, `from X import`, or importlib with "X".
        named = re.compile(r"\bimport ([\w. ]+,)* *{0}\b|\bfrom {0} import\b|"
                           r"\b(import_module|__import__|spec_from_file_location)\(\s*['\"]{0}['\"]".format(re.escape(stem)))
        if not any(p != path and (base in text or named.search(text))
                   for p, text in sources):
            unused.append(base)
    stale = [p for pattern in ("*/*.bak*", "bin/*.bak*", ".claude/*.bak*", ".claude.json.tmp.*", ".claude/*.tmp.*")
             for p in glob.glob("%s/%s" % (HOME, pattern))]
    return unused, stale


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
    if review_state.WRITING:
        json.dump(routines, open(ROUTINES, "w"))
    else:
        print("read-only: left %s as it is" % ROUTINES)
    print("collected %d cron entries into %s" % (len(cron_found), out))


if __name__ == "__main__":
    if sys.argv[1:2] == ["collect"] and sys.argv[3:] in ([], ["--write"]):
        review_state.WRITING = sys.argv[3:] == ["--write"]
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
