#!/usr/bin/env python3
"""Finds conventions and orchestrate runs on the Pi that stopped partway, and the worktrees they left.
A run is stalled when its folder under ~/runs/<skill>/ has not changed for IDLE_HOURS, it wrote no
report, and no running process stands in it. A worktree under ~/runs/trees/ is stalled the same way.
A folder holding a `keep.md` with a reason written in it is kept on purpose for KEEP_DAYS from the day the file
was last written, so a run whose work is deliberately left standing is not ticketed every morning. Once that hold
runs out the run is ticketed again, so someone checks whether its block has cleared and brings the repo back in,
or writes the reason as it stands that day, which holds it again.
Keeps one `tooling` ticket per stalled run or worktree and closes it once the run is finished, removed,
marked kept or moving again. Usage: stalled-runs.py [--dry]. Prints one ROUTINE-STATUS line; exits 0."""
import datetime
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.expanduser("~/bin")]
import mtoa_config  # noqa: E402

RUNS = Path(os.environ.get("STALLED_RUNS_HOME", Path.home() / "runs"))
SKILLS = ["conventions", "orchestrate"]
# A Ralph loop rewrites its checklist every round, so half a day with no change is a run that stopped.
IDLE_HOURS = 12
LABEL = "tooling"
KEEP = "keep.md"
# A hold is a judgment about a block that can clear, such as a branch rule or a retired repo, so it is read again.
KEEP_DAYS = 14
TAG = re.compile(r"\(stalled-run:([^)]+)\)")
DRY = "--dry" in sys.argv[1:]


def newest(folder):
    stamp = folder.stat().st_mtime
    for root, _, files in os.walk(folder):
        for name in files:
            try:
                stamp = max(stamp, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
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
    stamp = tree.stat().st_mtime
    gitdir = git(tree, "rev-parse", "--absolute-git-dir")
    if gitdir and (Path(gitdir) / "index").exists():
        stamp = max(stamp, (Path(gitdir) / "index").stat().st_mtime)
    committed = git(tree, "log", "-1", "--format=%ct")
    if committed.isdigit():
        stamp = max(stamp, int(committed))
    branch = git(tree, "rev-parse", "--abbrev-ref", "HEAD") or "unknown"
    ahead = git(tree, "rev-list", "--count", "origin/main..HEAD") or "?"
    dirty = len([l for l in git(tree, "status", "--porcelain").splitlines() if l.strip()])
    return stamp, "branch `%s`, %s commits not on origin/main, %d changed files not committed" % (branch, ahead, dirty)


def open_boxes(folder):
    checklist = folder / "checklist.md"
    if not checklist.is_file():
        return None
    return len(re.findall(r"^\s*[-*] \[ \]", checklist.read_text(errors="replace"), re.M))


def kept(folder, now):
    """The first line of the folder's `keep.md`, the reason it stays, and whether its hold still runs. An empty
    marker says nothing, so it does not count: a run cannot be taken off this check without a reason a reader
    can hold it to. A hold runs KEEP_DAYS from the day the file was last written; once it has run out the
    reason comes back as a line for the ticket, so the run is checked again instead of left out for good."""
    marker = folder / KEEP
    if not marker.is_file():
        return "", None
    reason = next((l.strip() for l in marker.read_text(errors="replace").splitlines() if l.strip()), "")
    if not reason:
        return "", None
    written = marker.stat().st_mtime
    until = datetime.date.fromtimestamp(written + KEEP_DAYS * 86400).isoformat()
    if now - written < KEEP_DAYS * 86400:
        return reason, until
    return "", "Its `%s` held it on purpose from %s until %s, and that hold has run out: %s" % (
        KEEP, datetime.date.fromtimestamp(written).isoformat(), until, reason)


def stalled(now, busy):
    """Each stalled run or worktree by its tag, with the lines its ticket shows."""
    found = {}
    trees = sorted(p for p in (RUNS / "trees").glob("*") if p.is_dir()) if (RUNS / "trees").is_dir() else []
    claimed = set()
    in_use = lambda path: any(b == str(path) or b.startswith(str(path) + "/") for b in busy)
    for skill in SKILLS:
        for folder in sorted(p for p in (RUNS / skill).glob("*") if p.is_dir()) if (RUNS / skill).is_dir() else []:
            name = folder.name
            mine = [t for t in trees if t.name == "%s-%s" % (name, skill) or (skill == "orchestrate" and t.name.startswith(name + "-"))]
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
        found["tree/%s" % tree.name] = ["Worktree `%s` belongs to no run folder: %s, last changed %s." % (
            tree, state, datetime.datetime.fromtimestamp(stamp).isoformat(timespec="minutes"))] + ([held] if held else [])
    return found


def body_for(tag, lines):
    skill, _, name = tag.partition("/")
    if skill == "tree":
        fix = ("Nothing on the Pi is working in it. Land what it holds with `/ship` from the worktree, or, once "
               "its work is on origin/main or worth nothing, remove it with "
               "`python3 ~/.claude/skills/orchestrate/disk.py --remove %s`. If it is being held on purpose, "
               "write `%s/%s` saying why, and this check will leave it alone for %d days." % (
                   lines[0].split("`")[1], lines[0].split("`")[1], KEEP, KEEP_DAYS))
    else:
        fix = ("It stopped partway: it has not changed for %d hours, wrote no report to `~/runs/reports/` and no "
               "session stands in it, so its repo is still off the standard and its worktree still holds the "
               "Pi's disk. Resume it with `/%s %s` (a run that finds an open checklist goes on from it), or, if "
               "the work is not wanted, delete the run folder and remove the worktree with "
               "`python3 ~/.claude/skills/orchestrate/disk.py --remove <worktree>`. If the run is being kept "
               "on purpose, write `%s` in the run folder with the reason on its first line, and this check "
               "will leave it alone for %d days." % (IDLE_HOURS, skill, name, KEEP, KEEP_DAYS))
    if any(l.startswith("Its `%s`" % KEEP) for l in lines):
        fix = ("It was kept on purpose and its hold has run out, so read whether the block in its reason has "
               "cleared. If it has, bring the work in: land it, resume the run, or remove the run and its "
               "worktree as said below, so the repo comes back under the standard. If the block still stands, write "
               "`%s` again with the reason as it stands today on its first line; that holds it for %d more "
               "days. ") % (KEEP, KEEP_DAYS) + fix
    return ("The Pi's stalled-run check found `%s` stopped.\n\n%s\n\n%s\n\nThe check runs each morning and closes "
            "this ticket once the run has written its report, is gone, is marked kept or is moving again.\n" % (
                tag, "\n".join("- " + l for l in lines), fix))


def main():
    today = datetime.date.today().isoformat()
    try:
        tickets = mtoa_config.get("github.tickets")
        if not tickets:
            raise ValueError("github.tickets is not set in the profile")
        listed = json.loads(subprocess.run(
            ["gh", "issue", "list", "-R", tickets, "--state", "open", "--label", LABEL, "-L", "1000",
             "--json", "number,title"], capture_output=True, text=True, timeout=120, check=True).stdout)
    except (ValueError, subprocess.SubprocessError, OSError) as error:
        print("stalled runs: %s" % error)
        print("ROUTINE-STATUS: attention the stalled-run check could not read the ticket queue: %s" % error)
        return 0
    standing = {m.group(1): i["number"] for i in listed for m in [TAG.search(i["title"])] if m}
    found = stalled(time.time(), busy_folders())
    filed, held, closed, failed = [], [], [], []
    for tag, lines in sorted(found.items()):
        print("%s: stalled" % tag)
        for line in lines:
            print("  " + line)
        if tag in standing:
            held.append("#%d" % standing[tag])
            continue
        title = "A %s stopped partway on the Pi (stalled-run:%s)" % (
            "worktree" if tag.startswith("tree/") else "run", tag)
        if DRY:
            print("  would file: %s" % title)
            continue
        done = subprocess.run(["gh", "issue", "create", "-R", tickets, "--label", LABEL, "--title", title,
                               "--body", body_for(tag, lines)], capture_output=True, text=True, timeout=120)
        (filed if done.returncode == 0 else failed).append(done.stdout.strip() or "%s: %s" % (tag, done.stderr.strip()[-200:]))
    for tag, number in sorted(standing.items()):
        if tag in found or DRY:
            continue
        done = subprocess.run(["gh", "issue", "close", str(number), "-R", tickets, "--comment",
                               "On %s `%s` has written its report, is gone, is marked kept or is moving again, so this is closed." % (today, tag)],
                              capture_output=True, text=True, timeout=120)
        (closed if done.returncode == 0 else failed).append("#%d" % number)
    print("stalled runs: %d stalled; tickets filed: %s; still open: %s; closed: %s" % (
        len(found), ", ".join(filed) or "none", ", ".join(held) or "none", ", ".join(closed) or "none"))
    if failed:
        print("ROUTINE-STATUS: attention the stalled-run check could not file or close %d tickets: %s" % (
            len(failed), "; ".join(failed)[:600]))
    else:
        print("ROUTINE-STATUS: ok %d stalled runs and worktrees, each on its own ticket" % len(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
