#!/usr/bin/env python3
"""Carries the Mac's memory notes to the Pi for the weekly prune and back.

  memory_prune.py due     print `done`, `due` or `late` from when the last prune finished
  memory_prune.py pull    copy the notes and their archive from the Mac, and note what each file was
  memory_prune.py push    check the pruned copies, then write them back; a file the Mac changed since
                          the pull is left alone and named. Exit 1 when anything was not written.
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
DONE_DAYS, LATE_DAYS = 5, 9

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


def due():
    try:
        with open(LAST) as handle:
            days = (time.time() - float(handle.read())) / 86400
    except FileNotFoundError:
        return "due"
    return "done" if days < DONE_DAYS else "late" if days > LATE_DAYS else "due"


def pull():
    done = subprocess.run(SSH + ["COPYFILE_DISABLE=1 tar -C %s -cf - %s" % (BASE, " ".join(FOLDERS))], capture_output=True, timeout=300)
    if done.returncode != 0 or not done.stdout:
        print("the Mac did not send its notes: %s" % done.stderr.decode("utf-8", "replace").strip()[:200])
        return 1
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        for member in archive:
            # Plain files under the two folders only, so nothing lands outside WORK.
            if member.isfile() and ".." not in member.name.split("/") and member.name.split("/")[0] in FOLDERS:
                path = os.path.join(WORK, member.name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(archive.extractfile(member).read())
    with open(PULLED, "w") as handle:
        json.dump({rel: sha(data) for rel, data in tree().items()}, handle)
    print("pulled %d files" % len(tree()))
    return 0


def faults(now, pulled):
    """What the pruned copies break: an index line or a note with no match, or a lost file."""
    notes = {rel.split("/", 1)[1] for rel in now if rel.startswith("memory/") and rel.endswith(".md")} - {"MEMORY.md"}
    index = now.get("memory/MEMORY.md", b"").decode("utf-8", "replace")
    listed = re.findall(r"^- \[[^\]]*\]\(([^)]+)\)", index, re.M)
    found = ["MEMORY.md names %s, which is gone" % name for name in sorted(set(listed) - notes)]
    found += ["MEMORY.md has %d lines for %s" % (listed.count(name), name) for name in sorted(notes) if listed.count(name) != 1]
    kept = {sha(data) for rel, data in now.items() if rel.startswith("memory-archive/") and "/snapshots" not in rel}
    found += ["%s left the notes and is not in the archive" % rel for rel, was in pulled.items()
              if rel.startswith("memory/") and rel not in now and was not in kept]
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
    job = {"write": {rel: [pulled.get(rel), base64.b64encode(now[rel]).decode()] for rel in changed},
           "remove": {rel: was for rel, was in pulled.items() if rel.startswith("memory/") and rel not in now}}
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


if __name__ == "__main__":
    verb = sys.argv[1] if len(sys.argv) == 2 else ""
    if verb == "due":
        print(due())
    elif verb in ("pull", "push"):
        sys.exit(pull() if verb == "pull" else push())
    else:
        sys.exit(__doc__)
