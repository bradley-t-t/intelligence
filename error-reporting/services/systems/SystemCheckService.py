"""Counts what is out of date or against the rules in the register, its charts and the page."""
import datetime
import itertools
import pathlib
import re
import subprocess

import SystemNetworkService as network
import SystemRegistryService as register
from JobWatchResultRuleService import faults
from SystemChangeService import self_checked, unrecorded
from SystemEntryService import SCOPE, drawings_of, held, load, misordered, projects, public_charts, stored
from SystemLayoutService import crossings, views
from SystemOverlapService import pieces
from SystemPageService import PUBLISHED, page_hash
from SystemStoredChartService import FETCH_SECONDS, REPO, out_of_date, place
from SystemWordingService import undefined, wording_faults

# Days a chart may go undated: the judge compares each one twice a day, and one whose Mac files it cannot read waits.
CHECK_DAYS = 15
MAX_PRIOR, MAX_APART = 3, 2
# Feedback loops one chart may hold, so a new one replaces the weakest rather than piling up beside it.
MAX_CHECKS = 8
# Gates stand on the line itself rather than beside it, so they have a cap of their own.
MAX_GATES = 4
# Checkouts of the other repos an entry may name as <repo>:<path>, on the Mac or the Pi.
CHECKOUTS = {"sunday": [pathlib.Path(p).expanduser() for p in ("~/Development/GitHub/AI/sunday", "~/work/sunday")]}
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"
# What an entry writes in front of a path the Pi holds, and the note some paths carry after them.
PI_HELD = "pi:"
ANNOTATION = re.compile(r" \(.*\)$")


def stale_paths(systems):
    """(stale, untested): entries' `files` paths that are gone, and the ones this machine can't test.
    A path is never passed untested: what can't be looked up here, or is RUN_MADE, counts as untested."""
    def tracked(root, ref):
        if root not in listed:
            # Another repo's checkout keeps origin/main only as fresh as its last fetch, so a file merged there since
            # reads as gone. A fetch that fails leaves the last one, which still names what was there then.
            if root != REPO:
                try:
                    subprocess.run(["git", "-C", str(root), "fetch", "--quiet", "origin", "main"],
                                   capture_output=True, timeout=FETCH_SECONDS)
                except Exception:
                    pass
            out = subprocess.run(["git", "-C", str(root)] + (["ls-files"] if root == REPO else
                                 ["ls-tree", "-r", "--name-only", ref]), capture_output=True, text=True)
            listed[root] = set(out.stdout.split()) if out.returncode == 0 else None
            if root == REPO and listed[root] is not None:
                listed[root] |= set(register.tracked())
        return listed[root]
    listed, stale, untested = {}, [], []
    for system in systems:
        for name in system["files"]:
            if name.endswith(RUN_MADE):
                untested.append(f'{system["slug"]} {name}')
                continue
            repo, _, path = name.partition(":") if ":" in name.split("/")[0] else ("", "", name)
            root, ref = (REPO if repo == "intelligence" else None), "origin/main"
            if repo in CHECKOUTS:
                root = next((p for p in CHECKOUTS[repo] if (p / ".git").exists()), None)
            elif not repo and path.startswith("~/"):
                full = pathlib.Path(path).expanduser()
                root = next((p for p in full.parents if p != pathlib.Path.home() and (p / ".git").exists()), None)
                path = str(full.relative_to(root)) + "/" * path.endswith("/") if root else path
            files = tracked(root, ref) if root else None
            if files is None:
                untested.append(f'{system["slug"]} {name}')
            elif not (path in files or path.endswith("/") and any(f.startswith(path) for f in files)):
                stale.append(f'{system["slug"]} {name}')
    return stale, untested


def read_date(system):
    """The day a reader last compared the entry with its files, or None when it carries no date at all."""
    try:
        return datetime.date.fromisoformat(system.get("checked") or "")
    except ValueError:
        return None


def counts(at_door=False):
    """Every count as name -> its lines. At the door (a pull request) only the ones a change itself can break."""
    SCOPE["private"] = not at_door
    systems, public = load(), public_charts()
    overview = dict(held()["overview"], slug="overview", goal=".")
    overview["now"] = overview
    found = {"undrawn": [f"drawings/{name} is missing or is not the chart systems.json gives" for name, drawing in stored()
                         if out_of_date(place(name, drawing, public), drawing)],
             "overcap": [s["slug"] for s in systems if len(s.get("prior", [])) > MAX_PRIOR or len(s.get("apart", [])) > MAX_APART
                         or any(sum(1 for node in s["now"]["nodes"] if len(node) > 4 and node[4] == kind) > most
                                for kind, most in (("check", MAX_CHECKS), ("gate", MAX_GATES)))],
             "unworded": [line for s in systems + [overview] for line in wording_faults(s)],
             "undefined": [line for s in systems + [overview] for line in undefined(s)],
             # Every mix of switched-off kinds is a chart the page shows, so each one is counted too.
             "crossed": [f'{s["slug"]}{f" without {mix}" if mix else ""} {line}' for s in systems + [overview]
                         for _, now in itertools.islice(drawings_of(s), 1) for mix in views(now) for line in crossings(now, frozenset(filter(None, mix.split(","))))],
             "split": [f'{s["slug"]} {" / ".join(", ".join(group) for group in groups)}' for s in systems + [overview]
                       for groups in [pieces(s["now"])] if len(groups) > 1],
             "unordered": [line for s in systems for line in misordered(s)],
             "unlinked": network.unlinked(systems, projects()),
             "unlooked": faults(register.results(not at_door), [s["slug"] for s in systems])}
    # The overview is compared too, so it carries a date like every system.
    dated = systems + [overview]
    found["undated"] = [f'{s["slug"]} has no `checked` date; an entry is dated the day its chart is drawn'
                        for s in dated if read_date(s) is None]
    if at_door:
        found["selfchecked"] = self_checked()
        found["unrecorded"] = unrecorded()
        return found
    today = datetime.date.today()
    found["unchecked"] = [s["slug"] for s in dated
                          if read_date(s) is None or (today - read_date(s)).days > CHECK_DAYS]
    found["unpublished"] = [] if PUBLISHED.exists() and PUBLISHED.read_text().strip() == page_hash() else ["the page"]
    found["stale"], found["untested"] = stale_paths(systems)
    # A `pi:` path is a file on the Pi, so the Pi is the computer asked for it. Without that every one of them
    # counted as untested, and a path for one computer written as another's went by with nothing printing it.
    on_pi = {}
    for system in systems:
        for name in system["files"]:
            if name.startswith(PI_HELD) and not name.startswith(network.JOB) and not name.endswith(RUN_MADE):
                on_pi.setdefault(ANNOTATION.sub("", name[len(PI_HELD):]), []).append(f'{system["slug"]} {name}')
    gone, unread = network.pi_missing(list(on_pi))
    found["misplaced"] = [f"{line} is not on the Pi; name the computer the file is really kept on"
                          for path in gone for line in on_pi[path]]
    found["untested"] += [line for path in unread for line in on_pi[path]]
    found["unclaimed"], asked = network.unclaimed(systems)
    if not asked:
        found["untested"].append("the Pi's home folders")
    jobs, timers = network.schedule()
    found["unowned"] = []
    if jobs is None:
        found["untested"].append("the Pi's schedule")
    else:
        found["unowned"], gone = network.unowned(systems, jobs)
        found["stale"] += gone
        found["untested"] = [line for line in found["untested"] if network.JOB not in line]
        if timers is None:
            found["untested"].append("the Pi's timers")
        else:
            found["unowned"] += network.unowned_timers(systems, timers)
    return found


def check(at_door=False):
    found = counts(at_door)
    shown = [name for name in ("undrawn", "undated", "unchecked", "overcap", "unordered", "unworded", "undefined", "crossed", "split", "unlinked", "unlooked", "unowned", "unclaimed", "misplaced",
                               "unpublished", "stale", "selfchecked", "unrecorded", "untested") if name in found]
    print(" ".join([f"systems: {len(load())}"] + [f"{name}: {len(found[name])}" for name in shown]))
    bad = [(name, line) for name in shown if name not in ("unpublished", "untested") for line in found[name]]
    for name, line in bad:
        print(f"{name} {line}")
    return 1 if bad or found.get("unpublished") else 0
