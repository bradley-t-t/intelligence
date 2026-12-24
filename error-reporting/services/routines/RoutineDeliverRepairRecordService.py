"""Reads the records repairs leave: handed back to the owner, fixed and waiting, running, or late."""
import json
import time

from RoutineDeliverComplaintUtility import alike, covered

# Hours a complaint a repair handed back (not-fixed) stays the owner's: it is still emailed each
# time, but gets no new repair agent until this passes.
REPAIR_RETRY_HOURS = 168

# Hours a complaint a repair fixed gets no second repair agent, when the routine keeps reporting it.
# A fix often cannot show in the routine's own words until the thing it mended next runs, and a
# daily task's next run is up to a day out: offbox-watch said the Mac's watcher had been silent for
# 30 hours, the repair put its registration back at 01:49 on 2026-12-11, and the watcher's next pass
# was not until 12:30, so every hourly run between the two reported the same silence as a new
# complaint and started another agent on a cause already mended. Past this the fix demonstrably did
# not hold, and the complaint is new again with its own sends.
FIXED_WAIT_HOURS = 24

# The most hand-backs one routine's record keeps. Age removes entries; this only caps a routine
# that hands back something new every day.
HANDED_BACK_KEEP = 20


def hand_backs(path):
    """Every complaint this routine's repairs handed back that still stands, oldest first. A file
    holding a single object is read as a list of one."""
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    entries = held if isinstance(held, list) else [held]
    now = time.time()
    return [entry for entry in entries
            if isinstance(entry, dict)
            and now - float(entry.get("at", 0)) < REPAIR_RETRY_HOURS * 3600]


def handed_back(path, reason):
    """The newest repair that gave this complaint to the owner, if it stands. Only a not-fixed
    verdict counts: a turn stopped at its limit diagnosed nothing, so it blocks no new repair."""
    for entry in reversed(hand_backs(path)):
        if covered(reason, entry.get("reason", "")):
            return entry
    return None


def fixes(path):
    """Every complaint this routine's repairs fixed inside FIXED_WAIT_HOURS, oldest first."""
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    entries = held if isinstance(held, list) else [held]
    now = time.time()
    return [entry for entry in entries
            if isinstance(entry, dict)
            and now - float(entry.get("at", 0)) < FIXED_WAIT_HOURS * 3600]


def mended(path, reason):
    """The newest repair that fixed this complaint and is still waiting for the routine's own words
    to show it, or None. While one stands the complaint reaches neither the owner nor another agent:
    the fix is already written on the ticket, which stays open until a clean run closes it."""
    for entry in reversed(fixes(path)):
        if covered(reason, entry.get("reason", "")):
            return entry
    return None


def handed_to_owner(state_dir, routine, kept):
    """The standing hand-back for this ticket, or None: one handed back after the ticket was filed,
    or one for the complaint the ticket was filed for."""
    opened = float(kept.get("at") or 0)
    for entry in reversed(hand_backs(state_dir / ("%s.tried.json" % routine))):
        if (float(entry.get("at", 0)) >= opened
                or (kept.get("reason") and alike(entry.get("reason", ""),
                                                 kept["reason"]))):
            return entry
    return None


def pending_live(state_dir):
    """A repair already running, if there is one. Only one runs at a time, so two can't edit the
    same files; a failure meanwhile is queued, and --drain starts it once this one ends."""
    now = time.time()
    for path in sorted(state_dir.glob("*.repair.json")):
        try:
            open_repair = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if float(open_repair.get("deadline", 0)) > now:
            return open_repair
    return None


def overdue(state_dir):
    """Every dispatched repair whose deadline has passed without a word."""
    now = time.time()
    late = []
    for path in sorted(state_dir.glob("*.repair.json")):
        try:
            open_repair = json.loads(path.read_text())
        except (OSError, ValueError):
            # An unreadable record is a repair nobody can account for, so it counts as late.
            late.append((path, {}))
            continue
        if float(open_repair.get("deadline", 0)) <= now:
            late.append((path, open_repair))
    return late
