#!/usr/bin/env python3
"""Decides which tickets an Error Monitor turn may work, so a Claude session starts only for what needs one.

    ErrorMonitorQueueService.py sync    keeps the waiting list, closes what a script can prove, prints the counts
    ErrorMonitorQueueService.py peek    the turn that is due now, as JSON, or nothing
    ErrorMonitorQueueService.py take    the same, and records that the turn started

A site error starts a turn at once, at most SITE_TURNS in a day. Everything else waits for one turn a night of at
most TURN_TICKETS tickets, and gets there only when its harm shows from outside the routine that reported it: Job
Watch, the stall count or Ship Watch opened the ticket, or the owner said it himself. A fault that broke no result goes on the
waiting list, where it is dropped after LISTED_DAYS."""
import datetime
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, os.pardir, "tickets")]
from TicketRecheckService import CHECK_BACK_DAYS, RESTARTS, WAITS, due, moment, recheck_at, waiting_from
try:
    import tickets
except ImportError:
    import TicketService as tickets

TURNS = HOME + "/routine-logs/error-monitor.turns.json"
CENTRAL = ZoneInfo("America/Chicago")
LANES = ("auto-report", "maintenance", "tooling")
LISTED = "waiting-list"
LISTED_DAYS = 14
TURN_TICKETS, STALLED_TICKETS = 8, 2
USE_RECHECK_DAYS = 2  # how long a correction waits for more use before its count is read again
SITE_TURNS = 6
# The night turn starts in these hours, Central: after the evening reviews have filed, before the morning reports.
NIGHT_FROM, NIGHT_UNTIL = 23, 5
DEAD_CLAIM_MINUTES = 90
# A re-check due this long stands with new harm. The nightly review calls one missed at 72 hours, so a night is left.
RECHECK_TURN_HOURS = 48
# Each of these waits for somebody else.
ELSEWHERE = {"needs-approval", "handed-off", "in-pr"}
# With any of these a tooling ticket is already in somebody's hands, so it never goes on the list.
HELD = ELSEWHERE | {"auto-report", "maintenance", "in-progress", "unresolved", "stalled", "exhausted"}
# A site that is down or was broken by a release is in front of visitors, whatever label it was filed under.
SITE_DOWN = re.compile(r"\(job:outage-|^ship: (?:live load|ship:smoke|ship:deploy)\b")
# Ship Watch files a ticket only for work that did not reach main or did not go live, so each one shows its harm.
UNSHIPPED = "ship: "
BROKE_A_RESULT = re.compile(r"\((?:job|stall):[\w.-]+\)\s*$")
OWNER_SAID = {"answered", "approved"}


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def reached(row):
    """Whether a tooling ticket has shown its harm from outside, or carries the owner's own word."""
    return bool(set(row["labels"]) & OWNER_SAID or BROKE_A_RESULT.search(row["title"])
                or SITE_DOWN.search(row["title"]) or row["title"].startswith((UNSHIPPED, tickets.CORRECTION)))


def rank(row, said, at):
    """The order the night turn takes tickets in, lowest first, and the longest waiting first within each. No kind of
    new harm goes ahead of another, or a night full of one kind would keep the other waiting for as long as it came.
    A re-check goes after them until it is RECHECK_TURN_HOURS late, or nights full of new harm would keep it waiting
    the same way. `said` is the ticket's comments as (time, body), oldest first."""
    labels = set(row["labels"])
    if labels & OWNER_SAID:
        return 0
    if "unresolved" not in labels or "stalled" in labels:
        return 1
    late = at - recheck_at(row["updated_at"], said, labels)
    return 1 if late >= datetime.timedelta(hours=RECHECK_TURN_HOURS) else 2


def retired():
    """What names each machine Device Guard has retired: its ticket has nothing to re-check until it returns."""
    def read(*parts):
        try:
            with open(os.path.join(HOME, *parts)) as handle:
                return json.load(handle) or {}
        except (OSError, ValueError):
            return {}
    names = {name for name, entry in (read("device-guard", "state.json").get("devices") or {}).items()
             if isinstance(entry, dict) and entry.get("retired")}
    hosts = {urlsplit(site.get("url") or "").netloc for site in read("uptime-monitor", "config.json").get("sites") or []
             if site.get("device") in names}
    return [one.lower() for one in names | hosts if one]


def queue(at):
    """The open tickets a turn may take now, as (site errors, the night's)."""
    rows = tickets.rows([("state", "eq.open"), ("labels", "ov." + tickets.quoted(LANES))], 1000, "created_at.asc")
    gone = retired()
    parked = {row["number"] for row in due(tickets, at)
              if not any(one in (row["title"] + " " + (row["body"] or "")).lower() for one in gone)}
    site, night = [], []
    for row in rows:
        labels = set(row["labels"])
        quiet = at - moment(row["updated_at"])
        if labels & ELSEWHERE or LISTED in labels:
            continue
        if "in-progress" in labels:
            if quiet < datetime.timedelta(minutes=DEAD_CLAIM_MINUTES):
                continue
        elif "exhausted" in labels:
            if quiet < datetime.timedelta(days=CHECK_BACK_DAYS):
                continue
        elif "unresolved" in labels and "stalled" not in labels and row["number"] not in parked:
            continue
        fresh = "unresolved" not in labels
        if fresh and ("auto-report" in labels or SITE_DOWN.search(row["title"])):
            site.append(row)
        elif "tooling" not in labels or not fresh or "in-progress" in labels or reached(row):
            night.append(row)
    # By the start of the wait that Job Watch measures, not the day it was opened: an old ticket sent back today would
    # otherwise go ahead of one that has waited since yesterday.
    found = tickets.comments([row["number"] for row in night]) if night else {}
    said = {number: [(c["created_at"], c["body"] or "") for c in comments] for number, comments in found.items()}
    return site, sorted(night, key=lambda row: (
        rank(row, said[row["number"]], at), moment(waiting_from(row["created_at"], said[row["number"]]))))


def started():
    try:
        with open(TURNS) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def turn(at):
    """The turn that is due now, or None. Site errors go first; the night's tickets wait for the night."""
    site, night = queue(at)
    held = started()
    if site and len([one for one in held.get("site", []) if at.timestamp() - one < 86400]) < SITE_TURNS:
        return {"lane": "site", "tickets": site[:TURN_TICKETS]}
    local = at.astimezone(CENTRAL)
    if not night or NIGHT_UNTIL <= local.hour < NIGHT_FROM or held.get("night") == night_of(local):
        return None
    stalled = [row for row in night if "stalled" in row["labels"]][STALLED_TICKETS:]
    return {"lane": "night", "tickets": [row for row in night if row not in stalled][:TURN_TICKETS]}


def night_of(local):
    """One name for a night that runs over midnight."""
    return (local - datetime.timedelta(hours=12)).date().isoformat()


def record(lane, at):
    held = started()
    if lane == "site":
        held["site"] = [one for one in held.get("site", []) if at.timestamp() - one < 86400] + [at.timestamp()]
    else:
        held["night"] = night_of(at.astimezone(CENTRAL))
    with open(TURNS + ".tmp", "w") as handle:
        json.dump(held, handle)
    os.replace(TURNS + ".tmp", TURNS)


def keep_list(at):
    """Puts a fault that broke no result on the waiting list, takes back one that has, and drops the old ones."""
    for row in tickets.rows([("state", "eq.open"), ("labels", "cs." + tickets.quoted(["tooling"]))], 1000):
        labels = set(row["labels"])
        if LISTED in labels:
            if reached(row) or "auto-report" in labels or "maintenance" in labels:
                tickets.relabel(row["number"], drop=[LISTED])
            elif at - moment(row["created_at"]) > datetime.timedelta(days=LISTED_DAYS):
                tickets.note(row["number"], "Dropped from the waiting list: in %d days it broke no result that Job Watch, "
                             "the stall count or the owner could see. It is filed again if it returns." % LISTED_DAYS)
                tickets.change(row["number"], {"state": "closed", "state_reason": "not_planned"})
        elif not labels & HELD and not reached(row):
            tickets.relabel(row["number"], add=[LISTED])


def close_proved(at):
    """Closes an owner correction whose fix has had its use with no repeat, which needs nobody to look. One that only
    lacks use is dated again here: a turn could do no more for it, and its new conclusion would start the count over."""
    waiting = [row for row in due(tickets, at)
               if row["title"].startswith(tickets.CORRECTION) and "in-progress" not in row["labels"]]
    said = tickets.comments([row["number"] for row in waiting]) if waiting else {}
    for row in waiting:
        concluded = [c["body"].lstrip() for c in said[row["number"]] if RESTARTS.match(c["body"])]
        if not concluded or not concluded[-1].startswith(WAITS):
            continue
        try:
            tickets.settled(row["number"])
        except tickets.TooLittleUse as short:
            back = at + datetime.timedelta(days=USE_RECHECK_DAYS)
            tickets.note(row["number"], "Not enough use yet to call it proved. %s.\n\nCheck back: %s\n\n## Links\n"
                         "- [#%d](https://github.com/bradley-t-t/intelligence/issues/%d)"
                         % (short, back.strftime("%Y-%m-%dT%H:%MZ"), row["number"], row["number"]))
            continue
        except tickets.TicketError:
            continue
        tickets.note(row["number"], "Proved: the fix has had its time in use and the owner has not said it again.")
        tickets.close(row["number"], {"state": "closed", "state_reason": "completed"})
        tickets.relabel(row["number"], add=["resolved"], drop=["unresolved"])


def counts(at):
    """What the server feed reads: `open` is only what a turn is due for now, so a quiet day is not a stuck one."""
    site, night = queue(at)
    chosen = turn(at)
    listed = tickets.rows([("state", "eq.open"), ("labels", "cs." + tickets.quoted([LISTED]))], 1000)
    return {"at": int(time.time()), "open": len(chosen["tickets"]) if chosen else 0, "site": len(site),
            "night": len(night), "listed": len(listed)}


def main(verb):
    at = now()
    if verb == "sync":
        keep_list(at)
        close_proved(at)
        print(json.dumps(counts(at)))
        return 0
    if verb not in ("peek", "take"):
        print(__doc__)
        return 2
    chosen = turn(at)
    if not chosen:
        return 0
    if verb == "take":
        record(chosen["lane"], at)
    print(json.dumps({"lane": chosen["lane"], "stalled": any("stalled" in row["labels"] for row in chosen["tickets"]),
                      "tickets": [{key: row[key] for key in ("number", "title", "labels")} for row in chosen["tickets"]]}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main((sys.argv[1:] or [""])[0]))
    except tickets.TicketError as error:
        sys.exit("error-monitor queue: %s" % error)
