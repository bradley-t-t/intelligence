#!/usr/bin/env python3
"""Pushes commits that exist on only this disk, then removes finished worktrees and branches that lose
nothing. ship-janitor-run.sh packs it and the ShipJanitor modules it imports into one script and pipes that
over ssh to the Mac (Python 3.9) and the PC, so all of them use the standard library only."""
import json
import os
import subprocess
import sys
import time

from ShipJanitorGitService import git, landed, ours, unpushed
from ShipJanitorHeadsService import deleted_at, fetched_only, keep_heads, known_heads, origin_heads
from ShipJanitorReportService import DAY, DRY, PUSH_ONLY, ROOT, ROOTS, report
from ShipJanitorRescueService import dropped, lost_record, push, rescue_lost

REBUILDABLE = {"node_modules", "dist", "build", "out", ".next", ".vercel", ".turbo", "coverage", "__pycache__"}
# Folders of a whole home folder that hold no live work, skipped on the Pi: caches only tools refill, and
# Archives, the frozen copies kept after a removal, often of a repository GitHub no longer has.
HOME_CACHES = {".cache", ".npm", ".gradle", ".deno", ".java", ".keras", ".m2", ".cargo", ".rustup", ".nvm",
               ".pyenv", ".mozilla", ".pki", ".dbus", ".runelite", ".hawtjni", "Trash", "node_modules", "Archives"}


def checkouts():
    for top, dirs, files in os.walk(ROOT):
        depth = top[len(ROOT):].count(os.sep)
        if os.path.isdir(os.path.join(top, ".git")):
            yield top
        elif os.path.isfile(os.path.join(top, ".git")):
            record = lost_record(top)
            # A folder whose git record is gone goes up as a rescue branch; only a folder that cannot be
            # rescued is an error the run's status line raises.
            if record:
                try:
                    branch = rescue_lost(top, record)
                except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
                    report["errors"].append("worktree folder %s lost its git record and its files could not be "
                                            "rescued: %s" % (top, str(error)[:200]))
                else:
                    if branch:
                        report["left"].append({"path": top, "reason": "its git record is gone and its files %s "
                                               "on origin as %s, so nothing here is on this disk alone: it can "
                                               "be deleted" % ("would be" if DRY else "are", branch)})
                    else:
                        report["errors"].append("worktree folder %s lost its git record (%s is gone) and the "
                                                "repository it belonged to is not here, so nothing it holds can "
                                                "be pushed: copy out what is not on GitHub, then delete it"
                                                % (top, record))
                dirs[:] = []
                continue
        # A home folder's caches and the trash hold no work of anyone's; every other dot folder is walked.
        dirs[:] = [] if depth >= 5 else [d for d in dirs if d not in REBUILDABLE and d != ".git"
                                         and not (ROOTS and d in HOME_CACHES)]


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
    # A push address that is not GitHub's (pushurl no-push-old-history) is pushing switched off on purpose.
    push_to = git(cwd, "remote", "get-url", "--push", "origin", check=False)
    if "github.com" not in push_to.lower():
        report["left"].append({"path": cwd, "reason": "origin's push address is %r, so pushing is switched off "
                               "here on purpose: nothing is pushed or swept" % push_to})
        return
    known = known_heads(cwd)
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
    if not git(cwd, "merge-base", main, "HEAD", check=False):  # a clone from before a history rewrite
        report["left"].append({"path": cwd, "reason": "shares no history with origin/main: nothing is pushed"})
        return
    trees = worktrees(cwd)
    rows = git(cwd, "for-each-ref", "refs/heads", "--format=%(refname:short)\t%(objectname)\t%(upstream:track)")
    branches = {}
    tracks = {}
    for row in rows.splitlines():
        name, sha, track = (row.split("\t") + [""])[:3]
        branches[name], tracks[name] = sha, track
    live = origin_heads(cwd)
    known.update(live)
    for name, sha in branches.items():
        if not unpushed(cwd, name, main):
            continue
        # A branch origin deleted is not pushed back while this holds nothing beyond origin's old head:
        # whoever deleted it had that work in front of them, so it is named under "kept" instead.
        gone = deleted_at(cwd, name, sha, known, live, main)
        if gone:
            report["kept"].append("%s: %s not pushed back, since origin deleted it at %s and this checkout holds "
                                  "nothing beyond that" % (cwd, name, gone[:7]))
            continue
        if fetched_only(cwd, name):
            report["kept"].append("%s: %s not pushed, since only fetches from origin ever moved it, so origin "
                                  "already holds its commits" % (cwd, name))
            continue
        push(cwd, name, sha)
    if not DRY:
        keep_heads(cwd, known, branches)
    dropped(cwd, main)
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
        if not ours(cwd):
            continue
        report["checkouts"] += 1
        try:
            tend(cwd, busy)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            report["errors"].append(str(error)[:400])
    print(json.dumps(report))


if __name__ == "__main__":
    main()
