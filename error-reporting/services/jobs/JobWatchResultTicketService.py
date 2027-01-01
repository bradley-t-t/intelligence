"""The life of a wrong result's ticket: opened by a failed look, closed only by the same look passing, and pushed
further each time it returns - a new design the first time, every other way to fix it and then an alert the second."""
import datetime

import TicketService as tickets
from JobWatchConfig import DRY, NOW
from JobWatchTextUtility import when
from JobWatchTicketService import finding

KEY = "result-%s"
# A result that goes wrong again this soon after its look passed is the same fault, and its last fix did not hold.
RETURN_DAYS = 30
CAME_BACK = "Came back:"
WAITING = ["stalled", "handed-off", "exhausted", "unresolved", "in-progress", "in-pr", "fixed-awaiting-run"]


def item(slug, one, wrong):
    place = one["read"] if one.get("read") else "`%s` in JobWatchResultLookService.py, judged by `%s` in JobWatchResultRule.py" % (one["look"], one["rule"])
    made = finding(KEY % slug, "%s: the result is wrong" % one["name"], one["shows"], wrong, [
        "The look: %s" % place,
        "Run it again with `python3 ~/job-watch/job_watch.py look %s` on the Pi" % slug,
        "The system's files and goal: `%s` in error-reporting/services/systems/systems.json" % (one.get("system") or slug)])
    made["body"] += (
        "\n\nThis was seen from outside the system, whatever the system says of itself. Fix what let it through, not only "
        "what is on show now, through `/systems` Change. This ticket closes when the same look passes and cannot be "
        "closed before: once the fix is live and the look has yet to pass, conclude it `Waits for its proof:` with its "
        "`Check back:` line. A look that is wrong about the result is itself the fault: correct it in results.json with a planted failure.")
    return made


def returns(said):
    since = NOW - datetime.timedelta(days=RETURN_DAYS)
    return sum(1 for one in said if one["body"].startswith(CAME_BACK) and when(one["created_at"]) > since)


def reopen(row, made, wrong):
    count = returns(tickets.comments([row["number"]])[row["number"]]) + 1
    saw = "; ".join(wrong)[:900]
    if count == 1:
        said = ("%s the look passed and the result is wrong again: %s\n\nThe last fix did not hold, so the same kind of "
                "fix is not enough. Change how the system works: read what was done here before, find why the result can "
                "still go wrong, and take a stronger kind of fix from Choosing the fix in SYSTEMS.txt." % (CAME_BACK, saw))
    else:
        said = ("%s time %d in %d days: %s\n\nThe new design did not hold either. Every way to fix it is tried now, and "
                "if none works the owner is told." % (CAME_BACK, count, RETURN_DAYS, saw))
    print("%s #%d, back %d time(s): %s" % ("would reopen" if DRY else "reopened", row["number"], count, made["title"]))
    if DRY:
        return
    tickets.note(row["number"], said)
    tickets.change(row["number"], {"state": "open", "title": made["title"], "body": made["body"]})
    tickets.relabel(row["number"], add=["tooling"] + (["stalled", "unresolved"] if count > 1 else []),
                    drop=["resolved", "no-defect", "answered"] + ([] if count > 1 else WAITING))


def close(row, saw):
    print("%s #%d, its look passes" % ("would close" if DRY else "closed", row["number"]))
    if DRY:
        return
    tickets.note(row["number"], "Proved: the look that opened this passes now. %s" % saw)
    tickets.relabel(row["number"], add=["resolved"], drop=WAITING)
    tickets.change(row["number"], {"state": "closed", "state_reason": "completed"})


def retire(row, why):
    """Closes the ticket of a system that was retired: its look is gone, so no look can ever close it."""
    print("%s #%d, its system was retired" % ("would close" if DRY else "closed", row["number"]))
    if DRY:
        return
    tickets.note(row["number"], "Closed without a fix: the system this looked at was retired. %s" % why)
    tickets.relabel(row["number"], drop=WAITING)
    tickets.change(row["number"], {"state": "closed", "state_reason": "not_planned"})


def settle(judged, cap, label, retired):
    """Brings each result's one ticket in step with its look: `judged` is {slug: (entry, what is wrong)}, and `retired`
    is {slug: why its look is gone}. A slug merely missing from the list closes nothing, since a list that failed to
    load in full looks the same."""
    known = {}
    for row in tickets.rows([("title", "ilike.*(job:result-*")], 1000, "created_at.asc"):
        known[row["title"].rsplit("(job:result-", 1)[1].rstrip(")")] = row
    done = {"opened": 0, "reopened": 0, "closed": 0, "held": 0}
    for slug, why in sorted(retired.items()):
        row = known.get(slug)
        if row and slug not in judged and row["state"] == "open" and "in-progress" not in row["labels"]:
            retire(row, why)
            done["closed"] += 1
    for slug, (one, wrong) in sorted(judged.items()):
        row = known.get(slug)
        live = row and row["state"] == "open"
        if not wrong:
            # A worker in the middle of it concludes its own turn first, and the next look closes it.
            if live and "in-progress" not in row["labels"]:
                close(row, one["shows"])
                done["closed"] += 1
            continue
        made = item(slug, one, wrong)
        if live:
            # A parked ticket is tried again once it has been left alone for hours, so it is not touched.
            if row["body"] != made["body"] and "unresolved" not in row["labels"] and not DRY:
                tickets.change(row["number"], {"body": made["body"]})
            continue
        if row and row["state_reason"] == "not_planned" and (NOW - when(row["closed_at"])).days < RETURN_DAYS:
            continue
        if done["opened"] + done["reopened"] >= cap:
            done["held"] += 1
            print("held back by the cap of %d: %s" % (cap, made["title"]))
        elif row:
            reopen(row, made, wrong)
            done["reopened"] += 1
        else:
            number = "dry run" if DRY else "#%d" % tickets.create(made["title"], made["body"], [label])["number"]
            print("opened %s: %s" % (number, made["title"]))
            done["opened"] += 1
    return done
