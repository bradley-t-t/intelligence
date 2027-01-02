"""What past runs did, and what became of their files."""

import json
import subprocess
import time
from pathlib import Path

from LocustRunService import ROOT, git

HISTORY = ROOT / "history.jsonl"
HISTORY_LINES = 100
ASKS, ASKS_LINES = ROOT / "asks.jsonl", 3000      # apart from the history, which a day of asks would push out


def remember(run, seconds, in_use=False):
    book, most = (ASKS, ASKS_LINES) if run.ask else (HISTORY, HISTORY_LINES)
    lines = book.read_text(encoding="utf-8").splitlines() if book.exists() else []
    lines.append(json.dumps({
        "run": run.dir.name, "for": run.plan.get("for"), "chars": run.plan.get("chars"), "at": time.strftime("%Y-%m-%d %H:%M"), "repo": run.repo, "base": run.plan.get("base"),
        "git": common_git(run.repo), "files": sorted({f for s in run.state.values()
                                                      if s["status"] in ("passed", "taken") for f in s.get("files", [])}),
        "in_use": in_use, "tasks": len(run.tasks), "through": run.count("passed", "taken"), "failed": run.count("failed"),
        "refused": run.count("refused"), "sent_back": sum(s.get("sent_back", 0) for s in run.state.values()),
        "tries": sum(s["tries"] for s in run.state.values()), "seconds": round(seconds),
        "tokens_in": sum(s.get("tokens_in", 0) for s in run.state.values()),
        "tokens_out": sum(s.get("tokens_out", 0) for s in run.state.values())}))
    book.write_text("\n".join(lines[-most:]) + "\n", encoding="utf-8")


def common_git(repo):
    """The repo's shared .git folder, which outlives the worktree the run used."""
    if not repo:
        return None
    try:
        return git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()
    except (RuntimeError, OSError):
        return None


def after(entry):
    """What became of one past run's files: every later commit on main that touched them."""
    where, base, files = entry.get("git") or entry.get("repo"), entry.get("base"), entry.get("files")
    if not (where and base and files):
        return []
    run = entry.get("run", "?")
    gitdir = ["git", "--git-dir", where] if entry.get("git") else ["git", "-C", where]
    if not Path(where).exists():
        return ["AFTER %s: its repo at %s is gone, so nothing can be read." % (run, where)]
    try:
        subprocess.run(gitdir + ["fetch", "--quiet", "origin"], capture_output=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        pass
    for ref in ("origin/main", "HEAD"):
        p = subprocess.run(gitdir + ["log", "--format=%h %ad %s", "--date=short", "%s..%s" % (base, ref), "--", *files],
                           capture_output=True, text=True)
        if p.returncode == 0:
            break
    else:
        return ["AFTER %s: git could not read what came after %s: %s" % (run, base[:10], p.stderr.strip()[-200:])]
    commits = p.stdout.splitlines()
    if not commits:
        return ["AFTER %s: nothing has touched its files since." % run]
    return (["AFTER %s: %d later commits touch its files. Read each: a revert or a fix to what the swarm wrote is a lesson."
             % (run, len(commits))] + ["  " + c for c in commits[:10]])
