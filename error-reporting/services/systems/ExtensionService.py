"""What this setup adds to Systemizer's check: the files and the schedule on the Pi, and the result
check. Systemizer loads this file and calls the functions below, and `texts`, which reads what a chart's proof rests on."""
import re

import SystemRegistryService as register
import SystemScheduleService as schedule
from SystemProofSourceService import texts  # noqa: F401
from JobWatchResultRule import faults

# Every job on the Pi's schedule runs through this system's wrapper, or is one it lists as left unwrapped.
DOOR = "routine-failure-door"
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"
# What an entry writes in front of a path the Pi holds, and the note some paths carry after them.
PI_HELD = "pi:"
ANNOTATION = re.compile(r" \(.*\)$")
# The prompts and lists beside the systems folder that decide what Chart Review finds.
JUDGED_BY = "error-reporting/constants/systems"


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


def judged_by():
    """More of what Chart Review is judged by, which the door lets no change that dates a chart touch."""
    return [JUDGED_BY]


def counts(systems, at_door):
    found = {"unlooked": faults(register.results(not at_door), [s["slug"] for s in systems])}
    if at_door:
        return found
    found["misplaced"] = misplaced(systems)
    found["unclaimed"], asked = schedule.unclaimed(systems)
    found["untested"] = [] if asked else ["the Pi's home folders"]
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
