"""Clears the junk off one machine with its own cleaner script, and records what the clean freed and found."""
import base64
import json
import os
import subprocess
from datetime import datetime

from DiskUpkeepMachineService import CLEANERS, connect_opts, cycle_start, guard_says_unreachable, ssh

BASE = os.path.dirname(os.path.abspath(__file__))
REMOTE_PS1 = "disk-upkeep-clean.ps1"
GIB = 1024 ** 3
DEEP_WEEKDAY = 6        # Sunday: Windows also clears superseded updates, which is slow
GONE_AFTER = 20 * 3600  # an app missing this long, over two runs, counts as uninstalled
HISTORY_DAYS = 30


def gb(n):
    return "%.0f GB" % (n / GIB) if n >= 10 * GIB else "%.1f GB" % (n / GIB)


def is_low(free, total):
    """Short of room: under 5% free, or under 15 GB when that is also under 10%."""
    if total <= 0:
        return False
    percent = free * 100.0 / total
    return percent < 5 or (free < 15 * GIB and percent < 10)


def run_cleaner(device, args, timeout):
    """Runs a machine's cleaner with the given arguments and returns what it printed."""
    kind = device["kind"]
    script_path = os.path.join(BASE, CLEANERS[kind])
    if kind == "windows":
        copy = subprocess.run(["scp", "-q"] + connect_opts(device) +
                              [script_path, "%s:%s" % (device["ssh"], REMOTE_PS1)],
                              capture_output=True, text=True, timeout=120)
        if copy.returncode != 0:
            raise RuntimeError((copy.stderr or "scp failed").strip()[-300:])
        command = "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File %s %s" % (
            REMOTE_PS1, " ".join(args))
        result = subprocess.run(ssh(device) + [command], capture_output=True, text=True,
                                timeout=timeout)
    else:
        with open(script_path) as handle:
            script = handle.read()
        shell = ["bash" if kind == "mac" else "sh", "-s", "--"] + args
        argv = shell if device.get("local") else ssh(device) + [" ".join(shell)]
        result = subprocess.run(argv, input=script, capture_output=True, text=True, timeout=timeout)
    if "@" not in result.stdout:
        raise RuntimeError((result.stderr or "the cleaner printed nothing (exit %d)" % result.returncode)
                           .strip()[-300:])
    return result.stdout


def parse(output):
    """The cleaner's lines, as one result."""
    result = {"freed": {}, "moved": {}, "big": [], "notes": [], "alerts": [], "apps": {}}
    for raw in output.splitlines():
        line = raw.rstrip("\r")
        kind, _, rest = line.partition(" ")
        try:
            if kind in ("@before", "@after"):
                free, total = rest.split()[:2]
                result[kind[1:]] = (int(float(free)), int(float(total)))
            elif kind in ("@freed", "@moved"):
                size, _, what = rest.partition(" ")
                bucket = result[kind[1:]]
                bucket[what] = bucket.get(what, 0) + int(float(size))
            elif kind == "@big":
                size, _, path = rest.partition(" ")
                result["big"].append((int(float(size)), path))
            elif kind == "@note":
                result["notes"].append(rest)
            elif kind == "@alert":
                result["alerts"].append(rest)
            elif kind == "@app":
                bundle, _, name = rest.partition("|")
                result["apps"][bundle] = name
        except ValueError:
            continue
    return result


def uninstalled(entry, current, now, record):
    """The apps missing for two runs a day apart. The first reading is only remembered."""
    known = entry.get("apps")
    if known is None:
        if record:
            entry["apps"] = {bundle: {"name": name} for bundle, name in current.items()}
        return []
    known = json.loads(json.dumps(known))
    gone = []
    for bundle, name in current.items():
        known[bundle] = {"name": name}
    for bundle, info in known.items():
        if bundle in current:
            continue
        info.setdefault("missing_since", now)
        info["missing_runs"] = info.get("missing_runs", 0) + 1
        if info["missing_runs"] >= 2 and now - info["missing_since"] >= GONE_AFTER:
            gone.append((bundle, info["name"]))
    if record:
        entry["apps"] = {b: i for b, i in known.items() if b not in {g[0] for g in gone}}
    return gone


def clean(device, entry, now, dry, force):
    """Cleans one machine and updates its entry. Returns a line for the log, or None when skipped."""
    if not dry and not force and entry.get("last_ok", 0) >= cycle_start(now):
        return None
    kind = device["kind"]
    today = datetime.fromtimestamp(now)
    # The slow one runs once that day, on the first clean that reaches the PC.
    deep = kind == "windows" and today.weekday() == DEEP_WEEKDAY and \
        entry.get("deep_on") != today.strftime("%Y-%m-%d")
    timeout = device.get("timeout_seconds", 3600 if deep else 1800)
    findings = entry.setdefault("findings", {})
    try:
        args = ["clean"] if kind != "windows" else []
        if dry:
            args.append("dry")
        elif deep:
            args.append("deep")
        gone = []
        if kind == "mac":
            current = parse(run_cleaner(device, ["apps"], 120))["apps"]
            if current:
                gone = uninstalled(entry, current, now, record=not dry)
            if gone:
                spec = "\n".join("%s|%s" % pair for pair in gone)
                args.append(base64.b64encode(spec.encode()).decode())
        result = parse(run_cleaner(device, args, timeout))
        if "before" not in result or "after" not in result:
            raise RuntimeError("the cleaner did not report the free space")
    except Exception as error:
        if dry:
            return "%s: could not be read (%s)" % (device["name"], str(error)[-200:])
        entry["misses_since"] = entry.get("misses_since") or now
        entry["last_error"] = str(error)[-300:]
        hours = (now - entry["misses_since"]) / 3600
        if hours >= device.get("offline_ok_hours", 24) and not guard_says_unreachable(device["name"]):
            findings["unreachable"] = {
                "text": "Could not clear its junk for %d hours: %s" % (hours, entry["last_error"]),
                "since": findings.get("unreachable", {}).get("since", now)}
        return "%s: not reached (%s)" % (device["name"], entry["last_error"][-120:])

    freed = sum(result["freed"].values())
    moved = sum(result["moved"].values())
    free, total = result["after"]
    if dry:
        return "%s: would free %s%s, %s free of %s" % (
            device["name"], gb(freed), ", and move %s of leftovers to the Trash" % gb(moved) if moved else "",
            gb(free), gb(total))

    current = {}
    if is_low(free, total):
        where = ", ".join("%s %s" % (p.replace("\\", "/").rstrip("/").split("/")[-1] or p, gb(s))
                          for s, p in result["big"][:3])
        current["low-space"] = "Only %s free (%d%%) after clearing the junk%s" % (
            gb(free), free * 100 / total, "; the biggest folders are " + where if where else "")
    for text in result["alerts"]:
        current["alert:%s" % text[:60]] = text
    entry["findings"] = {key: {"text": text, "since": findings.get(key, {}).get("since", now)}
                         for key, text in current.items()}
    entry["last_ok"] = now
    if deep:
        entry["deep_on"] = today.strftime("%Y-%m-%d")
    entry.pop("misses_since", None)
    entry.pop("last_error", None)
    entry["last"] = {"at": now, "freed": freed, "moved": moved, "free": free, "total": total,
                     "items": result["freed"], "leftovers": result["moved"], "notes": result["notes"]}
    history = [h for h in entry.get("history", []) if h["at"] > now - HISTORY_DAYS * 86400]
    history.append({"at": now, "freed": freed, "moved": moved, "free": free})
    entry["history"] = history
    return "%s: freed %s%s, %s free of %s" % (
        device["name"], gb(freed), ", moved %s of leftovers to the Trash" % gb(moved) if moved else "",
        gb(free), gb(total))
