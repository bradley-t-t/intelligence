#!/usr/bin/env python3
"""When a parked ticket is due to be tried again: the one rule every reader of the queue shares.

    ticket-recheck.py      the parked tickets due now, as JSON

A parked site error is tried a day after its last change and anything else a week after, or on the date its conclusion names on a line of its
own, `Check back: 2026-12-26T18:00Z`. A conclusion that waits for its proof has to name one, and `tickets` refuses
it otherwise, because a check made before the proof exists costs a turn and settles nothing."""
import datetime
import json
import os
import re
import sys

# A blocked site error is in front of visitors, so it is tried daily; anything else waits a week.
SITE_RECHECK_HOURS, RECHECK_HOURS = 24, 7 * 24
# A date further out would hide a ticket on one wrong guess, so a longer wait is dated again each week.
CHECK_BACK_DAYS = 7
WAITS = "Waits for its proof:"
CHECK_BACK = re.compile(r"^\W*Check back:\W*(\d{4}-\d\d-\d\dT\d\d:\d\d)(?::\d\d)?Z", re.I | re.M)
# A comment that opens like this starts the ticket over, so a date written before it no longer holds.
RESTARTS = re.compile(r"\W*(came back:|the owner answered on the systems index|cannot[\s-]+fix|still[\s-]+blocked"
                      r"|waits for its proof)", re.I)
# Every worker's conclusion carries its links, under a heading written plain, with #, bold or with a colon, and Job Watch
# or the queue says `Proved:` when a script closes one.
CONCLUDED = re.compile(r"^(?:#+ *)?[*_]*Links:?[*_]*:?\s*$|\AProved:", re.M)
# A turn that ran out of time leaves the ticket waiting, so this conclusion finishes nothing.
OUT_OF_TIME = re.compile(r"\W*out of clock\b", re.I)
PARKED = {"auto-report", "tooling"}
# What the daily read of the owner's messages has ruled on. Only a message in it counts as use, so a chat nobody read
# proves nothing.
RULED = os.environ.get("CORRECTIONS_STATE") or os.path.expanduser("~/owner-corrections/corrections.jsonl")
# A fix is proved over as many messages as it used to take to hear the same thing three times, so that hearing it zero
# times is no accident. The cap keeps a thing said once from waiting for months.
TIMES_OVER, MOST_MESSAGES = 3, 500
# Each of these waits by a rule of its own.
ELSEWHERE = {"stalled", "handed-off", "exhausted"}


def moment(text):
    return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", text.replace("Z", "+00:00")))


def check_back(body):
    """The date on a comment's `Check back:` line, or None."""
    found = CHECK_BACK.search(body)
    try:
        return moment(found.group(1) + ":00Z") if found else None
    except ValueError:
        return None


def recheck_at(updated, said, labels):
    """When a parked ticket is due. `said` is its comments as (time, body), oldest first."""
    usual = moment(updated) + datetime.timedelta(
        hours=SITE_RECHECK_HOURS if "auto-report" in labels else RECHECK_HOURS)
    for written, body in reversed(said):
        named = check_back(body)
        if named:
            named = min(named, moment(written) + datetime.timedelta(days=CHECK_BACK_DAYS))
            # A ticket touched after its date passed was tried then, so the usual wait starts from that.
            return named if named > moment(updated) else usual
        if RESTARTS.match(body):
            break
    return usual


def waiting_from(opened, said):
    """When an unclaimed ticket began to wait: when it was opened, or at the first comment after its newest conclusion,
    whatever its words, since each reviewer that sends a finished ticket back says so in its own. `said` is its comments
    as (time, body), oldest first. A repeat on a ticket nobody has finished since moves nothing, or a fault said again
    each day would never look late."""
    since, finished = opened, False
    for written, body in said:
        if CONCLUDED.search(body):
            finished = finished or not OUT_OF_TIME.match(body)
        elif finished:
            since, finished = written, False
    return since


def undated(body):
    """Why a conclusion that waits for its proof cannot be posted yet, or nothing."""
    if not body.lstrip().startswith(WAITS):
        return ""
    named, now = check_back(body), datetime.datetime.now(datetime.timezone.utc)
    if named and now < named <= now + datetime.timedelta(days=CHECK_BACK_DAYS):
        return ""
    return ("a `%s` comment needs a line of its own saying when that proof can first be read, such as `Check back: %s`, "
            "in UTC, later than now and at most %d days out. When nobody can know, name the day a look is worth a turn. "
            "The comment was not posted" % (WAITS, (now + datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%MZ"),
                                           CHECK_BACK_DAYS))


def use_since(number, since):
    """(the messages ruled on since a correction's fix, how many its proof needs, whether one of them said it again)."""
    with open(RULED, encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    before, after = [], []
    for row in rows:
        (after if moment(row["at"]) > moment(since) else before).append(row.get("ticket") == int(number))
    times = sum(before)
    needed = min(MOST_MESSAGES, -(-TIMES_OVER * len(before) // times)) if times else MOST_MESSAGES
    return len(after), needed, any(after)


def due(tickets, at):
    """The parked tickets due at `at`. One whose claim a dead run left is due like any other."""
    rows = [row for row in tickets.rows([("state", "eq.open"), ("labels", "cs." + tickets.quoted(["unresolved"]))], 1000)
            if set(row["labels"]) & PARKED and not set(row["labels"]) & ELSEWHERE]
    said = tickets.comments([row["number"] for row in rows]) if rows else {}
    return [{"number": row["number"], "title": row["title"], "body": row["body"], "labels": row["labels"],
             "updatedAt": tickets.stamp(row["updated_at"])} for row in rows
            if recheck_at(row["updated_at"], [(c["created_at"], c["body"]) for c in said[row["number"]]],
                          row["labels"]) <= at]


if __name__ == "__main__":
    sys.path.insert(0, os.path.expanduser("~/error-reporter"))
    import tickets as queue
    try:
        print(json.dumps(due(queue, datetime.datetime.now(datetime.timezone.utc))))
    except queue.TicketError as error:
        sys.exit("ticket-recheck: %s" % error)
