"""Brings one caps.json row back under its cap: trims, archives, expires or prunes what is past it.
Sent to the Macs and the PC by DiskCapMachineService.py, with DiskCapMeasureService.py before it."""
import glob
import os
import shutil
import subprocess
import sys
from collections import deque
from datetime import datetime

from DiskCapMeasureService import HOME, Gone, archived_on, leftover, newest_mtime

DEFERRED = ("open", "recent")  # skip reasons that pass by themselves
LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb"}
# What Chrome downloads or builds again by itself. History, sign-ins and site data are not here.
CHROME_REBUILDS = ("optimization_guide_model_store", "component_crx_cache", "WasmTtsEngine", "Safe Browsing",
                   "CertificateRevocation", "OnDeviceHeadSuggestModel", "GraphiteDawnCache", "GrShaderCache",
                   "ShaderCache", "GPUPersistentCache", "Default/Cache", "Default/Code Cache", "Default/GPUCache")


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
    """True when a work tree is dirty, has a stash or unpushed commits, or git cannot tell. A linked
    worktree (.git is a file) counts only when dirty: its commits and stash stay in the main repository."""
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


def rebuildable(top):
    """The folders under an archived one that a tool makes again from what stays beside them: a
    node_modules next to its lock file, and the downloads and caches in a Chrome profile."""
    found = []
    for root, dirs, files in os.walk(top):
        if "node_modules" in dirs and LOCKFILES.intersection(files):
            found.append(os.path.join(root, "node_modules"))
        if "Local State" in files and "Default" in dirs:
            found += [os.path.join(root, *name.split("/")) for name in CHROME_REBUILDS]
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules")]
    return [path for path in found if os.path.isdir(path) and not os.path.islink(path)]


def shed(top):
    """Deletes what is rebuildable in a folder already in ~/Archives/caps-<date>/, where it would take
    up room for 30 days. One that will not delete stays, and never fails the archive."""
    store = os.path.join(os.path.realpath(HOME), "Archives", "caps-")
    if os.path.islink(top) or not os.path.realpath(top).startswith(store):
        return
    for path in rebuildable(top):
        shutil.rmtree(path, ignore_errors=True)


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
    shed(dest)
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
