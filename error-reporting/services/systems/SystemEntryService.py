"""Reads the register's entries: the systems in list order, their priors, and the drawing each stored chart is made from."""
import SystemRegistryService as register

# A pull request is judged on what the repository alone holds, whichever computer the door runs on.
SCOPE = {"private": True}


def held():
    """The register this run reads: the private part too, except at the door."""
    return register.registry(SCOPE["private"])


def load():
    return held()["systems"]


def categories():
    """The list's top level: [name, [projects]] pairs in the order the list shows them."""
    return held()["categories"]


def projects():
    """Every project in list order, read from the categories so each project sits in exactly one."""
    return [project for _, members in categories() for project in members]


def by_name(systems, project):
    """A project's systems in order of name."""
    return sorted((s for s in systems if s.get("project") == project), key=lambda s: s["name"].lower())


def moment(prior):
    """When a redraw happened, as one value that sorts. `until` is a day, and a day and a time where two redraws share a day."""
    return prior["until"] if "T" in prior["until"] else prior["until"] + "T00:00"


def day_of(prior):
    """The day a prior's `until` names, for a file name, a heading or the page's date."""
    return prior["until"][:10]


def newest_prior(system):
    """A system's newest prior, which is the first in its list. `unordered` counts a list that is in any other order, so
    nothing here has to guess between two redraws that share a day."""
    return (system.get("prior") or [None])[0]


def misordered(system):
    """The priors of a system whose list is not newest first, as one line, or nothing when it is."""
    priors = system.get("prior", [])
    if all(moment(older) < moment(newer) for newer, older in zip(priors, priors[1:])):
        return []
    return [f'{system["slug"]} priors are not newest first: {", ".join(p["until"] for p in priors)}']


def mark(system):
    """When what the system does last changed: its newest prior's `until`. The page tags a system Updated when this differs from
    the one it kept the last time that reader opened the chart, so new wording or a new look tags nothing."""
    prior = newest_prior(system)
    return prior["until"] if prior else "first"


def drawings_of(system):
    """(file path relative to drawings/, drawing) for the current drawing and each prior one."""
    now = dict(system["now"], slug=system["slug"], title=system["name"], keep=system.get("keep", "low"))
    yield f'{system["slug"]}.svg', now
    seen = {}
    for prior in system.get("prior", []):
        # Two priors from the same day get -2, -3 on the older ones, so neither overwrites the other.
        seen[day_of(prior)] = seen.get(day_of(prior), 0) + 1
        name = f'{system["slug"]}-{day_of(prior)}' + (f'-{seen[day_of(prior)]}' if seen[day_of(prior)] > 1 else "")
        yield (f'prior/{name}.svg', dict(prior, slug=name, title=f'{system["name"]}, As It Was Until {day_of(prior)}',
                                         keep=system.get("keep", "low")))


def overview_drawing():
    overview = held()["overview"]
    return dict(overview, slug="overview", title=overview["name"])


def stored():
    """Every stored chart as (file path relative to drawings/, drawing): each system's, its priors, and the overview."""
    for system in load():
        yield from drawings_of(system)
    yield "overview.svg", overview_drawing()


def public_charts():
    """The charts the repository's own register gives, by file path."""
    was, SCOPE["private"] = SCOPE["private"], False
    try:
        return dict(stored())
    finally:
        SCOPE["private"] = was
