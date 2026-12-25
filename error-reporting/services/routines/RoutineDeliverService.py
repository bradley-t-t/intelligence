#!/usr/bin/env python3
"""Files a routine's failure as a ticket and sends one repair turn.
Modes: <routine> <exit> <log>, --report, --clean, --sweep, --overdue, --drain.

Its parts, installed beside it from the rows above its own in installed.tsv:
  RoutineDeliverConfig.py
  RoutineDeliverProseUtility.py
  RoutineDeliverComplaintUtility.py
  RoutineDeliverVerdictService.py
  RoutineDeliverSharedCauseService.py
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
from RoutineDeliverConfig import LOGS, MAX_REPORTS, SUPPRESS_HOURS, TAIL, TICKETS
from RoutineDeliverProseUtility import named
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
    counters aside, is the same complaint; a new way of failing is always reported."""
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
    # A hold written before the count was kept stands for one report.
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
        # An ok run reports nothing. It clears the repeat hold so the next failure is new; the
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
    # A fresh finding leaves the report count as it was, so the still-open runs after it stay held.
    fresh = standing is not None and fresh_findings(reason)
    if fresh:
        print("new findings inside a standing complaint: reported past the hold, count left at %s"
              % standing["sent"])
    if standing is not None and not fresh and standing["sent"] >= MAX_REPORTS:
        # Reported enough times: no ticket note and no repair until the routine reports ok or
        # something else.
        standing["folded"] += 1
        state.write_text(json.dumps(standing))
        print("held: already reported %s times, the cap is %s (%s held since)"
              % (standing["sent"], MAX_REPORTS, standing["folded"]))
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

    folded = standing["folded"] if standing else 0
    sends = standing["sent"] if fresh else (standing["sent"] if standing else 0) + 1

    working = pending_live(state_dir)
    tried = handed_back(state_dir / ("%s.tried.json" % routine), reason)
    # A fix the routine has had no chance to show yet is not a new failure. A fixed verdict drops the
    # repeat hold, so without this the next run would reopen the ticket and start another agent on a cause
    # already mended. The ticket stays open, and the routine's own clean run closes it.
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
    # Over the account's usage limit a repair turn can't start either, so only the ticket is filed.
    over_limit = bool(LIMIT_MESSAGE.search(reason))
    # One cause outside the routine must not become one ticket and one repair turn per routine. The
    # first routine to meet it reports it, the rest are folded onto that report, and while it is held
    # routine-run.py starts no run at all, except for a Mac that is off.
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
    # A decision never gets an agent: nothing in it to edit, and it would hold the one repair slot.
    repairable = (kind != "decision" and tried is None and not over_limit
                  and not no_agent(routine) and not restart_cut_off(reason)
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
        # when that repair ends.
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

    # Nothing will fix this on its own, so it is filed: the ticket says what is wrong and holds the log.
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
    if TICKETS and not filed:
        # No hold over a report that reached no ticket: it would swallow the retry as a repeat.
        print("not reported: no ticket took this, so the next run tries again: %s" % reason)
        return 1
    state.write_text(json.dumps({"reason": reason, "folded": 0, "at": time.time(),
                                 "sent": sends}))
    print("reported on %s (report %s of %s)%s: %s"
          % ("ticket #%s" % filed if filed else "no ticket, as no tickets repository is set",
             sends, MAX_REPORTS,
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
