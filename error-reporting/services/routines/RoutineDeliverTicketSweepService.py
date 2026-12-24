"""Goes over the open repair tickets each hour: takes back the ones no record holds, and queues
another repair for the ones stalled over a day."""
import datetime
import json
import os
import re
import time

from RoutineDeliverComplaintUtility import problem_key
from RoutineDeliverConfig import MAX_SENDS, TICKETS, TICKET_LABEL
from RoutineDeliverRepairQueueService import no_agent, queue, queued_path, restart_cut_off
from RoutineDeliverRepairRecordService import mended
from RoutineDeliverTicketCloseService import close_ticket
from RoutineDeliverTicketFilingService import kept_complaint
from RoutineDeliverTicketQueueService import note_ticket, ticket_call
from RoutineDeliverTicketRecordService import ticket_records, write_ticket_state
from RoutineDeliverVerdictService import decided, newest_run_log, printed_reason

# How old an open repair ticket must be before the age sweep gives its complaint another repair
# turn, and the least time between two of those turns for the same ticket: a day for both. The
# second is what stops a turn being started on the hour, every hour, on something it cannot fix.
STALLED_AFTER = 86400
STALLED_EVERY = 86400
# How long a stamp is kept once its ticket is closed, so the file cannot grow without bound.
STALLED_KEEP = 7 * 86400


def stalled_stamps(state_dir):
    """Ticket number -> when the age sweep last gave it a repair turn. Kept on disk, so a restart,
    a second sweep or a crash mid-pass cannot forget it and start the same turn again."""
    try:
        held = json.loads((state_dir / "stalled.json").read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(held, dict):
        return {}
    out = {}
    for number, when in held.items():
        try:
            out[str(number)] = float(when)
        except (TypeError, ValueError):
            continue
    return out


def write_stalled_stamps(state_dir, stamps, open_tickets):
    """Write the stamps back by rename, dropping those whose ticket is neither open nor recent."""
    now = time.time()
    kept = {number: when for number, when in stamps.items()
            if number in open_tickets or now - when < STALLED_KEEP}
    path = state_dir / "stalled.json"
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps(kept))
    os.replace(spare, path)


def stalled(state_dir, found):
    """Queue another repair turn for every routine whose complaint is held and whose ticket has
    been open over a day. `found` is the open repair tickets the untracked pass already read, so
    this asks GitHub nothing of its own. Returns how many it queued.

    Held is the end of the line otherwise: `run()` returns at the fold before it can dispatch, the
    fold is undone only by an ok run or a new complaint, and nothing else reads an open ticket. So
    a repair that handed the owner a choice left the routine saying the same thing every run, for
    as long as he did not answer. This gives it back to an agent instead, at most once a day per
    ticket. It queues work and nothing else: the send hold, the send count and the hand-back are
    left exactly as they are, so no email comes of it.
    """
    open_at = {}
    for issue in found:
        number = int(issue.get("number") or 0)
        if not number or issue.get("pull_request"):
            continue
        try:
            open_at[str(number)] = datetime.datetime.fromisoformat(
                issue["created_at"].replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
    stamps = stalled_stamps(state_dir)
    now = time.time()
    queued = 0
    for path in sorted(state_dir.glob("*.deliver.json")):
        routine = path.name[:-len(".deliver.json")]
        try:
            standing = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        # Held means the complaint reaches nobody and nothing: the send cap is spent, or a run has
        # already been folded into it.
        if (int(standing.get("sent") or 0) < MAX_SENDS
                and int(standing.get("folded") or 0) < 1):
            continue
        reason = standing.get("reason") or ""
        # The same two exemptions dispatch has: these failures are the owner's by design.
        if no_agent(routine) or restart_cut_off(reason):
            continue
        # A repair has answered this one and the ticket is waiting for a clean run to show it. That
        # is not a stall, and queueing past it is the hourly-agent loop the hold is there to end.
        if mended(state_dir / ("%s.fixed.json" % routine), reason):
            continue
        # Its own repair is running, or a complaint of its own is already waiting: either way the
        # routine is not stalled, and a second entry would only displace the first.
        if (state_dir / ("%s.repair.json" % routine)).exists():
            continue
        if queued_path(state_dir, routine).exists():
            continue
        records = ticket_records(state_dir, routine)
        kept = records.get(problem_key(reason))
        number = str((kept or {}).get("ticket") or "")
        if number not in open_at:
            # A reason reworded since its ticket was filed moves its record's key, so fall back to
            # the routine's oldest still-open ticket rather than leave it stalled under a stale one.
            others = sorted((str(held.get("ticket")) for held in records.values()
                             if str(held.get("ticket")) in open_at),
                            key=lambda one: open_at[one])
            number = others[0] if others else ""
            # The exemptions below belong to the ticket a turn would actually be given, so the
            # fallback brings that ticket's own record with it. Reading them off the record the key
            # missed exempted nothing at all: on 2026-12-20 offbox-watch's held complaint had been
            # reworded since its ticket was filed, `kept` was None, and ticket #3429 - marked an
            # owner's call that same hour - was handed to a repair turn by age alone.
            kept = next((held for held in records.values()
                         if str(held.get("ticket")) == number), None) if number else None
        # A call the routine left for the owner on `decision` gets no repair turn, however long its
        # sends have been held: nothing in it is an agent's to edit, and owner_call() is what gives
        # it a way out, a quiet day and then a clean run.
        if (kept or {}).get("owner_call"):
            continue
        if not number or now - open_at[number] < STALLED_AFTER:
            continue
        if now - stamps.get(number, 0) < STALLED_EVERY:
            continue
        log = newest_run_log(state_dir, routine)
        if log is None:
            print("stalled: ticket #%s of %s has no run log for a repair to read" % (number, routine))
            continue
        # The run's own status line, which is the routine saying outright whose call this is, and
        # the one test no bookkeeping can drift away from: a record keyed on an older wording, a
        # ticket filed before `decision` existed, or a hand-cleared state file all leave
        # `owner_call` unset above while the routine goes on printing `decision` every hour. The
        # reason a turn would be given is read from this same log, so where it says `decision`
        # there is nothing in the turn but the same words handed back.
        if decided(log, routine):
            continue
        # The reason is taken from that log rather than from the held complaint, so the turn's
        # reason and the log it is sent to read describe one run. The ticket and its record are
        # still the held complaint's, and a log with nothing of its own leaves that complaint whole.
        queue(routine, printed_reason(log, routine) or reason, 1, log, int(number), state_dir)
        # `aged` is what lets --drain start this past the hand-back that is the stall itself.
        waiting = queued_path(state_dir, routine)
        item = json.loads(waiting.read_text())
        item["aged"] = True
        waiting.write_text(json.dumps(item))
        # Stamped before anything can start, and on disk: the cost of forgetting is a repair turn
        # every hour on one ticket, which is worse than the stall it is here to end.
        stamps[number] = now
        write_stalled_stamps(state_dir, stamps, set(open_at))
        queued += 1
        print("stalled: ticket #%s of %s has been open %s day(s) with its sends held, so its "
              "complaint is queued for another repair turn"
              % (number, routine, int((now - open_at[number]) // 86400)))
    # A call a routine left for the owner on `decision` is not queued for a repair turn, at any age.
    # No agent may land, open a pull request for or delete unmerged work, so the turn could only
    # hand the same words back, and a not-fixed hand-back sends a second email carrying a
    # synthesised exit status and a run log that holds nothing. owner_call() gives such a ticket the
    # way out instead: it stands a day, and the routine's own clean run closes it.
    write_stalled_stamps(state_dir, stamps, set(open_at))
    return queued


# How often the untracked pass asks GitHub, and how old a ticket must be before it counts as
# untracked: a ticket filed moments ago may not have its record written yet.
UNTRACKED_EVERY = 3600
UNTRACKED_AFTER = 3600
# How long the read may go on failing before it is a person's problem. The sweep asks again every
# five minutes, so a GitHub outage is ridden out quietly and a break in the setup here - a token
# that expired, a repository renamed, scopes taken away - still says so, after some forty tries.
UNTRACKED_UNREAD_GRACE = 3 * 3600


def unread_since(state_dir, failed_now):
    """How long the ticket read has been failing without a success in between, in seconds, or 0
    where it has just failed for the first time. Clears itself on the first read that works."""
    stamp = state_dir / "untracked.unread"
    if not failed_now:
        stamp.unlink(missing_ok=True)
        return 0
    if not stamp.exists():
        stamp.touch()
        return 0
    return max(0.0, time.time() - stamp.stat().st_mtime)


def untracked(state_dir):
    """Take back every open repair ticket no `<routine>.ticket.json` holds; one whose problem has
    another open ticket is closed onto it. Exit 2 when GitHub could not be read just now, and 1
    once it has been unreadable long enough that the break is in the setup here."""
    stamp = state_dir / "untracked.stamp"
    if not TICKETS or (stamp.exists() and time.time() - stamp.stat().st_mtime < UNTRACKED_EVERY):
        return 0
    found = []
    for page in range(1, 11):
        batch = ticket_call("/repos/%s/issues?state=open&labels=%s&per_page=100&page=%d"
                   % (TICKETS, TICKET_LABEL, page))
        if not isinstance(batch, list):
            unread = unread_since(state_dir, True)
            if unread < UNTRACKED_UNREAD_GRACE:
                print("untracked: the open repair tickets could not be read, failing for %d "
                      "minute(s); the next sweep asks again" % (unread / 60))
                return 2
            print("untracked: the open repair tickets could not be read for %d hour(s)"
                  % (unread / 3600))
            return 1
        found += batch
        if len(batch) < 100:
            break
    unread_since(state_dir, False)
    held = set()
    for path in state_dir.glob("*.ticket.json"):
        held |= {int(kept.get("ticket") or 0) for kept in
                 ticket_records(state_dir, path.name[:-len(".ticket.json")]).values()}
    now = datetime.datetime.now(datetime.timezone.utc)
    taken = 0
    for issue in found:
        number = int(issue.get("number") or 0)
        named_as = re.search(r"^routine:\s*([\w.-]+)\s*$", issue.get("body") or "", re.M)
        # Such a ticket lost its record (a renamed record file, a delivery cut off after filing),
        # so no clean run read it and it stayed open as a false problem.
        if issue.get("pull_request") or not number or number in held or not named_as:
            continue
        opened = datetime.datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        if (now - opened).total_seconds() < UNTRACKED_AFTER:
            continue
        routine = named_as.group(1)
        reason = kept_complaint(routine, {}, issue)
        other = ticket_records(state_dir, routine).get(problem_key(reason), {}).get("ticket")
        if other and int(other) != number:
            close_ticket(number, "Closed: no record held this ticket, so no clean run could close "
                                 "it, and #%s tracks the same problem." % other)
            print("untracked: ticket #%s of %s closed onto #%s" % (number, routine, other))
        else:
            # Its record again: the routine's next clean run, or the watchdog once the routine is
            # gone, closes it the usual way.
            write_ticket_state(state_dir, routine, {"ticket": number, "reason": reason,
                                                    "at": opened.timestamp()})
            note_ticket(number, "Tracked again: no record held this ticket, so no clean run could "
                                "close it. The next clean run of `%s` closes it." % routine)
            print("untracked: ticket #%s of %s is tracked again" % (number, routine))
        taken += 1
    # The same read answers the other way an open repair ticket waits: one whose routine is still
    # complaining with its sends held, which nothing else would ever look at again.
    queued = stalled(state_dir, found)
    stamp.touch()
    print("untracked: %d open repair ticket(s), %d had no record, %d stalled and queued again"
          % (len(found), taken, queued))
    return 0
