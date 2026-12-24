"""What this setup adds to Systemizer's check: files on several computers and repositories, the Pi's schedule, the result check
and whether the engine is the newest. Systemizer loads this file and calls the functions below."""
import pathlib
import re
import subprocess

import SystemEngineService as engine
import SystemRegistryService as register
import SystemScheduleService as schedule
from JobWatchResultRuleService import faults

# Every job on the Pi's schedule runs through this system's wrapper, or is one it lists as left unwrapped.
DOOR = "routine-failure-door"
# Checkouts of the other repos an entry may name as <repo>:<path>, on the Mac or the Pi.
CHECKOUTS = {repo: [pathlib.Path(p, repo).expanduser() for p in ("~/Development/GitHub/AI", "~/work")] for repo in ("sunday", "systemizer")}
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"
# What an entry writes in front of a path this repo or the Pi holds, and the note some paths carry after them.
OWN, PI_HELD = "intelligence:", "pi:"
ANNOTATION = re.compile(r" \(.*\)$")
FETCH_SECONDS = 10


def own_path(name):
    return name.removeprefix(OWN) if name.startswith(OWN) else None


def other_names():
    return schedule.installed()


def unlinked(systems, joined):
    """A job on the Pi whose system no chart links to the Failure Door."""
    return [f'{s["slug"]} runs on the Pi and no chart links it to {DOOR}' for s in systems if s["slug"] != DOOR
            and any(f.startswith(schedule.JOB) for f in s["files"]) and frozenset((s["slug"], DOOR)) not in joined]


def listing(root):
    """The files a checkout holds: this one's own, or another repo's main, or None when they could not be read."""
    if root == register.REPO:
        return set(register.tracked())
    git = ["git", "-C", str(root)]
    try:
        # A fetch that fails leaves the last one, which still names what was there then.
        subprocess.run([*git, "fetch", "--quiet", "origin", "main"], capture_output=True, timeout=FETCH_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass
    out = subprocess.run([*git, "ls-tree", "-r", "--name-only", "origin/main"], capture_output=True, text=True)
    return set(out.stdout.split()) if out.returncode == 0 else None


def place(name):
    """(checkout, path in it) for a `files` line, or (None, path) when no checkout here holds it."""
    repo, _, path = name.partition(":") if ":" in name.split("/")[0] else ("", "", name)
    if repo:
        return (register.REPO if repo + ":" == OWN else next((p for p in CHECKOUTS.get(repo, []) if (p / ".git").exists()), None)), path
    if not path.startswith("~/"):
        return None, path
    full = pathlib.Path(path).expanduser()
    root = next((p for p in full.parents if p != pathlib.Path.home() and (p / ".git").exists()), None)
    return root, str(full.relative_to(root)) + "/" * path.endswith("/") if root else path


def stale(systems):
    """(gone, untested): the `files` paths that are gone, and the ones this machine cannot test. The Pi's jobs and files are left to counts()."""
    held, gone, untested = {}, [], []
    for system in systems:
        for name in system["files"]:
            if name.startswith(schedule.JOB):
                continue
            root, path = (None, name) if name.endswith(RUN_MADE) else place(name)
            if root and root not in held:
                held[root] = listing(root)
            files = held.get(root)
            if files is None:
                untested.append(f'{system["slug"]} {name}')
            elif not (path in files or path.endswith("/") and any(f.startswith(path) for f in files)):
                gone.append(f'{system["slug"]} {name}')
    return gone, untested


def misplaced(systems):
    """The `pi:` paths that are not on the Pi, each of which names the wrong computer."""
    on_pi = {}
    for system in systems:
        for name in system["files"]:
            if name.startswith(PI_HELD) and not name.startswith(schedule.JOB) and not name.endswith(RUN_MADE):
                on_pi.setdefault(ANNOTATION.sub("", name.removeprefix(PI_HELD)), []).append(f'{system["slug"]} {name}')
    gone, _ = schedule.pi_missing(list(on_pi))
    return [f"{line} is not on the Pi; name the computer the file is really kept on" for path in gone for line in on_pi[path]]


def behind():
    """(a line when Systemizer's main holds a newer commit than engine.txt names, a line when it could not be asked)."""
    newest = engine.newest()
    if newest is None:
        return [], ["Systemizer's newest commit"]
    if newest == engine.pinned():
        return [], []
    return [f"engine.txt names {engine.pinned()[:7]} and Systemizer is at {newest[:7]}; run pin, build and check"], []


def counts(systems, at_door):
    found = {"unlooked": faults(register.results(not at_door), [s["slug"] for s in systems])}
    if at_door:
        return found
    found["misplaced"] = misplaced(systems)
    found["unclaimed"], asked = schedule.unclaimed(systems)
    found["behind"], found["untested"] = behind()
    found["untested"] += [] if asked else ["the Pi's home folders"]
    jobs, timers = schedule.schedule()
    found["unowned"] = []
    if jobs is None:
        found["untested"].append("the Pi's schedule")
        return found
    found["unowned"], found["stale"] = schedule.unowned(systems, jobs)
    if timers is None:
        found["untested"].append("the Pi's timers")
    else:
        found["unowned"] += schedule.unowned_timers(systems, timers)
    return found
