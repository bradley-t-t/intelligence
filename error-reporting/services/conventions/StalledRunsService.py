#!/usr/bin/env python3
"""Finds conventions and orchestrate runs on the Pi that stopped partway, and the worktrees they left.
One `tooling` ticket a run, worktrees included, and one a repo for worktrees no run folder claims. It is closed once
all of it is finished, removed, marked kept or moving again, and rewritten when what it covers changes."""
import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.expanduser("~/bin")]
import owner_config  # noqa: E402

RUNS = Path(os.environ.get("STALLED_RUNS_HOME", Path.home() / "runs"))
SKILLS = ["conventions", "orchestrate"]
# A Ralph loop rewrites its checklist every round, so half a day with no change is a run that stopped.
IDLE_HOURS = 12
LABEL = "tooling"
# A keep.md with a reason holds a folder for KEEP_DAYS from its last write; then it is ticketed again.
KEEP = "keep.md"
# A hold is a judgment about a block that can clear, such as a branch rule or a retired repo, so it is read again.
KEEP_DAYS = 14
# A run writes what it is doing, and whether anyone reviewed it, into `status.md`. That file is what
# says whether a run stopped by failing or was stopped on purpose, so it is read before the ticket
# offers any exit that moves the work.
STATUS = "status.md"
# A heading or a line in `status.md` saying the run was halted rather than that it failed.
STOPPED = re.compile(
    r"^\s{0,3}#{1,6}\s[^\n]*\bSTOPPED\b|\bstop(?:ped)? everything\b|\bdo not resume\b"
    r"|\bowner stopped\b|\bstopped (?:by|at) the owner\b", re.I | re.M)
# A piece `status.md` marks as nobody's having read it. Unreviewed work is not landed from here.
UNREVIEWED = re.compile(r"\bnot reviewed\b", re.I)
# Prefix on the ticket lines that take the landing and resuming exits off a ticket.
HOLD = "Not this check's to move:"
TAG = re.compile(r"\(stalled-run:([^)]+)\)")
DRY = "--dry" in sys.argv[1:]


def newest(folder):
    """The newest file time in a run, leaving out any later than now: a test that writes future dates
    would otherwise keep a stalled run looking fresh for months."""
    now = time.time()
    stamp = folder.stat().st_mtime
    stamp = stamp if stamp <= now else 0
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                when = os.lstat(os.path.join(root, name)).st_mtime
            except OSError:
                continue
            if stamp < when <= now:
                stamp = when
    return stamp


def busy_folders():
    """The working folder of every running process, so a run a session still stands in is never called stalled."""
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            found.append(os.readlink(proc / "cwd"))
        except OSError:
            pass
    return found


def git(tree, *args):
    done = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, timeout=120)
    return done.stdout.strip() if done.returncode == 0 else ""


def tree_state(tree):
    """When the worktree last moved (its index or its newest commit) and what would be lost with it."""
    times = [tree.stat().st_mtime]
    gitdir = git(tree, "rev-parse", "--absolute-git-dir")
    if gitdir and (Path(gitdir) / "index").exists():
        times.append((Path(gitdir) / "index").stat().st_mtime)
    committed = git(tree, "log", "-1", "--format=%ct")
    if committed.isdigit():
        times.append(int(committed))
    # A time later than now is a wrong clock or a test's date, never a sign the tree moved.
    stamp = max([t for t in times if t <= time.time()] or [0])
    branch = git(tree, "rev-parse", "--abbrev-ref", "HEAD") or "unknown"
    ahead = git(tree, "rev-list", "--count", "origin/main..HEAD") or "?"
    dirty = len([l for l in git(tree, "status", "--porcelain").splitlines() if l.strip()])
    return stamp, "branch `%s`, %s commits not on origin/main, %d changed files not committed" % (branch, ahead, dirty)


def repo_of(tree):
    """The repo a worktree is of, or the worktree's own name when git cannot say."""
    return re.sub(r"\.git$", "", git(tree, "remote", "get-url", "origin").rstrip("/").split("/")[-1]) or tree.name


def owned(name, skill, trees, names):
    """The worktrees a run made, by name: `<run>-<skill>`, or `<run>-<task>`. The longest run name that fits has it."""
    if skill != "orchestrate":
        return [t for t in trees if t.name == "%s-%s" % (name, skill)]
    longer = [n for n in names if n.startswith(name + "-")]
    return [t for t in trees if t.name.startswith(name + "-") and not any(t.name.startswith(n + "-") for n in longer)]


def open_boxes(folder):
    checklist = folder / "checklist.md"
    if not checklist.is_file():
        return None
    return len(re.findall(r"^\s*[-*] \[ \]", checklist.read_text(errors="replace"), re.M))


def held_back(folder):
    """The lines a run's own `status.md` puts on its ticket: that it was stopped on purpose, and how many
    of its pieces nobody reviewed. Either one takes the landing and resuming exits off the ticket, because
    a run the owner halted, and work no reviewer read, are not this check's to put on a live site."""
    report = folder / STATUS
    if not report.is_file():
        return []
    text = report.read_text(errors="replace")
    lines = []
    said = next((l.strip().lstrip("#").strip() for l in text.splitlines() if STOPPED.search(l)), "")
    if said:
        lines.append('%s its `%s` says it was stopped on purpose, not by failing: "%s"' % (
            HOLD, STATUS, said[:200]))
    unread = len([l for l in text.splitlines() if UNREVIEWED.search(l)])
    if unread:
        lines.append("%s its `%s` marks %d line%s of its work as not reviewed." % (
            HOLD, STATUS, unread, "" if unread == 1 else "s"))
    return lines


def run_behind(tree, branch):
    """The run folder whose `status.md` names this worktree or the branch it is on, so an orphan worktree
    is read against the run it came from rather than as a nameless leftover."""
    for skill in SKILLS:
        for folder in sorted(p for p in (RUNS / skill).glob("*") if p.is_dir()) if (RUNS / skill).is_dir() else []:
            report = folder / STATUS
            if not report.is_file():
                continue
            text = report.read_text(errors="replace")
            if tree.name in text or (branch not in ("", "unknown", "HEAD") and branch in text):
                return folder
    return None


def kept(folder, now):
    """The first line of the folder's `keep.md`, the reason it stays, and whether its hold still runs. An empty
    marker does not count: a run cannot leave this check without a reason a reader can hold it to."""
    marker = folder / KEEP
    if not marker.is_file():
        return "", None
    reason = next((l.strip() for l in marker.read_text(errors="replace").splitlines() if l.strip()), "")
    if not reason:
        return "", None
    written = marker.stat().st_mtime
    until = datetime.date.fromtimestamp(written + KEEP_DAYS * 86400).isoformat()
    # A hold runs KEEP_DAYS from the last write; after that the reason comes back as a ticket line.
    if now - written < KEEP_DAYS * 86400:
        return reason, until
    return "", "Its `%s` held it on purpose from %s until %s, and that hold has run out: %s" % (
        KEEP, datetime.date.fromtimestamp(written).isoformat(), until, reason)


def stalled(now, busy):
    """Each stalled run or worktree by its tag, with the lines its ticket shows."""
    # Stalled: unchanged for IDLE_HOURS (~/runs/<skill>/ or ~/runs/trees/), no report, no process in it.
    found = {}
    trees = sorted(p for p in (RUNS / "trees").glob("*") if p.is_dir()) if (RUNS / "trees").is_dir() else []
    claimed = set()
    in_use = lambda path: any(b == str(path) or b.startswith(str(path) + "/") for b in busy)
    for skill in SKILLS:
        folders = sorted(p for p in (RUNS / skill).glob("*") if p.is_dir()) if (RUNS / skill).is_dir() else []
        for folder in folders:
            name = folder.name
            mine = owned(name, skill, trees, [f.name for f in folders])
            claimed.update(mine)
            reason, held = kept(folder, now)
            if reason:
                print("%s/%s: kept on purpose until %s - %s" % (skill, name, held, reason))
                continue
            if (RUNS / "reports" / ("%s-%s.md" % (skill, name))).exists():
                continue
            stamps = [newest(folder)] + [tree_state(t)[0] for t in mine]
            if now - max(stamps) < IDLE_HOURS * 3600 or in_use(folder) or any(in_use(t) for t in mine):
                continue
            boxes = open_boxes(folder)
            lines = ["Run folder: `%s`, last changed %s." % (folder, datetime.datetime.fromtimestamp(max(stamps)).isoformat(timespec="minutes")),
                     "Open boxes in its checklist: %s." % ("none written" if boxes is None else boxes)]
            lines += ["Worktree `%s`: %s." % (t, tree_state(t)[1]) for t in mine]
            lines += [held] if held else []
            lines += held_back(folder)
            found["%s/%s" % (skill, name)] = lines
    for tree in trees:
        if tree in claimed:
            continue
        reason, held = kept(tree, now)
        if reason:
            print("tree/%s: kept on purpose until %s - %s" % (tree.name, held, reason))
            continue
        stamp, state = tree_state(tree)
        if now - stamp < IDLE_HOURS * 3600 or in_use(tree):
            continue
        lines = ["Worktree `%s` belongs to no run folder: %s, last changed %s." % (
            tree, state, datetime.datetime.fromtimestamp(stamp).isoformat(timespec="minutes"))]
        lines += [held] if held else []
        source = run_behind(tree, git(tree, "rev-parse", "--abbrev-ref", "HEAD"))
        if source is not None:
            lines.append("It came from the run in `%s`, which names it." % source)
            lines += held_back(source)
        found.setdefault("tree/%s" % repo_of(tree), []).extend(lines)
    return found


def body_for(tag, lines):
    skill, _, name = tag.partition("/")
    loose = [l.split("`")[1] for l in lines if skill == "tree" and l.startswith("Worktree `")]
    # What its own `status.md` said. Either of these takes the moving exits off this ticket.
    stopped = [l for l in lines if l.startswith(HOLD) and "stopped on purpose" in l]
    unread = [l for l in lines if l.startswith(HOLD) and "not reviewed" in l]
    gone = ("remove it with `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py --remove %s`" % " ".join(loose) if skill == "tree"
            else "delete the run folder and remove the worktree with "
                 "`python3 ~/.claude/skills/orchestrate/DiskSpaceService.py --remove <worktree>`")
    mark = ("If it is being held on purpose, write `%s` in the %s with the reason on its first line, and this "
            "check will leave it alone for %d days." % (
                KEEP, "worktree, each one listed above," if skill == "tree" else "run folder", KEEP_DAYS))
    if stopped:
        fix = ("This one is not for landing, resuming or deleting from here. Its own `%s` says it was stopped on "
               "purpose rather than by failing, so whether its work goes on, lands or comes out is the owner's "
               "call and no routine's: never take it to `/ship`, never resume it, and never remove it to clear "
               "the ticket. Write `%s` in the %s with that reason on its first line - that is the honest exit "
               "for work held on purpose, and it is what closes this ticket. Put the decision to the owner once, "
               "as one line in the next report, and leave it with him." % (
                   STATUS, KEEP, "worktree, each one listed above," if skill == "tree" else "run folder"))
    elif skill == "tree" and unread:
        fix = ("Nothing on the Pi is working in it, and by its own run's account the work in it is unreviewed, so "
               "it is not landed from here: never take it to `/ship`. Once its work is on origin/main or worth "
               "nothing, %s. %s" % (gone, mark))
    elif skill == "tree":
        fix = ("Nothing on the Pi is working in any worktree listed here. Settle them together: land what each holds "
               "with `/ship` from it, or, once its work is on origin/main or worth nothing, %s. %s" % (gone, mark))
    else:
        stop_point = ("It stopped partway: it has not changed for %d hours, wrote no report to `~/runs/reports/` "
                      "and no session stands in it, so its repo is still off the standard and its worktree still "
                      "holds the Pi's disk. " % IDLE_HOURS)
        if unread:
            fix = (stop_point + "By its own account the work it holds is unreviewed, so none of it is landed from "
                   "here: never take its branches or worktrees to `/ship`. Resume it with `/%s %s`, which reviews "
                   "its own pieces and goes on from an open checklist, or, if the work is not wanted, %s. %s" % (
                       skill, name, gone, mark))
        else:
            fix = (stop_point + "Resume it with `/%s %s` (a run that finds an open checklist goes on from it), or, "
                   "if the work is not wanted, %s. %s" % (skill, name, gone, mark))
    if any(l.startswith("Its `%s`" % KEEP) for l in lines):
        held_out = ("It was kept on purpose and its hold has run out, so read whether the block in its reason has "
                    "cleared. If the block still stands, write `%s` again with the reason as it stands today on "
                    "its first line; that holds it for %d more days. " % (KEEP, KEEP_DAYS))
        if not stopped:
            held_out += ("If it has cleared, bring the work in: land it, resume the run, or remove the run and its "
                         "worktree as said below, so the repo comes back under the standard. ")
        fix = held_out + fix
    return ("The Pi's stalled-run check found `%s` stopped.\n\n%s\n\n%s\n\nThe check runs each morning and closes "
            "this ticket once the run has written its report, is gone, is marked kept or is moving again.\n" % (
                tag, "\n".join("- " + l for l in lines), fix))


def main():
    today = datetime.date.today().isoformat()
    try:
        tickets = owner_config.get("github.tickets")
        if not tickets:
            raise ValueError("github.tickets is not set in the profile")
        listed = json.loads(subprocess.run(
            ["tickets", "issue", "list", "-R", tickets, "--state", "open", "--label", LABEL, "-L", "1000",
             "--json", "number,title,body"], capture_output=True, text=True, timeout=120, check=True).stdout)
    except (ValueError, subprocess.SubprocessError, OSError) as error:
        print("stalled runs: %s" % error)
        print("ROUTINE-STATUS: attention the stalled-run check could not read the ticket queue: %s" % error)
        return 0
    standing = {m.group(1): i["number"] for i in listed for m in [TAG.search(i["title"])] if m}
    written = {i["number"]: (i.get("body") or "").strip() for i in listed}
    found = stalled(time.time(), busy_folders())
    filed, held, closed, failed = [], [], [], []
    for tag, lines in sorted(found.items()):
        print("%s: stalled" % tag)
        for line in lines:
            print("  " + line)
        if tag in standing:
            number, body = standing[tag], body_for(tag, lines)
            held.append("#%d" % number)
            # A worktree that stalls after its ticket was opened joins it, so the ticket always lists what is there now.
            if written[number] != body.strip() and not DRY:
                done = subprocess.run(["tickets", "issue", "edit", str(number), "-R", tickets, "--body", body],
                                      capture_output=True, text=True, timeout=120)
                if done.returncode:
                    failed.append("#%d: %s" % (number, done.stderr.strip()[-200:]))
            continue
        title = "%s stopped partway on the Pi (stalled-run:%s)" % (
            "Worktrees no run claims" if tag.startswith("tree/") else "A run", tag)
        if DRY:
            print("  would file: %s" % title)
            continue
        done = subprocess.run(["tickets", "issue", "create", "-R", tickets, "--label", LABEL, "--title", title,
                               "--body", body_for(tag, lines)], capture_output=True, text=True, timeout=120)
        (filed if done.returncode == 0 else failed).append(done.stdout.strip() or "%s: %s" % (tag, done.stderr.strip()[-200:]))
    for tag, number in sorted(standing.items()):
        if tag in found or DRY:
            continue
        done = subprocess.run(["tickets", "issue", "close", str(number), "-R", tickets, "--comment",
                               "On %s `%s` has written its report, is gone, is marked kept or is moving again, so this is closed." % (today, tag)],
                              capture_output=True, text=True, timeout=120)
        (closed if done.returncode == 0 else failed).append("#%d" % number)
    print("stalled runs: %d stalled; tickets filed: %s; still open: %s; closed: %s" % (
        len(found), ", ".join(filed) or "none", ", ".join(held) or "none", ", ".join(closed) or "none"))
    if failed:
        print("ROUTINE-STATUS: attention the stalled-run check could not file or close %d tickets: %s" % (
            len(failed), "; ".join(failed)[:600]))
    else:
        print("ROUTINE-STATUS: ok %d stalled runs and worktrees, one ticket a run or repo" % len(found))
    return 0


# Usage: stalled-runs.py [--dry]. Prints one ROUTINE-STATUS line; exits 0.
if __name__ == "__main__":
    sys.exit(main())
