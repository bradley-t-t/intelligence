"""A Job Watch finding and its ticket: how one is worded, filed and refreshed, and when its last one closed."""
import datetime
import re
import subprocess

import owner_config
from JobWatchConfig import DRY, NOW
from JobWatchReadService import Unreadable, gh
from JobWatchTextUtility import when


def finding(key, title, purpose, facts, links, match=()):
    return {"key": key, "title": "%s (job:%s)" % (title, key), "match": [m for m in match if m],
            "body": "\n".join(
                ["Job Watch found this on its hourly read.", "",
                 "**What the job is for:** %s" % purpose, "", "**What it found**"]
                + ["- %s" % f for f in facts] + ["", "**Where to look**"] + ["- %s" % l for l in links])}


# When this queue last closed each job's ticket. A job is judged only on runs since then, or the same
# ticket is refiled; the stopped-running check ignores this floor.
JUDGED_FROM = {}


def judged_from(key):
    """The ticket last closed for this job key, as (the moment it closed, its number), or (None, None)."""
    if key not in JUDGED_FROM:
        tickets = owner_config.get("github.tickets")
        tag, best = "(job:%s)" % key, (None, None)
        closed = gh("issue", "list", "-R", tickets, "--state", "closed", "-L", "20", "--search",
                    '"job:%s" in:title' % key, "--json", "number,title,closedAt") if tickets else []
        for issue in closed or []:
            if tag in (issue.get("title") or "") and issue.get("closedAt"):
                moment = when(issue["closedAt"])
                if best[0] is None or moment > best[0]:
                    best = (moment, issue["number"])
        JUDGED_FROM[key] = best
    return JUDGED_FROM[key]


def judged_since(key, hours):
    """The oldest run a job is judged on: `hours` back, or the close of its last ticket if that is later."""
    floor = NOW - datetime.timedelta(hours=hours)
    fixed, ticket = judged_from(key)
    return (max(floor, fixed) if fixed else floor), fixed, ticket


# Only a ticket in these lanes that mentions a host holds its finding back; others (a repair log quoting
# the address, a ship ticket) close on their own complaint, not when the host answers.
QUEUE_LABELS = ("auto-report", "maintenance", "tooling")


def in_queue(issue):
    """Whether an open issue is one of the queue's own, by its labels."""
    return any((label.get("name") or "") in QUEUE_LABELS for label in issue.get("labels") or [])


FOUND_HEAD, WHERE_HEAD = "**What it found**", "**Where to look**"


def refresh(tickets, issue, item):
    """Rewrite an open ticket of this job's own key to this read's title and facts, so the queue and its
    re-check never work from the measurement it was filed with. Everything outside the facts is kept."""
    body = issue.get("body") or ""
    start, end = body.find(FOUND_HEAD), body.find(WHERE_HEAD)
    fresh = item["body"]
    facts = fresh[fresh.find(FOUND_HEAD):fresh.find(WHERE_HEAD)].rstrip()
    if start < 0 or end < start:
        return False
    old = re.sub(r"\n_Facts as of [^\n]*_$", "", body[start:end].rstrip())
    if old == facts and issue["title"] == item["title"]:
        return False
    stamp = "_Facts as of %s UTC, Job Watch's latest hourly read._" % NOW.strftime("%Y-%m-%d %H:%M")
    body = body[:start] + facts + "\n" + stamp + "\n\n" + body[end:]
    if DRY:
        print("would refresh #%d: %s" % (issue["number"], item["title"]))
        return True
    done = subprocess.run(["tickets", "issue", "edit", str(issue["number"]), "-R", tickets, "--title", item["title"],
                           "--body", body], capture_output=True, text=True, timeout=90)
    if done.returncode:
        raise Unreadable("tickets issue edit: %s" % (done.stderr or done.stdout).strip()[-300:])
    print("refreshed #%d: %s" % (issue["number"], item["title"]))
    return True


def file_tickets(found, conf, notes):
    tickets = owner_config.get("github.tickets")
    if not tickets:
        raise Unreadable("github.tickets is not set in the profile")
    open_issues = gh("issue", "list", "-R", tickets, "--state", "open", "-L", "1000",
                     "--json", "number,title,body,labels")
    filed = held = refreshed = 0
    stuck = []
    for item in found:
        tag = "(job:%s)" % item["key"]
        # Only this job's own key covers it outright. A mention of the host covers it only from a
        # ticket in the queue's own lanes, so a finding is never held back by a ticket nobody works.
        cover = next((i for i in open_issues if tag in i["title"]), None) or next(
            (i for i in open_issues if in_queue(i) for m in item["match"]
             if re.search(r"(?<![\w.-])%s(?![\w-])" % re.escape(m), (i["title"] or "") + "\n" + (i["body"] or ""))),
            None)
        if cover:
            print("already open: %s as #%d" % (tag, cover["number"]))
            try:
                if tag in (cover["title"] or "") and refresh(tickets, cover, item):
                    refreshed += 1
            except (Unreadable, subprocess.TimeoutExpired) as error:
                stuck.append("#%d %s" % (cover["number"], error))
            continue
        if filed >= conf["ticket_cap"]:
            held += 1
            print("held back by the cap of %d: %s" % (conf["ticket_cap"], item["title"]))
            continue
        closed = [i for i in gh("issue", "list", "-R", tickets, "--state", "closed", "-L", "20", "--search",
                                '"job:%s" in:title' % item["key"], "--json", "number,title")
                  if tag in i["title"]]
        body = item["body"]
        if closed:
            body += "\n\nThis came back: #%d about the same job was closed earlier." % max(i["number"] for i in closed)
        body += ("\n\nJob Watch files one ticket per job and holds a new one back while this one is open. "
                 "Close it once the job runs clean.")
        filed += 1
        if DRY:
            print("would file in %s [%s]: %s" % (tickets, conf["label"], item["title"]))
            print("    " + body.replace("\n", "\n    "))
            continue
        done = subprocess.run(["tickets", "issue", "create", "-R", tickets, "--label", conf["label"], "--title",
                               item["title"], "--body", body], capture_output=True, text=True, timeout=90)
        if done.returncode:
            raise Unreadable("tickets issue create: %s" % (done.stderr or done.stdout).strip()[-300:])
        print("filed %s" % done.stdout.strip())
    notes.append("tickets: %d %s, %d held back by the cap, %d open %s with this read's facts"
                 % (filed, "would be filed" if DRY else "filed", held, refreshed,
                    "would be refreshed" if DRY else "refreshed"))
    if stuck:
        raise Unreadable("could not refresh " + "; ".join(stuck))
