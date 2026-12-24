"""How the systems connect: the links their charts hold, the network drawn from them, and what no chart links.
SystemDrawingService.py prints the counts and builds the page."""
import collections
import html
import json
import os
import pathlib
import re
import subprocess

import SystemColorService as colors
import SystemRegistryService as register

HERE = pathlib.Path(__file__).resolve().parent
# Every job on the Pi's schedule runs through this system's wrapper, or is one it lists as left unwrapped.
DOOR = "routine-failure-door"
JOB = "pi:crontab "
# The Pi, for a check run from another computer.
PI = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "sunday")
# Where a systemd unit the owner installed is kept. The distribution's own units are not under this.
OWN_UNITS = "/etc/systemd/system/"
# Files whose text talks about every system, or about the past, so a name in them is not a connection.
QUIET = ("systems.json", "published.txt", "lessons.txt")
# The folders in a home that the operating system makes, which belong to no system.
SYSTEM_FOLDERS = {"Desktop", "Documents", "Downloads", "Music", "Pictures", "Public", "Templates", "Videos"}
CAPS = "error-reporting/constants/disks/caps.json"
WIDTH, LEFT, RIGHT, ROW, GROUP, TOP, BOX = 760, 262, 498, 34, 30, 8, 26


def linked(node):
    """The slugs a box points to."""
    slugs = node[5] if len(node) > 5 else []
    return [slugs] if isinstance(slugs, str) else slugs


def parts(drawing):
    """The drawing's boxes by id, and its arrows."""
    nodes = {n[0]: {"id": n[0], "label": n[1], "c": n[2], "r": n[3], "kind": n[4] if len(n) > 4 else "part", "links": linked(n)}
             for n in drawing["nodes"]}
    edges = [{"from": e[0], "to": e[1], "label": e[2] if len(e) > 2 else "", "kind": e[3] if len(e) > 3 else "flow"}
             for e in drawing["edges"]]
    # A gate aims at a flow instead of a box, written "from>to", and stands on it: the flow runs through each of its gates in the
    # entry's order, and what a gate turns away goes back to the box it came from. A missing gate stands there and turns nothing away.
    valves = any(">" in e["to"] and nodes[e["from"]]["kind"] not in ("gate", "miss") for e in edges)
    for name in dict.fromkeys(e["to"] for e in edges if ">" in e["to"]):
        a, b = name.split(">")
        held = [e for e in edges if e["to"] == name and nodes[e["from"]]["kind"] in ("gate", "miss")]
        if held and not valves:
            at = next(i for i, e in enumerate(edges) if e["kind"] == "flow" and (e["from"], e["to"]) == (a, b))
            flow, ways, stop, yes = edges[at], [], a, ""
            for e in held:
                ways.append(dict(flow, **{"from": stop, "to": e["from"], "label": yes, "made": True}))
                stop, yes = e["from"], "Yes" if nodes[e["from"]]["kind"] == "gate" else ""
                if nodes[stop]["kind"] == "miss":
                    nodes[stop]["kind"] = "nogate"
            last = f'Yes, {flow["label"][:1].lower()}{flow["label"][1:]}' if yes else flow["label"]
            ways.append(dict(flow, **{"from": stop, "label": last, "made": True}))
            ways += [{"from": e["from"], "to": a, "label": f'No, {e["label"].lower()}', "kind": "info", "no": True, "made": True}
                     for e in held if nodes[e["from"]]["kind"] == "gate"]
            edges[at:at + 1] = ways
            edges = [e for e in edges if e not in held]
            continue
        # A valve is how a chart from before gates marks a loop on a flow; only priors still hold one.
        nodes[name] = {"id": name, "label": "", "c": (nodes[a]["c"] + nodes[b]["c"]) / 2,
                       "r": (nodes[a]["r"] + nodes[b]["r"]) / 2, "kind": "valve", "links": []}
        at = next(i for i, e in enumerate(edges) if e["kind"] == "flow" and (e["from"], e["to"]) == (a, b))
        flow = edges[at]
        edges[at:at + 1] = [dict(flow, to=name, label="", pipe=True), dict(flow, **{"from": name})]
    return nodes, edges


def stock_name(drawing):
    """The heading of the drawing's stock box."""
    return next((node["label"].partition("\n")[0] for node in parts(drawing)[0].values() if node["kind"] == "stock"), "None")


def links(systems):
    """Every (system, other system, box label, role of the box) the charts hold."""
    found = []
    for s in systems:
        nodes, edges = parts(s["now"])
        boxes, _ = colors.roles(nodes, edges)
        # A link is a chart box's sixth item (a slug or a list of slugs); nothing else records a connection.
        found += [(s["slug"], other, node["label"], colors.paint(boxes[name], s.get("keep", "low")))
                  for name, node in nodes.items() for other in node["links"]]
    return found


def pairs(systems):
    """Every pair of linked systems -> the roles of the boxes that link them, in the legend's order."""
    found = collections.defaultdict(set)
    for a, b, _, role in links(systems):
        if a != b:
            found[frozenset((a, b))].add(role)
    return {pair: [role for role in colors.ROLES if role in held] for pair, held in found.items()}


def tracked():
    return [f for f in register.tracked() if "/drawings/" not in f]


def owned_files(systems):
    """Each system's files in this repo and in its private folder."""
    every = tracked()
    return {s["slug"]: [f for name in s["files"] if name.startswith("intelligence:")
                        for path in [name.partition(":")[2]]
                        for f in every if f == path or path.endswith("/") and f.startswith(path)] for s in systems}


def names_of(files):
    """The names another file would call each file by -> the systems that own it: its own name when no other file
    has it, and its installed path on the Pi."""
    installed = {}
    for line in register.read("error-reporting/constants/routines/installed.tsv").splitlines():
        if line.strip() and not line.startswith("#"):
            source, target = line.split("\t")
            installed[source] = target
    same = collections.Counter(os.path.basename(f) for f in tracked())
    names = collections.defaultdict(set)
    for slug, owned in files.items():
        for f in owned:
            if same[os.path.basename(f)] == 1:
                names[os.path.basename(f)].add(slug)
            if f in installed:
                names[installed[f]].add(slug)
    return {name: owners for name, owners in names.items() if os.path.basename(name) not in QUIET}


def _ran(command, machine):
    """What the command printed on the machine, or None when it could not be run from here.
    machine is () for this computer, or the ssh words that reach the Pi."""
    if os.environ.get("CI"):
        return None
    words = list(machine) + [" ".join(command)] if machine else command
    try:
        return subprocess.run(words, capture_output=True, text=True, errors="replace", timeout=40).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None


def schedule():
    """Sunday's schedule as (cron jobs by name, own systemd timers by unit name); a timer job runs as a
    crontab line does. A half is None when unreadable here: an unread half must never count as nothing."""
    for machine in ((), PI):
        text = _ran(["crontab", "-l"], machine)
        # The crontab that names the wrapper is the Pi's, so another computer's own cron is not read as it.
        if text and "routine-run.py" in text:
            return cron_jobs(text), timer_units(machine)
    return None, None


def cron_jobs(text):
    """Every job on a crontab by name: the id after routine-run.py, or the script where the line skips it."""
    jobs = set()
    for line in text.splitlines():
        if line and line[0] in "0123456789*@":
            job = re.search(r"routine-run\.py (\S+)", line) or re.search(r"/([\w-]+\.(?:py|sh))\b", line)
            jobs.add(job.group(1) if job else line)
    return jobs


def timer_units(machine):
    """Every systemd timer on the machine's schedule that the owner installed, by unit name, or None when the
    timers cannot be read from there."""
    listed = _ran(["systemctl", "list-timers", "--all", "--no-legend"], machine)
    if listed is None:
        return None
    units = sorted({word for line in listed.splitlines() for word in line.split() if word.endswith(".timer")})
    if not units:
        return set()
    shown = _ran(["systemctl", "show", "--no-pager", "-p", "Id", "-p", "FragmentPath"] + units, machine)
    if shown is None:
        return None
    own = set()
    for block in shown.split("\n\n"):
        said = dict(line.partition("=")[::2] for line in block.splitlines() if "=" in line)
        # Owner units live in /etc/systemd/system and the distribution's under /lib, so the unit file's place
        # tells them apart, not a list of names that would have to be kept up to date.
        if "Id" in said and said.get("FragmentPath", "").startswith(OWN_UNITS):
            own.add(said["Id"])
    return own


def pi_machine():
    """How the Pi is reached from here: () on the Pi itself, its ssh words elsewhere, None when it does not answer."""
    for machine in ((), PI):
        text = _ran(["crontab", "-l"], machine)
        if text and "routine-run.py" in text:
            return machine
    return None


def unclaimed(systems):
    """(folders no system holds, whether the Pi could be asked). A folder belongs to a system when an entry's
    `files` names it or something in it, or an installed file lands there. Read are the folders in ~/.claude that
    caps.json calls ours, where Disk Upkeep raises any other name on every machine, and the Pi's home folders."""
    held = {f.removeprefix("pi:") for s in systems for f in s["files"]}
    for line in register.read("error-reporting/constants/routines/installed.tsv").splitlines():
        if line.strip() and not line.startswith("#"):
            held.add(line.split("\t")[1].replace("/home/sunday/", "~/", 1))
    folders = [f'{row["path"]}/{name}' for row in json.loads((HERE.parents[2] / CAPS).read_text())["caps"] for name in row.get("ours", [])]
    machine = pi_machine()
    listed = None if machine is None else _ran(["ls", "-p", "--"] + ["~" if machine else str(pathlib.Path.home())], machine)
    folders += [f"~/{name[:-1]}" for name in (listed or "").splitlines()
                if name.endswith("/") and name[:-1] not in SYSTEM_FOLDERS]
    return sorted({f for f in folders if not any(re.match(re.escape(f) + r"(?![\w.-])", h) for h in held)}), bool(listed)


def pi_missing(paths):
    """(gone, unread): of the paths an entry names on the Pi, the ones that are not there and the ones the Pi
    could not be asked about. The Pi answers for its own files, so a path named as the Pi's while it is kept on
    another computer reads as gone here rather than passing as something nothing could look up."""
    paths = list(dict.fromkeys(paths))
    if not paths:
        return [], []
    machine = pi_machine()
    if machine is None:
        return [], paths
    # The home directory rides along as the first operand: a reply that lists nothing at all is a door that shut
    # between the two commands, not a machine whose every file has gone.
    home = "~" if machine else str(pathlib.Path.home())
    asked = [home] + [p if machine else str(pathlib.Path(p).expanduser()) for p in paths]
    said = _ran(["ls", "-d", "--"] + [p.rstrip("/") for p in asked], machine)
    there = [line.rstrip("/") for line in (said or "").splitlines() if line.strip()]
    if not there:
        return [], paths
    return [p for p in paths if not any(line.endswith(p.rstrip("/").lstrip("~")) for line in there)], []


def unlinked(systems, projects):
    """Every link that is missing or leads nowhere, as one line each."""
    slugs = {s["slug"] for s in systems}
    joined = set(pairs(systems))
    apart = {frozenset((s["slug"], other)) for s in systems for other, _ in s.get("apart", [])}
    found = [f'{a} has a box that points to {b}, which is {"itself" if a == b else "no system"}'
             for a, b, *_ in links(systems) if a == b or b not in slugs]
    found += [f'{s["slug"]} has no project in any category' for s in systems if s.get("project") not in projects]
    found += [f'{s["slug"]} runs on the Pi and no chart links it to {DOOR}' for s in systems if s["slug"] != DOOR
              and any(f.startswith(JOB) for f in s["files"]) and frozenset((s["slug"], DOOR)) not in joined]

    def joins(one, others):
        return any(frozenset((one, other)) in joined | apart for other in others)

    files = owned_files(systems)
    owners = collections.defaultdict(set)
    for slug, owned in files.items():
        for f in owned:
            owners[f].add(slug)
    names = names_of(files)
    for f, mine in owners.items():
        if os.path.basename(f) in QUIET:
            continue
        text = register.read(f)
        for name, theirs in names.items():
            if not mine & theirs and not any(joins(one, theirs) for one in mine) \
                    and re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", text):
                found.append(f'{"/".join(sorted(mine))} names {name} of {"/".join(sorted(theirs))} in {os.path.basename(f)}')
    shared = collections.defaultdict(set)
    for s in systems:
        for name in s["files"]:
            shared[name].add(s["slug"])
    for f, group in list(shared.items()) + list(owners.items()):
        reached, queue = set(), [min(group)]
        while queue:
            one = queue.pop()
            reached.add(one)
            queue += [other for other in group - reached if frozenset((one, other)) in joined | apart]
        found += [f"{slug} shares {f} with {min(group)}" for slug in sorted(group - reached)]
    return sorted(set(found))


def unowned(systems, jobs):
    """(cron jobs on the Pi's schedule that no entry names, named jobs that are not on it)."""
    named = {f[len(JOB):]: s["slug"] for s in systems for f in s["files"] if f.startswith(JOB)}
    return sorted(jobs - set(named)), sorted(f"{named[job]} {JOB}{job}" for job in set(named) - jobs)


def unowned_timers(systems, timers):
    """The timers on the Pi's schedule that no entry names. An entry names one by holding its unit file, the
    service that unit starts, or a drop-in folder for that service, wherever in the repos the file is kept."""
    held = {part for s in systems for f in s["files"] for part in f.partition(":")[2].split("/")}
    return sorted(unit for unit in timers if not held & {unit, unit.removesuffix(".timer") + ".service",
                                                         unit.removesuffix(".timer") + ".service.d"})


def said(label):
    """A box label on one line: its heading, then the sentences under it."""
    heading, _, rest = label.partition("\n")
    return f"{heading}. {' '.join(rest.split())}".strip()


def connections(systems):
    """slug -> {other slug: [(role, what a chart says about the two)]}, in the order of systems."""
    name = {s["slug"]: s["name"] for s in systems}
    out = {slug: collections.defaultdict(list) for slug in name}
    for a, b, label, role in links(systems):
        if b in name and a != b:
            words = role, f"The {name[a]} chart says: \u201c{said(label)}\u201d"
            out[a][b].append(words)
            out[b][a].append(words)
    return {slug: {other: found[other] for other in name if other in found} for slug, found in out.items()}


def connections_html(slug, systems, found):
    name = {s["slug"]: s["name"] for s in systems}
    if not found[slug]:
        return '<p class="none">No connection to another system was found.</p>'
    # The spans are joined outside the f-string: a quoted string nested inside an f-string of the
    # same quote needs Python 3.12, and the Pi this runs on has 3.11.
    return '<ul class="conns">' + "".join(
        f'<li><button type="button" data-open="{other}">{html.escape(name[other])}</button>'
        + "".join('<span class="r-%s">%s</span>' % (role, html.escape(line)) for role, line in words)
        + "</li>"
        for other, words in found[slug].items()) + "</ul>"


def columns(systems, projects):
    """The projects in order, split into two columns of about the same height."""
    groups = [(p, [s for s in systems if s.get("project") == p]) for p in projects]
    groups = [(p, members) for p, members in groups if members]
    tall = [GROUP + ROW * len(members) for _, members in groups]
    split = min(range(1, len(groups) + 1), key=lambda n: abs(sum(tall[:n]) - sum(tall[n:])))
    return groups[:split], groups[split:]


def network(systems, projects):
    """One SVG of every system, grouped by project, with a line for each linked pair."""
    spots, marks, deepest = {}, [], TOP
    for left, groups in zip((True, False), columns(systems, projects)):
        y = TOP
        for project, members in groups:
            x, anchor = (LEFT, "end") if left else (RIGHT, "start")
            marks.append(f'<text x="{x}" y="{y + 20}" text-anchor="{anchor}" class="ngroup">{html.escape(project)}</text>')
            y += GROUP
            for s in members:
                spots[s["slug"]] = (x, y + ROW / 2, left)
                y += ROW
        deepest = max(deepest, y)
    lines = []
    for (a, b), held in sorted((tuple(sorted(pair)), held) for pair, held in pairs(systems).items()):
        if a not in spots or b not in spots:
            continue
        (ax, ay, al), (bx, by, bl) = spots[a], spots[b]
        pull = 100 if al != bl else min(108, 34 + abs(ay - by) * 0.22)
        for i, role in enumerate(held):
            # A pair joined by boxes of two roles gets one strand of each color, side by side.
            side = (i - (len(held) - 1) / 2) * 3
            lines.append(f'<path class="nline r-{role}" data-a="{a}" data-b="{b}" d="M{ax} {ay + side:.1f}C{ax + (pull if al else -pull):.0f} '
                         f'{ay + side:.1f} {bx + (pull if bl else -pull):.0f} {by + side:.1f} {bx} {by + side:.1f}"/>')
    for s in systems:
        if s["slug"] not in spots:
            continue
        x, y, left = spots[s["slug"]]
        wide = int(len(s["name"]) * 6.6) + 26
        edge = x - wide if left else x
        marks.append(f'<g class="node" data-pick="{s["slug"]}" role="button" tabindex="0" aria-pressed="false">'
                     f'<rect x="{edge}" y="{y - BOX / 2:.0f}" width="{wide}" height="{BOX}" rx="13"/>'
                     f'<text x="{edge + wide / 2:.0f}" y="{y + 4:.0f}" text-anchor="middle">{html.escape(s["name"])}</text></g>')
    key, key_h = colors.legend(WIDTH, 24, lambda role: f"var(--{role})", "var(--soft)", list(colors.ROLES))
    tall = int(deepest + 26 + key_h)
    return (f'<svg id="net" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {tall}" role="group" '
            f'aria-label="How the Systems Connect" style="max-width:{WIDTH}px;width:100%;height:auto">'
            f'{"".join(lines)}{"".join(marks)}'
            f'<g transform="translate(0 {int(deepest) + 26})">{key}</g></svg>')


def _bar(share):
    return f'<span class="nbar"><i style="width:{max(share, 0.04) * 100:.0f}%"></i></span>'


def summary_html(systems, projects):
    """The panel beside the network before a system is picked: the totals, what joins the systems, the busiest ones,
    the project pairs with the most links between them, and the systems no chart links."""
    held = pairs(systems)
    name = {s["slug"]: s["name"] for s in systems}
    project = {s["slug"]: s.get("project", "") for s in systems}
    degree = collections.Counter()
    for pair in held:
        for slug in pair:
            degree[slug] += 1
    alone = [s for s in systems if not degree[s["slug"]]]
    tiles = "".join(f'<div class="nstat"><span class="nv">{n}</span><span class="tl">{label}</span></div>'
                    for label, n in (("Systems", len(systems)), ("Links", len(held)), ("Projects", len({project[slug] for slug in name}))))
    roles = collections.Counter(role for kinds in held.values() for role in kinds)
    top = max(roles.values(), default=1)
    kinds = "".join(f'<li class="r-{role}" data-role="{role}"><span class="nk"><i class="dot"></i>{html.escape(colors.ROLES[role][0])}</span>'
                    f'<b>{roles[role]}</b>{_bar(roles[role] / top)}</li>' for role in colors.ROLES if roles[role])
    busy = sorted((s for s in systems if degree[s["slug"]]), key=lambda s: -degree[s["slug"]])[:8]
    most = degree[busy[0]["slug"]] if busy else 1
    hubs = "".join(f'<li><button type="button" data-pick="{s["slug"]}"><span class="nk">{html.escape(s["name"])}</span>'
                   f'<b>{degree[s["slug"]]}</b>{_bar(degree[s["slug"]] / most)}</button></li>' for s in busy)
    order = {p: i for i, p in enumerate(projects)}
    across = collections.Counter()
    for pair in held:
        a, b = sorted((project[slug] for slug in pair), key=lambda p: order.get(p, len(order)))
        if a != b:
            across[(a, b)] += 1
    ranked = across.most_common(6)
    widest = ranked[0][1] if ranked else 1
    spans = "".join(f'<li><span class="nk">{html.escape(a)}<i data-lucide="arrow-left-right" class="ico"></i>{html.escape(b)}</span>'
                    f'<b>{n}</b>{_bar(n / widest)}</li>' for (a, b), n in ranked)
    lonely = "".join(f'<button type="button" class="nchip" data-pick="{s["slug"]}">{html.escape(s["name"])}</button>' for s in alone)
    parts_ = [
        '<h2>Pick a System</h2>',
        '<p class="goal">Every line joins two systems that work together. Its color says what the box that joins them does in its chart. '
        'Pick a system to see which ones it touches and how.</p>',
        f'<div class="nstats">{tiles}</div>',
        f'<section class="nsec"><h3>What Joins Them</h3><ul class="nlist nkinds">{kinds}</ul></section>',
        f'<section class="nsec"><h3>Most Connected</h3><ul class="nlist nhubs">{hubs}</ul></section>',
    ]
    if spans:
        parts_.append(f'<section class="nsec"><h3>Most Links Between Projects</h3><ul class="nlist">{spans}</ul></section>')
    if lonely:
        parts_.append(f'<section class="nsec"><h3>Not Linked to Any System</h3><div class="nchips">{lonely}</div></section>')
    return "".join(parts_)
