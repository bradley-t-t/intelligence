"""Serves /server.json: this machine's uptime, load, memory, disk and heat, and every routine
that should be running and whether it is. Read-only; a reading it cannot take shows as unread."""

import json
import os
import threading
import time
import sys

from ServerFeedReadingService import _stamp, disk, host, load, memory, temperature, throttling
from ServerFeedRoutineService import _routine_row, _stamp_row, _sweep_row, _ticked_row, _unit_row

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "lib"))
import owner_config  # noqa: E402  the owner's names, from the profile

# The console polls this; nothing here changes faster than half a minute.
CACHE_SECONDS = 30

# Listed by hand so a missing routine shows as missing. host.routines_feed in the profile replaces
# this list; edit both (deploy/routines-feed-check.py compares them).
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
        "id": "portfolio-speed-scores",
        "label": "Portfolio Speed Scores",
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
        "does": "Answers for a routine that said it needs a person, and puts what broke and whether it is fixed on its ticket.",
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


def routines():
    """Every routine that is meant to be running, and whether it is."""
    rows = []
    own = owner_config.get("host.routines_feed")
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
