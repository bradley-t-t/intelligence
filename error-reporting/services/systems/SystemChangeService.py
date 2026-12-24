"""What a change does to the register: the charts it both edits and dates, and the systems it alters with no record of why."""
import json
import os
import subprocess

from SystemEntryService import mark, newest_prior
from SystemStoredChartService import HERE, REPO

DATA = HERE / "systems.json"
# What a chart says. A change to any of these needs a second reader before its `checked` date moves.
CHART_FIELDS = ("now", "goal", "stock", "keep")


def charts_and_dates(data):
    """Each chart's fields and its `checked` date, by slug, the overview included."""
    found = {s["slug"]: ({k: s.get(k) for k in CHART_FIELDS}, s.get("checked")) for s in data["systems"]}
    overview = data.get("overview", {})
    found["overview"] = ({k: v for k, v in overview.items() if k != "checked"}, overview.get("checked"))
    return found


def base_register():
    """(the public register this change starts from, None), or (None, why it could not be read)."""
    git = ["git", "-C", str(REPO)]
    base = os.environ.get("SYSTEMS_BASE") or subprocess.run(git + ["merge-base", "HEAD", "origin/main"],
                                                            capture_output=True, text=True).stdout.strip()
    shown = subprocess.run(git + ["show", f"{base}:{DATA.relative_to(REPO)}"], capture_output=True, text=True) if base else None
    if not shown or shown.returncode:
        return None, f"systems.json could not be read at {base or 'the base'} to compare with"
    return json.loads(shown.stdout), None


def self_checked():
    """Charts this change both edits and dates as checked. Only a turn that did not make an edit may date it, so the
    edit waits for a second reader (the judge's next pass) instead of reaching the index as checked on one reading."""
    base, fault = base_register()
    if fault:
        return [fault]
    before, after = charts_and_dates(base), charts_and_dates(json.loads(DATA.read_text()))
    return [f"{slug} is edited and dated {date} in one change; leave the date for a turn that did not make the edit"
            for slug, (chart, date) in after.items() if slug in before and chart != before[slug][0] and date != before[slug][1]]


def workings(system):
    """What a chart says the system does, apart from its words: its boxes, which loops are missing, its flows and its aim."""
    now = system["now"]
    return ({(n[0], len(n) > 4 and n[4] == "miss") for n in now["nodes"]},
            {tuple(e[:2]) for e in now["edges"] if len(e) < 4 or e[3] == "flow"}, system.get("keep"))


def unrecorded():
    """Edits the page would tell the owner wrongly about: a system that works differently with no new prior, which is never
    tagged Updated, and a box only reworded whose twin in the newest prior keeps the old words, which is marked Changed."""
    base, fault = base_register()
    if fault:
        return [fault]
    was, found = {s["slug"]: s for s in base["systems"]}, []
    for system in json.loads(DATA.read_text())["systems"]:
        old = was.get(system["slug"])
        if not old or mark(old) != mark(system):
            continue
        if workings(old) != workings(system):
            found.append(f'{system["slug"]} works differently and has no new prior that says why')
        labels = lambda drawing: {n[0]: n[1] for n in (drawing or {}).get("nodes", [])}
        before, now = labels(old["now"]), labels(system["now"])
        twin, kept = labels(newest_prior(old)), labels(newest_prior(system))
        found += [f'{system["slug"]} box {name} is reworded in now and not in the newest prior, which had the same words'
                  for name in now if name in before and now[name] != before[name] and twin.get(name) == before[name] != now[name]
                  and kept.get(name) != now[name]]
    return found
