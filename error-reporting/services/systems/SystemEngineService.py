"""Puts Systemizer, the public engine that draws and checks the charts, on Python's path.

The Systems Index runs off one fixed commit of it, named in engine.txt, so every machine and every pull request draws the
same chart. Each machine fetches that commit once and keeps it. SYSTEMIZER_ENGINE names a checkout to use in its place while
the engine itself is being changed."""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

SOURCE = "https://github.com/bradley-t-t/systemizer"
HERE = pathlib.Path(__file__).resolve().parent
PIN = HERE / "engine.txt"
CACHE = pathlib.Path.home() / ".cache" / "systemizer"
# Versions kept, so a checkout on an older commit does not fetch on every run. One loaded in the last few days stays whatever its
# place, since an upkeep run lasts for hours and imports from its folder until it ends.
KEEP, IN_USE = 3, 3 * 86400
FETCH_SECONDS, ASK_SECONDS = 60, 10
QUIET = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def pinned(from_main=False):
    """The commit engine.txt names here, or on main as last fetched, for a run that must not wait for this checkout to move."""
    commit = PIN.read_text(encoding="utf-8").strip()
    if from_main:
        said = subprocess.run(["git", "-C", str(HERE), "show", f"origin/main:./{PIN.name}"], capture_output=True, text=True, timeout=ASK_SECONDS).stdout
        commit = said.strip() or commit
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        sys.exit(f"{PIN.name} holds no full commit id")
    return commit


def git(folder, *args):
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True, timeout=FETCH_SECONDS, env=QUIET)


def fetch(commit):
    """That commit in a folder of its own. It is filled beside its place and moved in whole, so two runs at once never read a
    half-filled one."""
    CACHE.mkdir(parents=True, exist_ok=True)
    made = pathlib.Path(tempfile.mkdtemp(prefix="fetch-", dir=CACHE))
    try:
        git(made, "init", "-q")
        git(made, "fetch", "-q", "--depth", "1", SOURCE, commit)
        git(made, "checkout", "-q", "FETCH_HEAD")
        made.rename(CACHE / commit)
    except (OSError, subprocess.SubprocessError) as fault:
        # Another run may have moved the same commit in first.
        if not (CACHE / commit).is_dir():
            said = (getattr(fault, "stderr", "") or str(fault)).strip()
            sys.exit(f"Systemizer {commit[:7]} could not be fetched from {SOURCE}: {said}")
    finally:
        shutil.rmtree(made, ignore_errors=True)
    old = sorted((p for p in CACHE.iterdir() if p.name != commit and len(p.name) == 40), key=lambda p: p.stat().st_mtime, reverse=True)
    for left in old[KEEP - 1:]:
        if time.time() - left.stat().st_mtime > IN_USE:
            shutil.rmtree(left, ignore_errors=True)


def load(from_main=False):
    """The folder the engine is imported from, first on the path."""
    own = os.environ.get("SYSTEMIZER_ENGINE")
    if own:
        folder = pathlib.Path(own).expanduser().resolve()
    else:
        folder = CACHE / pinned(from_main)
        if not folder.is_dir():
            fetch(folder.name)
        os.utime(folder)
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    return folder


def newest():
    """The newest commit on Systemizer's main, or None when it could not be asked."""
    try:
        said = subprocess.run(["git", "ls-remote", SOURCE, "refs/heads/main"], capture_output=True, text=True, timeout=ASK_SECONDS, env=QUIET).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return said.split()[0] if said.split() else None


def pin():
    """Names Systemizer's newest commit as the one to use."""
    commit = newest() or sys.exit(f"{SOURCE} could not be asked for its newest commit")
    PIN.write_text(commit + "\n", encoding="utf-8")
    fetch(commit) if not (CACHE / commit).is_dir() else None
    print(f"engine: {commit}")
