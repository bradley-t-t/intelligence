"""Keeps .skills in this repository the same as the Mac mini's skills, and the Mac mini's /systems and /system the same as
Systemizer's. A skill changed on main first is written to the Mac mini, so the copy never puts an older one back. The repository is public, so nothing is pushed until the names, the secret scan and the reader have passed it."""

import base64
import hashlib
import os
import subprocess
import tempfile
import time

from ClaudeSyncAccountService import MARKET, is_current, plugin_files, publish
from ClaudeSyncMainService import MAIN_REF, MAIN_URL, git_main, on_main
from ClaudeSyncRemoteService import remote
from ClaudeSyncRunService import REPO, public_path, run, write_files
from ClaudeSyncSkillsDoorService import Undecided, client_names, named, private_lines, secret_lines, without_names
from ClaudeSyncSourceService import source_file

FOLDER = ".skills/"
BRANCH = "chore/skills-copy"
ENGINE = "bradley-t-t/systemizer"
PIN = "error-reporting/services/systems/engine.txt"
# Written by a run about a run, so they say nothing about how a skill works.
RUN_RECORDS = ("runs.md",)
CHECK_SECONDS = 480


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
    return write_skills(host, held, {rel: data for rel, data in engine_skills().items()
                                     if (held.get(rel) or {}).get("sha") != hashlib.sha256(data).hexdigest()})


def main_history(path):
    """(when main last changed a file, the blob ids main has held for it)."""
    shown = git_main("log", "--format=%ct", "--raw", "--no-abbrev", "--no-renames", MAIN_REF, "--", path)
    if shown.returncode:
        raise RuntimeError("could not read the history of %s on main" % path)
    lines = shown.stdout.decode().splitlines()
    return int(lines[0]) if lines else 0, {line.split()[3] for line in lines if line.startswith(":")}


def match_main(host, source):
    """Writes the skills changed on main first to the Mac mini: its file is a version main has moved on from, and was not
    touched since main moved. Returns the names written."""
    held, main, behind = source.get("files") or {}, on_github(), {}
    for rel, info in held.items():
        path = public_path(rel)
        if not rel.startswith("skills/") or path not in main:
            continue
        with open(source_file(rel), "rb") as handle:
            mine = blob_id(handle.read())
        if mine == main[path]:
            continue
        moved, versions = main_history(path)
        if mine in versions and info["mtime"] < moved:
            behind[rel] = on_main(path)
    return write_skills(host, held, behind)


def write_skills(host, held, behind):
    """Writes path under ~/.claude -> bytes on the Mac mini, each only while it is still as listed. Returns the names."""
    if not behind:
        return []
    done = remote(host, "setup-apply", payload={"files": {
        rel: {"b64": base64.b64encode(data).decode(), "mode": (held.get(rel) or {}).get("mode"),
              "was": (held.get(rel) or {}).get("sha")}
        for rel, data in behind.items()}})
    if done["refused"]:
        raise RuntimeError("; ".join("%s: %s" % (rel, why) for rel, why in done["refused"]))
    return sorted(done["copied"])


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


def open_pull():
    """The number of the copy's open pull request, or None."""
    return (run("gh", "pr", "list", "--repo", REPO, "--head", BRANCH, "--state", "open", "--json", "number", "--jq",
                ".[].number").split() or [None])[0]


def land(files, gone, plugin):
    """Puts the change on main by pull request, with the marketplace file when the account needs a new plugin. Returns what
    happened, or raises with why it did not land."""
    skills = ", ".join(sorted({path.split("/")[1] for path in list(files) + gone}))
    title = "Copy the skills as they are now: " + skills if skills else "Give the Claude account the skills as they are now"
    body = ("Why: The public copy of the skills had fallen behind the ones in use, so anyone reading it saw old instructions.\n\n"
            "`.skills` holds a copy of every skill, written each hour by the setup sync, and `%s` names the commit the Claude "
            "account loads them from. This brings them up to date.\n" % MARKET)
    with tempfile.TemporaryDirectory(prefix="skills-copy-") as folder:
        run("git", "clone", "--quiet", "--depth=1", "--single-branch", "--branch=main", MAIN_URL, folder, timeout=300)
        for path in gone:
            os.remove(os.path.join(folder, path))
        write_files(folder, files)
        run("git", "add", "--all", "--", FOLDER, cwd=folder)
        run("git", "commit", "--quiet", "--allow-empty", "-m", title, "-m", body, cwd=folder)
        # The git hook ends the commit with the line that says a system made it, and the pull request carries it too.
        body = run("git", "log", "-1", "--format=%b", cwd=folder)
        # Read before the push, because a pushed branch is already public.
        leaks = secret_lines(folder)
        if leaks:
            raise RuntimeError("the secret scan stopped it: %s" % "; ".join(leaks[:3]))
        if plugin:
            write_files(folder, {MARKET: (publish(plugin), None)})
            run("git", "add", "--", MARKET, cwd=folder)
            run("git", "commit", "--quiet", "--amend", "--no-edit", cwd=folder)
        run("git", "push", "--quiet", "--force", "origin", "HEAD:refs/heads/" + BRANCH, cwd=folder, timeout=300)
        head = run("git", "rev-parse", "HEAD", cwd=folder).strip()
    number = open_pull()
    if number:
        run("gh", "pr", "edit", number, "--repo", REPO, "--title", title, "--body", body)
    else:
        number = run("gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", BRANCH, "--title", title,
                     "--body", body).strip().rsplit("/", 1)[-1]
    wait_for_checks(number)
    run("gh", "pr", "merge", number, "--repo", REPO, "--squash", "--delete-branch", "--match-head-commit", head,
        "--subject", "%s (#%s)" % (title, number), "--body", body)
    return "landed %s in pull request %s" % (skills or "the account's plugin", number)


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
    public = {path: ready.get(path) or (on_main(path), files[path][1]) for path in files if path in ready or path in main}
    plugin = plugin_files(source, public)
    if is_current(plugin):
        plugin = None
    if ready or gone or plugin:
        out.append("@skills copy: " + land(ready, gone, plugin))
    else:
        left = open_pull()
        if left:
            # An earlier run's copy that never landed. Merged now, it would put old text back.
            run("gh", "pr", "close", left, "--repo", REPO, "--delete-branch")
            out.append("@skills copy: closed pull request %s, which holds nothing main needs" % left)
        out.append("@skills copy: main and the account's plugin hold every skill as the Mac mini has it")
    stuck = sorted(path for path in changed if path in held)
    if stuck:
        attention.append("kept out of the public skills copy until the line is reworded on the Mac mini: %s" % "; ".join(
            "%s (%s)" % (path[len(FOLDER):], held[path]) for path in stuck[:5]))
    return out, attention
