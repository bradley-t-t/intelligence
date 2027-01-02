"""How much of the Error Monitor's goal was due and met: the ticket queue it works."""
import datetime
import json
import os
import re

from RoutineResultCommandService import gh_json
from TicketRecheckService import recheck_at, waiting_from

HOME = os.path.expanduser("~")
WINDOW = datetime.timedelta(hours=24)
ERROR_LABELS = "label:auto-report,maintenance,tooling"
# A claimable ticket the monitor has not picked up this long after it was opened is waiting: a site error starts a
# turn at once, and everything else waits for the night turn, whose cap can hold a ticket over to the next nights.
WAITING_HOURS, NIGHT_WAITING_HOURS = 4, 72
# A fault that broke no result waits on this list, which ErrorMonitorQueueService.py keeps and empties.
LISTED = "waiting-list"
# A claim older than this belongs to no live run (only one turn runs at a time).
DEAD_CLAIM_MINUTES = 90
# A parked ticket's re-check is late once it is this long past the time TicketRecheckService.py says it is due.
RECHECK_SLACK_HOURS = 72
# How long a stalled ticket may wait for the turn that tries every route, a hand-off for Routine Watch, and an
# alert on the Systems Index for its weekly look (StallService.py).
STALL_HOURS = {"stalled": 72, "handed-off": 52, "exhausted": 10 * 24}

# How Job Watch's last comment starts when it closes the ticket of a retired system (JobWatchResultTicketService.py).
RETIRED = "Closed without a fix: the system this looked at was retired."


def errors_repo():
    with open(HOME + "/error-reporter/config.json") as handle:
        repo = json.load(handle).get("errors_repo", "")
    if not repo:
        raise RuntimeError("no errors_repo in ~/error-reporter/config.json")
    return repo


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def waiting_since(ticket):
    """When a claimable ticket began to wait, by the one rule Job Watch and the queue read too."""
    return moment(waiting_from(ticket["createdAt"], [(one["createdAt"], one["body"] or "") for one in ticket["comments"]]))


def retired(ticket):
    """Whether Job Watch closed its own result ticket because the system it looked at is gone."""
    said = ticket["comments"]
    return "(job:result-" in (ticket.get("title") or "") and bool(said) and (said[-1]["body"] or "").startswith(RETIRED)


def error_monitor(now):
    """Due is every error, maintenance and tooling ticket that is open now or was closed in the last 24 hours.
    A ticket is not met when it waits: claimable and unclaimed past WAITING_HOURS (a site error) or
    NIGHT_WAITING_HOURS (the rest) since it was opened or last came back, claimed by a run that died (no update for 90 minutes), parked with its re-check
    past RECHECK_SLACK_HOURS, on neither count when it is on the waiting list, or stalled, handed off or exhausted for longer than STALL_HOURS. A ticket closed as not planned without naming the ticket it
    duplicates is not met
    either, since closing work unworked is not working it; a `no-defect` close is the error prompt's own ending
    for a report with no defect to fix, so it is met once the conclusion it asks for is on the ticket, and
    so is Job Watch's close of a retired system's ticket. A parked ticket with its blocker written down is met."""
    repo = errors_repo()
    since = (now - WINDOW).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fields = "number,title,labels,createdAt,updatedAt,stateReason,comments"
    opened = gh_json("issue", "list", "--repo", repo, "--state", "open", "--search", ERROR_LABELS,
                     "--limit", "1000", "--json", fields)
    closed = gh_json("issue", "list", "--repo", repo, "--state", "closed",
                     "--search", "%s closed:>=%s" % (ERROR_LABELS, since), "--limit", "1000", "--json", fields)
    misses = []
    for ticket in opened:
        labels = {label["name"] for label in ticket["labels"]}
        hours = (now - waiting_since(ticket)).total_seconds() / 3600
        quiet = (now - moment(ticket["updatedAt"])).total_seconds() / 60
        if LISTED in labels:
            continue
        held = next((name for name in STALL_HOURS if name in labels), None)
        if held:
            if quiet / 60 >= STALL_HOURS[held]:
                misses.append("#%d %s for %.0f hours" % (ticket["number"], held, quiet / 60))
        elif "unresolved" in labels:
            said = [(comment["createdAt"], comment["body"]) for comment in ticket["comments"]]
            late = (now - recheck_at(ticket["updatedAt"], said, labels)).total_seconds() / 3600
            if late >= RECHECK_SLACK_HOURS:
                misses.append("#%d re-check %.0f hours late" % (ticket["number"], late))
        elif "in-progress" in labels:
            if quiet >= DEAD_CLAIM_MINUTES:
                misses.append("#%d claimed by a run that died" % ticket["number"])
        elif hours >= (WAITING_HOURS if "auto-report" in labels else NIGHT_WAITING_HOURS):
            misses.append("#%d waiting %.0f hours" % (ticket["number"], hours))
    for ticket in closed:
        if ticket.get("stateReason") != "NOT_PLANNED":
            continue
        # `no-defect` is the ending the error prompt gives a report whose error does not reproduce and whose site
        # verifies healthy, so there is no ticket to name as its duplicate and the close is worked, not unworked.
        # What it owes is the conclusion the prompt asks for, which is a comment past the one the claim writes;
        # a second close on one fingerprint is held at the reporter's door, which raises the bar itself.
        names = {label["name"] for label in ticket["labels"]}
        if LISTED in names:
            continue  # It broke no result in its time on the list, so the queue's script dropped it.
        if "answered" in names:
            continue  # The owner chose on the Systems Index to have nothing done.
        if "Onboarding check for " in (ticket.get("title") or ""):
            continue  # A new site's error thrown on purpose to prove reporting works: there is nothing to fix.
        if retired(ticket):
            continue  # The system is gone, so there is nothing left to fix and no look that could prove a fix.
        if "no-defect" in names:
            if len(ticket["comments"]) < 2:
                misses.append("#%d closed no-defect with no conclusion written" % ticket["number"])
        elif not any(re.search(r"duplicate|#\d+", comment.get("body") or "", re.I)
                     for comment in ticket["comments"]):
            misses.append("#%d closed as not planned with no duplicate named" % ticket["number"])
    due = len(opened) + len(closed)
    return due - len(misses), due, misses
