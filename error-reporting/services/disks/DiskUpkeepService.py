#!/usr/bin/env python3
"""Cleans every machine at 02:00 and 14:00, files loose files on the Macs and the PC, and counts caps.json on each run.
Args: --dry-run, --force, --device <name>, show, caps <machine>; only self-rebuilding junk is deleted."""

import base64
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CONFIG_PATH = os.path.join(BASE, "config.json")
STATE_PATH = os.path.join(BASE, "state.json")
GUARD_CONFIG = os.path.join(HOME, "device-guard", "config.json")
GUARD_STATE = os.path.join(HOME, "device-guard", "state.json")
LOG_PATH = os.path.join(HOME, "routine-logs", "disk-upkeep.log")
CLEANERS = {"mac": "clean_mac.sh", "linux": "clean_linux.sh", "windows": "clean_windows.ps1"}
CONNECT_WAIT = 20       # seconds ssh waits to connect to a machine that answered last run
CONNECT_WAIT_MISSED = 5  # and to one that did not, so a machine gone for weeks costs 5 s an hour
UNREACHED_DAYS = 3      # missed this long in a row, a machine is raised every run
UNCOUNTED_HOURS = 6     # a machine that answers but whose caps fail this long is raised every run
REMOTE_PS1 = "disk-upkeep-clean.ps1"
CAPS_PATH = os.path.join(BASE, "caps.json")
FILING_PATH = os.path.join(BASE, "filing.py")
LAYOUT_PATH = os.path.join(BASE, "layout.json")
FILED = re.compile(r"^@filed (\d+) failed=(\d+) busy=(\d+)$", re.M)
UNFILED_DAYS = 3        # a machine that answers but whose files fail to be filed this long is raised
REMOTE_CAPS = "disk-upkeep-caps.py"
CAP_UNITS = ("count", "bytes", "days", "lines", "hours")
# An expire row deletes for good, so it reaches only the folders an archive row made itself,
# ~/Archives/caps-<date>/, and ages each by the date in its name: a move keeps the files' own times.
ARCHIVED = re.compile(r"^caps-(\d{4}-\d{2}-\d{2})$")

# Bytes. A home folder no caps.json row covers is raised only at this size (SYSTEMS.md test 6);
# smaller, every scratch folder would be listed. Checkouts and tool caches below are skipped.
UNLISTED_FLOOR = 100 * 1024 ** 2
UNLISTED_DEPTH = 2
UNLISTED_SKIP = {".cache", ".npm", ".nvm", ".gradle", ".cargo", ".rustup", ".pyenv", ".local",
                 ".config", ".m2", ".bun", "go", "snap", "node_modules", "__pycache__",
                 ".venv", "venv", "Downloads", "Desktop"}


def cap_stems(rows):
    """Each row's path as a real folder, with its glob cut off."""
    stems = set()
    for row in rows or []:
        target = os.path.expanduser(str(row.get("path") or ""))
        stem = target.split("*")[0].rstrip("/")
        if stem.startswith(HOME + os.sep):
            stems.add(stem)
    return stems


def declared(path, stems):
    """True when a row names this path, something above it or something inside it."""
    return any(stem == path or stem.startswith(path + os.sep) or path.startswith(stem + os.sep)
               for stem in stems)


def is_checkout(path):
    return os.path.exists(os.path.join(path, ".git"))


def workspace(path):
    """A folder holding a git checkout: a working area, not a system's data. That covers
    ~/work/worktrees, every child a checkout, and a run folder keeping its clone beside its notes."""
    try:
        kids = [os.path.join(path, name) for name in os.listdir(path)]
    except OSError:
        return False
    # A system folder holding a checkout is missed: the price of naming no working copy every hour.
    return any(os.path.isdir(k) and not os.path.islink(k) and is_checkout(k) for k in kids)


def unlisted(rows):
    """(@unlisted lines, how many) for each path under ~ on this machine over UNLISTED_FLOOR that
    no caps.json row declares. Read-only, and it never walks a folder a row already covers."""
    stems = cap_stems(rows)
    found, stack = [], [(HOME, 1)]
    while stack:
        parent, depth = stack.pop()
        try:
            names = sorted(os.listdir(parent))
        except OSError:
            continue
        for name in names:
            path = os.path.join(parent, name)
            if name in UNLISTED_SKIP or os.path.islink(path) or declared(path, stems):
                continue
            if os.path.isdir(path):
                if is_checkout(path):
                    continue
                if depth < UNLISTED_DEPTH:
                    stack.append((path, depth + 1))
                    continue
                if workspace(path) or is_checkout(path):
                    continue
            try:
                size = size_of(path)
            except Exception:
                continue
            if size >= UNLISTED_FLOOR:
                found.append("@unlisted %s %d bytes with no caps.json row" % (shown(path), size))
    return sorted(found), len(found)
SLOW_ROW = 5            # seconds: a row slower than this is counted twice a day, and carried in between
DEFER_HOURS = 24        # an item a row cannot act on yet (open, too young) is unfixed only after this long
DEFER_KEEP = 20         # first-deferred times kept per row; the oldest are kept, so their clocks run on
DEFERRED = ("open", "recent")  # skip reasons that pass by themselves
GIB = 1024 ** 3

RUN_HOURS = (2, 14)     # a clean starts at 02:00 and at 14:00; the runs between only catch up
DEEP_WEEKDAY = 6        # Sunday: Windows also clears superseded updates, which is slow
GONE_AFTER = 20 * 3600  # an app missing this long, over two runs, counts as uninstalled
HISTORY_DAYS = 30


def load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp_path, STATE_PATH)


def gb(n):
    return "%.0f GB" % (n / GIB) if n >= 10 * GIB else "%.1f GB" % (n / GIB)


def cycle_start(now):
    """The newest 02:00 or 14:00 gone by: a machine cleaned since is done until the next one."""
    moment = datetime.fromtimestamp(now)
    starts = [moment.replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(days=back)
              for back in (0, 1) for hour in RUN_HOURS]
    return max(start for start in starts if start <= moment).timestamp()


def is_low(free, total):
    """Short of room: under 5% free, or under 15 GB when that is also under 10%."""
    if total <= 0:
        return False
    percent = free * 100.0 / total
    return percent < 5 or (free < 15 * GIB and percent < 10)


def connect_opts(device):
    """ssh and scp's options for a machine. clean_and_count sets the connect wait."""
    return ["-o", "BatchMode=yes", "-o", "ConnectTimeout=%d" % device.get("connect_wait", CONNECT_WAIT)]


def ssh(device):
    return ["ssh"] + connect_opts(device) + ["-o", "ServerAliveInterval=15", device["ssh"]]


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


def shown(path):
    """A path as caps.json writes it: under ~, with forward slashes."""
    if path.startswith(HOME):
        path = "~" + path[len(HOME):]
    return path.replace("\\", "/")


class Gone(Exception):
    """A path that vanished between listing and measuring (a .tmp, a session key).
    It is one fewer thing to count, not a failed row, so measurements skip it."""


def newest_mtime(path):
    """When a file last changed, or for a folder the newest file anywhere inside it.
    Raises Gone when it is no longer there."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise Gone(path)
    newest = info.st_mtime
    if stat.S_ISDIR(info.st_mode):
        for root, dirs, files in os.walk(path):
            for name in dirs + files:
                try:
                    newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
                except OSError:
                    continue
    return newest


def size_of(path):
    if os.path.isdir(path) and not os.path.islink(path):
        total = 0
        for root, _, files in os.walk(path):
            for name in files:
                try:
                    total += os.lstat(os.path.join(root, name)).st_size
                except OSError:
                    continue
        return total
    try:
        return os.lstat(path).st_size
    except FileNotFoundError:
        raise Gone(path)


def line_count(path):
    count = 0
    try:
        handle = open(path, "rb")
    except FileNotFoundError:
        raise Gone(path)
    with handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            count += chunk.count(b"\n")
    return count


def first_line_time(path):
    """The time in a ledger's first line (ISO date or epoch seconds), or None."""
    try:
        handle = open(path, errors="replace")
    except FileNotFoundError:
        raise Gone(path)
    with handle:
        field = handle.readline().split("\t")[0].split(" ")[0].strip()
    try:
        return float(field)
    except ValueError:
        pass
    for size, form in ((19, "%Y-%m-%dT%H:%M:%S"), (16, "%Y-%m-%dT%H:%M"), (10, "%Y-%m-%d")):
        try:
            return datetime.strptime(field[:size].replace(" ", "T"), form).timestamp()
        except ValueError:
            continue
    return None


def mtimes(items):
    """Each item's newest mtime, leaving out the ones that have gone since they were listed."""
    found = {}
    for path in items:
        try:
            found[path] = newest_mtime(path)
        except Gone:
            continue
    return found


KEEP_WHOLE = {".git", "node_modules"}     # their empty folders are part of them


def leftover(folder, name):
    """Whether a file is only what a tool leaves behind: the Finder's own, or the cache the Supabase
    CLI writes in any folder it is run from. One holding a project link is never a leftover."""
    return name == ".DS_Store" or (name in ("cli-latest", "linked-project.json") and
                                   folder.replace("\\", "/").endswith("/supabase/.temp") and
                                   not os.path.exists(os.path.join(folder, "project-ref")))


def empty_folders(row):
    """The topmost folders under a prune row's path with no file but leftovers anywhere inside, down to its depth.
    A link, a skipped name, or a folder that cannot be read counts as something inside."""
    skip, found = row.get("skip", []), []

    def empty(folder, level):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return False
        inside, clear = [], True
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and entry.name not in KEEP_WHOLE and \
                    not any(fnmatch.fnmatch(entry.name, s) for s in skip):
                if empty(entry.path, level + 1):
                    inside.append((entry.path, level))
                else:
                    clear = False
            elif not leftover(folder, entry.name):
                clear = False
        if not clear or level == 0:
            found.extend(path for path, at in inside if at < row.get("depth", 99))
        return clear

    top = os.path.expanduser(row["path"])
    if os.path.isdir(top):
        empty(top, 0)
    return sorted(found)


def prune(path):
    """Removes one folder that holds only empty folders. rmdir refuses a folder something was put in
    since it was counted. Returns why it was skipped, or None."""
    if outside(path):
        return "outside"
    for root, _, files in os.walk(path, topdown=False):
        for name in files:
            if leftover(root, name):
                os.remove(os.path.join(root, name))
        os.rmdir(root)
    return None


def cap_items(row):
    """What a row counts: a folder's top-level entries, or what its glob or file matches."""
    if row["action"] == "prune":
        return empty_folders(row)
    full = os.path.expanduser(row["path"])
    if glob.has_magic(full):
        items = glob.glob(full, recursive=True)
    elif os.path.isdir(full) and "lines" not in row:
        items = [os.path.join(full, name) for name in os.listdir(full)]
    elif os.path.lexists(full):
        items = [full]
    else:
        items = []
    skip = row.get("skip", []) + row.get("ours", [])
    skipped = [p for p in items if any(fnmatch.fnmatch(os.path.basename(p), s) for s in skip)]
    # A skipped link (a routine's -latest.log) also keeps the file it points to in the same folder.
    targets = {os.path.realpath(p) for p in skipped if os.path.islink(p) and
               os.path.dirname(os.path.realpath(p)) == os.path.realpath(os.path.dirname(p))}
    # realpath reads every folder on the way, so it is skipped when no link is skipped
    # (156,000 items in ~/.claude/sessions on the Pi took 3.4 s).
    skipped = set(skipped)
    keep = [p for p in items if p not in skipped and not (targets and os.path.realpath(p) in targets)]
    return sorted(os.path.normpath(p) for p in keep)


def measure(row, now):
    """Each place a row is over its cap: (path shown, count, items past the cap)."""
    unit = [u for u in CAP_UNITS if u in row]
    if len(unit) != 1 or row.get("action") not in ("trim", "archive", "report", "expire", "prune"):
        raise ValueError("needs one of %s and an action" % "/".join(CAP_UNITS))
    unit = unit[0]
    if row["action"] == "expire" and unit != "days":
        raise ValueError("expire needs a days cap")
    if (row["action"] == "prune") != (unit == "hours"):
        raise ValueError("a prune row, and no other, needs an hours cap")
    cap = row[unit]
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0 or \
            (cap == 0 and row["action"] != "report"):
        raise ValueError("the cap must be a whole number, above 0 unless the row only reports")
    items = cap_items(row)
    if unit == "lines" or (unit == "bytes" and row.get("each")):
        overs = []
        for path in items:
            if os.path.isdir(path):
                continue
            try:
                n = line_count(path) if unit == "lines" else size_of(path)
            except Gone:
                continue
            if n > cap:
                overs.append((shown(path), n, [path]))
        return unit, cap, overs
    if unit == "count" and cap == 0:  # nothing may be here, so each entry is named
        return unit, cap, [(shown(path), 1, []) for path in items]
    if unit == "count":
        # Entries are only counted. Their ages are read (a walk of each folder) only to pick what
        # an archive row moves, never for a report row or a row under its cap.
        if len(items) <= cap:
            return unit, cap, []
        past = []
        if row["action"] != "report":
            ages = mtimes(items)
            past = sorted(ages, key=ages.get, reverse=True)[cap:]
        return unit, cap, [(row["path"], len(items), past)]
    if unit == "bytes":
        sizes = {}
        for path in items:
            try:
                sizes[path] = size_of(path)
            except Gone:
                continue
        total = sum(sizes.values())
        if total <= cap or not sizes:
            return unit, cap, []
        past, left = [], total
        ages = mtimes(sizes)
        for path in sorted(ages, key=ages.get):
            if left <= cap:
                break
            past.append(path)
            left -= sizes[path]
        return unit, cap, [(row["path"], total, past)]
    ages = {}
    one_file = items == [os.path.normpath(os.path.expanduser(row["path"]))]
    for path in items:
        if row["action"] == "expire":
            when = archived_on(path)
            if when is not None:
                ages[path] = (now - when) / 86400
            continue
        try:
            when = first_line_time(path) if one_file and os.path.isfile(path) else None
            ages[path] = (now - (when or newest_mtime(path))) / (3600 if unit == "hours" else 86400)
        except Gone:
            continue
    past = [p for p, age in ages.items() if age > cap]
    if not past:
        return unit, cap, []
    return unit, cap, [(row["path"], int(max(ages.values())), sorted(past, key=ages.get, reverse=True))]


_OPEN = None


def is_open(path, fresh=False):
    """Whether any process holds the file, or a file inside the folder, open right now.
    fresh re-reads the Linux list instead of using the one read earlier in the run."""
    global _OPEN
    if sys.platform.startswith("linux"):
        if _OPEN is None or fresh:
            _OPEN = set()
            for fd_dir in glob.glob("/proc/[0-9]*/fd"):
                try:
                    for fd in os.listdir(fd_dir):
                        _OPEN.add(os.readlink(os.path.join(fd_dir, fd)))
                except OSError:
                    continue
        real = os.path.realpath(path)
        return any(p == real or p.startswith(real + os.sep) for p in _OPEN)
    if sys.platform == "darwin":
        argv = ["lsof", "-t", "+D", path] if os.path.isdir(path) else ["lsof", "-t", "--", path]
        try:
            return bool(subprocess.run(argv, capture_output=True, text=True, timeout=120).stdout.strip())
        except (OSError, subprocess.TimeoutExpired):
            return True
    return False  # Windows refuses to move or replace a file in use, which skips it anyway


def git_root(path):
    """The work tree a path is in or is, or None."""
    probe = path if os.path.isdir(path) else os.path.dirname(path)
    while probe.startswith(HOME) and probe != HOME:
        if os.path.exists(os.path.join(probe, ".git")):
            return probe
        probe = os.path.dirname(probe)
    return None


def git_holds_work(root):
    """True when a work tree is dirty, has a stash, or has commits not on a remote, or git cannot tell.
    A linked worktree (its .git is a file) holds only its checked-out files: its branches, commits and
    stash live in the repository it was added from, which moving the folder leaves in place, so only
    a dirty tree is work there. Reading the shared branches instead kept a clean worktree forever over
    its cap for every merged branch of that repository whose remote copy was deleted."""
    checks = [["status", "--porcelain"]]
    if not os.path.isfile(os.path.join(root, ".git")):
        checks += [["stash", "list"], ["log", "--oneline", "--branches", "--not", "--remotes"]]
    try:
        results = [subprocess.run(["git", "-C", root] + c, capture_output=True, text=True, timeout=120)
                   for c in checks]
    except (OSError, subprocess.TimeoutExpired):
        return True
    return any(r.returncode != 0 or r.stdout.strip() for r in results)


def outside(path):
    """True for anything caps must not touch: outside home, or already in ~/Archives."""
    real = os.path.realpath(path)
    home = os.path.realpath(HOME)
    return not real.startswith(home + os.sep) or real.startswith(os.path.join(home, "Archives") + os.sep)


def appends_only(path):
    """Whether every descriptor open on the file right now is one a trim in place cannot hurt: a
    reader, which sees the file shorten, or an O_APPEND writer. Linux only: it reads /proc."""
    if not sys.platform.startswith("linux"):
        return False
    real, found = os.path.realpath(path), False
    for fd_dir in glob.glob("/proc/[0-9]*/fd"):
        try:
            names = os.listdir(fd_dir)
        except OSError:
            continue  # a process this user cannot read, which is_open cannot see either
        for fd in names:
            try:
                if os.readlink(os.path.join(fd_dir, fd)) != real:
                    continue
            except OSError:
                continue  # the descriptor closed between the listing and the read
            try:
                with open(os.path.join(os.path.dirname(fd_dir), "fdinfo", fd)) as handle:
                    flags = next(int(line.split()[1], 8)
                                 for line in handle if line.startswith("flags:"))
            except (OSError, StopIteration, ValueError):
                # Unreadable flags give the trim no grounds to believe the writer would keep up.
                return False
            found = True
            # An O_APPEND writer seeks to the end on every write, so it writes after the kept lines;
            # a writer holding a place in the file gives no such grounds.
            if flags & (os.O_WRONLY | os.O_RDWR) and not flags & os.O_APPEND:
                return False
    return found  # False when nothing holds it


def trim_in_place(path, keep):
    """Keeps the newest lines of a file a process holds open in the file itself: the inode stays, so
    the writer's descriptor writes to the file the owner reads, not an unlinked copy nothing can."""
    with open(path, "r+b") as handle:
        tail = b"".join(deque(handle, maxlen=keep))
        # A line appended between the read and the truncate is lost, as in any trim of a file in
        # use: the price of a log in use having any outflow at all.
        handle.seek(0)
        handle.write(tail)
        handle.truncate()
    return None


def trim(path, keep):
    """Keeps the newest lines of a file, written beside it and renamed over it, or kept in the file
    itself when a process holds it open and appends to it. Never a link, never outside home."""
    if os.path.islink(path):  # the rename would turn it into a plain file
        return "link"
    if outside(path):
        return "outside"
    if is_open(path):
        # A rename leaves the holder appending to an unlinked copy, so trim in place, only where every
        # writer appends; without this a cap on a running service's log never acts.
        if not os.path.isfile(path) or not appends_only(path):
            return "open"
        return trim_in_place(path, keep)
    with open(path, "rb") as handle:
        tail = deque(handle, maxlen=keep)
    tmp_path = "%s.caps-%d.tmp" % (path, os.getpid())
    with open(tmp_path, "wb") as handle:
        handle.writelines(tail)
    try:
        shutil.copymode(path, tmp_path)
        if is_open(path, fresh=True):  # a job may have opened it while the tail was read
            os.remove(tmp_path)
            return "open"
        os.replace(tmp_path, path)
    except OSError:
        os.remove(tmp_path)
        raise
    return None


def archive(path, now):
    """Moves one item past its cap into ~/Archives/caps-<date>/, keeping its place under home.
    Returns why it was skipped, or None once moved."""
    store = os.path.join(HOME, "Archives")
    if outside(path if not os.path.islink(path) else os.path.dirname(path)):
        return "outside"
    if newest_mtime(path) > now - 86400:
        return "recent"
    if is_open(path):
        return "open"
    root = git_root(path)
    if root and (root != path or git_holds_work(root)):
        return "git"
    dest = os.path.join(store, "caps-" + datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
                        os.path.relpath(path, HOME))
    base, n = dest, 1
    while os.path.lexists(dest):
        dest, n = "%s.%d" % (base, n), n + 1
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(path, dest)
    return None


def archived_on(path):
    """When an archive row made this folder, read from its caps-<date> name, or None for anything
    else in ~/Archives, which an expire row never touches."""
    match = ARCHIVED.match(os.path.basename(os.path.normpath(path)))
    if not match or os.path.islink(path) or not os.path.isdir(path) or \
            os.path.dirname(os.path.realpath(path)) != os.path.realpath(os.path.join(HOME, "Archives")):
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d").timestamp()
    except ValueError:
        return None


def expire(path):
    """Deletes one caps-<date> folder an archive row made. Returns why it was skipped, or None."""
    if archived_on(path) is None:
        return "outside"
    shutil.rmtree(path)
    return None


def keep_lines(row):
    """How many lines a trim keeps: the row's own "keep", or 80% of its cap, so a busy log is not
    over again by the next hour."""
    keep = row.get("keep")
    if isinstance(keep, int) and not isinstance(keep, bool) and 0 < keep <= row["lines"]:
        return keep
    return max(1, row["lines"] * 4 // 5)


def enforce(row, overs, now):
    """Brings one row back under its cap (report rows change nothing). Returns a note or None,
    the paths deferred for a reason that passes by itself, and the skip count per reason."""
    action = row["action"]
    if action == "report" or not overs:
        return None, [], {}
    done, skipped, deferred = 0, {}, []
    for _, _, past in overs:
        for path in past:
            try:
                why = trim(path, keep_lines(row)) if action == "trim" else \
                    expire(path) if action == "expire" else \
                    prune(path) if action == "prune" else archive(path, now)
            except (Gone, FileNotFoundError):
                why = "gone"
            except Exception as error:
                why = "error: %s" % str(error)[-80:]
            if why in DEFERRED:
                deferred.append(path)
            if why:
                skipped[why] = skipped.get(why, 0) + 1
            else:
                done += 1
    word = {"trim": "trimmed", "expire": "expired", "prune": "removed"}.get(action, "archived")
    skips = ", ".join("%s %d" % kv for kv in sorted(skipped.items()))
    note = "@note caps %s %d of %s%s" % (word, done, row["path"], "; skipped " + skips if skips else "")
    return note, deferred, skipped


SKIP_WORDS = {"link": "a link", "outside": "outside home", "git": "in a git folder with work"}


def unfixed_why(skipped, expired):
    """Why a row is still over, in a few words for the ticket: each skip reason with its count.
    A waiting reason is named only once it has waited DEFER_HOURS (expired)."""
    parts = []
    for why, n in sorted(skipped.items()):
        if why == "gone" or (why in DEFERRED and not expired):
            continue
        if why in DEFERRED:
            word = "%s for %d hours" % ("open" if why == "open" else "too new", DEFER_HOURS)
        elif why.startswith("error"):
            word = "not allowed" if "denied" in why or "not permitted" in why else "error (%s)" % why[7:47]
        else:
            word = SKIP_WORDS.get(why, why)
        parts.append("%d %s" % (n, word))
    return ", ".join(parts) or "still over after acting"


def clean_deferred(value):
    """A row's saved first-deferred times ({path: epoch}), with anything damaged left out."""
    if not isinstance(value, dict):
        return {}
    return {p: t for p, t in value.items()
            if isinstance(p, str) and isinstance(t, (int, float)) and not isinstance(t, bool)}


def count_caps(rows, dry, deferred=None):
    """Counts and, unless dry, enforces this machine's rows; prints @over, @row and @defer lines
    the Pi parses. Returns the lines and the @caps numbers."""
    now = time.time()
    lines, over, unfixed = [], 0, 0
    for index, row in enumerate(rows):
        acts = not dry and row.get("action") != "report"
        started, over_before, unfixed_before, ok = time.time(), over, unfixed, "ok"
        try:
            unit, cap, overs = measure(row, now)
            if acts and overs:
                if row["action"] == "trim" and unit != "lines":
                    raise ValueError("trim needs a lines cap")
                note, waiting, skipped = enforce(row, overs, now)
                # A file that vanished needs nobody: the count after acting says whether the row is under.
                stuck = any(why not in DEFERRED + ("gone",) for why in skipped)
                lines.append(note)
                unit, cap, overs = measure(row, now)
                before = clean_deferred((deferred or [])[index] if index < len(deferred or []) else {})
                since = {p: min(before.get(p, now), now) for p in waiting}
                kept = sorted(since, key=since.get)[:DEFER_KEEP]
                for path in kept:
                    lines.append("@defer %d %.0f %s" % (index, since[path], path))
                if waiting:
                    first = min(since.values())
                    lines.append("@note caps deferred %d of %s, waiting since %s" % (
                        len(waiting), row["path"], datetime.fromtimestamp(first).strftime("%Y-%m-%d %H:%M")))
                # Still over is unfixed unless all it waits on passes by itself and has not waited
                # DEFER_HOURS yet. An item dropped past DEFER_KEEP restarts its clock.
                expired = bool(waiting) and min(since.values()) <= now - DEFER_HOURS * 3600
                young = waiting and not stuck and not expired
                if overs and not young:
                    unfixed += 1
                    lines.append("@why %d %s: %s" % (index, row["path"], unfixed_why(skipped, expired)))
            for path, count, _ in overs:
                lines.append("@over %s %d %d %s" % (path, count, cap, unit))
            over += len(overs)
        except Exception as error:
            if acts:
                unfixed += 1
                lines.append("@why %d %s: failed (%s)" % (index, row.get("path", "?"), str(error)[-60:]))
            ok = "failed"
            lines.append("@note caps row %d (%s) failed: %s" % (index + 1, row.get("path", "?"),
                                                                str(error)[-200:]))
        lines.append("@row %d %.2f %d %d %s" % (index, time.time() - started, over - over_before,
                                                unfixed - unfixed_before, ok))
    lines.append("@caps over=%d of=%d unfixed=%d" % (over, len(rows), unfixed))
    return lines, over


def caps_machine(device):
    """Which machine's caps.json rows a device takes: the Pi itself, the Mac, the PC."""
    if device.get("caps"):
        return device["caps"]
    if device.get("local"):
        return "pi"
    return {"mac": "mac", "windows": "pc"}.get(device["kind"], device["name"].lower())


def rows_for(rows, machine):
    """The caps.json rows one machine takes: its own, and the ones for "all"."""
    return [r for r in rows if r.get("machine") in (machine, "all")]


def run_caps(device, rows, dry, deferred=None):
    """Counts one machine's caps where it lives. Returns the lines it printed."""
    if device.get("local"):
        return count_caps(rows, dry, deferred)[0]
    payload = base64.b64encode(json.dumps({"dry": dry, "caps": rows, "deferred": deferred or []}).encode()).decode()
    with open(os.path.abspath(__file__), "rb") as handle:
        source = handle.read()

    def ask(argv, stdin):
        result = subprocess.run(argv, input=stdin, capture_output=True, timeout=900)
        if result.returncode == 255:  # ssh itself could not connect
            raise Asleep()
        out = result.stdout.decode(errors="replace")
        return [l.rstrip("\r") for l in out.splitlines() if l.startswith("@")], result

    if device["kind"] == "windows":
        # The PC keeps its copy; it is sent again only when it is missing or differs from this one.
        # The rows go in on stdin: cmd.exe cuts a command line off at 8,191 characters.
        argv = ssh(device) + ["python %s caps --rows - --expect %s" % (
            REMOTE_CAPS, hashlib.sha256(source).hexdigest())]
        lines, result = ask(argv, payload.encode())
        if not any(l.startswith("@caps over=") for l in lines):
            copy = subprocess.run(["scp", "-q"] + connect_opts(device) +
                                  [os.path.abspath(__file__), "%s:%s" % (device["ssh"], REMOTE_CAPS)],
                                  capture_output=True, text=True, timeout=120)
            if copy.returncode != 0:
                raise RuntimeError((copy.stderr or "scp failed").strip()[-300:])
            lines, result = ask(argv, payload.encode())
    else:
        lines, result = ask(ssh(device) + ["python3 - caps --rows %s" % payload], source)
    if not any(l.startswith("@caps over=") for l in lines):
        raise RuntimeError((result.stderr.decode(errors="replace") or
                            "the counter printed nothing (exit %d)" % result.returncode).strip()[-300:])
    return lines


def unique_keys(pairs):
    """A JSON object as a dict, refusing a key given twice (json would keep the last one silently)."""
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError("duplicate key %r" % key)
        seen[key] = value
    return seen


def read_caps():
    """caps.json as (rows, dry). No file means no rows. Raises ValueError saying what is wrong
    with a file that is there but badly shaped."""
    if not os.path.exists(CAPS_PATH):
        return [], True
    try:
        with open(CAPS_PATH) as handle:
            caps = json.load(handle, object_pairs_hook=unique_keys)
    except (OSError, ValueError) as error:
        raise ValueError("caps.json cannot be read (%s)" % str(error)[-120:])
    if not isinstance(caps, dict):
        raise ValueError("caps.json is not an object")
    rows, dry = caps.get("caps"), caps.get("dry", True)
    if not isinstance(rows, list):
        raise ValueError('"caps" in caps.json is not a list')
    if not all(isinstance(r, dict) for r in rows):
        raise ValueError("a row in caps.json is not an object")
    if not isinstance(dry, bool):
        raise ValueError('"dry" in caps.json is not true or false')
    return rows, dry


class Asleep(Exception):
    """The machine did not answer ssh."""


def saved_row(last):
    """A saved row count, or None when any part of it is the wrong type (a damaged or
    hand-edited state file): that row is then counted again and its entry replaced."""
    if not isinstance(last, dict) or not isinstance(last.get("lines"), list) or \
            not all(isinstance(l, str) for l in last["lines"]):
        return None
    numbers = [last.get(k) for k in ("secs", "at", "over", "unfixed")]
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
        return None
    return last


def row_key(row):
    """A row's name in the saved counts: the whole row, so an edited row is counted afresh."""
    return json.dumps(row, sort_keys=True)


def machines_said(names):
    """Machine names for a status line: "the Mac", or "the Desktop, the Mac and the Pi"."""
    named = ["the %s" % name for name in names]
    if len(named) < 3:
        return " and ".join(named)
    return "%s and %s" % (", ".join(named[:-1]), named[-1])


def report_row(key):
    """The row a saved count's key names when it only reports, or None."""
    try:
        row = json.loads(key)
    except ValueError:
        return None
    return row if isinstance(row, dict) and row.get("action") == "report" else None


def caps_for(device, rows, dry, saved, now):
    """One machine's count: its lines and @caps numbers, or why it failed (never affects the clean).
    A row slower than SLOW_ROW is counted after 02:00 and after 14:00, and carried in between."""
    rows = rows_for(rows, caps_machine(device))
    if not rows:
        return None
    before = saved.get("rows") if isinstance(saved, dict) and isinstance(saved.get("rows"), dict) else {}
    since = cycle_start(now)
    counted = {}
    for key in {row_key(r) for r in rows}:
        last = saved_row(before.get(key))
        # Recount when the dry setting changed (so the row really acts) or items wait (so an open
        # file is retried next hour).
        if last and last.get("ok") and last.get("dry") is dry and last["secs"] > SLOW_ROW and \
                last["at"] >= since and not last.get("deferred"):
            counted[key] = last
    todo = [r for r in rows if row_key(r) not in counted]
    notes = []
    if todo:
        waited = [clean_deferred(before.get(row_key(r), {}).get("deferred")
                                 if isinstance(before.get(row_key(r)), dict) else None) for r in todo]
        try:
            lines = run_caps(device, todo, dry, waited)
        except Asleep:
            return {"error": "asleep", "of": len(rows)}
        except Exception as error:
            return {"error": str(error)[-200:], "of": len(rows)}
        overs, waiting, whys = [], {}, {}
        for line in lines:
            if line.startswith("@why "):
                fields = line.split(None, 2)
                if len(fields) == 3 and fields[1].isdigit():
                    whys[int(fields[1])] = fields[2]
                continue
            if line.startswith("@defer "):
                fields = line.split(None, 3)
                try:
                    waiting.setdefault(int(fields[1]), {})[fields[3]] = float(fields[2])
                except (IndexError, ValueError):
                    pass
            elif line.startswith("@over "):
                overs.append(line)
            elif line.startswith("@note "):
                notes.append(line)
            elif line.startswith("@row "):
                fields = line.split()
                try:
                    row = todo[int(fields[1])]
                    counted[row_key(row)] = {"lines": overs, "secs": float(fields[2]), "over": int(fields[3]),
                                             "unfixed": int(fields[4]), "ok": fields[5] == "ok", "at": now,
                                             "dry": dry, "deferred": waiting.get(int(fields[1]), {}),
                                             "why": whys.get(int(fields[1]), "")}
                except (IndexError, ValueError):
                    pass
                overs = []
        for row in todo:  # a counter that printed no @row lines: count the row once, carry nothing
            counted.setdefault(row_key(row), {"lines": [], "secs": 0, "over": 0, "unfixed": 0,
                                              "ok": False, "at": now, "dry": dry})
    result = {"lines": [], "over": 0, "of": len(rows), "unfixed": 0, "notes": notes, "rows": counted,
              "carried": sorted(r["at"] for r in counted.values() if r["at"] < now)}
    for key in sorted(counted, key=lambda k: [row_key(r) for r in rows].index(k)):
        entry = counted[key]
        mark = "" if entry["at"] >= now else "\tcounted %s" % datetime.fromtimestamp(entry["at"]).strftime(
            "%Y-%m-%d %H:%M")
        result["lines"] += [line + mark for line in entry["lines"]]
        result["over"] += entry["over"]
        result["unfixed"] += entry["unfixed"]
    return result


def file_loose(device, entry, now, dry, force):
    """Runs filing.py on a Mac or the PC after 02:00 and after 14:00: loose files go into layout.json's folders under
    one naming style. Returns a line for the log, or None when there is nothing to say."""
    if device["kind"] not in ("mac", "windows") or \
            (not dry and not force and entry.get("filed_at", 0) >= cycle_start(now)):
        return None
    try:
        with open(FILING_PATH, encoding="utf-8") as handle:
            source = handle.read()
        with open(LAYOUT_PATH, encoding="utf-8") as handle:
            layout = json.dumps(json.load(handle))
        source += "\nrun(json.loads(%r), %r)\n" % (layout, dry)
        python = "python" if device["kind"] == "windows" else "python3"
        result = subprocess.run(ssh(device) + [python + " -"], input=source.encode(),
                                capture_output=True, timeout=600)
        out = result.stdout.decode(errors="replace").replace("\r", "")
        counts = FILED.search(out)
        if result.returncode or not counts:
            raise RuntimeError((result.stderr.decode(errors="replace") or "it printed nothing").strip()[-200:])
        filed, failed, _ = map(int, counts.groups())
        if failed:
            raise RuntimeError("; ".join(l[8:] for l in out.splitlines() if l.startswith("@failed "))[:200])
    except Exception as error:
        if not dry:
            entry["unfiled_since"] = entry.get("unfiled_since") or now
        return "%s: loose files not filed (%s)" % (device["name"], str(error)[-200:])
    if not dry:
        entry["filed_at"] = now
        entry.pop("unfiled_since", None)
    moved = [l[6:] for l in out.splitlines() if l.startswith("@file ")]
    return "%s: %s %d loose files%s" % (device["name"], "would file" if dry else "filed", filed,
                                        "".join("\n    " + m for m in moved)) if filed else None


def clean_and_count(device, entry, now, dry, force, rows, caps_dry, saved):
    """Cleans one machine when due, then counts its caps every run. caps_dry alone decides
    whether caps act (caps.json's dry flag, or True under --dry-run)."""
    # misses_since means the machine did not answer last run, so it gets the short connect wait;
    # the 02:00 and 14:00 cleans always give the full wait, so a slow machine is locked out half a day at most.
    missed = entry.get("misses_since") and datetime.fromtimestamp(now).hour not in RUN_HOURS
    device = dict(device, connect_wait=CONNECT_WAIT_MISSED if missed else CONNECT_WAIT)
    line = clean(device, entry, now, dry, force)
    if not entry.get("misses_since"):
        line = "; ".join(filter(None, (line, file_loose(device, entry, now, dry, force)))) or None
    if rows is None:
        return line, None
    if line and (line.startswith(device["name"] + ": not reached") or
                 line.startswith(device["name"] + ": could not be read")):
        mine = rows_for(rows, caps_machine(device))
        return line, ({"error": "asleep", "of": len(mine)} if mine else None)
    return line, caps_for(device, rows, caps_dry, saved, now)


def caps_main(argv):
    """`caps <machine>` reads caps.json beside this file; `caps --rows <base64>` is how ssh calls it,
    with - for base64 on stdin."""
    if argv[:1] == ["--rows"] and len(argv) > 1:
        if argv[2:3] == ["--expect"]:
            with open(os.path.abspath(__file__), "rb") as handle:
                mine = hashlib.sha256(handle.read()).hexdigest()
            if argv[3:4] != [mine]:
                print("@caps stale: this copy differs from the Pi's")
                return 0
        spec = json.loads(base64.b64decode(sys.stdin.read() if argv[1] == "-" else argv[1]).decode())
        rows, dry, deferred = spec.get("caps", []), spec.get("dry", True), spec.get("deferred")
    else:
        try:
            rows, dry = read_caps()
        except ValueError as error:
            print("@caps skipped: %s" % error)
            return 0
        machine = argv[0] if argv else "pi"
        rows, deferred = rows_for(rows, machine), None
    print("\n".join(count_caps(rows, dry, deferred if isinstance(deferred, list) else None)[0]))
    return 0


def devices():
    own = load(CONFIG_PATH, {})
    listed = own.get("devices") or load(GUARD_CONFIG, {}).get("devices", [])
    skip = set(own.get("skip", [])) | guard_retired()
    return [d for d in listed if d.get("kind") in CLEANERS and d["name"] not in skip]


def run_all(dry, force, only):
    machines = [d for d in devices() if not only or d["name"].lower() == only.lower()]
    if not machines:
        print("disk upkeep: no machines to clean", file=sys.stderr)
        return 1
    state = load(STATE_PATH, {})
    # A state file of the wrong shape counts as empty, the same as a cut-off one.
    if not isinstance(state, dict) or not all(isinstance(state.get(k, {}), dict) for k in ("devices", "caps")):
        state = {}
    entries = state.setdefault("devices", {})
    # A machine the guard has retired keeps no record here either: a finding nothing can clear and a miss
    # that only grows would go on being reported long after the machine stopped being cleaned.
    for name in sorted(guard_retired()):
        print("disk upkeep: %s skipped, the device guard has retired it" % name)
        if entries.get(name):
            entries[name] = {}
    for name, entry in list(entries.items()):
        numbers = [entry.get(k, 0) for k in ("misses_since", "last_ok")] if isinstance(entry, dict) else [""]
        if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
            entries[name] = {}
    now = time.time()
    # caps.json is read once, here. A broken one skips the caps and never touches a clean. Its dry
    # flag is remembered, so a broken file during the dry period files no ticket and after it does.
    caps_dry, skipped = state.get("caps_dry", True), None
    try:
        caps_rows, caps_dry = read_caps()
        caps_dry = caps_dry or dry
        if not dry:
            state["caps_dry"] = caps_dry
    except ValueError as error:
        caps_rows, skipped = None, str(error)
    # Each machine's last good count is kept, so a run that cannot reach a machine still prints
    # its last count (marked with its time) instead of nothing, and a slow row is carried.
    saved = dict(state.get("caps", {}))
    with ThreadPoolExecutor(max_workers=len(machines)) as pool:
        jobs = {d["name"]: pool.submit(clean_and_count, d, entries.setdefault(d["name"], {}), now, dry,
                                       force, caps_rows, caps_dry, saved.get(d["name"]))
                for d in machines}
    lines, counted, crashed = [], {}, []
    for name, job in jobs.items():
        try:
            line, caps = job.result()
            if caps:
                counted[name] = caps
        except Exception as error:
            if dry:
                line = "%s: the cleaner failed: %s" % (name, error)
            else:
                entries[name].setdefault("findings", {})["upkeep-error"] = {
                    "text": "Disk upkeep failed on it: %s" % error, "since": now}
                line = "%s: failed: %s" % (name, error)
                crashed.append("disk upkeep failed on %s" % name)
        if line:
            lines.append(line)
    failed, notes = {}, []
    for name, caps in counted.items():
        if "error" in caps:
            failed[name] = caps
        else:
            notes += ["%s (%s)" % (note, name) for note in caps.pop("notes")]
            saved[name] = dict(caps, at=now)
    # Never time a clause below: a reworded line reads as a new failure to routine-deliver.py. Its
    # send hold and MAX_SENDS already limit repeats; never limit them again here.
    attention = list(crashed)
    if not dry:
        for device in machines:
            since = entries[device["name"]].get("misses_since")
            if since and now - since >= UNREACHED_DAYS * 86400:
                attention.append("%s not reached since %s" % (
                    device["name"], datetime.fromtimestamp(since).strftime("%Y-%m-%d")))
        for device in machines:
            since = entries[device["name"]].get("unfiled_since")
            if since and now - since >= UNFILED_DAYS * 86400:
                attention.append("loose files not filed on %s since %s" % (
                    device["name"], datetime.fromtimestamp(since).strftime("%Y-%m-%d")))
        # A disk short of room is raised every run until a clean finds room again.
        for device in machines:
            findings = entries[device["name"]].get("findings")
            if isinstance(findings, dict) and "low-space" in findings:
                attention.append("%s is low on space" % device["name"])
        # A machine that answered the clean but whose caps could not be counted keeps its last
        # count. Past UNCOUNTED_HOURS in a row it is raised every run until it is counted again.
        uncounted = state.get("uncounted") if isinstance(state.get("uncounted"), dict) else {}
        for device in machines:
            name = device["name"]
            if name in failed and failed[name]["error"] != "asleep" and not entries[name].get("misses_since"):
                uncounted.setdefault(name, now)
            else:
                uncounted.pop(name, None)
        for name, since in sorted(uncounted.items()):
            if isinstance(since, (int, float)) and now - since >= UNCOUNTED_HOURS * 3600:
                attention.append("caps not counted on %s since %s" % (
                    name, datetime.fromtimestamp(since).strftime("%Y-%m-%d %H:%M")))
        state["uncounted"] = uncounted
        state["caps"] = saved
        known = {d["name"] for d in devices()}
        for table in (entries, state["caps"], state["uncounted"]):
            for name in list(table):
                if name not in known:
                    del table[name]
        state["checked_at"] = now
        save_state(state)
        if lines:
            os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
            stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M")
            with open(LOG_PATH, "a") as log:
                for line in lines:
                    log.write("%s %s\n" % (stamp, line))
    print("disk upkeep%s: %s" % (" (dry run)" if dry else "", "; ".join(lines) or "every machine is done for now"))
    for name, entry in sorted(entries.items()):
        for finding in entry.get("findings", {}).values():
            print("  %s: %s" % (name, finding["text"]))
    if skipped:
        print("@caps skipped: %s" % skipped)
        if not (dry or caps_dry):
            attention.append("caps skipped: %s" % skipped)
    elif saved or failed:
        for note in notes:
            print(note)
        over = rows = unfixed = 0
        for name, caps in sorted(saved.items()):
            for line in caps["lines"]:
                line, _, when = line.partition("\t")
                print("%s (%s%s)" % (line, name, ", " + when if when else ""))
            over, rows, unfixed = over + caps["over"], rows + caps["of"], unfixed + caps["unfixed"]
        gaps = []
        for name, caps in sorted(saved.items()):
            carried = caps.get("carried") if name not in failed and caps.get("at") == now else None
            if carried:
                gaps.append("%s %d slow rows carried from %s" % (
                    name, len(carried), datetime.fromtimestamp(carried[0]).strftime("%Y-%m-%d %H:%M")))
        for name, caps in sorted(failed.items()):
            why = "asleep" if caps["error"] == "asleep" else "not counted"
            if caps["error"] != "asleep":
                print("@note caps could not be counted on %s: %s" % (name, caps["error"]))
            if name in saved:
                gaps.append("%s %s, its count from %s used" % (
                    name, why, datetime.fromtimestamp(saved[name]["at"]).strftime("%Y-%m-%d %H:%M")))
            else:
                gaps.append("%s %s, %d rows not counted" % (name, why, caps["of"]))
        print("@caps over=%d of=%d unfixed=%d%s" % (over, rows, unfixed,
                                                    " (%s)" % "; ".join(gaps) if gaps else ""))
        # This machine only: the Mac's and the PC's homes aren't this routine's to walk. The
        # wording keeps while any folder is unlisted, so a standing complaint stays one complaint.
        door, unlisted_count = unlisted(caps_rows)
        for line in door:
            print(line)
        print("@unlisted folders=%d floor=%d bytes" % (unlisted_count, UNLISTED_FLOOR))
        if unlisted_count and not dry:
            attention.append("%d folder(s) this machine writes have no caps.json row, so nothing "
                             "caps them (each named in the log)" % unlisted_count)
        # While caps.json is dry nothing is acted on and unfixed stays 0, so no ticket is filed.
        if unfixed and not caps_dry:
            whys = ["%s on %s" % (entry["why"], name) for name, caps in sorted(saved.items())
                    for entry in (caps.get("rows") or {}).values()
                    if isinstance(entry, dict) and entry.get("unfixed") and isinstance(entry.get("why"), str)
                    and entry["why"]]
            said = "caps over=%d%s" % (unfixed, ": " + "; ".join(whys) if whys else "")
            attention.append(said if len(said) < 200 else said[:196] + "...")
        # Name machines, not paths (those are in the @over lines): routine-deliver.py holds a
        # standing complaint only while its wording keeps, counters aside.
        if not caps_dry:
            reported = {}
            for name, caps in saved.items():
                over = sum(1 for key, entry in (caps.get("rows") or {}).items()
                           if report_row(key) and isinstance(entry, dict) and entry.get("over"))
                if over:
                    reported[name] = over
            if reported:
                said = "report rows over cap: %d on %s (each named in the log)" % (
                    sum(reported.values()), machines_said(sorted(reported)))
                attention.append(said if len(said) < 200 else said[:196] + "...")
    # One status line: whoever reads it takes the last ROUTINE-STATUS line only.
    if attention:
        print("ROUTINE-STATUS: attention %s" % "; ".join(attention))
    else:
        counts = [c for c in saved.values() if isinstance(c, dict)]
        caps = "caps skipped" if skipped else "caps over=%d of=%d" % (
            sum(c.get("over", 0) for c in counts), sum(c.get("of", 0) for c in counts))
        # Each machine line up to its first bracket, so no ssh error or address goes in.
        said = "%s; %s" % (caps, "; ".join(line.split(" (")[0] for line in lines)
                           or "every machine is done for now")
        print("ROUTINE-STATUS: ok %s" % (said if len(said) < 140 else said[:136] + "..."))
    return 0


def show():
    state = load(STATE_PATH, {})
    for name, entry in sorted(state.get("devices", {}).items()):
        last = entry.get("last")
        if last:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last["at"]))
            print("%s: cleaned %s, freed %s, %s free of %s" % (name, when, gb(last["freed"]), gb(last["free"]),
                                                              gb(last["total"])))
            for what, size in sorted(last["items"].items(), key=lambda kv: -kv[1]):
                print("    %8s  %s" % (gb(size), what))
            for what, size in sorted(last.get("leftovers", {}).items(), key=lambda kv: -kv[1]):
                print("    %8s  %s (in the Trash)" % (gb(size), what))
        else:
            print("%s: never cleaned" % name)
        if entry.get("last_error"):
            print("  last try failed: %s" % entry["last_error"])
        for finding in entry.get("findings", {}).values():
            print("  - %s" % finding["text"])
    return 0


def main(argv):
    if argv[:1] == ["show"]:
        return show()
    if argv[:1] == ["caps"]:
        return caps_main(argv[1:])
    import fcntl  # here, not at the top: the PC runs this file for its caps and has no fcntl
    only = None
    if "--device" in argv:
        at = argv.index("--device")
        only = argv[at + 1] if at + 1 < len(argv) else None
    with open(os.path.join(BASE, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return run_all("--dry-run" in argv, "--force" in argv, only)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
