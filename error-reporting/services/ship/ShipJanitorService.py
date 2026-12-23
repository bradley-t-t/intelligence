#!/usr/bin/env python3
"""Pushes commits that exist on only this disk, then removes finished worktrees and branches that lose
nothing. It is piped over ssh to the Mac (Python 3.9) and the PC, so it uses the standard library only."""
import calendar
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
# Folders of a whole home folder that hold no live work: the walk skips them on the Pi. The dot folders are
# caches only tools refill; Archives holds frozen copies kept on purpose after a removal, often of a repository
# GitHub no longer has, so there is nothing in them to push and nothing to raise.
HOME_CACHES = {".cache", ".npm", ".gradle", ".deno", ".java", ".keras", ".m2", ".cargo", ".rustup", ".nvm",
               ".pyenv", ".mozilla", ".pki", ".dbus", ".runelite", ".hawtjni", "Trash", "node_modules", "Archives"}
# Written into a folder whose files have been rescued, so a later run names the branch, not pushes it twice.
RESCUED = ".rescued-to-origin"
# One row a try of the local model each routine turn runs first, with the second it ended and how long it ran.
# A commit written inside one of those spans is that model's provisional work, since the script and not the
# model decides whether a try is kept and the turn taking a handed-over one over is told to undo what it
# changed: reset away, it is a turn throwing away its own work, not an agent losing work it never saw.
LOCAL_TRIES = os.path.join(os.path.expanduser("~"), "routine-usage", "local-first.jsonl")
# In each checkout's git folder: the last head this janitor saw origin hold for every branch name, so a branch
# deleted on origin, even by a fetch that pruned it before this run, is known by the head it was deleted at.
ORIGIN_HEADS = "janitor-origin-heads"
# What a remote git call says when the far side answered and the answer is no. Another minute cannot mend
# any of them, so they are never asked again. The set is finite; the wordings of a broken transport are not.
NET_FATAL_SIGNS = ("authentication failed", "could not read username", "could not read password",
                   "invalid username or password", "terminal prompts disabled", "access denied",
                   "support for password authentication was removed", "repository not found",
                   "permission denied", "returned error: 401", "returned error: 403", "returned error: 404")
# git prefixes every transport failure of an https remote with this line, whatever libcurl called the thing
# that broke: a dropped handshake, an SSL timeout, a 503, a reset mid-transfer.
NET_TRANSPORT_SIGNS = ("unable to access", "could not read from remote repository",
                       "the remote end hung up unexpectedly", "rpc failed")
# A run reaches hundreds of checkouts, so a blip costs seconds on the one checkout it hit, not the run.
NET_TRIES = 3
NET_WAIT = 5
# Reflog subjects that only move HEAD onto a commit something else wrote: a checkout, a reset, a clone, a fetch
# or a fast-forward. A commit this checkout only visited is origin's own and cannot be work this disk holds
# alone, so it is never counted as dropped even once origin has deleted the branch it was the tip of.
FETCHED = re.compile(r"^(checkout:|reset:|clone:|fetch|pull|switch:|branch:|rebase \((start|abort|finish)\))"
                     r"|: Fast-forward$")
report = {"host": socket.gethostname(), "checkouts": 0, "pushed": [], "swept": [], "left": [], "errors": [],
          "dropped": [], "kept": []}
# Per checkout, what `git ls-remote` answered for origin's branches, for the checkouts that have to ask.
LISTED = {}


def net_away(text):
    """True when a remote git call failed in the transport rather than at the far side's door. Read
    transport-first, as OneTickBotUpdateService.net_away is, so a wording libcurl has not used yet is
    still the internet having a bad minute rather than a broken checkout."""
    low = (text or "").lower()
    if any(sign in low for sign in NET_FATAL_SIGNS):
        return False
    return any(sign in low for sign in NET_TRANSPORT_SIGNS)


def git(cwd, *args, **kwargs):
    """Runs git in `cwd`, asking again when the internet spoiled a call that had to leave the machine. Only
    remote calls fail that way and all of them bear repeating: a fetch asks again, and a push that landed
    before its answer was lost comes back up to date. A local call never says "unable to access"."""
    check = kwargs.pop("check", True)
    env = kwargs.pop("env", None)
    assert not kwargs, kwargs
    for attempt in range(1, NET_TRIES + 1):
        done = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=600, env=env)
        if not done.returncode:
            return done.stdout.strip()
        said = (done.stderr or done.stdout).strip()[-300:]
        if not check:
            return done.stdout.strip()
        if attempt == NET_TRIES or not net_away(said):
            raise RuntimeError("git %s in %s: %s" % (" ".join(args[:2]), cwd, said))
        time.sleep(NET_WAIT * attempt)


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


def squashed_onto(cwd, sha, main):
    """True when main carries a commit made no earlier than this one and holding the same subject, give or take
    the `(#12)` a squash merge adds. GitHub's squash keeps the subject and rewrites the patch against main's head
    at merge time, so once main has moved under the branch neither `git cherry` nor the blobs can tell that the
    work landed. This only ever stops a report, never a branch delete: a wrong yes here costs a quiet night,
    and in `landed` it would cost the branch."""
    subject, _, when = git(cwd, "log", "-1", "--format=%s%x09%ct", sha, check=False).rpartition("\t")
    base = git(cwd, "merge-base", main, sha, check=False)
    if not subject or not base:
        return False
    # The date is what keeps an older namesake out: a routine that repeats its subjects week to week can only
    # be answered for by a commit that landed after the one in hand.
    same = re.compile(re.escape(subject) + r"( \(#\d+\))?\t(\d+)$")
    found = git(cwd, "log", "--format=%s%x09%ct", "-F", "--grep", subject, "%s..%s" % (base, main), check=False)
    return any(hit and int(hit.group(2)) >= int(when) for hit in map(same.match, found.splitlines()))


def last_on_main(cwd, base, name, main):
    """The short sha of the last commit main landed over one file since a dropped tip's base, or None when main
    has not written it. `squashed_onto` answers only for work that landed under its own subject, so two agents
    who each wrote the same thing their own way leave a tip reading as work nobody holds when it is really a
    design main answered another way. Per file and never across them: a registry every change touches would
    otherwise answer for the one file the reader has to open."""
    return base and git(cwd, "log", "-1", "--format=%h", "%s..%s" % (base, main), "--", name, check=False) or None


def narrow(cwd):
    """True when this checkout's fetch refspec covers only some of origin's branches, so its remote-tracking refs
    cannot say which branches origin holds. A single-branch clone, which most tool-made checkouts are, is one."""
    spec = git(cwd, "config", "--get-all", "remote.origin.fetch", check=False).splitlines()
    return not any(row.strip().endswith("refs/remotes/origin/*") and "refs/heads/*" in row for row in spec)


def listed_heads(cwd):
    """Every branch origin holds, asked of origin itself, or None when it cannot be asked. Kept for the run, since
    only a push of this run's own can change the answer, and push() drops it when it does."""
    if cwd not in LISTED:
        try:
            rows = git(cwd, "ls-remote", "--heads", "origin").splitlines()
        except RuntimeError:
            # Not answered after every try: the caller falls back to the remote-tracking refs, which on a
            # narrow clone cannot show a delete, so a branch is pushed back rather than quietly swept.
            rows = None
        LISTED[cwd] = None if rows is None else {
            ref[len("refs/heads/"):]: sha for sha, _, ref in
            (row.partition("\t") for row in rows) if ref.startswith("refs/heads/")}
    return LISTED[cwd]


def origin_heads(cwd):
    """Every branch origin holds as this checkout last fetched it, name to head."""
    rows = git(cwd, "for-each-ref", "refs/remotes/origin", "--format=%(refname:lstrip=3)\t%(objectname)")
    heads = dict(row.split("\t", 1) for row in rows.splitlines() if "\t" in row and not row.startswith("HEAD\t"))
    # A single-branch clone fetches one branch, so its remote-tracking refs can neither show a branch this
    # checkout pushed nor lose one origin deleted, even under --prune. origin is asked outright there and its
    # answer stands in place of them, because it is the whole of what origin holds. Without this the head a
    # branch was deleted at is never recorded, deleted_at can never see the delete, and the branch is pushed
    # back on every run: bradley-t-t/intelligence fix/job-watch-ignore-preview-repos came back four nights.
    if narrow(cwd):
        listed = listed_heads(cwd)
        if listed is not None:
            return listed
    return heads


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
    # A checkout whose origin push address is not a GitHub address has had pushing switched off on purpose,
    # like the clones of bradley-t-t/sunday made before its history was rewritten (pushurl no-push-old-history):
    # what they hold must never go up. Named and left, not tried and raised every night.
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
    # On Sunday it runs with --root=<home> --push-only: it pushes what is only there and removes nothing.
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
