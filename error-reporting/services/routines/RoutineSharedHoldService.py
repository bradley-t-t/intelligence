#!/usr/bin/env python3
"""One hold, shared by every routine, for a cause that is not any one routine's fault.

On 2026-12-10 a single account limit failed seven routines. Each one judged itself alone, so it
read the limit as its own breakage: seven tickets, nine repair turns that met the same wall, and
eleven emails telling the owner his automatic fixes had crashed. The repair turns alone spent the
week's allowance, and the cause was outside all of them.

Each routine holding its own state cannot see that. This module is the piece that can: one file
both sides read, written when a shared cause is recognised and read at the door before a run
starts. While it holds, `routine-run.py` skips the run (exit 75, a `skip` line in the ledger), so
no turn starts and nothing is spent. One ticket is filed and one email sent for the cause itself.

Two things trip it, and the second is the one that matters. The first is the account's own limit by
any wording, which `routine-deliver.py` already recognises. The second reads no wording at all: when
three or more routines fail inside ten minutes with the same exit, something they share is down,
whatever it is. A cause nobody has worded yet still trips it, which is the point.

A third trips it slowly: a Mac that is off fails each routine that needs it hours apart, too far
apart for the second to see. A failure that names the Mac, confirmed by the Mac not answering, holds
cause "mac". That one stops no run at the door; it only folds every such failure onto the first
one's ticket and email, with no repair turn, until a folded routine runs clean or the Mac answers.

Folding three unrelated failures into one cause is the risk that buys this. It is bounded: the
owner still hears, once, and the email names every routine folded in, so nothing goes quiet. An
unrecognised cause holds for THIRTY_MINUTES only, so a wrong fold costs each routine one slot.
"""
import contextlib
import fcntl
import json
import os
import re
import time

HOLD = os.path.expanduser("~/routine-logs/shared-hold.json")
# How long a hold lasts when nothing in the cause says when it ends. Short, because this is also
# how long a wrong fold keeps real work waiting.
UNKNOWN_SECONDS = 30 * 60
# A limit runs to the top of an hour or the top of a week and the refusal rarely says which, so an
# hour is the wait, and the probe below decides whether it was long enough.
LIMIT_SECONDS = 60 * 60
# Routines failing this close together, this many of them, are one cause and not that many faults.
TOGETHER_SECONDS = 10 * 60
TOGETHER_COUNT = 3
# A routine that runs less often than this loses real work when a slot is skipped, so its slot is
# run once when the hold clears. The rest catch their next tick on their own.
RARE_SECONDS = 2 * 60 * 60
# A Mac that is off stays off for hours, and the routines that need it report it one by one across
# them, never ten minutes apart. Each report of it renews the hold by this much, so one closed lid is
# one ticket however long it stays closed.
MAC_SECONDS = 12 * 60 * 60
# Causes that fold the tickets of the routines that meet them but stop no run at the door: a routine
# that needs the Mac often does other work too, and its own run is how the Mac's return is seen.
FOLD_ONLY = {"mac"}
# Wordings that carry a reset time, so a hold can end when the limit does instead of guessing.
RESETS_AT = re.compile(r"resets?(?:\s+at)?\s+(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m", re.I)


@contextlib.contextmanager
def _held():
    """The hold's lock, over each read and the write it decides."""
    os.makedirs(os.path.dirname(HOLD), exist_ok=True)
    with open(HOLD + ".lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read():
    try:
        with open(HOLD) as handle:
            kept = json.load(handle)
        return kept if isinstance(kept, dict) and kept.get("cause") else None
    except (OSError, ValueError):
        return None


def _write(kept):
    """Replaced whole, through a temporary file: both sides read this while routines are running,
    and a half-written hold would read as no hold at all."""
    try:
        os.makedirs(os.path.dirname(HOLD), exist_ok=True)
        temporary = HOLD + ".tmp.%d" % os.getpid()
        with open(temporary, "w") as handle:
            json.dump(kept, handle)
        os.replace(temporary, HOLD)
        return True
    except OSError:
        return False


def resets_at(said, now=None):
    """The reset time a refusal names, as a timestamp, or None. A time already past today is
    tomorrow's: a limit refused at 11 PM that resets at 1 AM resets after midnight."""
    found = RESETS_AT.search(said or "")
    if not found:
        return None
    hour = int(found.group(1)) % 12
    if found.group(3).lower() == "p":
        hour += 12
    now = time.time() if now is None else now
    parts = time.localtime(now)
    try:
        when = time.mktime((parts.tm_year, parts.tm_mon, parts.tm_mday, hour,
                            int(found.group(2) or 0), 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    return when + 86400 if when <= now else when


def together(routine, now=None, ledger=None):
    """The other routines that failed in the last TOGETHER_SECONDS, when there are enough of them
    to be one cause. Empty otherwise, and empty when the ledger cannot be read: a reading that
    failed is not evidence of a quiet system."""
    now = time.time() if now is None else now
    if ledger is None:
        try:
            import routine_ledger as ledger
        except ImportError:
            return []
    try:
        rows = ledger.read(now - TOGETHER_SECONDS)
    except Exception:
        return []
    failed = {}
    for row in rows:
        if str(row.get("outcome")) != "fail":
            continue
        name = str(row.get("id") or "")
        if name:
            failed.setdefault(name, row.get("exit"))
    failed.setdefault(str(routine), None)
    if len(failed) < TOGETHER_COUNT:
        return []
    return sorted(failed)


def hold(cause, routine, said="", now=None, seconds=None):
    """Record the cause, and say whether this routine is the first to report it.

    True means this run is the one that files the ticket and sends the email. False means the cause
    is already held and this routine is folded into it, which is how one cause stops being N. None
    means another cause took the hold while the Mac was being probed, and it stands: a "mac" hold
    stops no run, so writing it over a limit would start every held routine again."""
    now = time.time() if now is None else now
    with _held():
        kept = _read()
        if kept and kept.get("cause") == cause and now < kept.get("clears_at", 0):
            kept["folded"] = sorted(set(kept.get("folded") or []) | {str(routine)})
            if cause == "mac":
                kept["clears_at"] = max(kept.get("clears_at", 0), now + MAC_SECONDS)
            _write(kept)
            return False
        if cause == "mac" and kept and kept.get("cause") != "mac":
            return None
        if seconds is None:
            seconds = {"limit": LIMIT_SECONDS, "mac": MAC_SECONDS}.get(cause, UNKNOWN_SECONDS)
        clears = resets_at(said, now) or (now + seconds)
        _write({"cause": cause, "said": " ".join((said or "").split())[:300],
                "at": now, "clears_at": clears, "by": str(routine),
                "folded": [str(routine)], "skipped": (kept or {}).get("skipped") or {},
                "probe": None})
    return True


def check(routine, now=None, command=()):
    """What to tell the door: None to run, or the line the ledger records for a skipped run.

    Past the hold's own time one routine is let through as the probe, so the cause is tested by a
    single run rather than by all of them at once. The probe's own result writes the hold again or
    clears it, through hold() and clear() below.

    The command is kept with the skipped slot, because the door is the only place that knows how
    cron starts this routine, and releasing the slot later means running exactly that again."""
    now = time.time() if now is None else now
    with _held():
        kept = _read()
        if not kept or kept.get("cause") in FOLD_ONLY:
            return None
        if now >= kept.get("clears_at", 0):
            probe = kept.get("probe") or {}
            # A probe that never reported is not a probe that passed, so after one UNKNOWN_SECONDS
            # another routine takes its turn rather than the hold standing for ever.
            if probe.get("routine") and now - probe.get("at", 0) < UNKNOWN_SECONDS:
                if probe["routine"] == str(routine):
                    return None
                return "held: %s, waiting on the %s run that is testing it" % (
                    reason(kept), probe["routine"])
            kept["probe"] = {"routine": str(routine), "at": now}
            _write(kept)
            return None
        note = kept.get("skipped") or {}
        note[str(routine)] = {"at": now, "command": [str(part) for part in command]}
        kept["skipped"] = note
        _write(kept)
    return "held: %s, so this run was not started" % reason(kept)


def sparse(routine, now=None, ledger=None):
    """True when this routine runs seldom enough that a skipped slot is work lost rather than work
    a few minutes late. Read from how often it has actually run, so no routine has to declare it
    and a changed schedule needs no edit here."""
    now = time.time() if now is None else now
    if ledger is None:
        try:
            import routine_ledger as ledger
        except ImportError:
            return False
    try:
        rows = ledger.read(now - 7 * 86400)
    except Exception:
        return False
    # `start` is the ledger's own name for when a run began; a row carries no other time.
    times = sorted(float(row.get("start") or 0) for row in rows
                   if str(row.get("id") or "") == str(routine))
    times = [when for when in times if when]
    if len(times) < 3:
        # Too little history to call it either way, and releasing a slot costs one run while
        # losing one may cost a day's report.
        return True
    gaps = sorted(later - earlier for earlier, later in zip(times, times[1:]))
    return gaps[len(gaps) // 2] > RARE_SECONDS


def clear(routine=None, now=None):
    """Drop the hold after a run that worked, and give back (routine, command) for each slot it
    skipped that is worth running now: the sparse routines, whose next tick is hours away. The
    caller runs each command once, the way cron would have."""
    now = time.time() if now is None else now
    with _held():
        kept = _read()
        if not kept:
            return []
        if kept.get("cause") in FOLD_ONLY and routine is not None and \
                str(routine) not in (kept.get("folded") or []):
            # A routine that never needed the Mac working says nothing about whether the Mac is back.
            return []
        if routine is not None and kept.get("probe") and \
                kept["probe"].get("routine") not in (None, str(routine)):
            # Another routine is the probe. A run that got through on its own schedule proving the
            # cause gone is good news, and taking the hold away here would start every held run at
            # once, which is the pile-up this module exists to stop.
            return []
        try:
            os.unlink(HOLD)
        except OSError:
            pass
    out = []
    for name, slot in sorted((kept.get("skipped") or {}).items(),
                             key=lambda pair: (pair[1] or {}).get("at", 0)):
        slot = slot if isinstance(slot, dict) else {}
        if now - slot.get("at", 0) >= 24 * 3600 or name == str(routine):
            continue
        if slot.get("command") and sparse(name, now):
            out.append((name, list(slot["command"])))
    return out


def reason(kept=None):
    """The cause in the owner's words, for a ledger line, a ticket or an email."""
    kept = kept or _read() or {}
    if kept.get("cause") == "limit":
        return "Claude's usage limit is used up"
    if kept.get("cause") == "mac":
        return "the Mac is not answering"
    folded = kept.get("folded") or []
    if len(folded) > 1:
        return "%s routines failed together, so one thing they share is down" % len(folded)
    return "a cause outside the routine is holding every run"


def drop(cause):
    """Take out a hold of this cause, once the thing it waited on is seen back."""
    with _held():
        kept = _read()
        if kept and kept.get("cause") == cause:
            try:
                os.unlink(HOLD)
            except OSError:
                pass


def keep_ticket(number):
    """Keep the cause's one ticket on the hold while it holds, unless it has one."""
    with _held():
        kept = live()
        if kept and not kept.get("ticket"):
            kept["ticket"] = number
            _write(kept)


def live(now=None):
    """The hold itself, while it holds, for a caller that needs more than reason()."""
    now = time.time() if now is None else now
    kept = _read()
    return kept if kept and now < kept.get("clears_at", 0) else None
