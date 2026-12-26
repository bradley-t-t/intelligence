#!/usr/bin/env python3
"""Counts what is left of a thing the owner had removed, in the places this Pi can already read.

Driven by removed.tsv beside it, one line per entry of the owner's Removed things note: a line lands by pull
request, so the system that sweeps is never the one that decides what counts as removed. This reading
removes nothing - it says, per line, how many hits are left and where. With `hand-over`, which Device
Guard runs after each pass, it also keeps the count per line in removed-state.json and hands each new
hit to one `tooling` ticket, so a thing that comes back is worked by a reviewer instead of being found
by the owner.

`devices` is read out of Device Guard's own state file rather than by probing again: its probes already
collect the crontabs, units, LaunchAgents, login items, scheduled tasks, run keys, Startup folders,
services, apps, listening programs and hidden executables of the Mac, this Pi and the PC every run.
`claude-ai` is reported and never swept: no run here is admitted to that account.
"""

import datetime
import json
import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
REMOVED_PATH = os.path.join(BASE, "removed.tsv")
STATE_PATH = os.path.join(BASE, "state.json")
# This reading's own memory between runs: the hit count per line, so a line going from zero to one is
# seen as a return, and the hits already handed to a ticket, so each one is handed over once.
SWEEP_STATE_PATH = os.path.join(BASE, "removed-state.json")
TICKETS = "bradley-t-t/intelligence"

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

# The owner's Removed things note, as the hourly Claude sync copies it to this Pi. Each top-level entry
# of it must be named by the sixth field of a line, or by a `#not-a-line` line, in removed.tsv: an entry
# the list lacks is a removal nobody would hear about coming back.
NOTE_PATH = os.path.expanduser("~/.claude/memory-notes/removed-things.md")
NOTE_ROW_ID = "removed-things-note"


def lines():
    """Each line of removed.tsv as (id, removed_on, terms, places, kept). A term written `!word` is an
    exclusion: an item holding it is never a hit for that line."""
    out = []
    with open(REMOVED_PATH) as handle:
        for line in handle:
            if line.startswith("#") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) not in (5, 6):
                continue
            out.append((parts[0], parts[1], [t.strip().lower() for t in parts[2].split(",") if t.strip()],
                        [p.strip() for p in parts[3].split(",") if p.strip()], parts[4]))
    return out


def note_keys():
    """Every text in removed.tsv that names an entry of the note: the sixth field of a line, and the
    second field of a `#not-a-line` line."""
    keys = []
    with open(REMOVED_PATH) as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if line.startswith("#not-a-line") and len(parts) >= 2:
                keys.append(parts[1].strip().lower())
            elif not line.startswith("#") and len(parts) == 6 and parts[5].strip():
                keys.append(parts[5].strip().lower())
    return [key for key in keys if key]


def note_gaps():
    """Each top-level entry of the note that no key in removed.tsv names, as the start of its first
    line, or None when the note cannot be read."""
    try:
        with open(NOTE_PATH, errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    if text.startswith("---"):
        text = text.split("---", 2)[-1]
    keys = note_keys()
    gaps = []
    for line in text.splitlines():
        if not line.startswith("- "):
            continue
        low = line.lower()
        if not any(key in low for key in keys):
            gaps.append("note entry with no line: %s" % line[2:122])
    return gaps


def matches(text, terms):
    """True when the text holds a term and none of the line's `!` exclusions."""
    low = text.lower()
    if any(term.startswith("!") and term[1:] in low for term in terms):
        return False
    return any(not term.startswith("!") and term in low for term in terms)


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
                if matches(item, terms):
                    hits.append("%s %s: %s" % (name, list_name, item[:120]))
    return hits


def fresh_ledger_row(line, now, removed_on=""):
    """True when a run-ledger row started inside the window and after the day of the removal, since a
    row from that day is the last run before it. A row whose time cannot be read is kept, so a format
    change shows up as a hit to look at rather than as a silent zero."""
    stamp = line.split("\t")[0].strip()
    try:
        when = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    if removed_on and when.date().isoformat() <= removed_on:
        return False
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


def routine_hits(terms, removed_on=""):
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
            if not matches(ledger_subject(line) if label == "run-ledger" else line, terms):
                continue
            if label == "run-ledger" and not fresh_ledger_row(line, now, removed_on):
                continue
            hits.append("%s: %s" % (label, line.strip()[:120]))
    return hits


def sweep():
    """Every line of removed.tsv with its hits and the places it could not read."""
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
                hits += routine_hits(terms, removed_on)
            else:
                unread.append(place)
        total += len(hits)
        rows.append({"id": entry_id, "removed_on": removed_on, "hits": hits,
                     "places_not_read": unread, "kept_on_purpose": kept})
    gaps = note_gaps()
    rows.append({"id": NOTE_ROW_ID, "removed_on": "-", "hits": gaps or [],
                 "places_not_read": [] if gaps is not None else ["the note (not readable at %s)" % NOTE_PATH],
                 "kept_on_purpose": "-"})
    total += len(gaps or [])
    return rows, total


def ticket_body(due, rows):
    """What the reviewer needs for each returned line: the hits, what is kept on purpose, and the rule."""
    by_id = {row["id"]: row for row in rows}
    parts = ["Things the owner had removed for good are back in places this Pi reads. Each line below is "
             "one entry of `error-reporting/constants/devices/removed.tsv`:\n"]
    for entry_id in sorted({ref.split("|", 1)[0] for ref in due}):
        row = by_id[entry_id]
        if entry_id == NOTE_ROW_ID:
            parts.append("**%s**: entries of the owner's Removed things note that no line of `removed.tsv` "
                         "names. Add a line for each, with the entry's text in its sixth field, or a "
                         "`#not-a-line` line saying why it names nothing a sweep could find." % entry_id)
            parts += ["- `%s`" % ref.split("|", 1)[1] for ref in due if ref.split("|", 1)[0] == entry_id]
            parts.append("")
            continue
        parts.append("**%s** (removed %s)" % (entry_id, row["removed_on"]))
        parts += ["- `%s`" % ref.split("|", 1)[1] for ref in due if ref.split("|", 1)[0] == entry_id]
        if row["kept_on_purpose"].strip() and not row["kept_on_purpose"].strip().startswith("Nothing"):
            parts.append("- Kept on purpose, leave exactly as it is: %s" % row["kept_on_purpose"])
        parts.append("")
    parts.append("For each hit, take out what remains of the removed thing from his code, data, machine files, "
                 "routines and system entries, and never touch the vendor's account or ask for a sign-in. "
                 "Read the place again afterwards and quote it with the hit gone, then find what built it "
                 "back and stop that. A hit that is not the removed thing at all is fixed by a narrower term "
                 "or a kept-on-purpose note in `removed.tsv`, landed by pull request. The sweep names each hit "
                 "once and names it again if it clears and comes back.\n")
    return "\n".join(parts)


def hand_over(rows, now=None, tickets=TICKETS):
    """Keeps the count per line between runs and opens one `tooling` ticket naming each hit no ticket
    has named yet, or comments the new ones on the ticket still open. Returns the text of a problem when
    the ticket could not be written."""
    try:
        with open(SWEEP_STATE_PATH) as handle:
            memory = json.load(handle)
    except (OSError, ValueError):
        memory = {}
    current = {"%s|%s" % (row["id"], hit) for row in rows for hit in row["hits"]}
    # A hit that cleared is forgotten, so the same thing coming back is handed over again.
    asked = [ref for ref in memory.get("asked", []) if ref in current]
    due = sorted(current - set(asked))
    memory["counts"] = {row["id"]: len(row["hits"]) for row in rows}
    memory["checked_at"] = (now or datetime.datetime.now(datetime.timezone.utc)).isoformat()
    problem = None
    if due:
        body = ticket_body(due, rows)
        open_ticket = 0
        if memory.get("ticket"):
            seen = subprocess.run(["tickets", "issue", "view", str(memory["ticket"]), "--repo", tickets,
                                   "--json", "state", "--jq", ".state"], capture_output=True, text=True,
                                  timeout=60)
            if seen.returncode == 0 and seen.stdout.strip() == "OPEN":
                open_ticket = memory["ticket"]
        if open_ticket:
            done = subprocess.run(["tickets", "issue", "comment", str(open_ticket), "--repo", tickets,
                                   "--body-file", "-"], input=body, capture_output=True, text=True, timeout=60)
        else:
            lines = sorted({ref.split("|", 1)[0] for ref in due})
            title = "Removed sweep: %s came back" % ", ".join(lines)
            done = subprocess.run(["tickets", "issue", "create", "--repo", tickets, "--label", "tooling",
                                   "--title", title[:200], "--body-file", "-"], input=body,
                                  capture_output=True, text=True, timeout=60)
            found = re.search(r"/issues/(\d+)", done.stdout)
            if done.returncode == 0 and found:
                memory["ticket"] = int(found.group(1))
        if done.returncode == 0:
            asked += due
            print("removed sweep: handed %d hit(s) to ticket #%d" % (len(due), open_ticket or memory["ticket"]))
        else:
            problem = "The removed sweep could not write its ticket: %s" % (
                done.stderr.strip()[-200:] or "tickets exited %d" % done.returncode)
    memory["asked"] = asked
    tmp = SWEEP_STATE_PATH + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(memory, handle, indent=2)
    os.replace(tmp, SWEEP_STATE_PATH)
    return problem


def main(argv):
    rows, total = sweep()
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
    if argv[:1] == ["hand-over"]:
        problem = hand_over(rows)
        if problem:
            print(problem, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
