#!/usr/bin/env python3
"""Count what runs have left in ~/runs on the Pi, and remove what can lose nothing.

    python3 DiskSpaceService.py                        report free space and every leftover
    python3 DiskSpaceService.py --sweep                remove every leftover
    python3 DiskSpaceService.py --remove <worktree>..  remove a run's own worktrees now, whatever their age

The last line is always `leftovers: N`. `LOW DISK` is printed when free space is
under FLOOR_GB. Used by /orchestrate and /conventions, whose runs live on the Pi; on
another machine it counts nothing and says so. Only ~/runs is looked at, so no other
session's worktree is touched.

A leftover is one of:
  worktree    of a clone in ~/runs/repos, clean, every ignored
              file rebuildable or the same as the primary checkout's, its work on
              origin/main, no process standing in it, and nothing changed in it
              for WORKTREE_HOURS. --remove skips only the age test.
  scratch     a folder in a run folder's scratch/ with nothing changed for
              SCRATCH_HOURS, no process standing in it, and no checklist naming it.
  run folder  a whole run folder with nothing changed for RUN_DAYS, whose checklist.md
              has no open box. Any other is an unfinished run: listed, never removed.
Work that is not on origin/main is never removed, and nothing is forced.
"""
import filecmp
import glob
import os
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
ROOT = os.path.join(HOME, "runs")
RUN_ROOTS = [os.path.join(ROOT, "orchestrate"), os.path.join(ROOT, "conventions")]
REBUILDABLE = {"node_modules", "dist", "build", "out", ".next", ".vercel", ".turbo", "coverage", "__pycache__", "dist-ssr"}
THROWAWAY = {".DS_Store", "ralph-loop.local.md", "next-env.d.ts"}
OPEN_BOX = re.compile(r"^\s*- \[ \]", re.M)
FLOOR_GB, WORKTREE_HOURS, SCRATCH_HOURS, RUN_DAYS = 10, 2, 6, 3


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=600).stdout.strip()


def size(path):
    out = subprocess.run(["du", "-sk", path], capture_output=True, text=True).stdout.split()
    return int(out[0]) * 1024 if out else 0


def human(n):
    return "%.1f GB" % (n / 1e9) if n >= 1e9 else "%d MB" % (n / 1e6)


def free():
    return shutil.disk_usage(HOME).free


def changed_since(path, hours, skip=()):
    now = time.time()
    since = now - hours * 3600
    for top, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in skip]
        for name in [f for f in files if f not in THROWAWAY] + dirs:
            try:
                # A time later than now is a test's date or a wrong clock, never recent work.
                if since < os.lstat(os.path.join(top, name)).st_mtime <= now:
                    return True
            except OSError:
                pass
    return False


def unfinished(folder):
    """Whether a run still has work: no checklist to tell by, or one with an open box."""
    try:
        with open(os.path.join(folder, "checklist.md"), errors="ignore") as handle:
            return bool(OPEN_BOX.search(handle.read()))
    except OSError:
        return True


def plans():
    """Every run's checklist as one text: a scratch folder a plan names is part of the plan."""
    text = []
    for path in glob.glob(os.path.join(ROOT, "*", "*", "checklist.md")):
        with open(path, errors="ignore") as handle:
            text.append(handle.read())
    return "\n".join(text)


def idle_days(folder):
    now, newest = time.time(), 0
    for top, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != "scratch"]
        for name in files:
            if name not in THROWAWAY:
                try:
                    when = os.lstat(os.path.join(top, name)).st_mtime
                except OSError:
                    continue
                if newest < when <= now:   # a future time says nothing about when it was last worked
                    newest = when
    return (now - newest) / 86400 if newest else 0


def busy_dirs():
    try:
        out = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return [os.path.realpath(l[1:]) for l in out.splitlines() if l.startswith("n")] or None


def occupied(path, busy):
    real = os.path.realpath(path)
    return busy is None or any(d == real or d.startswith(real + os.sep) for d in busy)


def not_landed(cwd, ref):
    """None when every change on ref is on origin/main, squashed or not; else the first file that isn't."""
    if not git(cwd, "rev-parse", "-q", "--verify", "origin/main"):
        return "no origin/main ref"
    if "+" not in [l[:1] for l in git(cwd, "cherry", "origin/main", ref).splitlines()]:
        return None
    base = git(cwd, "merge-base", "origin/main", ref)
    if not base:
        return "no common history"
    squashed = git(cwd, "-c", "user.name=disk", "-c", "user.email=disk@localhost",
                   "commit-tree", ref + "^{tree}", "-p", base, "-m", "squash")
    if squashed and git(cwd, "cherry", "origin/main", squashed).startswith("-"):
        return None
    # A squash merge whose patch differs (main moved nearby): every file the branch
    # changed must have the same mode and content on origin/main (symlink targets too).
    for rel in git(cwd, "diff", "--name-only", "--no-renames", "-z", base, ref).split("\0"):
        if rel and git(cwd, "ls-tree", "-z", ref, "--", rel) != git(cwd, "ls-tree", "-z", "origin/main", "--", rel):
            return rel
    return None


def primaries():
    for top, dirs, files in os.walk(ROOT):
        if top in RUN_ROOTS:
            dirs[:] = []
            continue
        if os.path.isdir(os.path.join(top, ".git")):
            yield top
        depth = top[len(ROOT):].count(os.sep)
        dirs[:] = [] if depth >= 5 else [d for d in dirs if d not in REBUILDABLE and d != ".git"]


def worktrees(primary):
    found, entry = [], {}
    for line in git(primary, "worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if entry:
                found.append(entry)
            entry = {}
            continue
        key, _, value = line.partition(" ")
        entry[key] = value or True
    return found[1:]


def why_kept(primary, path, busy, hours):
    dirty = git(path, "status", "--porcelain")
    if dirty:
        return "uncommitted changes: %s" % dirty.splitlines()[0].split(None, 1)[1]
    for line in git(path, "status", "--porcelain", "--ignored=matching").splitlines():
        rel = line[3:].strip('"').rstrip("/")
        if not line.startswith("!!") or REBUILDABLE.intersection(rel.split("/")) or os.path.basename(rel) in THROWAWAY:
            continue
        mine, theirs = os.path.join(path, rel), os.path.join(primary, rel)
        if not (os.path.isfile(mine) and os.path.isfile(theirs) and filecmp.cmp(mine, theirs, shallow=False)):
            return "holds ignored file %s" % rel
    missing = not_landed(path, "HEAD")
    if missing:
        return "work not on origin/main: %s" % missing
    if occupied(path, busy):
        return "a process is working in it"
    if hours and changed_since(path, hours, REBUILDABLE | {".git"}):
        return "changed in the last %d hours" % hours
    return None


def remove_worktree(primary, tree):
    path, branch = tree["worktree"], str(tree.get("branch", "")).replace("refs/heads/", "")
    done = subprocess.run(["git", "-C", primary, "worktree", "remove", path], capture_output=True, text=True)
    if done.returncode:
        return done.stderr.strip()[-200:]
    if branch and branch != "main":
        git(primary, "branch", "-D", branch)
    return None


def main():
    if not os.path.isdir(ROOT):
        sys.exit("Runs live on the Pi, in ~/runs, and this machine has none. See pi.md beside this file.")
    args = sys.argv[1:]
    sweep = "--sweep" in args
    named = [os.path.realpath(a) for a in args if not a.startswith("--")] if "--remove" in args else None
    before, busy, leftovers, kept, open_runs = free(), busy_dirs(), 0, 0, 0

    for primary in primaries():
        trees = worktrees(primary)
        if not trees:
            continue
        fetched = subprocess.run(["git", "-C", primary, "fetch", "--prune", "origin"],
                                 capture_output=True, text=True, timeout=600).returncode == 0
        head = git(primary, "ls-remote", "--symref", "origin", "HEAD").split("\t")[0] if fetched else ""
        origin_bad = ("git fetch origin failed" if not fetched else
                      None if head == "ref: refs/heads/main" else "origin's default branch is not main")
        if sweep or named:
            git(primary, "worktree", "prune")
        for tree in trees:
            path = tree["worktree"]
            if not os.path.isdir(path) or (named is not None and os.path.realpath(path) not in named):
                continue
            reason = origin_bad or why_kept(primary, path, busy, 0 if named else WORKTREE_HOURS)
            if not reason and (sweep or named):
                bytes_ = size(path)
                reason = remove_worktree(primary, tree)
                if not reason:
                    print("removed   %8s  %s" % (human(bytes_), path))
                    continue
            if reason:
                kept += 1
                print("kept      %8s  %s  (%s)" % (human(size(path)), path, reason))
            else:
                leftovers += 1
                print("leftover  %8s  %s" % (human(size(path)), path))

    if named is None:
        planned = plans()
        for root in RUN_ROOTS:
            for run in sorted(os.listdir(root)) if os.path.isdir(root) else []:
                folder = os.path.join(root, run)
                if not os.path.isdir(folder):
                    continue
                working = unfinished(folder)
                if working:
                    open_runs += 1
                    print("unfinished %7s  %s  (idle %.0f days)" % (human(size(folder)), folder, idle_days(folder)))
                if not working and not changed_since(folder, RUN_DAYS * 24) and not occupied(folder, busy):
                    targets = [folder]
                else:
                    scratch = os.path.join(folder, "scratch")
                    targets = [os.path.join(scratch, d) for d in sorted(os.listdir(scratch))] if os.path.isdir(scratch) else []
                    targets = [t for t in targets if os.path.isdir(t)
                               and not changed_since(t, SCRATCH_HOURS) and not occupied(t, busy)
                               and "scratch/%s" % os.path.basename(t) not in planned]
                for target in targets:
                    bytes_ = size(target)
                    if sweep:
                        shutil.rmtree(target, ignore_errors=True)
                        print("removed   %8s  %s" % (human(bytes_), target))
                    else:
                        leftovers += 1
                        print("leftover  %8s  %s" % (human(bytes_), target))
                if os.path.isdir(folder):
                    total = size(folder)
                    if total > 1e9:
                        print("run folder %7s  %s" % (human(total), folder))

    now = free()
    low = "  LOW DISK (under %d GB)" % FLOOR_GB if now < FLOOR_GB * 1e9 else ""
    print("free: %s%s%s" % (human(now), "  (was %s)" % human(before) if sweep or named else "", low))
    print("kept: %d" % kept)
    print("unfinished runs: %d" % open_runs)
    print("leftovers: %d" % leftovers)


if __name__ == "__main__":
    main()
