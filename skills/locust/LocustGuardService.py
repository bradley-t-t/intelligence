"""Keeps the session that guides a swarm from doing its work."""

import json
import re
import sys
from datetime import datetime
from pathlib import Path

from LocustRunService import ROOT, Run, git

GUIDES_WITH = re.compile(r"/scratchpad/|/Locust/|/skills/locust/lessons\.md$|/\.claude/projects/.*/memory/")
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "uv.lock", "Cargo.lock", "go.sum"}
TAKE_OVER = re.compile(r"(?<!don't )(?<!not )\b((do|finish|fix|write) (it|this|that|them|the rest) yourself|"
                       r"take (it )?over|(skip|drop|without) the locusts?)\b", re.I)
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
NOT_YOURS = ("This is a /locust session: the workers do the work and you guide them. %s Write it as a task (brief, owns, "
             "check) and `LocustService.py run` it. A piece that came back wrong goes back with `again`, or is split smaller. If the "
             "workers cannot do it, leave it undone and tell the owner which piece and why.")


def locust_since(transcript, session):
    """When this session's /locust work began, or None once it is over: the owner has written again and no
    task is open or waiting for review, or the owner has told the session to do the work itself."""
    began, said = None, None
    for line in open(transcript, encoding="utf-8"):
        if '"user"' not in line and '"Skill"' not in line:
            continue
        e = json.loads(line)
        content = (e.get("message") or {}).get("content") or []
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if e.get("type") == "assistant":
            called = any(b.get("name") == "Skill" and (b.get("input") or {}).get("skill") == "locust" for b in blocks)
        elif e.get("type") == "user" and not (e.get("isMeta") or e.get("isCompactSummary") or e.get("isSidechain")):
            text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            called = "<command-name>/locust</command-name>" in text
            if text and not called and (not text.startswith("<") or (e.get("origin") or {}).get("kind") == "human"):
                said = text
        else:
            continue
        if called:
            began, said = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).timestamp(), None
    if not began or said and (TAKE_OVER.search(said) or not any(
            r.count("open", "passed") for r in session_runs(session))):
        return None
    return began


def session_runs(session):
    return [r for r in (Run(p.parent) for p in ROOT.glob("*/tasks.json"))
            if session and r.plan.get("session") == session and not r.ask]


def not_the_swarms(repo, since, made):
    """The files in a repo written since then that hold neither a worker's result nor anything git already had.
    Hidden files and lockfiles are left out, since a worker cannot write them, and so is anything that is not text."""
    def lines(*args):
        return [x for x in git(repo, *args, ok=(0, 128)).decode(errors="replace").split("\0") if x]
    base = git(repo, "rev-list", "-1", "--before=%d" % since, "HEAD", ok=(0, 128)).decode().strip() or EMPTY_TREE
    files = lines("diff", "--name-only", "--no-renames", "--diff-filter=AM", "-z", base) + lines(
        "ls-files", "--others", "--exclude-standard", "-z")
    known, found = set(made), []
    for ref in (base, "origin/main"):
        known |= {row.split()[2] for row in lines("ls-tree", "-r", "-z", ref)}
    for p in files:
        path = Path(repo) / p
        if (Path(p).name in LOCKFILES or any(x.startswith(".") for x in Path(p).parts) or not path.is_file()
                or path.stat().st_mtime < since or b"\0" in path.read_bytes()[:8000]):
            continue
        if git(repo, "hash-object", "--", p).decode().strip() not in known:
            found.append(p)
    return found


def cmd_guard():
    """Before an edit or a helper agent: refuse it. After a shell command: name what it wrote that no worker did."""
    e = json.load(sys.stdin)
    given, session = e.get("tool_input") or {}, e.get("session_id")
    before = e.get("hook_event_name") == "PreToolUse"
    path = str(given.get("file_path") or given.get("notebook_path") or "").replace("\\", "/")
    if before and path and GUIDES_WITH.search(path):
        return
    since = locust_since(e["transcript_path"], session)
    if not since:
        return
    if before:
        why = "It was about to write %s itself." % path if path else "It was about to hand the work to a Claude agent."
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": NOT_YOURS % why}}))
        return
    runs = [r for r in session_runs(session) if r.repo]
    made = {h for r in runs for s in r.state.values() for h in s.get("made") or []}
    top = git(e.get("cwd") or ".", "rev-parse", "--show-toplevel", ok=(0, 128)).decode().strip()
    for repo in {r.repo for r in runs if Path(r.repo).is_dir()} or ({top} if top else set()):
        found = not_the_swarms(repo, since, made)
        if found:
            print(json.dumps({"decision": "block", "reason": NOT_YOURS % (
                "These files in %s hold changes no worker made: %s. Put each one back as it was first." % (
                    repo, ", ".join(found[:12])))}))
            return
