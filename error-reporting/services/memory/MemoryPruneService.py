#!/usr/bin/env python3
"""Carries the Mac's memory notes to the Pi for the weekly prune and back.

  memory_prune.py due     print `done`, `due` or `late` from when the last prune finished
  memory_prune.py pull    copy the notes and their archive from the Mac, and note what each file was
  memory_prune.py push    check the pruned copies, then write them back; a file the Mac changed since
                          the pull is left alone and named. Exit 1 when anything was not written.
  memory_prune.py over    print one line for each cap the copies are still over; nothing when none

Besides the main notes it carries the notes in every other project folder on the Mac (to
work/others/<folder>/), so each has a cap and a prune.
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time

HOME_DIR = os.path.expanduser("~/memory-prune")
WORK = os.path.join(HOME_DIR, "work")
PULLED = os.path.join(HOME_DIR, "pulled.json")
LAST = os.path.join(HOME_DIR, "last-done")
MAC = "trenton-mac"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", MAC]
# Relative to the Mac's home directory, where the ssh command starts.
BASE = ".claude/projects/-Users-trentontaylor"
FOLDERS = ("memory", "memory-archive")
# The other project folders' notes, as the work copy names them (others/<folder>/<note>).
OTHERS = "others"
NOTES_CAP = 30
# Run on the Mac from ~/.claude: the main notes and archive, and every other project folder's notes
# when it holds any.
PACK = ("cd ~/.claude && COPYFILE_DISABLE=1 tar -cf - projects/-Users-trentontaylor/memory "
        "projects/-Users-trentontaylor/memory-archive $(for d in projects/*/memory; do "
        "[ \"$d\" != projects/-Users-trentontaylor/memory ] && [ -n \"$(ls -A \"$d\")\" ] && echo \"$d\"; done)")
LATE_DAYS = 9
# The window cron starts the prune in: Sunday 18:10-23:10 and Monday 7:10-21:10, this machine's own
# time. A prune counts as this week's only when it ran after the window opened, so a run on an
# off day never cancels the next scheduled one.
WINDOW_WEEKDAY, WINDOW_HOUR = 6, 18


def work_rel(member):
    """Where a packed file goes in the work copy, or None for one that is not carried."""
    parts = member.split("/")
    if ".." in parts or not member:
        return None
    if len(parts) >= 4 and parts[0] == "projects" and parts[1] == "-Users-trentontaylor" and parts[2] in FOLDERS:
        return "/".join(parts[2:])
    if len(parts) == 4 and parts[0] == "projects" and parts[2] == "memory":
        return "/".join((OTHERS, parts[1], parts[3]))
    return None


def mac_rel(rel):
    """A work-copy path as the Mac's path relative to BASE."""
    if rel.startswith(OTHERS + "/"):
        _, folder, name = rel.split("/", 2)
        return "../%s/memory/%s" % (folder, name)
    return rel


def is_note(rel):
    return rel.startswith("memory/") or rel.startswith(OTHERS + "/")

# Runs on the Mac. Writes a file only when it is still what was pulled, and removes a note only
# when the archive on the Mac holds the same bytes.
APPLY = r'''
import base64, hashlib, json, os, sys
base = os.path.expanduser("~/" + sys.argv[1])
job = json.load(sys.stdin)
left = []
def sha(path):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None
for rel, (old, data) in job["write"].items():
    path = os.path.join(base, rel)
    if sha(path) != old:
        left.append("changed on the Mac: " + rel)
        continue
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".prune-tmp", "wb") as handle:
        handle.write(base64.b64decode(data))
    os.replace(path + ".prune-tmp", path)
held = set()
for folder, _, names in os.walk(os.path.join(base, "memory-archive")):
    if "snapshots" not in os.path.relpath(folder, base).split(os.sep)[:2]:
        held.update(sha(os.path.join(folder, name)) for name in names)
for rel, old in job["remove"].items():
    path = os.path.join(base, rel)
    if sha(path) != old:
        left.append("changed on the Mac: " + rel)
    elif old not in held:
        left.append("not in the archive, so kept: " + rel)
    else:
        os.unlink(path)
print(json.dumps(left))
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tree():
    """{path under WORK: bytes} for every pulled file."""
    found = {}
    for folder, _, names in os.walk(WORK):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                found[os.path.relpath(path, WORK)] = handle.read()
    return found


def window_start(now):
    """When the Sunday-Monday window holding this moment opened: the newest Sunday 18:00 already
    past. A Sunday before 18:00 still belongs to the window that opened the Sunday before."""
    for back in range(8):
        day = time.localtime(now - back * 86400)
        start = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, WINDOW_HOUR, 0, 0, 0, 0, -1))
        if day.tm_wday == WINDOW_WEEKDAY and start <= now:
            return start
    return now - 7 * 86400


def due():
    """Whether this week's prune still has to run. Counted from the window, not from a fixed
    number of days: a prune on a Thursday is not this week's, so Sunday still asks for one."""
    try:
        with open(LAST) as handle:
            last = float(handle.read())
    except FileNotFoundError:
        return "due"
    now = time.time()
    if last >= window_start(now):
        return "done"
    return "late" if (now - last) / 86400 > LATE_DAYS else "due"


def pull():
    done = subprocess.run(SSH + [PACK], capture_output=True, timeout=300)
    if done.returncode != 0 or not done.stdout:
        print("the Mac did not send its notes: %s" % done.stderr.decode("utf-8", "replace").strip()[:200])
        return 1
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        for member in archive:
            # Plain files that work_rel names only, so nothing lands outside WORK.
            rel = work_rel(member.name) if member.isfile() else None
            if rel:
                path = os.path.join(WORK, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(archive.extractfile(member).read())
    with open(PULLED, "w") as handle:
        json.dump({rel: sha(data) for rel, data in tree().items()}, handle)
    print("pulled %d files" % len(tree()))
    return 0


def folders(files):
    """Each notes folder in the work copy (memory/ and others/<folder>/) -> its note names."""
    out = {}
    for rel in files:
        if is_note(rel) and rel.endswith(".md"):
            folder, name = rel.rsplit("/", 1)
            out.setdefault(folder, set()).add(name)
    return out


def faults(now, pulled):
    """What the pruned copies break: an index line or a note with no match, or a lost file."""
    found = []
    for folder, names in sorted(folders(now).items()):
        index_rel = folder + "/MEMORY.md"
        if index_rel not in now and index_rel not in pulled:
            continue
        notes = names - {"MEMORY.md"}
        listed = re.findall(r"^- \[[^\]]*\]\(([^)]+)\)", now.get(index_rel, b"").decode("utf-8", "replace"), re.M)
        found += ["%s names %s, which is gone" % (index_rel, name) for name in sorted(set(listed) - notes)]
        found += ["%s has %d lines for %s" % (index_rel, listed.count(name), name)
                  for name in sorted(notes) if listed.count(name) != 1]
    kept = {sha(data) for rel, data in now.items() if rel.startswith("memory-archive/") and "/snapshots" not in rel}
    found += ["%s left the notes and is not in the archive" % rel for rel, was in pulled.items()
              if is_note(rel) and rel not in now and was not in kept]
    return found


def push():
    with open(PULLED) as handle:
        pulled = json.load(handle)
    now = tree()
    broken = faults(now, pulled)
    if broken:
        print("\n".join(broken))
        return 1
    # Archive first, so a note is removed only after its copy is in place. The index goes last.
    changed = sorted((rel for rel, data in now.items() if pulled.get(rel) != sha(data)),
                     key=lambda rel: (not rel.startswith("memory-archive/"), rel.endswith("MEMORY.md"), rel))
    job = {"write": {mac_rel(rel): [pulled.get(rel), base64.b64encode(now[rel]).decode()] for rel in changed},
           "remove": {mac_rel(rel): was for rel, was in pulled.items() if is_note(rel) and rel not in now}}
    command = "python3 -c %s %s" % ("'" + APPLY.replace("'", "'\\''") + "'", BASE)
    done = subprocess.run(SSH + [command], input=json.dumps(job), capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        print("the Mac did not take the notes: %s" % done.stderr.strip()[-300:])
        return 1
    left = json.loads(done.stdout)
    print("sent %d files, removed %d, left %d" % (len(job["write"]), len(job["remove"]), len(left)))
    print("\n".join(left))
    with open(LAST, "w") as handle:
        handle.write(str(time.time()))
    return 1 if left else 0


def over():
    """One line for each notes folder the work copy holds past NOTES_CAP notes, MEMORY.md not counted."""
    now = tree()
    out = ["%s holds %d notes, over the cap of %d" % (
        "the main notes" if folder == "memory" else "the notes of " + folder.split("/", 1)[1],
        len(names - {"MEMORY.md"}), NOTES_CAP)
        for folder, names in sorted(folders(now).items()) if len(names - {"MEMORY.md"}) > NOTES_CAP]
    return out


if __name__ == "__main__":
    verb = sys.argv[1] if len(sys.argv) == 2 else ""
    if verb == "due":
        print(due())
    elif verb == "over":
        print("\n".join(over()))
    elif verb in ("pull", "push"):
        sys.exit(pull() if verb == "pull" else push())
    else:
        sys.exit(__doc__)
