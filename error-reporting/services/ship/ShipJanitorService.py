#!/usr/bin/env python3
"""Pushes commits that exist on only this disk, then removes finished worktrees and branches that lose
nothing. It is piped over ssh to the Mac (Python 3.9) and the PC, so it uses the standard library only.
On the Pi it runs with --root=<home> --push-only: it pushes what is only there and removes nothing. A worktree
folder whose git record is gone is an error on every machine, so the run's status line raises it."""
import json
import os
import re
import socket
import subprocess
import sys
import time

DRY = "--dry-run" in sys.argv
PUSH_ONLY = "--push-only" in sys.argv
OWNERS = {a.lower() for a in sys.argv[1:] if not a.startswith("--")}
ROOTS = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--root=")]
ROOT = ROOTS[0] if ROOTS else os.path.join(os.path.expanduser("~"), "Development")
REBUILDABLE = {"node_modules", "dist", "build", "out", ".next", ".vercel", ".turbo", "coverage", "__pycache__"}
DAY = 86400
# Dot folders of a whole home folder that only tools refill: the walk skips them on the Pi.
HOME_CACHES = {".cache", ".npm", ".gradle", ".deno", ".java", ".keras", ".m2", ".cargo", ".rustup", ".nvm",
               ".pyenv", ".mozilla", ".pki", ".dbus", ".runelite", ".hawtjni", "Trash", "node_modules"}
report = {"host": socket.gethostname(), "checkouts": 0, "pushed": [], "swept": [], "left": [], "errors": []}


def git(cwd, *args, check=True):
    done = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=600)
    if check and done.returncode:
        raise RuntimeError("git %s in %s: %s" % (" ".join(args[:2]), cwd, (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout.strip()


def lost_record(top):
    """The git folder a worktree's .git file points at, when that folder is gone, else None. Such a folder
    can't be pushed or swept, so whatever it holds is stranded until a person moves it."""
    try:
        with open(os.path.join(top, ".git"), errors="ignore") as handle:
            line = handle.readline().strip()
    except OSError:
        return None
    if not line.startswith("gitdir:"):
        return None
    record = os.path.join(top, line[len("gitdir:"):].strip())
    return None if os.path.isdir(record) else record


def checkouts():
    for top, dirs, files in os.walk(ROOT):
        depth = top[len(ROOT):].count(os.sep)
        if os.path.isdir(os.path.join(top, ".git")):
            yield top
        elif os.path.isfile(os.path.join(top, ".git")):
            record = lost_record(top)
            if record:
                report["errors"].append("worktree folder %s lost its git record (%s is gone), so nothing it "
                                        "holds can be pushed: copy out what is not on GitHub, then delete it"
                                        % (top, record))
                dirs[:] = []
                continue
        # A home folder's caches and the trash hold no work of anyone's; every other dot folder is walked.
        dirs[:] = [] if depth >= 5 else [d for d in dirs if d not in REBUILDABLE and d != ".git"
                                         and not (ROOTS and d in HOME_CACHES)]


def landed(cwd, ref, main):
    """True when every change on ref is already on main, squashed or not."""
    if "+" not in [l[:1] for l in git(cwd, "cherry", main, ref).splitlines()]:
        return True
    base = git(cwd, "merge-base", main, ref, check=False)
    if not base:
        return False
    # The whole branch as one commit, the way a squash merge lands it. Nothing points at it.
    squashed = git(cwd, "-c", "user.name=janitor", "-c", "user.email=janitor@localhost",
                   "commit-tree", ref + "^{tree}", "-p", base, "-m", "squash")
    return git(cwd, "cherry", main, squashed).startswith("-")


def unpushed(cwd, ref, main):
    return bool(git(cwd, "rev-list", "-n1", ref, "--not", "--remotes=origin")) and not landed(cwd, ref, main)


def push(cwd, branch, sha):
    if DRY:
        report["pushed"].append("%s: would push %s" % (cwd, branch or "detached HEAD " + sha[:7]))
        return
    if branch and branch not in ("main", "develop"):  # pushing develop by name would bring the old branch back
        if subprocess.run(["git", "-C", cwd, "push", "-u", "origin", branch], capture_output=True).returncode == 0:
            report["pushed"].append("%s: %s" % (cwd, branch))
            return
    git(cwd, "push", "origin", "%s:refs/heads/rescue/%s" % (sha, sha[:7]))
    report["pushed"].append("%s: %s as rescue/%s" % (cwd, branch or "detached HEAD", sha[:7]))


def worktrees(cwd):
    found, entry = [], {}
    for line in git(cwd, "worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if entry:
                found.append(entry)
            entry = {}
            continue
        key, _, value = line.partition(" ")
        entry[key] = value or True
    return found


def busy_dirs():
    """Every process's working directory, or None when that can't be asked."""
    try:
        out = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    dirs = [line[1:] for line in out.splitlines() if line.startswith("n")]
    return dirs or None


def why_not(path, branch, main, busy, tracks):
    if git(path, "status", "--porcelain"):
        return "uncommitted changes"
    for line in git(path, "status", "--porcelain", "--ignored=matching").splitlines():
        parts = line[3:].strip('"').rstrip("/").split("/")
        if line.startswith("!!") and not REBUILDABLE.intersection(parts):
            return "holds ignored file %s" % line[3:]
    if not landed(path, "HEAD", main) and tracks.get(branch) != "[gone]":
        return "work not on origin/main"
    since = time.time() - DAY
    for top, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in REBUILDABLE and d != ".git"]
        if any(os.path.getmtime(os.path.join(top, f)) > since for f in files if os.path.exists(os.path.join(top, f))):
            return "modified in the last 24 hours"
    real = os.path.realpath(path)
    if any(os.path.realpath(d) == real or os.path.realpath(d).startswith(real + os.sep) for d in busy):
        return "a process is working in it"
    return None


def tend(cwd, busy):
    try:
        git(cwd, "fetch", "origin") if DRY else git(cwd, "fetch", "--prune", "origin")
    except RuntimeError as error:
        # A clone of a repo that is gone loses nothing when it holds no commit or edit of its own.
        if git(cwd, "rev-list", "-n1", "--all", "--not", "--remotes=origin") or git(cwd, "status", "--porcelain"):
            raise
        report["left"].append({"path": cwd, "reason": "origin cannot be fetched and nothing here is unpushed: "
                               + str(error)[-150:]})
        return
    main = "origin/main"
    if not git(cwd, "rev-parse", "--verify", "-q", main, check=False):
        report["left"].append({"path": cwd, "reason": "no origin/main"})
        return
    trees = worktrees(cwd)
    rows = git(cwd, "for-each-ref", "refs/heads", "--format=%(refname:short)\t%(objectname)\t%(upstream:track)")
    branches = {}
    tracks = {}
    for row in rows.splitlines():
        name, sha, track = (row.split("\t") + [""])[:3]
        branches[name], tracks[name] = sha, track
    for name, sha in branches.items():
        if unpushed(cwd, name, main):
            push(cwd, name, sha)
    for tree in trees:
        if tree.get("detached") and tree.get("HEAD") and unpushed(cwd, tree["HEAD"], main):
            push(cwd, None, tree["HEAD"])
    if PUSH_ONLY:
        return
    if not DRY:
        git(cwd, "worktree", "prune")
    held = set()
    for tree in trees[1:]:
        path, branch = tree["worktree"], tree.get("branch", "").replace("refs/heads/", "")
        reason = "nothing can be swept here: no way to see which processes are running in it" if busy is None \
            else (why_not(path, branch, main, busy, tracks) if os.path.isdir(path) else None)
        if reason:
            report["left"].append({"path": path, "reason": reason})
            held.add(branch)
        elif os.path.isdir(path):
            if not DRY:
                git(cwd, "worktree", "remove", path)
            report["swept"].append(("would remove " if DRY else "removed ") + path)
    if busy is None:
        return
    held.add(trees[0].get("branch", "").replace("refs/heads/", ""))
    for name in branches:
        if name in held or name == "main" or not landed(cwd, name, main):
            continue
        if not DRY:
            git(cwd, "branch", "-D", name)
        report["swept"].append("%s: %s branch %s" % (cwd, "would delete" if DRY else "deleted", name))
    if "main" in branches and not git(cwd, "rev-list", main + "..main") and git(cwd, "rev-list", "main.." + main):
        home = next((t["worktree"] for t in trees if t.get("branch") == "refs/heads/main"), None)
        if home and git(home, "status", "--porcelain"):
            report["left"].append({"path": home, "reason": "main is behind but the tree is dirty"})
            return
        if not DRY:
            git(home, "merge", "--ff-only", "-q", main) if home else git(cwd, "fetch", ".", main + ":main")
        report["swept"].append("%s: %s main" % (cwd, "would fast-forward" if DRY else "fast-forwarded"))


def main():
    busy = busy_dirs() if sys.platform != "win32" and not PUSH_ONLY else None
    for cwd in checkouts():
        url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True).stdout
        owner = re.search(r"github\.com[:/]([^/]+)/", url)
        if not owner or owner.group(1).lower() not in OWNERS:
            continue
        report["checkouts"] += 1
        try:
            tend(cwd, busy)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            report["errors"].append(str(error)[:400])
    print(json.dumps(report))


if __name__ == "__main__":
    main()
