"""Starts one repair turn at a time and queues the failures that come in meanwhile."""
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from RoutineDeliverRepairRecordService import handed_back, mended, pending_live
from RoutineDeliverTicketQueueService import note_ticket

# Seconds: the runner stops the repair agent at REPAIR_LIMIT and reports; the sweep sends for
# any runner still silent at REPAIR_DEADLINE.
REPAIR_RUNNER = Path.home() / "bin" / "routine-repair.sh"
REPAIR_LIMIT = 3000
REPAIR_DEADLINE = 3600

# Routines no repair agent may judge: device-guard's alarms go to the owner, as an agent calling
# one fine ends the only alarm. Kept here because cron deliveries lack its unit's environment.
NO_AGENT = ("device-guard",)


def no_agent(routine):
    """True when this routine's failures go to the owner and never to a repair agent."""
    return (str(routine) in NO_AGENT
            or os.environ.get("ROUTINE_REPAIR_DISPATCH", "on") == "off")


# routine-watchdog.py's words for a run a restart cut off. Matched by words, not per routine:
# a restart cuts off whatever happened to be running.
RESTART_CUT_OFF = re.compile(r"was cut off when the machine restarted", re.I)


def restart_cut_off(reason):
    """True when the complaint is a restart taking a run down, which has no defect in it to repair.
    Why the machine restarted is the owner's to look at, and the email
    RoutineDeliverService.py sends says so."""
    # Nothing failed and the wrapper got no signal, so an agent can only find the plumbing working,
    # hand the words back and hold the one repair slot up to an hour while a real breakage queues.
    return bool(RESTART_CUT_OFF.search(str(reason)))


@contextlib.contextmanager
def repair_slot(state_dir):
    """Hold the lock on the one repair slot and the queue behind it. Never held over a ticket call,
    and never taken twice by one process, which would wait on itself."""
    with open(state_dir / "repair-slot.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write_whole(path, item):
    """Swap the file in whole, so a reader that takes no lock never sees half of one."""
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps(item))
    os.replace(spare, path)


def take_slot(state_dir, routine, reason, status, log):
    """Record the claim on the slot and return it, or None when a repair already runs. The caller
    holds repair_slot. A claim whose holder dies expires at REPAIR_DEADLINE."""
    if pending_live(state_dir) is not None:
        return None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    open_repair = {
        "routine": routine, "reason": reason, "exit": status,
        "log": log.name, "repair_log": "%s-repair-%s.log" % (routine, stamp),
        "dispatched": time.time(), "deadline": time.time() + REPAIR_DEADLINE,
        "limit": REPAIR_LIMIT, "ticket": None,
    }
    write_whole(state_dir / ("%s.repair.json" % routine), open_repair)
    return open_repair


def release_slot(path, open_repair):
    """Drop the record of a repair that is over, unless a newer repair of the same routine has
    written its own there since. An unreadable record is passed, and matched, as {}."""
    with repair_slot(path.parent):
        try:
            standing = json.loads(path.read_text())
        except (OSError, ValueError):
            standing = {}
        if standing == open_repair:
            path.unlink(missing_ok=True)


def dispatch(open_repair, state_dir, ticket=None):
    """Start the detached repair turn for a claimed slot, so the run script can drop its lock, and
    return its record. The mail key is withheld from the unattended turn; the runner fetches its
    own copy after."""
    open_repair["ticket"] = ticket
    # Counted from here, not from the claim: filing the ticket can take minutes of the runner's time.
    open_repair["dispatched"] = time.time()
    open_repair["deadline"] = time.time() + REPAIR_DEADLINE
    path = state_dir / ("%s.repair.json" % open_repair["routine"])
    with repair_slot(state_dir):
        write_whole(path, open_repair)

    env = {k: v for k, v in os.environ.items() if k != "RESEND_API_KEY"}
    runner_log = (state_dir / "repair-runner.log").open("a")
    try:
        subprocess.Popen(
            [str(REPAIR_RUNNER), str(path)], env=env,
            stdin=subprocess.DEVNULL, stdout=runner_log, stderr=runner_log,
            start_new_session=True, close_fds=True)
    finally:
        runner_log.close()
    return open_repair


def queued_path(state_dir, routine):
    return state_dir / ("%s.queued.json" % routine)


def queue(routine, reason, status, log, ticket, state_dir, aged=False):
    """Keep a failure that came in while another repair ran, so --drain repairs it next. One per
    routine: a later failure of the same routine replaces it, keeping its place in line. An `aged`
    one, from the age sweep, replaces nothing. True when it was written."""
    path = queued_path(state_dir, routine)
    item = {"routine": routine, "reason": reason, "exit": status, "log": log.name,
            "ticket": ticket}
    with repair_slot(state_dir):
        if aged and path.exists():
            return False
        try:
            first = float(json.loads(path.read_text()).get("at") or 0)
        except (OSError, ValueError):
            first = 0
        item["at"] = first or time.time()
        if aged:
            item["aged"] = True
        write_whole(path, item)
    return True


def reported_clean_since(routine, since):
    """True when the newest run the routine decided since `since` reported itself clean; False
    whenever the ledger cannot say, so losing it costs a wasted repair turn, not a missed one."""
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import routine_ledger
        rows = routine_ledger.read(float(since or 0))
    except Exception as problem:
        print("queued: the run ledger could not be read (%s), so %s is repaired as filed"
              % (problem, routine))
        return False
    # A skipped run (the one before it still going) decides nothing. By start, not file order: the
    # ledger is appended as a run ends, so a long run lands after the quick ones that followed it.
    decided = sorted((row for row in rows
                      if row.get("id") == routine and row.get("outcome") != "skip"),
                     key=lambda row: row.get("start") or 0)
    # Read as clean only on a plain `ok`: anything else goes to its repair as filed.
    return bool(decided) and decided[-1].get("outcome") == "ok"


def drain(state_dir):
    """`--drain <logs>`: with no repair running, start the oldest queued one, dropping a routine that
    reported itself clean since its complaint was queued and one a repair handed back to the owner."""
    waiting = []
    with repair_slot(state_dir):
        for path in state_dir.glob("*.queued.json"):
            try:
                waiting.append((float(json.loads(path.read_text()).get("at") or 0), path))
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                print("queued: dropped unreadable %s" % path.name)
    # Prints how many still wait, so the sweep log shows the queue.
    waiting.sort()
    if not waiting:
        return 0
    if pending_live(state_dir) is not None:
        print("queued: %d waiting behind a running repair" % len(waiting))
        return 0
    if os.environ.get("ROUTINE_REPAIR_DISPATCH", "on") == "off" or not os.access(REPAIR_RUNNER, os.X_OK):
        print("queued: %d waiting, and repair dispatch is off or not installed" % len(waiting))
        return 0
    for index, (_, path) in enumerate(waiting):
        # One hold from the read to the unlink, so a newer failure is never dropped unread.
        with repair_slot(state_dir):
            try:
                item = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            routine, reason = item.get("routine") or path.name.split(".")[0], item.get("reason", "")
            if no_agent(routine) or restart_cut_off(reason):
                # Its ticket is already filed, and the routine's next failure emails the owner rather than
                # starting an agent it is not allowed.
                print("queued: dropped %s, its failures go to the owner, not an agent" % routine)
                path.unlink(missing_ok=True)
                continue
            tried = handed_back(state_dir / ("%s.tried.json" % routine), reason)
            if tried and not item.get("aged"):
                print("queued: dropped %s, a repair already handed it back" % routine)
                path.unlink(missing_ok=True)
                continue
            if tried:
                # The age sweep queued this because the hand-back is the stall: the routine has said the
                # same thing for a day with its sends held, and a hand-back stands for
                # REPAIR_RETRY_HOURS.
                print("queued: %s was handed back a day or more ago and is still complaining, so the "
                      "age sweep is asking again" % routine)
            # Skip one a repair has answered since it was queued: the fix is on the ticket and the
            # routine's next clean run is what shows it, so a turn here would work a mended cause.
            if mended(state_dir / ("%s.fixed.json" % routine), reason):
                print("queued: dropped %s, a repair fixed this and the ticket waits for a clean run"
                      % routine)
                path.unlink(missing_ok=True)
                continue
            # Skip a queued complaint the routine stopped making: a turn costs an hour and blocks the
            # one repair slot, and a complaint that returns is filed again.
            if reported_clean_since(routine, item.get("at")):
                print("queued: dropped %s, it has reported itself clean since this was queued"
                      % routine)
                path.unlink(missing_ok=True)
                continue
            open_repair = take_slot(state_dir, routine, reason, item.get("exit", 1),
                                    state_dir / item.get("log", ""))
            if open_repair is None:
                print("queued: %d waiting behind a running repair" % (len(waiting) - index))
                return 0
            path.unlink(missing_ok=True)
        dispatch(open_repair, state_dir, item.get("ticket"))
        note_ticket(item.get("ticket"),
                    "This has been open for a day or more with the routine still reporting it and "
                    "its emails held, so the repair agent has started on it again."
                    if item.get("aged") else
                    "The repair that was running has ended, so the repair agent has now started "
                    "on this one.")
        print("dispatched: the queued repair for %s (%d still waiting)"
              % (routine, len(waiting) - index - 1))
        return 0
    return 0
