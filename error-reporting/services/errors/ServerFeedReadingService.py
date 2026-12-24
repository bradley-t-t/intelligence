"""Takes the machine's own readings for the server feed: uptime, load, memory, disk, heat and
throttling. Read-only; a reading it cannot take shows as unread."""

import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

# Each subprocess is a local read that answers at once or is stuck; this stops a stuck one.
COMMAND_TIMEOUT = 5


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
