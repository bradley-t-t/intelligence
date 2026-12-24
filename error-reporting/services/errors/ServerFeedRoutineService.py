"""Reads the state of one routine for the server feed, from its systemd unit, its run record, its
tick, its stamp file or its cron line."""

import fcntl
import json
import re
import time
from datetime import datetime
from pathlib import Path

from ServerFeedReadingService import _read, _run, _stamp

HOME = Path.home()
ROUTINE_LOGS = HOME / "routine-logs"


def _unit(name, prop):
    return _run(["systemctl", "show", name, "--property", prop, "--value"])


def _unit_row(spec):
    """A systemd unit's own state. For a timer, ask the timer, not its service: a service that ran
    and exited is inactive by design."""
    if spec["kind"] == "service":
        name = spec["id"] + ".service"
        active = _unit(name, "ActiveState")
        if not active:
            return {"state": "down", "detail": "the unit is not installed"}
        if active != "active":
            return {"state": "down", "detail": "the service is %s" % active}
        since = _unit(name, "ActiveEnterTimestamp")
        return {
            "state": "operational",
            "detail": _unit(name, "SubState") or "active",
            "since": _parse_systemd_time(since),
        }

    name = spec["id"] + ".timer"
    active = _unit(name, "ActiveState")
    if not active:
        return {"state": "down", "detail": "the timer is not installed"}
    if active != "active":
        return {"state": "down", "detail": "the timer is %s" % active}
    return {
        "state": "operational",
        "detail": "waiting",
        "last_run": _parse_systemd_time(_unit(name, "LastTriggerUSec")),
        "next_run": _next_elapse(name),
    }


# Match "min" and "ms" before "m" and "s", or "min" reads as a minute and then "in".
SPAN = re.compile(r"(\d+(?:\.\d+)?)\s*(us|ms|min|[wdhs])")
SPAN_SECONDS = {"us": 1e-6, "ms": 1e-3, "s": 1, "min": 60, "h": 3600, "d": 86400, "w": 604800}


def _next_elapse(name):
    """When a timer fires next. A calendar timer gives a clock time; a timer set from boot gives a
    span, counted here from the boot moment."""
    wall = _parse_systemd_time(_unit(name, "NextElapseUSecRealtime"))
    if wall:
        return wall
    span = _unit(name, "NextElapseUSecMonotonic")
    if not span or span.startswith("n/a"):
        return None
    seconds = sum(float(size) * SPAN_SECONDS[unit] for size, unit in SPAN.findall(span))
    if not seconds:
        return None
    try:
        booted = time.time() - float(_read("/proc/uptime", "0").split()[0])
    except (ValueError, IndexError):
        return None
    return _stamp(booted + seconds)


def _parse_systemd_time(text):
    """A systemd timestamp as an ISO moment, or None. The zone abbreviation is dropped, since
    `strptime` cannot read it, and the rest is read as local time."""
    if not text or text.startswith("n/a"):
        return None
    cleaned = re.sub(r"\s+[A-Z]{2,5}$", "", text.strip())
    cleaned = re.sub(r"^[A-Za-z]{3}\s+", "", cleaned)
    try:
        when = datetime.strptime(cleaned, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return _stamp(when.astimezone().timestamp())


def _routine_row(spec):
    """A cron routine's state from the record its runner left. A routine that never ran is reported
    apart from one that ran badly."""
    record_path = ROUTINE_LOGS / ("%s.status.json" % spec["id"])
    try:
        record = json.loads(record_path.read_text())
        ran = float(record["at"])
        exit_code = record.get("exit")
    except (OSError, ValueError, KeyError, TypeError):
        if record_path.exists():
            return {"state": "degraded", "detail": "its last record could not be read"}
        return {"state": "degraded", "detail": "it has not run since it was installed"}

    behind = (time.time() - ran) / 60 > spec.get("behind_after_minutes", 60)
    if exit_code == 0 and not behind:
        return {"state": "operational", "detail": "finished cleanly", "last_run": _stamp(ran)}
    if exit_code == 0:
        return {"state": "degraded", "detail": "it has not run when it should have", "last_run": _stamp(ran)}
    # 124 is what `timeout` exits with, which for the turns on this machine is
    # a routine that ran out its allowance rather than one that crashed.
    reason = "it ran out of time" if exit_code == 124 else "it exited %s" % exit_code
    return {"state": "degraded", "detail": reason, "last_run": _stamp(ran)}


def _held(path):
    """Whether something holds this lock right now, which for a turn is the run itself."""
    try:
        with open(path, "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def _ticked_row(spec):
    """A routine whose tick starts a turn only when a ticket waits. The tick proves it is alive, the
    lock says a turn is running, and the record says how the last turn ended."""
    tick_path = ROUTINE_LOGS / spec["tick"]
    try:
        tick = json.loads(tick_path.read_text())
        looked = float(tick["at"])
        waiting = int(tick.get("open") or 0) + int(tick.get("stale") or 0)
    except (OSError, ValueError, KeyError, TypeError):
        if tick_path.exists():
            return {"state": "degraded", "detail": "its last look at the queue could not be read"}
        return {"state": "degraded", "detail": "it has not looked at the queue since it was installed"}

    ran = exit_code = None
    try:
        record = json.loads((ROUTINE_LOGS / ("%s.status.json" % spec["id"])).read_text())
        ran = float(record["at"])
        exit_code = record.get("exit")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    last_run = _stamp(ran) if ran else None

    if (time.time() - looked) / 60 > spec.get("tick_behind_after_minutes", 30):
        return {"state": "degraded", "detail": "it has not looked at the queue when it should have", "last_run": last_run}
    if _held(ROUTINE_LOGS / spec["lock"]):
        return {"state": "operational", "detail": "working a ticket", "last_run": last_run}
    if exit_code not in (None, 0):
        reason = "it ran out of time" if exit_code == 124 else "it exited %s" % exit_code
        return {"state": "degraded", "detail": reason, "last_run": last_run}
    # The tick saw work but nothing holds the lock: the turn either already finished (the record is
    # newer) or never started. A couple of minutes of grace covers the gap between stamp and lock.
    if waiting and (ran is None or ran < looked) and time.time() - looked > 120:
        return {"state": "degraded", "detail": "a ticket is waiting and no turn has started on it", "last_run": last_run}
    detail = "nothing waiting" if ran is None else "finished cleanly, nothing waiting"
    return {"state": "operational", "detail": detail, "last_run": last_run}


def _stamp_row(spec):
    """A routine that marks its success by touching a file."""
    marker = ROUTINE_LOGS / spec["stamp"]
    try:
        ran = marker.stat().st_mtime
    except OSError:
        return {"state": "degraded", "detail": "no run has ever succeeded"}
    behind = (time.time() - ran) / 60 > spec.get("behind_after_minutes", 180)
    return {
        "state": "degraded" if behind else "operational",
        "detail": "it has not succeeded when it should have" if behind else "last run succeeded",
        "last_run": _stamp(ran),
    }


def _sweep_row(spec):
    """A sweep that leaves nothing behind when it finds nothing to do. Only its cron line can be
    checked, and the answer says so."""
    table = _run(["crontab", "-l"])
    if not table:
        return {"state": "degraded", "detail": "the schedule could not be read"}
    if spec["cron"] not in table:
        return {"state": "down", "detail": "it is no longer scheduled"}
    return {"state": "operational", "detail": "scheduled"}
