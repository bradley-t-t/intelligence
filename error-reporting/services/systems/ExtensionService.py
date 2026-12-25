"""What this setup adds to Systemizer's check: the files and the schedule on the Pi, the result check
and whether the engine is the newest. Systemizer loads this file and calls the functions below."""
import os
import re

import SystemEngineService as engine
import SystemRegistryService as register
import SystemScheduleService as schedule
from JobWatchResultRule import faults
from systemizer.services.registers import SystemChangeService as change

# Every job on the Pi's schedule runs through this system's wrapper, or is one it lists as left unwrapped.
DOOR = "routine-failure-door"
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"
# What an entry writes in front of a path the Pi holds, and the note some paths carry after them.
PI_HELD = "pi:"
ANNOTATION = re.compile(r" \(.*\)$")
# Chart Review's branches, what it is judged by, and the part of that it may change.
REVIEWER = "chore/chart-review-"
JUDGED_BY = ("error-reporting/services/systems", "error-reporting/constants/systems", ".github/workflows/systems.yml")
ITS_OWN = re.compile(r"error-reporting/services/systems/(systems\.json|streamline\.json|lessons\.txt|drawings/.*)")


def other_names():
    return schedule.installed()


def unlinked(systems, joined):
    """A job on the Pi whose system no chart links to the Failure Door."""
    return [f'{s["slug"]} runs on the Pi and no chart links it to {DOOR}' for s in systems if s["slug"] != DOOR
            and any(f.startswith(schedule.JOB) for f in s["files"]) and frozenset((s["slug"], DOOR)) not in joined]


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


def apart(systems):
    """Each pair of systems kept apart, which the check then never asks a link for."""
    return {(s["slug"], other) for s in systems for other, _ in s.get("apart", [])}


def overreach(systems):
    """What a Chart Review branch changed of the rules and checks it is judged by, and each pair it newly set apart."""
    branch = os.environ.get("GITHUB_HEAD_REF") or change.register.git_out("rev-parse", "--abbrev-ref", "HEAD") or ""
    if not branch.strip().startswith(REVIEWER):
        return []
    before, why = change.base_register()
    touched = change.register.git_out("diff", "--name-only", change.base_commit() or "HEAD", "--", *(f":/{p}" for p in JUDGED_BY))
    if before is None or touched is None:
        return [f"what Chart Review changed could not be read: {why or 'git gave no list'}"]
    return [f"Chart Review may not change {path}" for path in touched.split() if not ITS_OWN.fullmatch(path)] + [
        f"Chart Review may not set {one} and {other} apart" for one, other in sorted(apart(systems) - apart(before["systems"]))]


def counts(systems, at_door):
    found = {"unlooked": faults(register.results(not at_door), [s["slug"] for s in systems]), "overreach": overreach(systems)}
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
