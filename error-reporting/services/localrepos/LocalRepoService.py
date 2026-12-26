#!/usr/bin/env python3
"""Keeps every repository that is not on GitHub in ~/repos on the Pi and nowhere else.

A repository found on a Mac or the PC with no GitHub copy is saved to ~/repos/<name>.git, its unsaved files to
~/repos/local-files/<name>/<computer>/, and leaves that computer once it has sat untouched for IDLE_DAYS. One the owner
retired is a line in ~/repos/gone.txt and is deleted from every computer and from ~/repos.

`~/bin/local-repos.py` runs the pass, `--dry-run` says what it would do, `--now` looks at every computer again today, and
`gone <owner/name or folder name>` retires one."""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get("LOCAL_REPOS", str(Path.home() / "repos")))
PROBE = Path(__file__).resolve().with_name("LocalRepoProbeService.py")
STATE, GONE = ROOT / "state.json", ROOT / "gone.txt"
COMPUTERS = ("trenton-mini", "trenton-mac", "trentons-desktop")
# The Pi holds the store and the routines' own working clones, so only what the owner retired is taken off it,
# from wherever it sits in the home folder: a retired clone left in a routine's work folder is still a copy.
PI = "sunday"
# ~/Archives holds what a removal packed on purpose, which the owner's notes name as the copy to look in.
PI_KEPT = (ROOT, Path.home() / "Archives")
DAY = 86400
LOOK_EVERY = 20 * 3600
IDLE_DAYS = 3
# GitHub answers "not found" for a private repository when the sign-in is broken, so a linked repository
# counts as gone from GitHub only after this many days, and never when several vanish at once. One already
# stored here is known to be off GitHub, so it waits for neither.
MISSING_DAYS = 3
# A trial a chat makes and clears within the day is not worth a copy.
NEW_DAYS = 1
# How long past IDLE_DAYS a repository some program still sits in is left without a word.
IN_USE_DAYS = 7
MOST_MISSING = 3
UNSEEN_DAYS = 14
ON_GITHUB = re.compile(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$")


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, **dict({"timeout": 900}, **kwargs))


def on(host, *args, **kwargs):
    word = base64.b64encode(json.dumps(args).encode()).decode()
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15",
                           host, "python3 - " + word], input=PROBE.read_bytes(), stderr=subprocess.PIPE,
                          **dict({"timeout": 900, "stdout": subprocess.PIPE}, **kwargs))


def said(result):
    text = result.stderr.decode(errors="replace").strip().splitlines()
    return text[-1][:200] if text else "exit %d" % result.returncode


def git(path, *args):
    return run(["git", "-C", str(path)] + list(args), text=True)


def write(path, text):
    part = path.with_name(path.name + ".part")
    part.write_text(text)
    os.replace(part, path)


def retired():
    text = GONE.read_text() if GONE.exists() else ""
    return {line.split("#")[0].strip().lower() for line in text.splitlines()} - {""}


def slugs(urls):
    return sorted({m.group(1) for m in map(ON_GITHUB.search, urls) if m})


def name_of(repo):
    """A linked repository keeps its GitHub name, whatever its folder is called."""
    linked, (above, base) = slugs(repo["urls"]), repo["path"].rsplit("/", 2)[-2:]
    base = linked[0].split("/")[1] if linked else above + "-" + base if base in ("repo", "src", "app") else base
    base = base[:-4] if base.endswith(".git") else base
    return re.sub(r"[^a-z0-9._-]+", "-", base.lower()).strip("-.") or "unnamed"


def is_retired(repo, gone):
    linked = [slug.lower() for slug in slugs(repo["urls"])]
    return bool(gone & set(linked)) if linked else name_of(repo) in gone


def github(slug, seen):
    """True, False, or None when GitHub did not give an answer."""
    if slug not in seen:
        got = run(["git", "ls-remote", "https://github.com/%s.git" % slug, "HEAD"], text=True,
                  env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        seen[slug] = True if got.returncode == 0 else False if "not found" in got.stderr.lower() else None
    return seen[slug]


def holds(path, commits):
    """True when a name here leads to every one of these commits, with nothing missing behind them. A commit no
    name leads to is still there for a while, and then git clears it away."""
    if not commits:
        return path.exists()
    whole = git(path, "rev-list", "--objects", "--count", *commits)
    unnamed = git(path, "rev-list", "--count", *commits, "--not", "--all")
    return whole.returncode == 0 and unnamed.returncode == 0 and unnamed.stdout.strip() == "0"


def save(host, repo, name):
    """Puts one repository in ROOT and proves it is whole. Returns what stopped it, or None."""
    with tempfile.TemporaryDirectory(dir=str(ROOT), prefix=".incoming-") as held:
        held = Path(held)
        with open(held / "pack.tar", "wb") as out:
            got = on(host, "pack", repo["path"], stdout=out, timeout=1800)
        if got.returncode:
            return said(got)
        got = run(["tar", "-xf", str(held / "pack.tar"), "-C", str(held)])
        if got.returncode:
            return said(got)
        came, bare = held / "git", ROOT / (name + ".git")
        # Hooks and local settings of a checkout have no place in a stored copy, and could run code here.
        shutil.rmtree(came / "hooks", ignore_errors=True)
        for number, sha in enumerate(git(came, "log", "-g", "--format=%H", "refs/stash", "--").stdout.split()):
            git(came, "update-ref", "refs/stashes/%d" % number, sha)
        git(came, "config", "core.bare", "true")
        git(came, "config", "--unset", "core.worktree")
        if not holds(came, repo["refs"]):
            return "the copy is missing commits"
        if not bare.exists():
            os.replace(came, bare)
        elif not holds(bare, repo["refs"]):
            # A branch that only moved forward moves here too. Anything else is kept under its own commit, so
            # no save ever takes the name away from work an earlier one brought.
            git(bare, "fetch", "--no-tags", str(came), "refs/heads/*:refs/heads/*")
            for sha in repo["refs"]:
                git(bare, "fetch", "--no-tags", str(came), "%s:refs/from/%s/%s" % (sha, host, sha))
            if not holds(bare, repo["refs"]):
                return "its commits did not all reach the stored copy"
        if (held / "files").is_dir():
            kept = ROOT / "local-files" / name / host
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(held / "status.txt", held / "files" / ".status.txt")
            if kept.exists():
                # Files from an earlier save that are gone now stay; one that changed is replaced.
                shutil.copytree(held / "files", kept, symlinks=True, dirs_exist_ok=True)
            else:
                os.replace(held / "files", kept)
    return None


def clear_stored(gone, dry):
    """Deletes the retired ones from the folder here."""
    out = []
    for bare in sorted(ROOT.glob("*.git")):
        urls = git(bare, "config", "--get-regexp", r"^remote\..*\.url$").stdout.split()
        if is_retired({"path": str(bare), "urls": urls}, gone):
            out.append("deleted from the Pi: %s" % bare.name)
            if not dry:
                shutil.rmtree(bare)
                shutil.rmtree(ROOT / "local-files" / bare.stem, ignore_errors=True)
    return out


def work(host, repo, state, gone, now, dry):
    """Does what one repository needs. Returns (what was done, what is wrong, whether it is still there)."""
    name, key = name_of(repo), host + ":" + repo["path"]
    if is_retired(repo, gone):
        if dry:
            return "would delete %s, retired" % key, None, True
        got = on(host, "remove", repo["path"], "gone")
        return ("deleted %s, retired" % key, None, False) if got.returncode == 0 else (None, "%s: %s" % (key, said(got)), True)
    done = None
    if state["saved"].get(key, {}).get("print") != repo["print"]:
        if dry:
            return "would save %s as %s.git" % (key, name), None, True
        wrong = save(host, repo, name)
        if wrong:
            return None, "%s could not be saved: %s" % (key, wrong), True
        state["saved"][key] = {"print": repo["print"], "name": name, "at": int(now)}
        done = "saved %s as %s.git" % (key, name)
    if now - repo["touched"] < IDLE_DAYS * DAY:
        return done, None, True
    if repo["linked"]:
        return done, "%s has %d worktrees, so it was saved and not removed" % (key, repo["linked"]), True
    if dry:
        return "would remove %s, saved as %s.git" % (key, name), None, True
    if not holds(ROOT / (name + ".git"), repo["refs"]):
        state["saved"].pop(key)
        return done, "%s is no longer whole in ~/repos, so it stays where it is" % key, True
    got = on(host, "remove", repo["path"], repo["print"])
    if got.returncode:
        in_use = "working in it" in said(got) and now - repo["touched"] < (IDLE_DAYS + IN_USE_DAYS) * DAY
        return done, None if in_use else "%s was not removed: %s" % (key, said(got)), True
    state["saved"].pop(key)
    return "moved %s to %s.git" % (key, name), None, False


def look(host, state, seen, gone, now, dry):
    got = on(host, "list")
    if got.returncode == 255:
        return None
    if got.returncode:
        return [], ["%s could not be read: %s" % (host, said(got))], state["left"].get(host, 0)
    repos, local, before = json.loads(got.stdout), [], state["missing"].get(host, {})
    for repo in repos:
        # The Trash is already on its way out, so only what the owner retired is touched there.
        if repo["trash"] and not is_retired(repo, gone):
            continue
        answers = [github(slug, seen) for slug in slugs(repo["urls"])]
        if not (True in answers or None in answers):
            local.append(repo)
    unsure = {slug for repo in local for slug in slugs(repo["urls"])
              if not is_retired(repo, gone) and not (ROOT / (name_of(repo) + ".git")).exists()}
    state["missing"][host] = missing = {slug: before.get(slug, int(now)) for slug in sorted(unsure)}
    if len(unsure) > MOST_MISSING:
        return [], ["GitHub says %d repositories on %s are gone at once, so nothing was moved: %s"
                    % (len(unsure), host, ", ".join(sorted(unsure)))], len(local)
    done, wrong, left = [], [], 0
    for repo in local:
        waits = any(now - missing[slug] < MISSING_DAYS * DAY for slug in slugs(repo["urls"]) if slug in missing)
        if not is_retired(repo, gone) and (waits or now - repo["made"] < NEW_DAYS * DAY):
            left += 1
            continue
        did, bad, there = work(host, repo, state, gone, now, dry)
        done += [did] if did else []
        wrong += [bad] if bad else []
        left += there
    present = {host + ":" + repo["path"] for repo in repos}
    for key in [key for key in state["saved"] if key.startswith(host + ":") and key not in present]:
        state["saved"].pop(key)
    return done, wrong, left


def pi_retired(gone, dry):
    """Deletes each clone of a retired repository on the Pi outside ~/repos and ~/Archives. Nothing else on the Pi
    is moved. Gives the notes, and what could not be done, which the status line raises."""
    got = on(PI, "list")
    if got.returncode:
        return [], ["the Pi could not be read for retired clones: %s" % said(got)]
    notes, failed = [], []
    for repo in json.loads(got.stdout):
        path = Path(repo["path"])
        if any(path == kept or kept in path.parents for kept in PI_KEPT) or not is_retired(repo, gone):
            continue
        if dry:
            notes.append("would delete %s:%s, retired" % (PI, repo["path"]))
            continue
        done = on(PI, "remove", repo["path"], "gone")
        if done.returncode == 0:
            notes.append("deleted %s:%s, retired" % (PI, repo["path"]))
        else:
            failed.append("retired %s:%s could not be deleted: %s" % (PI, repo["path"], said(done)))
    return notes, failed


def main(args):
    dry, now = "--dry-run" in args, time.time()
    state = {"looked": {}, "left": {}, "missing": {}, "saved": {}, "wrong": {}}
    if STATE.exists():
        state.update(json.loads(STATE.read_text()))
    gone, seen, notes = retired(), {}, []
    for host in COMPUTERS:
        if not (dry or "--now" in args) and now - state["looked"].get(host, 0) < LOOK_EVERY:
            continue
        found = look(host, state, seen, gone, now, dry)
        if found is None:
            state["looked"].setdefault(host, int(now - LOOK_EVERY))
            notes.append("%s did not answer" % host)
            continue
        done, state["wrong"][host], state["left"][host] = found
        notes += done
        state["looked"][host] = int(now)
    notes += clear_stored(gone, dry)
    done, failed = pi_retired(gone, dry)
    notes += done + failed
    if not dry:
        write(STATE, json.dumps(state, indent=1, sort_keys=True) + "\n")
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), "stored %d, still on a computer: %s" % (
        len(list(ROOT.glob("*.git"))), ", ".join("%s %d" % pair for pair in sorted(state["left"].items())) or "none"))
    for note in notes:
        print("  " + note)
    raised = [line for found in state["wrong"].values() for line in found] + failed
    raised += ["%s has not answered for %d days" % (host, (now - at) // DAY)
               for host, at in state["looked"].items() if now - at > UNSEEN_DAYS * DAY]
    print("ROUTINE-STATUS: " + ("attention " + "; ".join(raised) if raised else "ok"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["gone"]:
        names = [name for name in sys.argv[2:] if name.lower() not in retired()]
        write(GONE, (GONE.read_text() if GONE.exists() else "") + "".join(name + "\n" for name in names))
    else:
        main(sys.argv[1:])
