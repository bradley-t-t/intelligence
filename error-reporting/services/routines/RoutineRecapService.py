#!/usr/bin/env python3
"""Prints, as JSON, where every routine in the run ledger stands, for the Daily Recap view of the
Systems Index. Reads only; writes nothing.

A routine is broken when its own runs are failing and have not had a clean run since: its newest
run failed, died or never started (twice in a row for one that runs more than twice a day, so a
single blip that the next run clears is not called broken), or an off-Pi routine that reports in
has been silent longer than offbox.json allows. A routine whose newest run ended in `attention`
is `flagged`: it ran and raised something, and the reader decides whether its main job failed.
Everything else is good. A watcher's attention line about another routine is that routine's,
not the watcher's.

Usage: routine-recap.py [YYYY-MM-DD]  (the day the recap is for; default the Central day just ended)."""
import datetime
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

LEDGER = os.path.expanduser("~/routine-logs/run-ledger.tsv")
REGISTRY = os.path.expanduser("~/offbox-watch/offbox.json")
CENTRAL = ZoneInfo("America/Chicago")
BAD = {"fail", "died", "missing"}
LOOK_DAYS = 8
FREQUENT = 14
ABOUT_ANOTHER = re.compile(r"^ROUTINE-STATUS: decision [\w.-]+:")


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
            rows.setdefault(parts[1], []).append((at, parts[2], parts[5] if len(parts) > 5 else ""))

    limits = {}
    try:
        with open(REGISTRY) as handle:
            for entry in json.load(handle):
                hours = entry.get("max_age_hours") or entry.get("fresh_hours")
                if entry.get("how") == "note" and hours:
                    limits[entry["id"]] = hours
    except (OSError, ValueError):
        pass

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
        if streak >= need:
            status = "broken"
        elif rid in limits and silent > limits[rid]:
            status, reason = "broken", "no word from it for %d hours" % silent
        elif newest == "attention" and not ABOUT_ANOTHER.match(reason):
            status = "flagged"
        else:
            status = "good"
        routines.append({
            "id": rid,
            "status": status,
            "runs_day": sum(1 for at, _, _ in runs if start <= at < end),
            "last_at": newest_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "last_outcome": newest,
            "reason": reason if status != "good" else "",
            "bad_in_a_row": streak,
        })

    counts = {s: sum(1 for r in routines if r["status"] == s) for s in ("good", "flagged", "broken")}
    counts["total"] = len(routines)
    print(json.dumps({"day": day.isoformat(), "made": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "counts": counts, "routines": routines}, indent=1))


if __name__ == "__main__":
    main()
