#!/usr/bin/env python3
"""Files a routine's failure as a ticket, sends one repair turn, and emails the owner only when the
machine can't fix it. Modes: <routine> <exit> <log>, --report, --clean, --sweep, --overdue, --drain.

Its parts, installed beside it from the rows above its own in installed.tsv:
  RoutineDeliverConfig.py
  RoutineDeliverProseUtility.py
  RoutineDeliverComplaintUtility.py
  RoutineDeliverVerdictService.py
  RoutineDeliverSharedCauseService.py
  RoutineDeliverMailService.py
  RoutineDeliverTicketQueueService.py
  RoutineDeliverTicketRecordService.py
  RoutineDeliverRepairRecordService.py
  RoutineDeliverRepairQueueService.py
  RoutineDeliverTicketCloseService.py
  RoutineDeliverTicketFilingService.py
  RoutineDeliverTicketSweepService.py
  RoutineDeliverRepairReportService.py
"""
import json
import os
import sys
import time
from pathlib import Path

# The parts sit beside this file on the Pi, and in these folders in the checkout.
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "utils" / "routines"),
                str(HERE.parents[1] / "constants" / "routines")]

from RoutineDeliverComplaintUtility import fresh_findings, issue_key, told_already
from RoutineDeliverConfig import LOGS, MAX_SENDS, RECIPIENT, SUPPRESS_HOURS, TAIL
from RoutineDeliverMailService import alarm, deliver
from RoutineDeliverProseUtility import named, sentence, shorten, spelled, title
from RoutineDeliverRepairQueueService import (
    NO_AGENT, REPAIR_RUNNER, dispatch, drain, no_agent, queue, queued_path, release_slot,
    repair_slot, restart_cut_off, take_slot)
from RoutineDeliverRepairRecordService import (
    FIXED_WAIT_HOURS, handed_back, mended, overdue, pending_live)
from RoutineDeliverRepairReportService import report, sweep
from RoutineDeliverSharedCauseService import hold_reason, hold_ticket, shared_cause
from RoutineDeliverTicketCloseService import (
    clean, collapse_ticket_records, locked_close, locked_close_gone, mark_owner_call)
from RoutineDeliverTicketFilingService import file_ticket
from RoutineDeliverTicketQueueService import note_ticket
from RoutineDeliverTicketRecordService import ticket_records
from RoutineDeliverTicketSweepService import untracked
from RoutineDeliverVerdictService import LIMIT_MESSAGE, verdict


def record(state_path, reason):
    """The standing complaint this run repeats, or None when it is new. Only the same reason,
    counters aside, is the same complaint; a new way of failing is always sent."""
    try:
        last = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return None
    known = last.get("reason")
    if issue_key(known) != issue_key(reason):
        if not told_already(known, reason):
            return None
        # The hold keeps the wording that went out, not this run's narrower one, so what counts
        # as new stays measured against what the owner was actually told. Closing the tickets of
        # the clauses this run dropped is locked_close_gone's, off the run's own reason, and is
        # already done by the time anything here is read.
        reason = known
    # A hold written before the count was kept stands for one send.
    return {"reason": reason, "folded": int(last.get("folded", 0)),
            "at": float(last.get("at", 0)), "sent": int(last.get("sent", 1))}


def run(routine, status, log):
    """The path a routine's run script takes, once, at the end of a turn."""
    text = log.read_text(errors="ignore") if log.exists() else ""
    when = log.stat().st_mtime if log.exists() else time.time()
    kind, reason = verdict(routine, status, text, when)
    state_dir = log.parent if log.parent.name else LOGS
    state = state_dir / ("%s.deliver.json" % routine)

    # Before anything reads the records: a problem holding two tickets, because one of its records
    # was written under an older spelling of its key, keeps the newest and closes the other.
    for number in collapse_ticket_records(state_dir, routine):
        print("ticket #%s closed as a duplicate: one standing problem had two" % number)

    if kind == "ok":
        # An ok run sends nothing. It clears the repeat hold so the next failure is new; the
        # hand-backs stay, since they are separate decisions that age out on their own.
        state.unlink(missing_ok=True)
        queued_path(state_dir, routine).unlink(missing_ok=True)
        print("quiet: the run reported itself clean")
        # Run scripts that call this on every run close their ticket here; the wrapper's
        # --clean closes the rest. A fixed record waiting on this run is dropped there too, so
        # a routine with no open ticket still has its hold ended by its own clean word.
        if (ticket_records(state_dir, routine)
                or (state_dir / ("%s.fixed.json" % routine)).exists()):
            locked_close(routine, log, state_dir, judged=True)
        return 0

    # A failing run still ends the tickets for the findings it no longer names, before any hold
    # below can return early and leave them open behind a finding that is still there.
    locked_close_gone(routine, log, state_dir, reason)

    standing = record(state, reason)
    # A fresh finding leaves the send count as it was, so the still-open runs after it stay held.
    fresh = standing is not None and fresh_findings(reason)
    if fresh:
        print("new findings inside a standing complaint: sent past the hold, count left at %s"
              % standing["sent"])
    if standing is not None and not fresh and standing["sent"] >= MAX_SENDS:
        # Sent enough times: no email and no repair until the routine reports ok or something
        # else.
        standing["folded"] += 1
        state.write_text(json.dumps(standing))
        print("held: already sent %s times, the cap is %s (%s held since)"
              % (standing["sent"], MAX_SENDS, standing["folded"]))
        return 0
    if (standing is not None and not fresh
            and time.time() - standing["at"] < SUPPRESS_HOURS * 3600):
        # The hold keeps its first timestamp, or a fast-failing routine would stay silent forever.
        # It holds the repair too, so one failure doesn't start an agent every ten minutes.
        standing["folded"] += 1
        state.write_text(json.dumps(standing))
        print("held: same complaint inside %sh (%s so far)"
              % (SUPPRESS_HOURS, standing["folded"] + 1))
        return 0

    # A hold that has run out still knows how many it swallowed, and the message
    # that breaks the silence is the right place to say so.
    folded = standing["folded"] if standing else 0
    sends = standing["sent"] if fresh else (standing["sent"] if standing else 0) + 1

    working = pending_live(state_dir)
    tried = handed_back(state_dir / ("%s.tried.json" % routine), reason)
    # A fix the routine has had no chance to show yet is not a new failure. A fixed verdict drops
    # the send hold, so without this the next run read the same complaint as new: it filed onto the
    # ticket again, counted it reopened, and started another agent on a cause already mended. One
    # account change on the Mac was set to cost sixteen of those, an hour each, between the repair
    # that fixed it and the watcher's next pass. The fix is on the ticket, the ticket stays open,
    # and the routine's own clean run is what closes it.
    answered = mended(state_dir / ("%s.fixed.json" % routine), reason)
    if answered and not fresh:
        state.write_text(json.dumps({"reason": reason, "folded": folded + 1,
                                     "at": float((standing or {}).get("at") or time.time()),
                                     "sent": int((standing or {}).get("sent") or 0)}))
        print("held: a repair fixed this at %s and ticket #%s carries it, waiting for a clean run "
              "of the routine; it is reported again if it still stands after %s"
              % (time.strftime("%-I:%M %p", time.localtime(float(answered.get("at") or 0))),
                 answered.get("ticket") or "?",
                 time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(
                     float(answered.get("at") or 0) + FIXED_WAIT_HOURS * 3600))))
        return 0
    # Over the account's usage limit a repair turn can't start either, so the email goes straight
    # out with the reset time instead.
    over_limit = bool(LIMIT_MESSAGE.search(reason))
    # One cause outside the routine must not become one ticket, one repair turn and one email per
    # routine, which is what it was on 2026-12-10. The first routine to meet it reports it and the
    # rest are folded onto that report, and while it is held routine-run.py starts no run at all.
    shared, first = shared_cause(routine, reason, status, over_limit)
    if shared and not first:
        if shared.get("ticket"):
            note_ticket(shared["ticket"], "%s met the same cause and was folded onto this ticket, "
                                          "so it filed none of its own and sent no repair turn."
                                          % named(routine))
        state.write_text(json.dumps({"reason": reason, "folded": folded + 1,
                                     "at": time.time(), "sent": sends}))
        print("held: %s, already reported by %s"
              % (hold_reason(shared), shared.get("by", "another routine")))
        return 0
    over_limit = over_limit or bool(shared)
    # A restart changes who hears about it, the owner and not an agent, and not whether.
    restarted = restart_cut_off(reason)
    # A decision never gets an agent: nothing in it to edit, and it would hold the one repair slot.
    repairable = (kind != "decision" and tried is None and not over_limit
                  and not no_agent(routine) and not restarted
                  and os.access(REPAIR_RUNNER, os.X_OK))
    open_repair = None
    if repairable:
        # Claimed before the ticket calls: another routine failing in the same minute must find
        # it taken.
        with repair_slot(state_dir):
            open_repair = take_slot(state_dir, routine, reason, status, log)
            working = pending_live(state_dir) or {}
    if open_repair:
        # Set the hold before the turn starts: a repair takes up to an hour, and a tick every
        # ten minutes would start more agents on the same failure.
        try:
            state.write_text(json.dumps({"reason": reason, "folded": 0,
                                         "at": time.time(), "sent": sends}))
            # The ticket first, so the failure is written down even if the agent
            # below never comes back to write anything itself.
            ticket = file_ticket(routine, reason, status, log.name, state_dir,
                                 text[-TAIL:].strip() or None)
        except BaseException:
            release_slot(state_dir / ("%s.repair.json" % routine), open_repair)
            raise
        dispatch(open_repair, state_dir, ticket)
        print("dispatched: a repair turn for %s, reporting by %s"
              % (reason, time.strftime("%-I:%M %p", time.localtime(
                  open_repair["deadline"]))))
        return 0

    if repairable:
        # Another repair holds the one slot: queue this one, and the sweep's --drain starts it
        # when that repair ends. Its repair emails the owner if it can't fix it, so none goes now.
        state.write_text(json.dumps({"reason": reason, "folded": 0,
                                     "at": time.time(), "sent": sends}))
        ticket = file_ticket(routine, reason, status, log.name, state_dir,
                             text[-TAIL:].strip() or None, repair="queued")
        queue(routine, reason, status, log, ticket, state_dir)
        note_ticket(ticket, "Queued: the repair agent is busy with %s, so it starts on this "
                            "once that repair ends." % working.get("routine", "another routine"))
        print("queued: a repair for %s, behind the running repair for %s"
              % (reason, working.get("routine", "another routine")))
        return 0

    # No repair: none is installed, one is already running, or dispatch is off. The alarm
    # says why nothing is fixing it.
    looked = time.strftime("%-d %B", time.localtime(float((tried or {}).get(
        "at", time.time()))))
    if kind == "decision":
        wrong = ["%s finished its own work and left this one for you. It is a "
                 "decision, so nothing here can make it."
                 % sentence(named(routine)).rstrip(".")]
        # The first sentence only: a routine that ends on a decision writes one plain line of its
        # own and the standing count follows it, and the count is not the thing to act on.
        todo = [sentence(shorten(reason.split(". ")[0], 160))]
    elif over_limit and (shared or {}).get("cause") == "together":
        folded_in = ", ".join(named(name) for name in (shared.get("folded") or []))
        wrong = ["%s stopped at the same moment, so one thing all of them need is "
                 "down rather than each of them being broken. Nothing is running "
                 "automatic fixes for them: every fix would meet the same cause."
                 % sentence(folded_in).rstrip("."),
                 "What they share has not been named, only counted, so this is "
                 "the one thing worth your eye."]
        todo = ["Look at what they have in common: the account, the network, the "
                "disk or the machine itself.",
                "Nothing else is needed. Each of them starts again on its own "
                "schedule once a run gets through."]
    elif over_limit and (shared or {}).get("cause") == "mac":
        wrong = ["The Mac is not answering, so every routine that needs it fails until it is "
                 "back. Each one that meets it is added to this one ticket rather than filing "
                 "its own, and no automatic fix is started, since none could reach it."]
        todo = ["Nothing for the routines: each starts again on its own schedule, and the first "
                "one that reaches the Mac ends this."]
    elif over_limit:
        wrong = ["None of the automatic checks or fixes can run until Claude's "
                 "usage limit resets."]
        todo = ["Nothing, unless this is urgent. Everything picks up again on "
                "its own once the limit resets."]
    elif restarted:
        wrong = ["Sunday restarted on its own while %s was part-way through, so that work "
                 "stopped where it was. Nothing in the work itself went wrong and it starts "
                 "again on its usual schedule, so there is nothing to put right. The restart is "
                 "the part worth a look: nobody asked for it, it leaves no record of why, and it "
                 "stops whatever else happens to be running at the time."
                 % title(routine).rstrip(".")]
        todo = ["Check that Sunday is plugged in firmly and that nothing heavy shares its power "
                "socket, which is the one cause that leaves no trace to read afterwards.",
                "If it restarts on its own again, tell me, so the two can be compared."]
    elif working:
        wrong = ["%s reported this while the automatic fix was busy with "
                 "another problem, so nothing is working on it."
                 % sentence(named(routine)).rstrip(".")]
        todo = ["Look into it when you can."]
    elif tried:
        wrong = ["%s keeps reporting this. The automatic fix already looked at "
                 "it on %s and said it needs you." %
                 (sentence(named(routine)).rstrip("."), looked)]
        todo = [sentence(shorten(tried.get("line", "Look into it"), 160))]
    else:
        wrong = ["%s reported this, and there's no automatic fix set up for "
                 "it." % sentence(named(routine)).rstrip(".")]
        todo = ["Look into it when you can."]
    footer = []
    if folded:
        footer.append(sentence("this has come up %s more time%s in the last %s "
                               "hours" % (spelled(folded),
                                          "" if folded == 1 else "s",
                                          spelled(SUPPRESS_HOURS))))

    # Nothing will fix this on its own, so it is filed: the email says what is wrong, and the
    # ticket records the work and the log.
    tail = text[-TAIL:].strip() if text.strip() else None
    # Nothing was dispatched on this path, whatever the reason, so the ticket never says one was.
    filed = file_ticket(routine, reason, status, log.name, state_dir, tail,
                        repair=("decision" if kind == "decision"
                                else "owner" if str(routine) in NO_AGENT else "none"))
    # A call left for the owner is held open past a clean run until a repair turn has looked at it.
    if kind == "decision" and filed:
        mark_owner_call(state_dir, routine, filed)
    # The one ticket for a shared cause, so every routine held behind it writes there.
    if shared:
        hold_ticket(filed)
    sent = deliver(routine, alarm(sentence(reason).rstrip("."), wrong, todo,
                                  footer=footer))
    # Written only once the message is away. A send that failed has told nobody
    # anything, and a hold over it would swallow the retry as a repeat.
    state.write_text(json.dumps({"reason": reason, "folded": 0, "at": time.time(),
                                 "sent": sends}))
    print("delivered %s to %s (send %s of %s)%s: %s"
          % (sent, RECIPIENT, sends, MAX_SENDS,
             ", your call, so no repair was sent" if kind == "decision" else "",
             reason))
    return 0


def main():
    argv = sys.argv[1:]
    if argv[:1] == ["--report"]:
        return report(argv[1:])
    if argv[:1] == ["--clean"]:
        return clean(argv[1:])
    if argv[:1] == ["--sweep"]:
        return sweep(Path(argv[1]) if len(argv) > 1 else LOGS)
    if argv[:1] == ["--untracked"]:
        return untracked(Path(argv[1]) if len(argv) > 1 else LOGS)
    if argv[:1] == ["--drain"]:
        return drain(Path(argv[1]) if len(argv) > 1 else LOGS)
    if argv[:1] == ["--overdue"]:
        late = overdue(Path(argv[1]) if len(argv) > 1 else LOGS)
        for path, open_repair in late:
            print(open_repair.get("routine") or path.name)
        return 0 if late else 1
    if len(argv) != 3:
        sys.exit("usage: routine-deliver.py <routine> <exit> <log>")
    return run(argv[0], int(argv[1]), Path(argv[2]))


if __name__ == "__main__":
    raise SystemExit(main())
