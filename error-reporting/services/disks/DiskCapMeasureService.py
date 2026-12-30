"""Measures one caps.json row on the machine it runs on: what the row counts, and what is past its cap.
Sent to the Macs and the PC by DiskCapMachineService.py, so it imports only the standard library."""
import fnmatch
import glob
import os
import re
import stat
from datetime import datetime

HOME = os.path.expanduser("~")
CAP_UNITS = ("count", "bytes", "days", "lines", "hours")

# An expire row deletes for good, so it reaches only the folders an archive row made itself,
# ~/Archives/caps-<date>/, and ages each by the date in its name: a move keeps the files' own times.
ARCHIVED = re.compile(r"^caps-(\d{4}-\d{2}-\d{2})$")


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


EMPTY_HOURS = 1         # how long an empty folder may sit before it is named, the same wait the prune rows give it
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


def new_empty_folders(row, now):
    """The empty folders in a row's folder that are too new for a prune row to remove yet. One still there
    after EMPTY_HOURS, or one that a file was put in, is not among them."""
    empty = empty_folders({"path": row["path"], "skip": row.get("skip", []) + row.get("ours", [])})
    return {os.path.normpath(path) for path, when in mtimes(empty).items() if now - when <= EMPTY_HOURS * 3600}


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
        waiting = new_empty_folders(row, now)
        return unit, cap, [(shown(path), 1, []) for path in items if path not in waiting]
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
