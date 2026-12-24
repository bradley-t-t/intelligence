"""Files a routine's failure as a ticket, or adds it to the open one for the same problem."""
import re
import time

from RoutineDeliverComplaintUtility import CLAUSE, covered, merged_reason, same_clause
from RoutineDeliverConfig import AWAITING_LABEL, TICKETS, TICKET_LABEL
from RoutineDeliverProseUtility import sentence, shorten
from RoutineDeliverRepairRecordService import handed_to_owner
from RoutineDeliverTicketCloseService import close_ticket, owner_call
from RoutineDeliverTicketQueueService import note_ticket, ticket_call
from RoutineDeliverTicketRecordService import (
    forget_ticket, ticket_record, ticket_records, write_ticket_state)


def remembered_ticket(state_dir, routine, reason=None):
    """The ticket this problem was last filed as, if still open. Read from the local record first,
    because GitHub's label search misses a ticket filed moments ago."""
    kept = ticket_record(state_dir, routine, reason)
    try:
        number = int(kept.get("ticket") or 0)
    except (ValueError, TypeError):
        return None
    if not number:
        return None
    issue = ticket_call("/repos/%s/issues/%s" % (TICKETS, number))
    if issue is None:
        # A failed read says nothing about the ticket, so the record stays; the label search
        # can still find it.
        return None
    if issue.get("state") == "open":
        return issue
    # Closed or gone: this problem's next failure files a fresh one. A stale number left
    # here would send every later comment to a closed ticket.
    forget_ticket(state_dir, routine, number)
    return None


def open_ticket(routine, state_dir=None, reason=None):
    """The open ticket for this problem of the routine's, if it has one. Matched on the body's
    `routine:` line, not the title, because the title names the failure and that changes."""
    if not TICKETS:
        return None
    if state_dir is not None:
        known = remembered_ticket(state_dir, routine, reason)
        if known:
            return known
    found = ticket_call("/repos/%s/issues?state=open&labels=%s&per_page=100"
               % (TICKETS, TICKET_LABEL)) or []
    for issue in found:
        if not re.search(r"^routine:\s*%s\s*$" % re.escape(routine),
                         issue.get("body") or "", re.M):
            continue
        # And on the complaint, so a second standing problem is never folded onto the first's
        # ticket: folded, a clean run closed one and the other stayed open, watched by nothing.
        if reason is None or covered(reason, kept_complaint(routine, {}, issue)):
            return issue
    return None


def folded_log(title, tail):
    """A log on a ticket, folded shut, or nothing when there is none. Four backticks, because a log
    can contain three."""
    if not tail:
        return ""
    return ("\n\n<details><summary>%s</summary>\n\n````\n%s\n````\n</details>"
            % (title, tail))


REPAIR_SAID = {
    # A repair turn has started on this one.
    "sent": "A repair agent was dispatched for this. If it fixes the cause, it posts its report "
            "here and the routine's next clean run closes this ticket. If a person has to decide "
            "something, it leaves its report here and the ticket stays open.",
    # One repair runs at a time, so this one waits for the slot and the sweep's --drain starts it.
    "queued": "A repair agent is queued for this: another repair holds the one slot, so it starts "
              "once that one ends and posts its report here. The routine's next clean run closes "
              "this ticket.",
    # The run ended on `decision`: its own work is done.
    "decision": "The routine ended on `decision`: its own work is done and what stands is yours "
                "to decide, so no repair agent was sent, and none will be. The email has gone "
                "out. This ticket stands for a day, and then the routine's first clean run closes "
                "it; for as long as the routine keeps reporting it, it stays open.",
    # A routine in NO_AGENT, whose findings are the owner's to judge and never an agent's.
    "owner": "No repair agent is sent for this routine: its findings are yours to judge, and an "
             "agent calling one of them fine would end the only alarm. Nothing is working this "
             "finding, and it stays open until you accept it or it clears.",
    # Nothing could be started this time: over the usage limit, a restart, a repair that already
    # handed this back, or no repair runner installed. The email that went out says which.
    "none": "No repair agent was sent for this. The email that went out says why nothing is "
            "fixing it, and the ticket stays open until the routine reports a clean run or you "
            "clear the cause yourself.",
}


def ticket_body(routine, reason, status, log, tail=None, repair="sent"):
    """What a new ticket says. The first line, `routine: <id>`, is the key `open_ticket` reads
    back, so nothing else in the body starts that way."""
    # Only a ticket a repair was really started for may say one was: a reader told an agent is
    # working the finding waits on a report that never comes. `repair` says which it is, and the
    # two dispatching callers are the only ones that pass "sent" or "queued".
    what = REPAIR_SAID.get(repair, REPAIR_SAID["none"])
    return ("routine: %s\n\n%s\n\nExit status: `%s`\nLog: `%s`\n\n%s%s"
            % (routine, sentence(reason), status, log, what,
               folded_log("The tail of the log", tail)))


def kept_complaint(routine, kept, standing):
    """The complaint the routine's open ticket was filed for: the record's own `reason` where it
    has one, and otherwise the ticket's own title, which is written as `<routine>: <reason>`."""
    held = " ".join(str((kept or {}).get("reason") or "").split())
    if held:
        return held
    # A missing reason must never read as "this ticket already covers every later failure": unknown
    # means nothing is covered, so the next different failure gets a ticket and repair of its own.
    title = " ".join(str((standing or {}).get("title") or "").split())
    head = "%s: " % routine
    if title.startswith(head):
        title = title[len(head):]
    if title.endswith("..."):
        title = title[:-3]
    return title.strip().rstrip(".")


def file_ticket(routine, reason, status, log, state_dir=None, tail=None,
                repair="sent"):
    """Open this routine's ticket, or add the new failure to the open one. Returns the ticket
    number, or None when there is no tickets repository or the call failed."""
    if not TICKETS:
        return None
    standing = open_ticket(routine, state_dir, reason)
    if standing:
        kept = ticket_record(state_dir, routine, reason) if state_dir is not None else {}
        mine = kept.get("ticket") == standing.get("number")
        known = kept_complaint(routine, kept if mine else {}, standing)
        if (mine and not covered(reason, known)
                and handed_to_owner(state_dir, routine, kept)):
            # A ticket a repair handed to a person stops swallowing other failures: this one gets
            # its own, and the handed-back ticket stays open for the owner.
            print("ticket #%s is waiting on you, so this failure is filed on its own"
                  % standing.get("number"))
            standing = None
    if standing:
        number = standing.get("number")
        lead = "Reported again"
        kept = ticket_record(state_dir, routine, reason) if state_dir is not None else {}
        if state_dir is not None and not kept.get("ticket"):
            # Found by the label search, so the record was gone. Writing it back lets the next
            # run find it without GitHub and lets a clean run close it.
            kept = {"ticket": number, "at": time.time(), "reason": reason}
            write_ticket_state(state_dir, routine, kept)
        if state_dir is not None and kept.get("ticket") == number and not kept.get("reason"):
            # A record from before the field existed: keep what the title says, so the next
            # different failure is read against a reason rather than against nothing.
            kept["reason"] = known
            write_ticket_state(state_dir, routine, kept)
        if kept.get("fixed_at"):
            # The repair said fixed, but the next run failed: back to plain open, and the count
            # tells the review how often a repair did not hold.
            lead = "The repair did not hold. The next run failed"
            kept.pop("fixed_at")
            kept["reopened"] = int(kept.get("reopened") or 0) + 1
            write_ticket_state(state_dir, routine, kept, gone=("fixed_at",))
            ticket_call("--method", "DELETE", "/repos/%s/issues/%s/labels/%s"
               % (TICKETS, number, AWAITING_LABEL))
        if state_dir is not None and kept.get("ticket") == number:
            wider = merged_reason(kept.get("reason"), reason)
            if wider != kept.get("reason"):
                kept["reason"] = wider
                write_ticket_state(state_dir, routine, kept)
        note_ticket(number, "%s: %s\n\nExit status: `%s`\nLog: `%s`%s"
                            % (lead, sentence(reason), status, log,
                               folded_log("The tail of the log", tail)))
        return number
    issue = ticket_call("--method", "POST", "/repos/%s/issues" % TICKETS, payload={
        "title": "%s: %s" % (routine, shorten(sentence(reason).rstrip("."), 110)),
        "body": ticket_body(routine, reason, status, log, tail, repair),
        "labels": [TICKET_LABEL],
    })
    number = (issue or {}).get("number")
    print("filed ticket #%s" % number if number else "no ticket filed")
    if number and state_dir is not None:
        write_ticket_state(state_dir, routine,
                           {"ticket": number, "at": time.time(), "reason": reason})
        fold_older_tickets(state_dir, routine, number, reason)
    return number


def fold_older_tickets(state_dir, routine, number, reason):
    """When the routine files ticket `number`, end each older ticket it still has open, so a run
    that ends on attention every time keeps one ticket rather than one beside each night's. An
    older ticket a clause of `reason` still names is folded into the new one, its clauses moving
    onto the new record; one none of them names is closed as gone. Returns the new record."""
    kept = ticket_record(state_dir, routine, number=number) or {
        "ticket": number, "at": time.time(), "reason": reason}
    here = CLAUSE.split(str(reason or ""))
    for older in list(ticket_records(state_dir, routine).values()):
        other = older.get("ticket")
        held = older.get("reason")
        if not other or other == number or not held:
            continue
        if owner_call(routine, older) or handed_to_owner(state_dir, routine, older):
            # Waiting on the owner: close_gone_problems decides those, not a newer filing.
            continue
        theirs = [part for part in CLAUSE.split(held) if part.strip()]
        if any(same_clause(mine, part) for mine in here if mine.strip() for part in theirs):
            text = ("Folded into #%s, this routine's newer ticket, which carries this problem now."
                    % number)
            folded = True
        else:
            text = ("Closed: the routine no longer reports this. Its newer ticket #%s was filed for "
                    "`%s`." % (number, " ".join(str(reason).split())[:300]))
            folded = False
        if close_ticket(other, text, state_dir, routine):
            print("ticket #%s %s #%s" % (other, "folded into" if folded else "closed beside", number))
            if folded:
                kept["reason"] = merged_reason(kept.get("reason"), held)
                write_ticket_state(state_dir, routine, kept)
    return kept
