#!/usr/bin/env python3
"""Counts what is left of a thing the owner had removed, in the places this Pi can already read.

Driven by removed.tsv beside it, one line per entry of his Removed things note: a line lands by pull
request, so the system that sweeps is never the one that decides what counts as removed. This reading
removes nothing and writes nothing - it says, per line, how many hits are left and where, so a line
that goes from one hit to zero is a loop closing and a line that goes from zero to one is a return.

`devices` is read out of Device Guard's own state file rather than by probing again: its probes already
collect the crontabs, units, LaunchAgents, login items, scheduled tasks, run keys, Startup folders,
services, apps, listening programs and hidden executables of the Mac, this Pi and the PC every run.
`claude-ai` is reported and never swept: no run here is admitted to that account.
"""

import datetime
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
REMOVED_PATH = os.path.join(BASE, "removed.tsv")
STATE_PATH = os.path.join(BASE, "state.json")

# The places this reading can read today, and the file each one is read from. The rest of the
# vocabulary in removed.tsv - repos, supabase, vercel, docs - needs a call this reading does not make
# yet, and is listed as not read rather than counted as zero, because an unread place is not a clean
# one.
PI_ROUTINE_FILES = {
    "run-ledger": os.path.expanduser("~/routine-logs/run-ledger.tsv"),
    "jobs": os.path.expanduser("~/job-watch/jobs.json"),
    "offbox": os.path.expanduser("~/offbox-watch/offbox.json"),
    "crontab.reviewed": os.path.join(BASE, "crontab.reviewed"),
    "units.reviewed": os.path.join(BASE, "units.reviewed"),
}
READABLE = {"devices", "pi-routines"}
NEVER_SWEPT = {"claude-ai"}

# The run ledger is append-only history, so a row from before the removal is a record of the thing
# having run, not the thing still running. Only a row inside this window is a hit; anything older is
# what the removal was for. Counting history as a leftover is the crying-wolf failure this reading
# exists to avoid.
LEDGER_WINDOW_HOURS = 24


def lines():
    """Each line of removed.tsv as (id, removed_on, terms, places, kept)."""
    out = []
    with open(REMOVED_PATH) as handle:
        for line in handle:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) != 5:
                continue
            out.append((parts[0], parts[1], [t.strip().lower() for t in parts[2].split(",") if t.strip()],
                        [p.strip() for p in parts[3].split(",") if p.strip()], parts[4]))
    return out


def device_hits(terms):
    """Every item in Device Guard's last reading of any device that holds one of the terms."""
    try:
        with open(STATE_PATH) as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return None
    hits = []
    for name, entry in sorted(state.get("devices", {}).items()):
        for list_name, items in sorted(entry.get("last", {}).get("lists", {}).items()):
            for item in items:
                low = item.lower()
                for term in terms:
                    if term in low:
                        hits.append("%s %s: %s" % (name, list_name, item[:120]))
                        break
    return hits


def fresh_ledger_row(line, now):
    """True when a run-ledger row started inside the window. A row whose time cannot be read is kept,
    so a format change shows up as a hit to look at rather than as a silent zero."""
    stamp = line.split("\t")[0].strip()
    try:
        when = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return (now - when).total_seconds() <= LEDGER_WINDOW_HOURS * 3600


def ledger_subject(line):
    """The part of a run-ledger row that says what ran: its routine column. The row's last column is
    that routine's own status message, free prose that may name anything - including a thing it is
    reporting as left somewhere a reading here cannot reach - so searching it turns every report of a
    leftover into a leftover of its own, filed against the wrong place. A row with no routine column is
    read whole, so a format change shows up as a hit to look at rather than as a silent zero."""
    parts = line.split("\t")
    if len(parts) < 2:
        return line
    return parts[1]


def routine_hits(terms):
    """Every line of the Pi's own routine records that holds one of the terms. A run-ledger row counts
    only when its routine column names the thing; the other records are registrations, so they are read
    whole."""
    hits = []
    now = datetime.datetime.now(datetime.timezone.utc)
    for label, path in sorted(PI_ROUTINE_FILES.items()):
        try:
            with open(path, errors="replace") as handle:
                text = handle.read()
        except OSError:
            # A record that cannot be read is said so, never counted as a clean zero.
            hits.append("%s: could not be read at %s" % (label, path))
            continue
        for line in text.splitlines():
            low = (ledger_subject(line) if label == "run-ledger" else line).lower()
            if not any(term in low for term in terms):
                continue
            if label == "run-ledger" and not fresh_ledger_row(line, now):
                continue
            hits.append("%s: %s" % (label, line.strip()[:120]))
    return hits


def main(argv):
    rows, total = [], 0
    for entry_id, removed_on, terms, places, kept in lines():
        hits, unread = [], []
        for place in places:
            if place in NEVER_SWEPT:
                unread.append("%s (never swept from here)" % place)
            elif place == "devices":
                found = device_hits(terms)
                if found is None:
                    unread.append("devices (no device guard state to read)")
                else:
                    hits += found
            elif place == "pi-routines":
                hits += routine_hits(terms)
            else:
                unread.append(place)
        total += len(hits)
        rows.append({"id": entry_id, "removed_on": removed_on, "hits": hits,
                     "places_not_read": unread, "kept_on_purpose": kept})
    if argv[:1] == ["--json"]:
        print(json.dumps({"total_hits": total, "lines": rows}, indent=2))
        return 0
    print("removed sweep: %d line(s), %d hit(s) in the places read (%s)" % (
        len(rows), total, ", ".join(sorted(READABLE))))
    for row in rows:
        print("  %-30s %d hit(s)%s" % (row["id"], len(row["hits"]),
              "" if not row["places_not_read"] else "  not read: " + ", ".join(row["places_not_read"])))
        for hit in row["hits"]:
            print("      hit: %s" % hit)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
