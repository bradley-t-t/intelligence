#!/usr/bin/env python3
"""Pushes commits that exist on only this disk, then removes finished worktrees and branches that lose
nothing. It is piped over ssh to the Mac (Python 3.9) and the PC, so it uses the standard library only.
On the Pi it runs with --root=<home> --push-only: it pushes what is only there and removes nothing. A worktree
folder whose git record is gone keeps its files and loses the history that could push them, so its files go up
as a rescue branch instead; only a folder that cannot be rescued is an error the run's status line raises.
A branch origin deleted is not pushed back under its name while this checkout holds nothing beyond the head
origin had: whoever deleted it had that work in front of them, so it is named under "kept" instead."""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time

DRY = "--dry-run" in sys.argv
PUSH_ONLY = "--push-only" in sys.argv
OWNERS = {a.lower() for a in sys.argv[1:] if not a.startswith("--")}
ROOTS = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--root=")]
ROOT = ROOTS[0] if ROOTS else os.path.join(os.path.expanduser("~"), "Development")
REBUILDABLE = {"node_modules", "dist", "build", "out", ".next", ".vercel", ".turbo", "coverage", "__pycache__"}
DAY = 86400
# How far back the HEAD log is read for a commit another agent's reset or branch delete left behind.
DROP_DAYS = 3
# Dot folders of a whole home folder that only tools refill: the walk skips them on the Pi.
HOME_CACHES = {".cache", ".npm", ".gradle", ".deno", ".java", ".keras", ".m2", ".cargo", ".rustup", ".nvm",
               ".pyenv", ".mozilla", ".pki", ".dbus", ".runelite", ".hawtjni", "Trash", "node_modules"}
# Written into a folder whose files have been rescued, so a later run names the branch, not pushes it twice.
RESCUED = ".rescued-to-origin"
# In each checkout's git folder: the last head this janitor saw origin hold for every branch name, so a branch
# deleted on origin, even by a fetch that pruned it before this run, is known by the head it was deleted at.
ORIGIN_HEADS = "janitor-origin-heads"
report = {"host": socket.gethostname(), "checkouts": 0, "pushed": [], "swept": [], "left": [], "errors": [],
          "dropped": [], "kept": []}


def git(cwd, *args, **kwargs):
    check = kwargs.pop("check", True)
    env = kwargs.pop("env", None)
    assert not kwargs, kwargs
    done = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=600, env=env)
    if check and done.returncode:
        raise RuntimeError("git %s in %s: %s" % (" ".join(args[:2]), cwd, (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout.strip()


def ours(cwd):
    """True when this checkout's origin belongs to one of the owners the run was given."""
    url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True).stdout
    owner = re.search(r"github\.com[:/]([^/]+)/", url)
    return bool(owner) and owner.group(1).lower() in OWNERS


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


def rescue_lost(top, record):
    """Puts a lost-record worktree's files on origin, and returns the branch they went up as.

    The folder's history went with its git record, so there is no commit left for push() to send; the files
    themselves are still here, and the repository the record pointed into is still the one they belong to. They
    go up as a single root commit on a rescue branch, carrying that repository's ignore rules, which is the same
    shape push() uses for a commit nothing points at. Returns None when there is nowhere to send them - the
    repository is gone, it is not an owner's, or the folder holds nothing that is not rebuildable - so the
    caller raises the folder instead of reporting it rescued.
    """
    # Asked before the repository is, so a folder already proven on origin keeps that answer even when the
    # clone it came from is later removed.
    done = os.path.join(top, RESCUED)
    if os.path.isfile(done):
        with open(done, errors="ignore") as handle:
            return handle.readline().strip() or None
    parent = record.split(os.sep + ".git" + os.sep + "worktrees" + os.sep)[0]
    if not os.path.isdir(os.path.join(parent, ".git")) or not ours(parent):
        return None
    # The parent's own index is left alone: a run of this can land while someone is staging in it.
    where = ["--git-dir=" + os.path.join(parent, ".git"), "--work-tree=" + top]
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tempfile.mkdtemp(), "index"))
    git(top, *(where + ["add", "-A"]), env=env)
    tree = git(top, *(where + ["write-tree"]), env=env)
    if not tree or not git(top, *(where + ["ls-tree", "-r", "--name-only", tree]), env=env):
        return None
    sha = git(top, *(where + ["commit-tree", tree, "-m", "Rescue the %s worktree folder, which lost its git "
              "record\n\nIts files are still on the disk but the history that could push them is not, so they go "
              "up as they stand, with this repository's ignore rules applied." % os.path.basename(top)]), env=env)
    branch = "rescue/%s" % sha[:7]
    if DRY:
        report["pushed"].append("%s: would rescue its files as %s" % (top, branch))
        return branch
    git(parent, "push", "origin", "%s:refs/heads/%s" % (sha, branch))
    # Proven on origin before the folder is called safe to delete, because that is what the marker claims.
    if not git(parent, "ls-remote", "origin", "refs/heads/" + branch):
        raise RuntimeError("pushed %s from %s, and origin does not show it" % (branch, top))
    with open(done, "w") as handle:
        handle.write(branch + "\n")
    report["pushed"].append("%s: files of a lost-record worktree as %s" % (top, branch))
    return branch


def checkouts():
    for top, dirs, files in os.walk(ROOT):
        depth = top[len(ROOT):].count(os.sep)
        if os.path.isdir(os.path.join(top, ".git")):
            yield top
        elif os.path.isfile(os.path.join(top, ".git")):
            record = lost_record(top)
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


def origin_heads(cwd):
    """Every branch origin holds as this checkout last fetched it, name to head."""
    rows = git(cwd, "for-each-ref", "refs/remotes/origin", "--format=%(refname:lstrip=3)\t%(objectname)")
    return dict(row.split("\t", 1) for row in rows.splitlines() if "\t" in row and not row.startswith("HEAD\t"))


def heads_file(cwd):
    return os.path.join(git(cwd, "rev-parse", "--absolute-git-dir"), ORIGIN_HEADS)


def known_heads(cwd):
    """The heads kept from earlier runs, with what origin holds now laid over them."""
    path = heads_file(cwd)
    known = {}
    if os.path.isfile(path):
        for row in open(path).read().splitlines():
            if "\t" in row:
                name, sha = row.split("\t", 1)
                known[name] = sha
    known.update(origin_heads(cwd))
    return known


def keep_heads(cwd, known, branches):
    """Saves the heads origin or this checkout still has, by name or by head, so a rescue push never comes back."""
    live = origin_heads(cwd)
    known.update(live)
    rows = sorted((n, s) for n, s in known.items() if n in live or n in branches or s in branches.values())
    with open(heads_file(cwd), "w") as handle:
        handle.write("".join("%s\t%s\n" % row for row in rows))


def deleted_at(cwd, name, sha, known, live):
    """The head origin had when it deleted this branch or the rescue name a push of it would land under, when this
    checkout holds nothing beyond it, else None. origin keeps `main`, so only the rescue name can say it went up."""
    for ref in (name, "rescue/" + sha[:7]):
        if (gone := known.get(ref)) and ref not in live and not subprocess.run(
                ["git", "-C", cwd, "merge-base", "--is-ancestor", sha, gone], capture_output=True).returncode:
            return gone
    return None


def unpushed(cwd, ref, main):
    return bool(git(cwd, "rev-list", "-n1", ref, "--not", "--remotes=origin")) and not landed(cwd, ref, main)


def dropped(cwd, main):
    """Commits a reset or a deleted branch left behind in the last DROP_DAYS: the tip HEAD moved away from, now
    reachable from no branch here or on origin, holding a file version that no tip has. That is one agent's work
    undone by another that did not know of it. Each one goes up once as a rescue branch, is written into
    .git/janitor-dropped so it is never counted or pushed twice, and is raised in the run's status line."""
    log = git(cwd, "log", "-g", "--format=%H%x09%ct%x09%gs", "HEAD", check=False).splitlines()
    rows = [line.split("\t", 2) for line in log if line.count("\t") >= 2]
    since = time.time() - DROP_DAYS * DAY
    tips = []
    for index in range(len(rows) - 1):
        sha, when, subject = rows[index]
        if int(when) < since:
            break
        if subject.startswith("reset:") or subject.startswith("checkout:"):
            tips.append(rows[index + 1][0])
    seen_file = os.path.join(git(cwd, "rev-parse", "--absolute-git-dir"), "janitor-dropped")
    seen = set(open(seen_file).read().split()) if os.path.isfile(seen_file) else set()
    tips = [t for t in dict.fromkeys(tips) if t not in seen and git(cwd, "cat-file", "-t", t, check=False) == "commit"]
    if not tips:
        return
    loose = set(git(cwd, "rev-list", "--no-walk", *tips, "--not", "--all", check=False).split())
    heads = git(cwd, "for-each-ref", "refs/heads", "refs/remotes/origin", "--format=%(objectname)").split()
    for tip in [t for t in tips if t in loose and not landed(cwd, t, main)]:
        base = git(cwd, "merge-base", main, tip, check=False)
        names = git(cwd, "diff", "--name-only", "--no-renames", base, tip, check=False).splitlines() if base else []
        gone = []
        for name in names:
            blob = git(cwd, "rev-parse", "-q", "--verify", "%s:%s" % (tip, name), check=False)
            if blob and not any(git(cwd, "rev-parse", "-q", "--verify", "%s:%s" % (head, name), check=False) == blob
                                for head in heads):
                gone.append(name)
        if gone:
            push(cwd, None, tip)
            report["dropped"].append("%s: commit %s left by a reset or a deleted branch, changes %s that no "
                                     "branch holds, is on origin as rescue/%s"
                                     % (cwd, tip[:7], ", ".join(gone[:4]) + (" and more" if len(gone) > 4 else ""),
                                        tip[:7]))
        if not DRY:
            seen.add(tip)
    if not DRY:
        with open(seen_file, "w") as handle:
            handle.write("\n".join(sorted(seen)) + "\n")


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
        gone = deleted_at(cwd, name, sha, known, live)
        if gone:
            report["kept"].append("%s: %s not pushed back, since origin deleted it at %s and this checkout holds "
                                  "nothing beyond that" % (cwd, name, gone[:7]))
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
