"""Puts work that only this disk holds on origin: a branch, a commit a reset left behind, or the files
of a worktree that lost its git record."""
import calendar
import json
import os
import re
import subprocess
import tempfile
import time

from ShipJanitorGitService import git, landed, last_on_main, ours, squashed_onto
from ShipJanitorHeadsService import LISTED
from ShipJanitorReportService import DAY, DRY, report

# How far back the HEAD log is read for a commit another agent's reset or branch delete left behind.
DROP_DAYS = 3
# Written into a folder whose files have been rescued, so a later run names the branch, not pushes it twice.
RESCUED = ".rescued-to-origin"
# One row a try of the local model each routine turn runs first, with the second it ended and how long it ran.
# A commit written inside one of those spans is that model's provisional work, since the script and not the
# model decides whether a try is kept and the turn taking a handed-over one over is told to undo what it
# changed: reset away, it is a turn throwing away its own work, not an agent losing work it never saw.
LOCAL_TRIES = os.path.join(os.path.expanduser("~"), "routine-usage", "local-first.jsonl")
# Reflog subjects that only move HEAD onto a commit something else wrote: a checkout, a reset, a clone, a fetch
# or a fast-forward. A commit this checkout only visited is origin's own and cannot be work this disk holds
# alone, so it is never counted as dropped even once origin has deleted the branch it was the tip of.
FETCHED = re.compile(r"^(checkout:|reset:|clone:|fetch|pull|switch:|branch:|rebase \((start|abort|finish)\))"
                     r"|: Fast-forward$")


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
    """Puts a lost-record worktree's files on origin as one root commit on a rescue branch, with the repository's
    ignore rules (the shape push() uses for a commit nothing points at), and returns the branch they went up as."""
    # Asked before the repository is, so a folder already proven on origin keeps that answer even when the
    # clone it came from is later removed.
    done = os.path.join(top, RESCUED)
    if os.path.isfile(done):
        with open(done, errors="ignore") as handle:
            return handle.readline().strip() or None
    parent = record.split(os.sep + ".git" + os.sep + "worktrees" + os.sep)[0]
    # None when the repository is gone or not an owner's, or the folder holds only rebuildable files, so
    # the caller raises the folder instead of reporting it rescued.
    if not os.path.isdir(os.path.join(parent, ".git")) or not ours(parent):
        return None
    # The parent's own index is left alone: a run of this can land while someone is staging in it.
    where = ["--git-dir=" + os.path.join(parent, ".git"), "--work-tree=" + top]
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tempfile.mkdtemp(), "index"))
    git(top, *(where + ["add", "-A"]), env=env)
    tree = git(top, *(where + ["write-tree"]), env=env)
    if not tree or not git(top, *(where + ["ls-tree", "-r", "--name-only", tree]), env=env):
        return None
    # The history went with the git record, so there is no commit for push() to send: the files go up.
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


def local_try(when):
    """The local-model try that was running when a commit was written, or None. Only the machine that runs the
    tries holds the ledger, and its rows are appended in the order the tries ended, so reading back stops at
    the first one that ended before the commit."""
    rows = open(LOCAL_TRIES, errors="ignore").read().splitlines() if when and os.path.isfile(LOCAL_TRIES) else []
    for row in reversed(rows):
        try:
            got = json.loads(row)
            end = calendar.timegm(time.strptime(got["at"], "%Y-%m-%dT%H:%M:%SZ"))
        except (ValueError, KeyError):
            continue
        if end < when:
            break
        if end - int(got.get("seconds", 0)) <= when:
            return got
    return None


def dropped(cwd, main):
    """Commits a reset or a deleted branch left in the last DROP_DAYS, reachable from no branch here or on origin,
    holding a file version no tip has. Each goes up once as a rescue branch and is raised in the status line."""
    log = git(cwd, "log", "-g", "--format=%H%x09%ct%x09%gs", "HEAD", check=False).splitlines()
    rows = [line.split("\t", 2) for line in log if line.count("\t") >= 2]
    since = time.time() - DROP_DAYS * DAY
    tips = []
    for index in range(len(rows) - 1):
        sha, when, subject = rows[index]
        if int(when) < since:
            break
        # The tip HEAD moved away from: one agent's work undone by another that did not know of it.
        if subject.startswith("reset:") or subject.startswith("checkout:"):
            tips.append(rows[index + 1][0])
    # A commit this checkout wrote has a reflog entry of its own that is not one of the moves onto something
    # fetched. Reading a remote branch and stepping off it again loses nothing, so those tips are left alone.
    written = {row[0] for row in rows if not FETCHED.search(row[2])}
    tips = [t for t in tips if t in written]
    # Written into .git/janitor-dropped so a commit is never counted or pushed twice.
    seen_file = os.path.join(git(cwd, "rev-parse", "--absolute-git-dir"), "janitor-dropped")
    seen = set(open(seen_file).read().split()) if os.path.isfile(seen_file) else set()
    tips = [t for t in dict.fromkeys(tips) if t not in seen and git(cwd, "cat-file", "-t", t, check=False) == "commit"]
    if not tips:
        return
    loose = set(git(cwd, "rev-list", "--no-walk", *tips, "--not", "--all", check=False).split())
    heads = git(cwd, "for-each-ref", "refs/heads", "refs/remotes/origin", "--format=%(objectname)").split()
    for tip in [t for t in tips if t in loose and not landed(cwd, t, main)]:
        if squashed_onto(cwd, tip, main):
            report["kept"].append("%s: commit %s was left behind by a reset or a branch delete, and its work is "
                                  "on main under a squash merge, so it is not pushed back" % (cwd, tip[:7]))
            if not DRY:
                seen.add(tip)
            continue
        if made := local_try(int(git(cwd, "log", "-1", "--format=%ct", tip, check=False) or 0)):
            report["kept"].append("%s: commit %s was written by the local model's try at the %s run, whose work "
                                  "the turn that took the run over undid, so it is not pushed back"
                                  % (cwd, tip[:7], made.get("routine", "unnamed")))
            if not DRY:
                seen.add(tip)
            continue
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
            # Each file carries the last commit main wrote it under, because whether this is work nobody has
            # or a rival design main already landed turns on that alone: "main none" is a file main never
            # held, and a sha is the one commit to read to settle it.
            named = ["%s [main %s]" % (name, last_on_main(cwd, base, name, main) or "none") for name in gone[:4]]
            report["dropped"].append("%s: commit %s left by a reset or a deleted branch, changes %s that no "
                                     "branch holds, is on origin as rescue/%s"
                                     % (cwd, tip[:7], ", ".join(named) + (" and more" if len(gone) > 4 else ""),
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
    # origin is about to hold a branch it did not, and keep_heads has to see it to record the head it went up
    # at, or the next run cannot tell a later delete of it from a branch origin never had.
    LISTED.pop(cwd, None)
    if branch and branch not in ("main", "develop"):  # pushing develop by name would bring the old branch back
        if subprocess.run(["git", "-C", cwd, "push", "-u", "origin", branch], capture_output=True).returncode == 0:
            report["pushed"].append("%s: %s" % (cwd, branch))
            return
    git(cwd, "push", "origin", "%s:refs/heads/rescue/%s" % (sha, sha[:7]))
    report["pushed"].append("%s: %s as rescue/%s" % (cwd, branch or "detached HEAD", sha[:7]))
