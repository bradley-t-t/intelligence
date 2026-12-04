"""Serves /server.json: this machine's uptime, load, memory, disk and heat, and every routine
that should be running and whether it is. Read-only; a reading it cannot take shows as unread."""

import fcntl
import json
import os
import re
import subprocess
import threading
import time
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "lib"))
import mtoa_config  # noqa: E402  the owner's names, from the profile

HOME = Path.home()
ROUTINE_LOGS = HOME / "routine-logs"

# The console polls this; nothing here changes faster than half a minute.
CACHE_SECONDS = 30

# Each subprocess is a local read that answers at once or is stuck; this stops a stuck one.
COMMAND_TIMEOUT = 5

# The routines meant to run here, listed by hand so a missing one shows as missing.
# A host with more sets the whole list as host.routines_feed in the profile, replacing this one.
# So editing a sentence here changes nothing a reader sees on such a host until that key is edited
# too: deploy/routines-feed-check.py compares the two, and deploy.sh check runs it.
ROUTINES = [
    {
        "id": "error-reporter",
        "label": "Error Reporter",
        "kind": "service",
        "cadence": "Continuous",
        "does": "Receives browser errors, dedupes them, files tickets, and serves the public feed.",
    },
    {
        "id": "uptime-monitor",
        "label": "Uptime Monitor",
        "kind": "timer",
        "cadence": "Every minute",
        "does": "Checks every site from outside and records a site going down and coming back for the status page.",
    },
    {
        "id": "error-monitor",
        "label": "Error Monitor",
        "kind": "routine",
        "cadence": "Every 10 minutes",
        "does": "Claims and fixes the tickets the reporter and the maintenance sweep file.",
        # The tick checks the queue every ten minutes and starts a turn only when a ticket waits,
        # so the tick proves the routine is alive and the record says how the last turn ended.
        "tick": "error-monitor.tick.json",
        "tick_behind_after_minutes": 30,
        "lock": "error-monitor.lock",
    },
    {
        "id": "daily-maintenance",
        "label": "Daily Maintenance",
        "kind": "routine",
        "cadence": "Daily",
        "does": "Re-measures every live site on PageSpeed, files a ticket for anything under 95, and closes the ones that now clear it.",
        "behind_after_minutes": 60 * 26,
    },
    {
        "id": "routine-repair",
        "label": "Routine Repair",
        "kind": "sweep",
        "cadence": "Every 5 minutes",
        "does": "Answers for a routine that said it needs a person, and mails what broke and whether it is fixed.",
        # A sweep that finds nothing leaves no record, so only its cron line can be checked.
        "cron": "routine-repair-sweep.sh",
    },
]

# The three states a row can be in, worst first. `overall` is the worst of them,
# so one dead routine on a quiet machine still reads as a machine with a problem.
RANK = {"down": 3, "degraded": 2, "operational": 1}

# Disk room and board heat: slow failures with no other alert. The board throttles at 80C.
DISK_WARN_PERCENT = 80
DISK_CRITICAL_PERCENT = 92
TEMP_WARN_C = 70
TEMP_CRITICAL_C = 80

_lock = threading.Lock()
_cache = {"body": None, "built": 0.0}


def _run(args):
    """One local command's output, or an empty string where it would not run."""
    try:
        done = subprocess.run(
            args, capture_output=True, text=True, timeout=COMMAND_TIMEOUT
        )
    except (subprocess.SubprocessError, OSError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _stamp(when):
    """A moment, written the way every other feed on this machine writes one."""
    if when is None:
        return None
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read(path, default=""):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def host():
    """What this machine is, and when it booted (a moment, not a duration, so the page can count
    forward without going stale)."""
    model = _read("/proc/device-tree/model").replace("\x00", "").strip()
    release = {}
    for line in _read("/etc/os-release").splitlines():
        name, _, value = line.partition("=")
        release[name] = value.strip('"')
    try:
        booted = time.time() - float(_read("/proc/uptime", "0").split()[0])
    except (ValueError, IndexError):
        booted = None
    return {
        "name": "Sunday Server",
        "model": model or None,
        "os": release.get("PRETTY_NAME") or None,
        "kernel": os.uname().release,
        "booted_at": _stamp(booted),
    }


def load():
    """What the machine is carrying, against how much it can carry, with a per-core figure."""
    try:
        one, five, fifteen = os.getloadavg()
    except OSError:
        return {"error": "the load average could not be read"}
    cores = os.cpu_count() or 1
    return {
        "one": round(one, 2),
        "five": round(five, 2),
        "fifteen": round(fifteen, 2),
        "cores": cores,
        "percent": round(one / cores * 100),
    }


def memory():
    """Memory and swap in megabytes: available, not free, as Linux fills spare memory with cache."""
    fields = {}
    for line in _read("/proc/meminfo").splitlines():
        name, _, value = line.partition(":")
        try:
            fields[name] = int(value.split()[0]) // 1024
        except (ValueError, IndexError):
            continue
    if "MemTotal" not in fields:
        return {"error": "memory could not be read"}
    total = fields["MemTotal"]
    available = fields.get("MemAvailable", fields.get("MemFree", 0))
    swap_total = fields.get("SwapTotal", 0)
    return {
        "total_mb": total,
        "used_mb": total - available,
        "available_mb": available,
        "percent": round((total - available) / total * 100) if total else None,
        "swap_total_mb": swap_total,
        "swap_used_mb": swap_total - fields.get("SwapFree", swap_total),
    }


def disk():
    """Room left on the root filesystem, which holds the home folder every service writes to."""
    try:
        usage = os.statvfs("/")
    except OSError:
        return {"error": "the disk could not be read"}
    block = usage.f_frsize
    total = usage.f_blocks * block
    free = usage.f_bavail * block
    used = total - free
    gb = 1024**3
    return {
        "total_gb": round(total / gb, 1),
        "used_gb": round(used / gb, 1),
        "free_gb": round(free / gb, 1),
        "percent": round(used / total * 100) if total else None,
    }


def temperature():
    """Board heat in Celsius, from the thermal zone file: `vcgencmd` may be missing and needs
    a group this service is not in."""
    raw = _read("/sys/class/thermal/thermal_zone0/temp")
    try:
        return round(int(raw) / 1000, 1)
    except ValueError:
        return None


# Each throttle bit, and whether it means now or at some point since boot.
THROTTLE_BITS = [
    (0, "now", "the power supply is not keeping up"),
    (1, "now", "the board is hot enough to be capped"),
    (2, "now", "the board is hot enough to be slowed"),
    (3, "now", "the board is too hot and is being slowed"),
    (16, "since_boot", "the power supply has not kept up at some point"),
    (17, "since_boot", "the board has been capped at some point"),
    (18, "since_boot", "the board has been slowed at some point"),
    (19, "since_boot", "the board has been too hot at some point"),
]


def throttling():
    """Whether the board is being throttled now, or has been since boot. Without `vcgencmd` this
    reads as unread, not as healthy."""
    raw = _run(["vcgencmd", "get_throttled"])
    match = re.search(r"0x([0-9a-fA-F]+)", raw)
    if not match:
        return {"read": False}
    word = int(match.group(1), 16)
    now = [text for bit, when, text in THROTTLE_BITS if when == "now" and word >> bit & 1]
    ever = [text for bit, when, text in THROTTLE_BITS if when == "since_boot" and word >> bit & 1]
    return {"read": True, "now": now, "since_boot": ever}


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


def routines():
    """Every routine that is meant to be running, and whether it is."""
    rows = []
    own = mtoa_config.get("host.routines_feed")
    for spec in (own if isinstance(own, list) and own else ROUTINES):
        if spec["kind"] in ("service", "timer"):
            reading = _unit_row(spec)
        elif spec["kind"] == "stamp":
            reading = _stamp_row(spec)
        elif spec["kind"] == "sweep":
            reading = _sweep_row(spec)
        elif "tick" in spec:
            reading = _ticked_row(spec)
        else:
            reading = _routine_row(spec)
        rows.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "kind": spec["kind"],
                "cadence": spec["cadence"],
                "does": spec["does"],
                "state": reading.get("state", "degraded"),
                "detail": reading.get("detail", ""),
                "last_run": reading.get("last_run"),
                "next_run": reading.get("next_run"),
                "since": reading.get("since"),
            }
        )
    return rows


def _machine_state(readings):
    """What the machine's readings add up to, and why. A reading that could not be taken never
    lowers the verdict."""
    notes = []
    worst = "operational"

    def lower(to, why):
        nonlocal worst
        notes.append(why)
        if RANK[to] > RANK[worst]:
            worst = to

    room = readings["disk"].get("percent")
    if room is not None and room >= DISK_CRITICAL_PERCENT:
        lower("down", "the disk is nearly full")
    elif room is not None and room >= DISK_WARN_PERCENT:
        lower("degraded", "the disk is filling up")

    heat = readings["temperature_c"]
    if heat is not None and heat >= TEMP_CRITICAL_C:
        lower("down", "the board is too hot")
    elif heat is not None and heat >= TEMP_WARN_C:
        lower("degraded", "the board is running warm")

    held = readings["throttling"]
    if held.get("read") and held.get("now"):
        lower("degraded", held["now"][0])

    return worst, notes


def build():
    """One reading of the whole machine."""
    readings = {
        "host": host(),
        "load": load(),
        "memory": memory(),
        "disk": disk(),
        "temperature_c": temperature(),
        "throttling": throttling(),
    }
    rows = routines()
    machine, notes = _machine_state(readings)

    # The worst problem from either half of the report, so one dead routine shows in the headline.
    overall = machine
    for row in rows:
        if RANK.get(row["state"], 2) > RANK[overall]:
            overall = row["state"]

    stopped = [row["label"] for row in rows if row["state"] == "down"]
    behind = [row["label"] for row in rows if row["state"] == "degraded"]

    return {
        "updated_at": _stamp(time.time()),
        "overall": overall,
        # Why the headline says what it says, in the order a reader would want
        # it: what has stopped, what is behind, then the machine itself.
        "notes": (
            ["%s is not running" % name for name in stopped]
            + ["%s is behind" % name for name in behind]
            + notes
        ),
        **readings,
        "routines": rows,
    }


def feed():
    """The last reading, taken again once older than the cache allows. Built inline, not in the
    background: it is only quick local reads."""
    with _lock:
        if _cache["body"] and time.time() - _cache["built"] < CACHE_SECONDS:
            return _cache["body"]
    body = json.dumps(build())
    with _lock:
        _cache.update(body=body, built=time.time())
    return body
