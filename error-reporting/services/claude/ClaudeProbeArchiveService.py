"""Writes a file by rename, and archives the copy a sync replaces or removes."""

import os
import re
import shutil
import time

from ClaudeProbeMachineService import WINDOWS, read_bytes
from ClaudeProbeSetupListService import CLAUDE_DIR

ARCHIVE_DIR = os.path.join(CLAUDE_DIR, "state", "claude-sync-archive")
# The archive keeps the newest copies of each file, and none older than this many days.
ARCHIVE_KEEP = 10
ARCHIVE_DAYS = 30
COPY_SUFFIX = re.compile(r"^\.\d{6}(-\d+)?$")


def archive(path, rel, tag, keep=False):
    """Moves a file into ~/.claude/state/claude-sync-archive/<date>/ (or copies it with keep),
    never writing over an earlier copy, then prunes that file's oldest copies."""
    target = os.path.join(ARCHIVE_DIR, tag, *rel.split("/"))
    if os.path.exists(target):
        base, count = target + "." + time.strftime("%H%M%S"), 1
        target = base
        while os.path.exists(target):
            count += 1
            target = "%s-%d" % (base, count)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if keep:
        shutil.copy2(path, target)
    else:
        shutil.move(path, target)
    prune_archive(rel)


def prune_archive(rel):
    """Removes the archived copies of one file beyond the newest ARCHIVE_KEEP, and any copy
    in a date folder older than ARCHIVE_DAYS, so the archive can't grow without end."""
    copies = []
    for day in os.listdir(ARCHIVE_DIR):
        folder = os.path.join(ARCHIVE_DIR, day, *rel.split("/")[:-1])
        if not re.match(r"^\d{8}$", day) or not os.path.isdir(folder):
            continue
        name = rel.split("/")[-1]
        for found in os.listdir(folder):
            if found == name or (found.startswith(name) and COPY_SUFFIX.match(found[len(name):])):
                suffix = found[len(name):]
                copies.append(((day, suffix[1:7], int(suffix.split("-")[1]) if "-" in suffix else 0),
                               os.path.join(folder, found)))
    copies.sort(reverse=True)
    oldest = time.strftime("%Y%m%d", time.localtime(time.time() - ARCHIVE_DAYS * 86400))
    for index, ((day, _, _), path) in enumerate(copies):
        if index >= ARCHIVE_KEEP or day < oldest:
            os.remove(path)
            folder = os.path.dirname(path)
            while folder != ARCHIVE_DIR and not os.listdir(folder):
                os.rmdir(folder)
                folder = os.path.dirname(folder)


def write_bytes(path, data, mode=None, was=None):
    """Writes a file by rename, keeping its mode when none is given. With was, the bytes it held when read (b"" for
    no file), writes nothing and returns False if it no longer holds them."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".claude-sync.tmp"
    with open(tmp, "wb") as handle:
        handle.write(data)
    if mode and not WINDOWS:
        os.chmod(tmp, mode)
    elif os.path.exists(path):
        shutil.copymode(path, tmp)
    if was is not None and read_bytes(path) != was:
        os.remove(tmp)
        return False
    os.replace(tmp, path)
    return True
