"""How much of the systems drawings check's goal was due and met: the charts it compares."""
import datetime
import json
import os
import sys

from RoutineResultCommandService import run

HOME = os.path.expanduser("~")
# The review's own clone, which routine-review-run.sh keeps at origin/main. A checkout other sessions
# share can be mid-reclone or on another branch at the moment the facts are collected.
REPO = os.environ.get("ROUTINE_REVIEW_REPO", HOME + "/routine-review/intelligence")
SYSTEMS = "error-reporting/services/systems/systems.json"
# Days before the day's passes a chart whose files are on the Mac may last have been compared: the MacBook can
# sleep through a week of passes.
MAC_DAYS = 8


def systems_drawings_check(now):
    """Due is every chart on main at the end of yesterday, the overview included. Met is each one compared by
    yesterday's passes, 6 AM and 6 PM: dated that day, or edited that day and so waiting for the next pass to read
    it as a second reader, or, for a chart whose files are on the Mac, dated within 8 days before it."""
    sys.path.insert(0, os.path.join(REPO, "error-reporting/services/systems"))
    from SystemDrawingService import charts_and_dates
    run("git", "-C", REPO, "fetch", "-q", "origin")
    day = (now.astimezone() - datetime.timedelta(days=1)).date()

    def at(moment_text):
        # Only the commits that changed the register: main also holds commits stamped years in the past (the
        # README rewording of Dec 24, 2026 is dated 2013 to 2019), and a plain --before walk stops at the first
        # of those, which carries a newer register than the moment asked for.
        sha = run("git", "-C", REPO, "rev-list", "-1", "--first-parent", "--before=" + moment_text, "origin/main",
                  "--", SYSTEMS).strip()
        # The register entered main's history only at the rewrite of Dec 22, 2026, so a moment before that
        # reads the first register main holds, which carries the dates the passes before it wrote.
        if not sha:
            sha = (run("git", "-C", REPO, "rev-list", "--first-parent", "--reverse", "origin/main", "--",
                       SYSTEMS).split() or [""])[0]
        if not sha:
            raise RuntimeError("main holds no %s" % SYSTEMS)
        return json.loads(run("git", "-C", REPO, "show", "%s:%s" % (sha, SYSTEMS)))

    start, end = at("%s 00:00" % day), at("%s 23:59:59" % day)
    before = charts_and_dates(start)
    mac = {s["slug"] for s in end["systems"]
           if any(isinstance(f, str) and f.startswith("~") for f in s.get("files", []))}
    misses = []
    found = charts_and_dates(end)
    for slug, (chart, date) in found.items():
        if (date or "") >= day.isoformat() or slug not in before or chart != before[slug][0]:
            continue
        if slug in mac:
            try:
                if (day - datetime.date.fromisoformat(date or "")).days <= MAC_DAYS:
                    continue
            except ValueError:
                pass
        misses.append("%s last compared %s" % (slug, date or "never"))
    return len(found) - len(misses), len(found), misses
