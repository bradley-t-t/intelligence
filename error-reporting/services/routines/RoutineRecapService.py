#!/usr/bin/env python3
"""Prints, as JSON, where every routine in the run ledger stands. index-save.py reads it to find
the routines that need an alert on the Systems Index. Reads only; writes nothing.

A routine is broken when its own runs are failing and have not had a clean run since: its newest
run failed, died or never started (twice in a row for one that runs more than twice a day, so a
single blip that the next run clears is not called broken), or an off-Pi routine that reports in
has been silent longer than offbox.json allows. A failure is over once a Failure Door ticket for the
routine closed as done after it and none is open, because a clean run is what closes one: some
routines, such as the privacy sweep, write their failures to the ledger and never a clean run. A
routine whose newest run ended in `attention` is `flagged`: it ran and raised something, and the
reader decides whether its main job failed.
Everything else is good. A watcher's attention line about another routine is that routine's,
not the watcher's.

Every verdict is then compared with the tickets the Failure Door holds open (label
`routine-repair`). A routine the ledger calls good while the door still holds a ticket for it is
`flagged` with that ticket as its reason, so the reader weighs it and a good verdict never hides an
open failure. A watcher's ticket about another routine is that routine's. When the tickets cannot
be read, `door.read` is false and the comparison did not happen.

A result in Job Watch's results.json with `alert` true is listed beside the routines, under its own id, for work that no
run in the ledger speaks for: broken once its look has failed as often as opens a ticket or can no longer see it, and
good again when the look passes.

Usage: routine-recap.py [YYYY-MM-DD]  (the day the recap is for; default the Central day just ended)."""
import datetime
import json
import os
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

LEDGER = os.path.expanduser("~/routine-logs/run-ledger.tsv")
RENAMED = {"daily-maintenance": "portfolio-speed-scores", "mac-supabase-cli-agent": "mac-cli-runner",
           "browser-blocks": "nightly-routine-review"}
REGISTRY = os.path.expanduser("~/offbox-watch/offbox.json")
CENTRAL = ZoneInfo("America/Chicago")
BAD = {"fail", "died", "missing"}
LOOK_DAYS = 8
FREQUENT = 14
ABOUT_ANOTHER = re.compile(r"^ROUTINE-STATUS: (?:decision [\w.-]+:|attention [\w.-]+: met \d+ of \d+ of its goal\b)")
TICKETS = "bradley-t-t/intelligence"
DOOR_LABEL = "routine-repair"
RESULTS = os.path.expanduser("~/job-watch/results.json")
RESULT_STATE = os.path.expanduser("~/job-watch/results-state.json")
NAMED = re.compile(r"^routine:\s*([\w.-]+)\s*$", re.M)


def door_tickets(known, state="open"):
    """The Failure Door's open or closed tickets by routine id, or None when they cannot be read."""
    try:
        done = subprocess.run(["tickets", "issue", "list", "--repo", TICKETS, "--label", DOOR_LABEL,
                               "--state", state, "--limit", "500", "--json",
                               "number,title,body,closedAt,stateReason"],
                              capture_output=True, text=True, timeout=60)
        issues = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        issues = None
    if issues is None:
        print("routine-recap: could not read the Failure Door tickets", file=sys.stderr)
        return None
    held = {}
    for issue in issues:
        named = NAMED.search(issue.get("body") or "")
        if not named:
            continue
        rid = named.group(1)
        title = issue.get("title") or ""
        if title.startswith(rid + ": "):
            title = title[len(rid) + 2:]
        other = re.match(r"([\w-]+):\s", title)
        if other and other.group(1).lower() in known:
            rid = other.group(1).lower()
            title = title[other.end():]
        held.setdefault(rid, []).append({"number": issue["number"], "title": title,
                                         "closed": issue.get("closedAt") or "",
                                         "done": str(issue.get("stateReason") or "").upper() == "COMPLETED"})
    return held


def alerting_results(now):
    """One row, shaped like a routine's, for each result set to alert that Job Watch has looked at."""
    try:
        with open(RESULTS) as handle:
            book = json.load(handle)
        with open(RESULT_STATE) as handle:
            state = json.load(handle)
    except (OSError, ValueError) as error:
        print("routine-recap: could not read Job Watch's results: %s" % error, file=sys.stderr)
        return []
    found = []
    for rid, one in sorted(book["results"].items()):
        was = state.get(rid)
        if not one.get("alert") or not was:
            continue
        seen = datetime.datetime.fromtimestamp(was["seen"], datetime.timezone.utc)
        silent = (now - seen).total_seconds() / 3600
        wrong = "; ".join(was.get("wrong") or [])
        if not wrong or was["fails"] < (1 if one.get("read") else book["times"]):
            wrong = ""
        if silent > book["read_hours" if one.get("read") else "look_hours"]:
            wrong = "nothing has been able to see its result for %d hours" % silent
        found.append({
            "id": rid,
            "status": "broken" if wrong else "good",
            "runs_day": 0,
            "last_at": seen.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_outcome": "fail" if wrong else "ok",
            "noted": False,
            "reason": "%s: %s" % (one["name"], wrong) if wrong else "",
            "shows": one["shows"],
            "bad_in_a_row": was["fails"],
            "open_tickets": [],
        })
    return found


def parse(stamp):
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def main():
    now = datetime.datetime.now(datetime.timezone.utc)
    if len(sys.argv) > 1:
        day = datetime.date.fromisoformat(sys.argv[1])
    else:
        day = now.astimezone(CENTRAL).date() - datetime.timedelta(days=1)
    start = datetime.datetime.combine(day, datetime.time(), CENTRAL)
    end = start + datetime.timedelta(days=1)
    since = now - datetime.timedelta(days=LOOK_DAYS)

    rows = {}
    with open(LEDGER) as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3 or parts[2] == "skip":
                continue
            try:
                at = parse(parts[0])
            except ValueError:
                continue
            if at < since:
                continue
            rows.setdefault(RENAMED.get(parts[1], parts[1]), []).append((at, parts[2], parts[5] if len(parts) > 5 else ""))

    limits = {}
    try:
        with open(REGISTRY) as handle:
            for entry in json.load(handle):
                hours = entry.get("max_age_hours") or entry.get("fresh_hours")
                if entry.get("how") == "note" and hours:
                    limits[entry["id"]] = hours
    except (OSError, ValueError):
        pass

    held = door_tickets(set(rows))
    closed = door_tickets(set(rows), "closed")
    disagreed = 0
    routines = []
    for rid in sorted(rows):
        runs = sorted(rows[rid])
        newest_at, newest, reason = runs[-1]
        streak = 0
        for _, outcome, _ in reversed(runs):
            if outcome not in BAD:
                break
            streak += 1
        week = sum(1 for at, _, _ in runs if at >= now - datetime.timedelta(days=7))
        need = 2 if week > FREQUENT else 1
        silent = (now - newest_at).total_seconds() / 3600
        failed_at = newest_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        over = any(t["done"] and t["closed"] > failed_at for t in (closed or {}).get(rid, []))
        if streak and over and not (held or {}).get(rid):
            streak = 0
            newest = "recovered"
        if streak >= need:
            status = "broken"
        elif rid in limits and silent > limits[rid]:
            status, reason = "broken", "no word from it for %d hours" % silent
        elif newest == "attention" and not ABOUT_ANOTHER.match(reason):
            status = "flagged"
        else:
            status = "good"
        tickets = (held or {}).get(rid, [])
        if status == "good" and tickets:
            status, disagreed = "flagged", disagreed + 1
            reason = "; ".join("Failure Door ticket #%d is still open: %s" % (t["number"], t["title"])
                               for t in tickets)
        routines.append({
            "id": rid,
            "status": status,
            "runs_day": sum(1 for at, _, _ in runs if start <= at < end),
            "last_at": newest_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_outcome": newest,
            "noted": rid in limits,
            "reason": reason if status != "good" else "",
            "bad_in_a_row": streak,
            "open_tickets": [t["number"] for t in tickets],
        })

    routines += [row for row in alerting_results(now) if row["id"] not in rows]
    counts = {s: sum(1 for r in routines if r["status"] == s) for s in ("good", "flagged", "broken")}
    counts["total"] = len(routines)
    print(json.dumps({"day": day.isoformat(), "made": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "counts": counts, "routines": routines,
                      "door": {"read": held is not None and closed is not None,
                               "open": sum(len(t) for t in (held or {}).values()),
                               "good_with_ticket": disagreed}}, indent=1))


if __name__ == "__main__":
    main()
