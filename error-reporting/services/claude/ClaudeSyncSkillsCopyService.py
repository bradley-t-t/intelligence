"""Keeps .skills in this repository the same as the Mac mini's skills, and the Mac mini's /systems and /system the same as
Systemizer's. The repository is public, so nothing is pushed until the names, the secret scan and the reader have passed it."""

import base64
import hashlib
import os
import subprocess
import tempfile
import time

from ClaudeSyncMainService import MAIN_REF, MAIN_URL, git_main, on_main
from ClaudeSyncRemoteService import remote
from ClaudeSyncSkillsDoorService import Undecided, client_names, named, private_lines, secret_lines, without_names
from ClaudeSyncSourceService import source_file

REPO = "bradley-t-t/intelligence"
FOLDER = ".skills/"
BRANCH = "chore/skills-copy"
ENGINE = "bradley-t-t/systemizer"
PIN = "error-reporting/services/systems/engine.txt"
# Written by a run about a run, so they say nothing about how a skill works.
RUN_RECORDS = ("runs.md",)
CHECK_SECONDS = 480


def run(*command, cwd=None, timeout=180):
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError("%s: %s" % (" ".join(command[:3]), (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout


def engine_skills():
    """Systemizer's own skills at the commit this setup is pinned to, as path under ~/.claude -> bytes. Empty while that
    commit has none."""
    pin = (on_main(PIN) or b"").decode().strip()
    if not pin:
        raise RuntimeError("engine.txt on main names no Systemizer commit")
    paths = run("gh", "api", "repos/%s/git/trees/%s?recursive=1" % (ENGINE, pin), "--jq", ".tree[].path").splitlines()
    out = {}
    for path in paths:
        parts = path.split("/")
        if len(parts) == 3 and parts[0] == ".skills" and parts[2] == "SKILL.txt":
            packed = run("gh", "api", "repos/%s/contents/%s?ref=%s" % (ENGINE, path, pin), "--jq", ".content")
            out["skills/%s/SKILL.md" % parts[1]] = base64.b64decode(packed)
    return out


def match_engine(host, source):
    """Writes Systemizer's skills on the Mac mini where they differ. Returns the names written."""
    held = source.get("files") or {}
    behind = {rel: data for rel, data in engine_skills().items()
              if (held.get(rel) or {}).get("sha") != hashlib.sha256(data).hexdigest()}
    if not behind:
        return []
    done = remote(host, "setup-apply", payload={"files": {
        rel: {"b64": base64.b64encode(data).decode(), "mode": (held.get(rel) or {}).get("mode"),
              "was": (held.get(rel) or {}).get("sha")}
        for rel, data in behind.items()}})
    if done["refused"]:
        raise RuntimeError("; ".join("%s: %s" % (rel, why) for rel, why in done["refused"]))
    return sorted(done["copied"])


def public_path(rel):
    """Where a skill's file sits in the repository. Only README.md and .agents hold MD files there, so each is plain text."""
    return "." + (rel[:-3] + ".txt" if rel.endswith(".md") else rel)


def on_github():
    """What .skills holds on main now, as path -> blob id."""
    shown = git_main("ls-tree", "-r", MAIN_REF, FOLDER)
    if shown.returncode:
        raise RuntimeError("could not read .skills on main")
    rows = (line.split("\t", 1) for line in shown.stdout.decode().splitlines())
    return {path: head.split()[2] for head, path in rows}


def blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def wanted(source, names):
    """(public path -> (bytes, mode), held path -> why) for every skill file on the Mac mini."""
    files, held = {}, {}
    for rel, info in sorted((source.get("files") or {}).items()):
        if not rel.startswith("skills/") or os.path.basename(rel) in RUN_RECORDS:
            continue
        with open(source_file(rel), "rb") as handle:
            data = handle.read()
        path = public_path(rel)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            files[path] = (data, info.get("mode"))
            continue
        if rel.endswith((".md", ".txt")):
            data = without_names(text, names).encode("utf-8")
        elif named(text, names):
            # A name inside code cannot be swapped without a chance of breaking it.
            held[path] = "it names a client on line %d" % named(text, names)[0]
        files[path] = (data, info.get("mode"))
    if not any(path.endswith("/SKILL.txt") for path in files):
        raise RuntimeError("the Mac mini's list holds no skill, so nothing was copied")
    return files, held


def before(path):
    """The lines of a file that are public already."""
    held = on_main(path)
    return set((held or b"").decode("utf-8", "replace").splitlines())


def new_lines(files, paths):
    """path -> [(number, line)] of the text no public copy holds yet."""
    out = {}
    for path in paths:
        try:
            text = files[path][0].decode("utf-8")
        except UnicodeDecodeError:
            continue
        public = before(path)
        fresh = [(at, line) for at, line in enumerate(text.splitlines(), 1) if line.strip() and line not in public]
        if fresh:
            out[path] = fresh
    return out


def land(files, gone):
    """Puts the change on main by pull request. Returns what happened, or raises with why it did not land."""
    skills = sorted({path.split("/")[1] for path in list(files) + gone})
    title = "Copy the skills as they are now: " + ", ".join(skills)
    body = ("`.skills` holds a copy of every skill, written each hour by the setup sync. This brings it up to date with "
            "%s.\n" % ", ".join(skills))
    with tempfile.TemporaryDirectory(prefix="skills-copy-") as folder:
        run("git", "clone", "--quiet", "--depth=1", "--single-branch", "--branch=main", MAIN_URL, folder, timeout=300)
        for path in gone:
            os.remove(os.path.join(folder, path))
        for path, (data, mode) in files.items():
            target = os.path.join(folder, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(data)
            os.chmod(target, 0o755 if mode and int(mode) & 0o100 else 0o644)
        run("git", "add", "--all", "--", FOLDER, cwd=folder)
        if not run("git", "status", "--porcelain", cwd=folder).strip():
            return "main already holds this copy"
        run("git", "commit", "--quiet", "-m", title, cwd=folder)
        # Read before the push, because a pushed branch is already public.
        leaks = secret_lines(folder)
        if leaks:
            raise RuntimeError("the secret scan stopped it: %s" % "; ".join(leaks[:3]))
        run("git", "push", "--quiet", "--force", "origin", "HEAD:refs/heads/" + BRANCH, cwd=folder, timeout=300)
        head = run("git", "rev-parse", "HEAD", cwd=folder).strip()
    opened = run("gh", "pr", "list", "--repo", REPO, "--head", BRANCH, "--state", "open", "--json", "number", "--jq",
                 ".[].number").split()
    if opened:
        number = opened[0]
        run("gh", "pr", "edit", number, "--repo", REPO, "--title", title, "--body", body)
    else:
        number = run("gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", BRANCH, "--title", title,
                     "--body", body).strip().rsplit("/", 1)[-1]
    wait_for_checks(number)
    run("gh", "pr", "merge", number, "--repo", REPO, "--squash", "--delete-branch", "--match-head-commit", head,
        "--subject", "%s (#%s)" % (title, number), "--body", body)
    return "landed %s in pull request %s" % (", ".join(skills), number)


def wait_for_checks(number):
    """Returns once every check on the pull request has passed. GitHub takes a moment to list them after a push."""
    watch = ["gh", "pr", "checks", number, "--repo", REPO, "--watch", "--fail-fast"]
    for _ in range(12):
        done = subprocess.run(watch, capture_output=True, text=True, timeout=CHECK_SECONDS)
        said = (done.stderr or done.stdout).strip()
        if done.returncode == 0:
            return
        if "no checks reported" not in said:
            raise RuntimeError("the checks on pull request %s are red" % number)
        time.sleep(5)
    raise RuntimeError("no check started on pull request %s" % number)


def copy_skills(source, state, apply_on):
    """Brings .skills on main in step with the Mac mini. Returns (lines to print, attention)."""
    out, attention = [], []
    names = client_names()
    files, held = wanted(source, names)
    main = on_github()
    changed = [path for path, (data, _) in files.items() if main.get(path) != blob_id(data)]
    gone = sorted(set(main) - set(files))
    if not apply_on:
        return ["@skills copy: %d files differ from main" % (len(changed) + len(gone))], []
    # A file the reader has passed is not read again while it stands as it was read.
    passed = state.setdefault("skills_copy", {})
    unread = [path for path in changed if path not in held and passed.get(path) != blob_id(files[path][0])]
    try:
        flagged = private_lines(new_lines(files, unread))
    except Undecided as error:
        return out, ["the skills copy waits, because the reader gave no answer: %s" % error]
    held.update(flagged)
    for path in unread:
        if path not in flagged:
            passed[path] = blob_id(files[path][0])
    for path in [path for path in passed if path not in files]:
        del passed[path]
    ready = {path: files[path] for path in changed if path not in held}
    if ready or gone:
        out.append("@skills copy: " + land(ready, gone))
    else:
        out.append("@skills copy: main holds every skill as the Mac mini has it")
    stuck = sorted(path for path in changed if path in held)
    if stuck:
        attention.append("kept out of the public skills copy until the line is reworded on the Mac mini: %s" % "; ".join(
            "%s (%s)" % (path[len(FOLDER):], held[path]) for path in stuck[:5]))
    return out, attention
