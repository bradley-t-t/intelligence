#!/usr/bin/env python3
"""Files loose files into the one layout in layout.json and gives them one naming style.
DiskUpkeepService.py sends it to each Mac and the PC once a day. On a machine by hand:
FilingService.py <layout.json> [--dry-run | move <from> <to> | undo <YYYY-MM-DD>].
It never deletes or overwrites, and never moves a folder, a link, a hidden file or an open file."""

import ctypes
import fnmatch
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
LOG_PATH = os.path.join(HOME, ".claude", "state", "filing.log")
SMALL_WORDS = {"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with"}
# A program finds these by name, so filing may move a loose one but never renames it.
CODE = {"py", "js", "mjs", "cjs", "ts", "jsx", "tsx", "css", "json", "sh", "ps1", "bat", "sql", "toml",
        "yml", "yaml", "xml", "ini", "log", "pine", "swift", "java", "blk"}
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-", re.I)


def real(path):
    """A layout path on this machine. A Mac keeps its videos in Movies."""
    if sys.platform == "darwin" and (path + "/").startswith("Videos/"):
        path = "Movies" + path[len("Videos"):]
    return os.path.join(HOME, *path.split("/"))


def shown(path):
    return os.path.relpath(path, HOME).replace("\\", "/")


def matches(name, patterns):
    return any(fnmatch.fnmatchcase(name.lower(), p.lower()) for p in patterns)


def tidy(name, spellings):
    """The file's name in the one style: words apart by spaces, in Title Case. A name that already
    has spaces was written by a person, so only its underscores and double spaces change."""
    stem, ending = os.path.splitext(name)
    if ending[1:].lower() in CODE or UUID.search(stem):
        return name
    known = {word.lower(): word for word in spellings}
    typed = " " in stem.strip()
    words = stem.replace("_", " ")
    if not typed:
        words = re.sub(r"(?<!\d)-|-(?!\d)", " ", words)
    words = words.split()
    if not typed:
        for at, word in enumerate(words):
            if word.lower() in known:
                words[at] = known[word.lower()]
            elif word.isalpha() and word.islower() and not (at and word in SMALL_WORDS):
                words[at] = word.capitalize()
    return (" ".join(words) or stem) + ending


def is_open(path):
    if sys.platform != "darwin":
        return False  # Windows refuses to move a file in use, which skips it anyway
    try:
        return bool(subprocess.run(["lsof", "-t", "--", path], capture_output=True, text=True,
                                   timeout=60).stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return True


def settled(path, hours):
    """Whether the file has sat here long enough: a download keeps its old change time, so the day
    it arrived counts too."""
    info = os.lstat(path)
    newest = max(info.st_mtime, info.st_ctime, getattr(info, "st_birthtime", 0))
    return time.time() - newest >= hours * 3600


def free_place(path):
    """The path, or the first of 'name 2', 'name 3' that nothing holds."""
    stem, ending = os.path.splitext(path)
    place, n = path, 2
    while os.path.lexists(place):
        place, n = "%s %d%s" % (stem, n, ending), n + 1
    return place


def rename_new(source, target):
    """Renames source to target, raising FileExistsError when target is taken: a plain POSIX rename replaces it."""
    if sys.platform != "darwin":
        os.rename(source, target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(source), os.fsencode(target), 4):  # RENAME_EXCL
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def move(source, target):
    """Moves one thing, logs it and returns where it went. A change of case alone keeps the name."""
    same = os.path.lexists(target) and os.path.samefile(source, target)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    if same:
        os.rename(source, target)
    else:
        wanted = target
        while True:
            target = free_place(wanted)
            try:
                rename_new(source, target)
                break
            except FileExistsError:
                continue  # taken since free_place looked
    with open(LOG_PATH, "a", encoding="utf-8") as log:
        log.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), "from": shown(source),
                              "to": shown(target)}) + "\n")
    return target


def loose(folder, keep):
    """The plain files at the top of a folder that filing may touch."""
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return []
    paths = [os.path.join(folder, n) for n in names if not n.startswith(".") and not matches(n, keep)]
    return [p for p in paths if os.path.isfile(p) and not os.path.islink(p)]


def place_for(name, inbox, layout):
    """The layout folder a loose file belongs in."""
    for rule in layout["rules"]:
        if matches(name, rule["match"]):
            return rule["to"]
    if inbox == "Downloads":
        ending = os.path.splitext(name)[1][1:].lower()
        for folder, endings in layout["types"].items():
            if ending in endings or "*" in endings:
                return folder
    return layout["unsorted"]


def plan(layout):
    """Every (from, to) due now: loose files first, then names in the filed folders."""
    keep, spellings, wait = layout["keep"], layout["spellings"], layout["wait_hours"]
    moves = []
    for inbox in layout["inboxes"]:
        for path in loose(real(inbox), keep):
            name = os.path.basename(path)
            if settled(path, wait):
                moves.append((path, os.path.join(real(place_for(name, inbox, layout)), tidy(name, spellings))))
    as_is = {real(p) for p in layout["as_is"]}
    for folder in map(real, layout["named"]):
        inside = [folder]
        if os.path.isdir(folder):
            inside += [e.path for e in os.scandir(folder) if e.is_dir(follow_symlinks=False)
                       and not e.name.startswith(".") and e.path not in as_is]
        for here in inside:
            for path in loose(here, keep):
                better = tidy(os.path.basename(path), spellings)
                if better != os.path.basename(path) and settled(path, wait):
                    moves.append((path, os.path.join(here, better)))
    return moves


def run(layout, dry):
    """Files what is due and prints the @ lines the Pi reads."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    done = failed = busy = 0
    for source, target in plan(layout):
        if is_open(source):
            busy += 1
            continue
        try:
            print("@file %s -> %s" % (shown(source), shown(target if dry else move(source, target))))
            done += 1
        except OSError as error:
            failed += 1
            print("@failed %s: %s" % (shown(source), error.strerror or error))
    print("@filed %d failed=%d busy=%d" % (done, failed, busy))


def undo(day):
    """Puts back what was moved on a day, newest first, where the old place is still free."""
    with open(LOG_PATH, encoding="utf-8") as log:
        entries = [json.loads(line) for line in log if line.strip()]
    for entry in reversed([e for e in entries if e["at"].startswith(day)]):
        now, before = os.path.join(HOME, entry["to"]), os.path.join(HOME, entry["from"])
        if os.path.lexists(now) and (not os.path.lexists(before) or os.path.samefile(now, before)):
            print("%s -> %s" % (entry["to"], shown(move(now, before))))


def main(argv):
    with open(argv[0], encoding="utf-8") as handle:
        layout = json.load(handle)
    if argv[1:2] == ["move"]:
        print(shown(move(os.path.join(HOME, argv[2]), os.path.join(HOME, argv[3]))))
    elif argv[1:2] == ["undo"]:
        undo(argv[2])
    else:
        run(layout, "--dry-run" in argv)
    return 0


if __name__ == "__main__" and sys.argv[1:]:
    sys.exit(main(sys.argv[1:]))
