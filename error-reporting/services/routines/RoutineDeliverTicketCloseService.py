"""Closes a routine's tickets: on a clean run, when it no longer reports the problem, or as a
duplicate."""
import datetime
import fcntl
import os
import sys
import time
from pathlib import Path

from RoutineDeliverComplaintUtility import covered, problem_clauses
from RoutineDeliverConfig import AWAITING_LABEL, LOGS, TICKETS
from RoutineDeliverRepairQueueService import queued_path
from RoutineDeliverRepairRecordService import handed_to_owner
from RoutineDeliverTicketQueueService import note_ticket, ticket_call
from RoutineDeliverTicketRecordService import (
    forget_ticket, merged_records, records_held, remember_close, stored_ticket_records,
    ticket_record, ticket_records, write_ticket_records, write_ticket_state)
from RoutineDeliverVerdictService import verdict

# Hours with no failure in the ledger before a clean run closes a handed-back ticket. A day,
# because some routines raise a standing problem once a day and report ok between.
QUIET_HOURS = 24


def collapse_ticket_records(state_dir, routine):
    """Close the older ticket wherever two of the routine's records key onto one standing problem,
    and write the collapsed records back. Returns the tickets closed. A close GitHub refuses
    leaves its record where it was written, so the next run tries it again."""
    records, duplicates = merged_records(stored_ticket_records(state_dir, routine))
    if not duplicates:
        return []
    try:
        lock = os.open(state_dir / ("%s.ticket.lock" % routine),
                       os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        records, duplicates = merged_records(stored_ticket_records(state_dir, routine))
        closed = []
        for _, older, newer in duplicates:
            number, live = older.get("ticket"), newer.get("ticket")
            if close_ticket(number, "Closed as a duplicate of #%s, which is this routine's open "
                                    "ticket for the same standing problem." % live):
                closed.append(number)
                remember_close(state_dir, routine, number, older)
        if closed:
            with records_held(state_dir, routine) as held:
                # Read again: another run may have written a record while GitHub was asked.
                records, duplicates = merged_records(stored_ticket_records(state_dir, routine))
                left = {key: kept for key, kept in records.items() if kept.get("ticket") not in closed}
                left.update((key, older) for key, older, _ in duplicates
                            if older.get("ticket") not in closed)
                write_ticket_records(state_dir, routine, left, held)
        return closed
    finally:
        if lock is not None:
            os.close(lock)


def close_ticket(number, text, state_dir=None, routine=None):
    """Post an account on a ticket and close it; True if GitHub closed it. A failed close keeps the
    record and marks `close_failed_at`, so the next clean run tries again without a second post."""
    if not TICKETS or not number:
        return False
    kept = (ticket_record(state_dir, routine, number=number)
            if state_dir is not None and routine else {})
    noted = bool(kept.get("close_noted"))
    if not noted:
        noted = note_ticket(number, text) is not None
    done = ticket_call("--method", "PATCH", "/repos/%s/issues/%s" % (TICKETS, number),
              payload={"state": "closed", "state_reason": "completed"})
    if not (isinstance(done, dict) and done.get("state") == "closed"):
        if kept and (not kept.get("close_failed_at")
                     or noted != bool(kept.get("close_noted"))):
            # Only this close's own fields: the rest was read before GitHub was asked and may be old.
            mark = {"ticket": number, "close_failed_at": kept.get("close_failed_at")
                    or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
            if noted:
                mark["close_noted"] = True
            write_ticket_state(state_dir, routine, mark)
        print("ticket #%s not closed: the ticket queue did not confirm it" % number)
        return False
    if state_dir is not None and routine:
        remember_close(state_dir, routine, number,
                       ticket_record(state_dir, routine, number=number))
        forget_ticket(state_dir, routine, number)
    print("closed ticket #%s" % number)
    return True


def await_clean_run(number, text, state_dir, routine, reason=""):
    """Mark a repaired ticket fixed and leave it open: a repair's own verdict is not proof, so only
    the next clean run (`--clean`) closes it."""
    if not TICKETS or not number:
        return
    note_ticket(number, text)
    ticket_call("--method", "POST", "/repos/%s/issues/%s/labels" % (TICKETS, number),
       payload={"labels": [AWAITING_LABEL]})
    kept = ticket_record(state_dir, routine, number=number)
    if kept.get("ticket") != number:
        # The record names another ticket (closed by hand and refiled), so it and its counts go.
        # The reason stays: without it ticket_record reads this as an old record covering all.
        kept = {"ticket": number, "at": time.time(), "reason": reason}
    # A new fix gets its own closing account, even if an older close was refused.
    kept.pop("close_failed_at", None)
    kept.pop("close_noted", None)
    kept["fixed_at"] = datetime.datetime.now(
        datetime.timezone.utc).isoformat(timespec="seconds")
    write_ticket_state(state_dir, routine, kept, gone=("close_failed_at", "close_noted"))
    print("ticket #%s fixed, waiting for the next clean run" % number)


def clean(argv):
    """`--clean <routine> <log> [why]`: close the ticket after an ok run (`why` for a removed
    routine). A handed-back ticket waits until QUIET_HOURS pass with no failure."""
    if len(argv) not in (2, 3):
        sys.exit("usage: routine-deliver.py --clean <routine> <log> [why]")
    routine, log = argv[0], Path(argv[1])
    state_dir = log.parent if log.parent.name else LOGS
    # A clean run ends the queued complaint. Cron routines reach this path via routine-run.py, not
    # run()'s ok path, so the queue is cleared here too.
    if queued_path(state_dir, routine).exists():
        queued_path(state_dir, routine).unlink(missing_ok=True)
        print("quiet: dropped the queued repair for %s, since this run reported itself clean"
              % routine)
    return locked_close(routine, log, state_dir, note=argv[2] if len(argv) == 3 else None)


def close_gone_problems(routine, log, state_dir, reason):
    """Close every recorded problem the run's own status no longer names, not only on a clean run:
    a routine that always has something to say would otherwise never close anything."""
    records = ticket_records(state_dir, routine)
    if not records:
        return
    # A repair reports onto its own ticket when it ends, so nothing closes while one is running.
    if (state_dir / ("%s.repair.json" % routine)).exists():
        return
    here = set(problem_clauses(reason))
    for key, kept in list(records.items()):
        number = int(kept.get("ticket") or 0)
        held = kept.get("reason")
        if not number or not held:
            # A record from before the reason was kept cannot say what it is about, so it stays.
            continue
        # A record is only gone when no clause of the status matches it, so a reworded or
        # renumbered complaint keeps its ticket.
        if key in here or here.intersection(problem_clauses(held)) or covered(reason, held):
            continue
        stands = owner_call(routine, kept)
        if stands:
            print("quiet: ticket #%s left open: %s, so the routine no longer reporting it does "
                  "not close it" % (number, stands))
            continue
        # Another report is not the owner acting: a hand-back inside QUIET_HOURS keeps its ticket
        # until the promised day is up.
        stood = handed_to_owner(state_dir, routine, kept)
        # A problem a repair handed to the owner is the one exception: it holds its ticket for
        # QUIET_HOURS from the hand-back, as close_if_clean does, since it waits on the owner.
        if stood and not kept.get("fixed_at"):
            # The hand-back's own time, not the last failure: a routine that fails every tick
            # would otherwise push the stay back for as long as it kept failing.
            since = max(float(stood.get("at") or 0), float(kept.get("at") or 0))
            if time.time() - since < QUIET_HOURS * 3600:
                print("quiet: ticket #%s left open: a repair handed it to you, so the routine no "
                      "longer reporting it does not close it before %s"
                      % (number, time.strftime("%Y-%m-%d %H:%M UTC",
                                               time.gmtime(since + QUIET_HOURS * 3600))))
                continue
        close_ticket(number, "Closed: the routine no longer reports this. Its status at %s was "
                             "`%s` (`%s`)."
                     % (time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
                        " ".join(str(reason).split())[:300], log.name),
                     state_dir, routine)


def locked_close_gone(routine, log, state_dir, reason):
    """close_gone_problems under the routine's ticket lock, as locked_close does."""
    try:
        lock = os.open(state_dir / ("%s.ticket.lock" % routine),
                       os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        return close_gone_problems(routine, log, state_dir, reason)
    finally:
        if lock is not None:
            os.close(lock)


def locked_close(routine, log, state_dir, judged=False, note=None):
    """close_if_clean under the routine's ticket lock, so two clean runs at once close the ticket
    only once."""
    try:
        lock = os.open(state_dir / ("%s.ticket.lock" % routine),
                       os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        return close_if_clean(routine, log, state_dir, judged, note)
    finally:
        if lock is not None:
            os.close(lock)


def last_failure(state_dir, routine):
    """When the routine last had a failing row in the run ledger, or 0. The file is read directly,
    so this still works where routine_ledger.py is not installed."""
    latest = 0.0
    try:
        with open(state_dir / "run-ledger.tsv", errors="ignore") as handle:
            for line in handle:
                parts = line.split("\t", 3)
                if (len(parts) < 3 or parts[1] != routine
                        or parts[2] not in ("fail", "attention", "missing", "died")):
                    continue
                try:
                    when = datetime.datetime.strptime(
                        parts[0], "%Y-%m-%dT%H:%M:%SZ").replace(
                            tzinfo=datetime.timezone.utc).timestamp()
                except ValueError:
                    continue
                latest = max(latest, when)
    except OSError:
        pass
    return latest


def owner_call(routine, kept):
    """Why a ticket a routine left for the owner on `decision` stays open, or "" when it need not.
    No repair turn is ever sent for a `decision`: there is nothing in one for an agent to edit, and
    the only turn it could take is handing the same words back. So the call stands QUIET_HOURS and
    then closes on a clean run, the same as a call from a routine no agent may judge. While the
    routine is still reporting it, there is no clean run and the ticket stays open."""
    since = float((kept or {}).get("owner_call") or 0)
    if not since or kept.get("fixed_at"):
        return ""
    if time.time() - since < QUIET_HOURS * 3600:
        return "it was left for you, and it stands until %s" % time.strftime(
            "%Y-%m-%d %H:%M UTC", time.gmtime(since + QUIET_HOURS * 3600))
    return ""


def mark_owner_call(state_dir, routine, number):
    """Note on the record of ticket `number` that the routine left it for the owner on `decision`."""
    kept = ticket_record(state_dir, routine, number=number)
    if kept and not kept.get("owner_call"):
        kept["owner_call"] = time.time()
        write_ticket_state(state_dir, routine, kept)


def close_if_clean(routine, log, state_dir, judged=False, note=None):
    """Close the routine's ticket if the log proves the run was clean. `judged` means the caller
    already read the log as ok with the real exit status, a stricter test."""
    records = ticket_records(state_dir, routine)
    hold = state_dir / ("%s.deliver.json" % routine)
    mends = state_dir / ("%s.fixed.json" % routine)
    if not records and not hold.exists() and not mends.exists():
        print("quiet: no ticket waiting on a clean run")
        return 0
    if not judged:
        # The wrapper calls a run ok when it exits 0, even one that printed no
        # status line. Only a log RoutineDeliverVerdictService.py would call ok proves the fix.
        text = log.read_text(errors="ignore") if log.exists() else ""
        kind, reason = verdict(routine, 0, text)
        if kind != "ok":
            # Said once per ticket: a routine with no status line asks this on every ok run, and
            # repeating it only fills deliver.log.
            for kept in list(records.values()):
                if kept.get("ticket") and not kept.get("unproven_noted"):
                    print("quiet: ticket #%s left open: %s, so this run does not "
                          "prove the fix" % (kept["ticket"], reason.rstrip(".")))
                    kept["unproven_noted"] = True
                    write_ticket_state(state_dir, routine, kept)
            return 0
    # This clean run is the routine's own word that the fix held, which is exactly what the fixed
    # record was waiting for, so it goes now rather than sitting out its hours.
    if mends.exists():
        mends.unlink(missing_ok=True)
        print("quiet: the clean run proves the repair's fix, so it holds nothing back now")
    # A handed-back ticket waits for QUIET_HOURS with no failure, since some routines report ok
    # between daily raises. Checked before any GitHub call, as this runs on every ok run.
    waiting = set()
    for kept in list(records.values()):
        number = int(kept.get("ticket") or 0)
        if number and not kept.get("fixed_at") and handed_to_owner(
                state_dir, routine, kept):
            quiet_since = max(last_failure(state_dir, routine),
                              float(kept.get("at") or 0))
            if time.time() - quiet_since < QUIET_HOURS * 3600:
                print("quiet: ticket #%s left open: a repair handed it to you, and "
                      "it closes on the first clean run after %s"
                      % (number, time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(
                          quiet_since + QUIET_HOURS * 3600))))
                waiting.add(number)
        stands = owner_call(routine, kept) if number else ""
        if stands and number not in waiting:
            print("quiet: ticket #%s left open: %s" % (number, stands))
            waiting.add(number)
    if records and len(waiting) == len(records):
        # Every ticket the routine has is the owner's for now, which is where a routine with one
        # standing problem stops: the repeat hold stays as it was until one of them can close.
        return 0
    # A clean run after a quiet day ends the repeat hold, so the next failure gets its own
    # MAX_REPORTS. Not sooner: the hold spaces out reports for a routine that keeps failing.
    if (hold.exists() and time.time() - last_failure(state_dir, routine)
            >= QUIET_HOURS * 3600):
        hold.unlink(missing_ok=True)
        print("quiet: clean run after a quiet day, repeat hold cleared")
    if not records:
        return 0
    # A repair still running reports onto its ticket when it ends, so the ticket stays open
    # until the next clean run after that.
    if (state_dir / ("%s.repair.json" % routine)).exists():
        for kept in records.values():
            print("quiet: ticket #%s left open: its repair is still running" % kept["ticket"])
        return 0
    for kept in list(records.values()):
        number = int(kept.get("ticket") or 0)
        if not number or number in waiting:
            continue
        if kept.get("fixed_at"):
            # The label stays until GitHub confirms the close, so a failed close still shows as
            # waiting.
            if close_ticket(number, "Closed: %s." % note if note else "Closed by the next clean run: `%s`" % log.name,
                            state_dir, routine):
                ticket_call("--method", "DELETE", "/repos/%s/issues/%s/labels/%s"
                   % (TICKETS, number, AWAITING_LABEL))
            continue
        ran = log.stat().st_mtime if log.exists() else time.time()
        close_ticket(number, "Closed: %s." % note if note else "Closed: the routine ran clean at %s (`%s`)."
                     % (time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ran)),
                        log.name), state_dir, routine)
    return 0
