"""The machines Disk Upkeep reaches: which they are, how ssh reaches one, and when each is next due."""
import json
import os
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CONFIG_PATH = os.path.join(BASE, "config.json")
GUARD_CONFIG = os.path.join(HOME, "device-guard", "config.json")
GUARD_STATE = os.path.join(HOME, "device-guard", "state.json")
CLEANERS = {"mac": "clean_mac.sh", "linux": "clean_linux.sh", "windows": "clean_windows.ps1"}
CONNECT_WAIT = 20       # seconds ssh waits to connect to a machine that answered last run
CONNECT_WAIT_MISSED = 5  # and to one that did not, so a machine gone for weeks costs 5 s an hour
RUN_HOURS = (2, 14)     # a clean starts at 02:00 and at 14:00; the runs between only catch up


def load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def cycle_start(now):
    """The newest 02:00 or 14:00 gone by: a machine cleaned since is done until the next one."""
    moment = datetime.fromtimestamp(now)
    starts = [moment.replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(days=back)
              for back in (0, 1) for hour in RUN_HOURS]
    return max(start for start in starts if start <= moment).timestamp()


def connect_opts(device):
    """ssh and scp's options for a machine. clean_and_count sets the connect wait."""
    return ["-o", "BatchMode=yes", "-o", "ConnectTimeout=%d" % device.get("connect_wait", CONNECT_WAIT)]


def ssh(device):
    return ["ssh"] + connect_opts(device) + ["-o", "ServerAliveInterval=15", device["ssh"]]


def guard_says_unreachable(name):
    """The device guard already raises a machine it cannot reach; one alarm is enough."""
    findings = load(GUARD_STATE, {}).get("devices", {}).get(name, {}).get("findings", {})
    return "unreachable" in findings


def guard_retired():
    """The machines the device guard has retired after days without an answer. A retired machine has no disk
    to clean and no end to its missing: cleaning it raises the same unreachable line every hour, which is an
    alarm nobody can answer. The guard drops `retired` the moment one answers again and raises that return
    itself, so the machine is cleaned again on the next run with nothing else to change."""
    devices = load(GUARD_STATE, {}).get("devices", {})
    return {name for name, entry in devices.items() if isinstance(entry, dict) and entry.get("retired")}


def devices():
    own = load(CONFIG_PATH, {})
    listed = own.get("devices") or load(GUARD_CONFIG, {}).get("devices", [])
    skip = set(own.get("skip", [])) | guard_retired()
    return [d for d in listed if d.get("kind") in CLEANERS and d["name"] not in skip]
