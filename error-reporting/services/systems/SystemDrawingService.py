#!/usr/bin/env python3
"""Draws every system in systems.json, builds the Systems Index page and counts what is out of date.

  SystemDrawingService.py build            write drawings/<slug>.svg, drawings/overview.svg and drawings/prior/<slug>-<date>.svg
  SystemDrawingService.py chat <name>      print one stored chart (a slug, overview, or a prior's file name) exactly as its file
                                           holds it, for the chat's diagram tool; exit 1 when the file is not what systems.json gives
  SystemDrawingService.py check            print `systems: N undrawn: N unchecked: N overcap: N unworded: N undefined: N crossed: N unlinked: N
                                           unowned: N unpublished: N stale: N untested: N` on one line; exit 1 unless every count but untested is 0
  SystemDrawingService.py door             the counts a pull request must leave at 0, the ones its own change can break
  SystemDrawingService.py page <out.html>  write the Systems Index page: the list of systems, and a view each for the overview, the network and every system
  SystemDrawingService.py stamp            record that the page as it builds now is the one published
"""
import datetime
import hashlib
import html
import json
import pathlib
import subprocess
import sys

import SystemColorService as colors
import SystemNetworkService as network

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "systems.json"
DRAWINGS = HERE / "drawings"
CHECK_DAYS = 2
PUBLISHED = HERE / "published.txt"
MAX_SYSTEMS, MAX_PRIOR, MAX_APART = 30, 3, 2
# Checks one chart may hold, so a new check replaces the weakest rather than piling up beside it.
MAX_CHECKS = 8
REPO = HERE.parents[2]
# Checkouts of the other repos an entry may name as <repo>:<path>, on the Mac or the Pi.
CHECKOUTS = {"sunday": [pathlib.Path(p).expanduser() for p in ("~/Development/GitHub/AI/sunday", "~/work/sunday")]}
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"

CELL_W, CELL_H, BOX_H, BOX_MAX, PAD, TITLE_H = 300, 122, 54, 216, 24, 46
# What the page cuts off the top of a chart: it heads each chart with the system's name, so the chart does not repeat it.
HEAD = 30


def theme(uid):
    """A stored chart's own colors, the page's on white or on black by the viewer's theme, so it reads the same in a chat as on the page."""
    light, dark, own = colors.css(), colors.css(dark=True), f".chart-{uid}"
    return (f"<style>{own} {{ {light} }} @media (prefers-color-scheme: dark) {{ {own} {{ {dark} }} }} "
            f"[data-mode=light] {own}, [data-theme=light] {own} {{ {light} }} "
            f"[data-mode=dark] {own}, [data-theme=dark] {own} {{ {dark} }}</style>")


def box_size(node):
    lines = node["label"].split("\n")
    width = max(124, min(BOX_MAX, int(max(len(lines[0]) * 7.7, *(len(line) * 6.1 for line in lines))) + 32))
    height = BOX_H if len(lines) <= 2 else BOX_H + 15 * (len(lines) - 2)
    return width, height


def center(node):
    return PAD + node["c"] * CELL_W + CELL_W / 2, TITLE_H + node["r"] * CELL_H + CELL_H / 2


def edge_of_box(node, toward):
    """Point where the line from the node's center toward `toward` leaves its box."""
    cx, cy = center(node)
    width, height = box_size(node)
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    scale = min((width / 2 + 3) / abs(dx) if dx else 1e9, (height / 2 + 3) / abs(dy) if dy else 1e9)
    return cx + dx * scale, cy + dy * scale


def route(edge, nodes):
    """(start, control point, end) of an arrow."""
    a, b = nodes[edge["from"]], nodes[edge["to"]]
    (ax, ay), (bx, by) = center(a), center(b)
    bend = edge["bend"]
    length = max(1.0, ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5)
    middle = (ax + bx) / 2 - (by - ay) / length * bend, (ay + by) / 2 + (bx - ax) / length * bend
    return edge_of_box(a, middle), middle, edge_of_box(b, middle)


def along(curve, t):
    return tuple((1 - t) ** 2 * s + 2 * t * (1 - t) * m + t * t * e for s, m, e in zip(*curve))


def crossings(drawing):
    """Every arrow that runs through a box it does not join, and every arrow label that sits on a box."""
    nodes, edges = network.parts(drawing)
    found = []
    for edge in edges:
        curve = route(edge, nodes)
        (lx, ly), half = along(curve, 0.5), len(edge["label"]) * 2.85 + 6
        for name, node in nodes.items():
            (cx, cy), (w, h) = center(node), box_size(node)
            w, h = w / 2, h / 2
            if name not in (edge["from"], edge["to"]) and any(
                    abs(x - cx) < w and abs(y - cy) < h for x, y in (along(curve, i / 60) for i in range(61))):
                found.append(f'arrow {edge["from"]} to {edge["to"]} runs through {name}')
            if edge["label"] and abs(lx - cx) < w + half and abs(ly - cy) < h + 8:
                found.append(f'label "{edge["label"]}" sits on {name}')
    return found


def draw(drawing, inline=False):
    """One SVG for one drawing: black and white, with a hue only where SystemColorService.py gives it a meaning.
    It is colored from CSS variables: a stored chart carries its own, and inline=True takes the page's and leaves its title to the page."""
    uid = drawing["slug"].replace("/", "-")
    nodes, edges = network.parts(drawing)
    boxes, arrows = colors.roles(nodes, edges)
    onink, text, soft, film, label = (f"var(--{k})" for k in ("onink", "text", "soft", "film", "label"))
    hues = {role: f"var(--{role})" for role in colors.ROLES}
    ink = hues["stock"]
    width = int(PAD * 2 + (max(n["c"] for n in nodes.values()) + 1) * CELL_W)
    floor = int(TITLE_H + (max(n["r"] for n in nodes.values()) + 1) * CELL_H)
    key, key_h = colors.legend(width, PAD, hues.get, soft, list(colors.ROLES) + ["link"], network.stock_name(drawing))
    height = floor + key_h + 10
    font = "font-family:'SF Pro Text',system-ui,-apple-system,'Segoe UI',sans-serif"
    own = "" if inline else f' class="chart-{uid}"'
    out = [f'<svg xmlns="http://www.w3.org/2000/svg"{own} viewBox="0 {HEAD * inline} {width} {height - HEAD * inline}" role="img" '
           f'aria-label="{html.escape(drawing["title"])}" style="{font};max-width:{width}px;width:100%;height:auto">']
    if not inline:
        out.append(theme(uid))
    out.append("<defs>" + "".join(
        f'<marker id="{uid}-{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" style="fill:{fill}"/></marker>'
        for name, fill in hues.items()) + "</defs>")
    if not inline:
        out.append(f'<rect width="{width}" height="{height}" style="fill:{label}"/>')
    if not inline:
        out.append(f'<text x="{PAD}" y="27" style="fill:{text};font-size:15px;font-weight:700;letter-spacing:-.01em">'
                   f'{html.escape(drawing["title"])}</text>')

    def line_style(kind, hue):
        if kind == "miss":
            return f"fill:none;stroke:{hue};stroke-width:1.3;stroke-dasharray:4 4"
        return f"fill:none;stroke:{hue};stroke-width:{2.4 if kind == 'flow' else 1.3}"

    def dot(x, y, solid, hue):
        if solid:
            return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" style="fill:{hue}"/>'
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" style="fill:none;stroke:{hue};stroke-width:1.3"/>'

    def corner(x, y, stroke):
        return (f'<path d="M{x:.1f} {y + 7:.1f}L{x + 7:.1f} {y:.1f}M{x + 1.6:.1f} {y:.1f}L{x + 7:.1f} {y:.1f}L{x + 7:.1f} {y + 5.4:.1f}" '
                f'style="fill:none;stroke:{stroke};stroke-width:1.2"/>')

    labels = []
    for edge, role in zip(edges, arrows):
        kind = edge["kind"]
        (sx, sy), (mx, my), (ex, ey) = route(edge, nodes)
        path = f"M{sx:.1f} {sy:.1f}Q{mx:.1f} {my:.1f} {ex:.1f} {ey:.1f}" if edge["bend"] else f"M{sx:.1f} {sy:.1f}L{ex:.1f} {ey:.1f}"
        out.append(f'<path d="{path}" style="{line_style(kind, hues[role])}" marker-end="url(#{uid}-{role})"/>')
        if edge["label"]:
            lx, ly = along(((sx, sy), (mx, my), (ex, ey)), 0.5)
            labels.append((lx, ly, edge["label"], text))

    for node in nodes.values():
        cx, cy = center(node)
        w, h = box_size(node)
        kind = node["kind"]
        hue, first, second = hues[boxes[node["id"]]], text, soft
        look = f"fill:{hue};fill-opacity:.16;stroke:{hue};stroke-width:1.6"
        if kind == "stock":
            look, first, second = f"fill:{hue};stroke:{hue};stroke-width:1", onink, onink
        elif kind == "miss":
            look = f"fill:none;stroke:{hue};stroke-width:1.4;stroke-dasharray:4 4"
        elif boxes[node["id"]] == "help":
            look = f"fill:{film};stroke:{hue};stroke-width:1.2"
        if node["links"] and inline:
            # A box for one system opens it; a box for several shows this system's own connections.
            go = node["links"][0] if len(node["links"]) == 1 else drawing["slug"]
            out.append(f'<g class="go" data-{"open" if len(node["links"]) == 1 else "pick"}="{go}" role="link" tabindex="0">')
        out.append(f'<rect x="{cx - w / 2:.1f}" y="{cy - h / 2:.1f}" width="{w}" height="{h}" rx="16" '
                   f'style="{look}"/>')
        if kind in ("check", "miss"):
            out.append(dot(cx - w / 2 + 10, cy - h / 2 + 10, kind == "check", hue))
        if node["links"]:
            out.append(corner(cx + w / 2 - 16, cy - h / 2 + 7, first))
        lines = node["label"].split("\n")
        top = cy - (len(lines) - 1) * 7.5 + 4
        for i, line in enumerate(lines):
            style = f"fill:{first};font-size:12px;font-weight:600" if i == 0 else f"fill:{second};font-size:11px"
            if i and kind == "stock":
                style += ";opacity:.72"
            out.append(f'<text x="{cx:.1f}" y="{top + i * 15:.1f}" text-anchor="middle" style="{style}">{html.escape(line)}</text>')
        if node["links"] and inline:
            out.append("</g>")

    for lx, ly, words, fill in labels:
        w = len(words) * 5.7 + 12
        out.append(f'<rect x="{lx - w / 2:.1f}" y="{ly - 9:.1f}" width="{w:.1f}" height="17" rx="8.5" style="fill:{label}"/>')
        out.append(f'<text x="{lx:.1f}" y="{ly + 3.5:.1f}" text-anchor="middle" style="fill:{fill};font-size:10.5px">{html.escape(words)}</text>')

    out.append(f'<g transform="translate(0 {floor + 18})">{key}</g>')
    out.append("</svg>")
    return "\n".join(out)


def load():
    return json.loads(DATA.read_text())["systems"]


def projects():
    return json.loads(DATA.read_text())["projects"]


def drawings_of(system):
    """(file path relative to drawings/, drawing) for the current drawing and each prior one."""
    now = dict(system["now"], slug=system["slug"], title=system["name"])
    yield f'{system["slug"]}.svg', now
    seen = {}
    for prior in system.get("prior", []):
        # Two priors from the same day get -2, -3 on the older ones, so neither overwrites the other.
        seen[prior["until"]] = seen.get(prior["until"], 0) + 1
        name = f'{system["slug"]}-{prior["until"]}' + (f'-{seen[prior["until"]]}' if seen[prior["until"]] > 1 else "")
        yield (f'prior/{name}.svg', dict(prior, slug=name, title=f'{system["name"]}, As It Was Until {prior["until"]}'))


def overview_drawing():
    return dict(json.loads(DATA.read_text())["overview"], slug="overview", title=json.loads(DATA.read_text())["overview"]["name"])


def stored():
    """Every stored chart as (file path relative to drawings/, drawing): each system's, its priors, and the overview."""
    for system in load():
        yield from drawings_of(system)
    yield "overview.svg", overview_drawing()


def out_of_date(name, drawing):
    target = DRAWINGS / name
    return not target.exists() or target.read_text() != draw(drawing) + "\n"


def chart(name):
    """One stored chart exactly as its file holds it, once the file is what systems.json gives. Only this goes in the chat."""
    found = dict(stored())
    path = next((p for p in (f"{name}.svg", f"prior/{name}.svg") if p in found), None)
    if path is None:
        sys.exit(f"No stored chart is named {name}. A name is a slug in systems.json, overview, or a file name in drawings/prior.")
    if out_of_date(path, found[path]):
        sys.exit(f"drawings/{path} is not the chart systems.json gives. Run build first.")
    return (DRAWINGS / path).read_text().strip()


def build():
    wanted = set()
    for name, drawing in stored():
        target = DRAWINGS / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(draw(drawing) + "\n")
        wanted.add(target)
    for stale in set(DRAWINGS.rglob("*.svg")) - wanted:
        stale.unlink()
    print(f"drawings: {len(wanted)}")


SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "off", "on", "or", "the", "to", "with"}


def title_cased(words):
    parts = words.split()
    return all(not part[0].isalpha() or part[0].isupper() or (index and part in SMALL_WORDS)
               for index, part in enumerate(parts))


# An arrow says what the box it leaves does, in the present tense: "Counts", "Files a ticket", "Is read".
# The arrow of a missing loop says what does not happen: "Not counted", "No ticket", "Never pruned".
MISSING_WORDS = ("Not", "No", "Never")


def arrow_fault(label, kind):
    """Why an arrow label breaks the one grammar every chart uses, or None."""
    if not label:
        return "has no label"
    if not label[0].isupper() or any(mark in label for mark in ".?:;!"):
        return "is not a phrase that starts with a capital and has no stop, colon or question mark"
    first = label.split()[0]
    if kind == "miss":
        return None if first in MISSING_WORDS else 'does not say what does not happen, starting "Not", "No" or "Never"'
    if first in MISSING_WORDS or not (first.endswith("s") or first == "Are"):
        return "does not say what the box it leaves does, starting with a verb such as Counts or Is"
    return None


def wording_faults(system):
    """Every name, goal, box and arrow that breaks the wording rules in SYSTEMS.md, one line each."""
    slug, found = system["slug"], []
    if not title_cased(system["name"]):
        found.append(f'{slug} name "{system["name"]}" is not in Title Case')
    if not system.get("goal", "").endswith("."):
        found.append(f"{slug} goal does not end with a period")
    for which, drawing in [("now", system["now"])] + [(p["until"], p) for p in system.get("prior", [])]:
        nodes, edges = network.parts(drawing)
        for node in nodes.values():
            heading, _, rest = node["label"].partition("\n")
            if not title_cased(heading):
                found.append(f'{slug} {which} box "{heading}" is not in Title Case')
            if rest and not rest.endswith("."):
                found.append(f'{slug} {which} box "{heading}" does not end its sentence with a period')
        # A prior is the record of how a chart was; it meets the arrow grammar once it is copied from a `now` that does.
        for edge in edges if which == "now" else []:
            fault = arrow_fault(edge["label"], edge["kind"])
            if fault:
                found.append(f'{slug} {which} arrow "{edge["label"]}" from {edge["from"]} to {edge["to"]} {fault}')
    return found


def undefined(system):
    """What keeps a reader from knowing what the system keeps track of, as one line each."""
    nodes, edges = network.parts(system["now"])
    stocks = {name for name, node in nodes.items() if node["kind"] == "stock"}
    found = [f'{system["slug"]} has no sentence that defines its stock'] * (not system.get("stock", "").endswith("."))
    found += [f'{system["slug"]} has {len(stocks)} stocks, not one'] * (len(stocks) != 1)
    for end, words in (("to", "adds to"), ("from", "takes from")):
        if not any(e["kind"] == "flow" and e[end] in stocks for e in edges):
            found.append(f'{system["slug"]} has nothing that {words} its stock')
    return found


def stale_paths(systems):
    """(stale, untested): entries' `files` paths that are gone, and the ones this machine can't test.
    A path is never passed untested: what can't be looked up here, or is RUN_MADE, counts as untested."""
    def tracked(root, ref):
        if root not in listed:
            out = subprocess.run(["git", "-C", str(root)] + (["ls-files"] if root == REPO else
                                 ["ls-tree", "-r", "--name-only", ref]), capture_output=True, text=True)
            listed[root] = set(out.stdout.split()) if out.returncode == 0 else None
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


def counts(at_door=False):
    """Every count as name -> its lines. At the door (a pull request) only the ones a change itself can break."""
    systems = load()
    overview = dict(json.loads(DATA.read_text())["overview"], slug="overview", goal=".")
    overview["now"] = overview
    found = {"undrawn": [f"drawings/{name} is missing or is not the chart systems.json gives" for name, drawing in stored()
                         if out_of_date(name, drawing)],
             "overcap": [s["slug"] for s in systems if len(s.get("prior", [])) > MAX_PRIOR or len(s.get("apart", [])) > MAX_APART
                         or sum(1 for node in s["now"]["nodes"] if len(node) > 4 and node[4] == "check") > MAX_CHECKS]
             + ["systems.json"] * (len(systems) > MAX_SYSTEMS),
             "unworded": [line for s in systems + [overview] for line in wording_faults(s)],
             "undefined": [line for s in systems + [overview] for line in undefined(s)],
             "crossed": [f'{s["slug"]} {line}' for s in systems + [overview] for line in crossings(s["now"])],
             "unlinked": network.unlinked(systems, projects())}
    if at_door:
        return found
    today = datetime.date.today()
    found["unchecked"] = [s["slug"] for s in systems
                          if (today - datetime.date.fromisoformat(s["checked"])).days > CHECK_DAYS]
    found["unpublished"] = [] if PUBLISHED.exists() and PUBLISHED.read_text().strip() == page_hash() else ["the page"]
    found["stale"], found["untested"] = stale_paths(systems)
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
    shown = [name for name in ("undrawn", "unchecked", "overcap", "unworded", "undefined", "crossed", "unlinked", "unowned", "unpublished",
                               "stale", "untested") if name in found]
    print(" ".join([f"systems: {len(load())}"] + [f"{name}: {len(found[name])}" for name in shown]))
    bad = [(name, line) for name in shown if name not in ("unpublished", "untested") for line in found[name]]
    for name, line in bad:
        print(f"{name} {line}")
    return 1 if bad or found.get("unpublished") else 0


def goal_html(system):
    return f'<p class="goal"><b>Goal</b>{html.escape(system["goal"])}</p>'


def stock_html(system, drawing):
    return f'<p class="goal"><b>The Stock: {html.escape(network.stock_name(drawing))}</b>{html.escape(system["stock"])}</p>'


def lacks(system):
    """How many loops the system's chart says it lacks."""
    return sum(node["kind"] == "miss" for node in network.parts(system["now"])[0].values())


def listed(system):
    """The system's line in the list, with a dot when its chart has a missing loop."""
    words = html.escape(f'{system["name"]} {system["slug"]} {system["project"]} {system["stock"]} {system["goal"]}'.lower(), quote=True)
    dot = '<i class="dot r-miss"><span class="sr">A loop is missing.</span></i>' if lacks(system) else ""
    return f'<a class="item" href="#{system["slug"]}" data-open="{system["slug"]}" data-k="{words}"><span>{html.escape(system["name"])}</span>{dot}</a>'


def page_html():
    """The Systems Index page: the list of systems by project, and one view each for the overview, the network and every system."""
    systems = load()
    found = network.connections(systems)
    overview = json.loads(DATA.read_text())["overview"]
    groups = [(p, [s for s in systems if s.get("project") == p]) for p in projects()]
    groups = "".join(f'<div class="grp"><div class="proj">{html.escape(p)}</div>{"".join(map(listed, members))}</div>'
                     for p, members in groups if members)
    views = []
    for system in systems:
        slug, joined = system["slug"], len(found[system["slug"]])
        heading = f'It Connects to {joined} System{"" if joined == 1 else "s"}'
        views.append(
            f'<section class="view" id="view-{slug}" data-view="{slug}"><p class="kind">{html.escape(system["project"])}</p>'
            f'<h1 tabindex="-1">{html.escape(system["name"])}</h1>'
            f'<div class="facts">{goal_html(system)}{stock_html(system, system["now"])}</div>'
            f'<div class="plate">{draw(dict(system["now"], slug=slug, title=system["name"]), inline=True)}</div>'
            f'<div class="joins"><div class="jhead"><h2>{heading}</h2>'
            f'<button type="button" class="map" data-pick="{slug}">Show It in the Network</button></div>'
            f'{network.connections_html(slug, systems, found)}</div></section>')
    template = (HERE / "SystemsPage.html").read_text()
    return (template.replace("<!--LIST-->", groups).replace("<!--VIEWS-->", "\n".join(views)).replace("<!--COUNT-->", str(len(systems)))
            .replace("<!--NETWORK-->", network.network(systems, projects()))
            .replace("/*LIGHT*/", colors.css()).replace("/*DARK*/", colors.css(dark=True)).replace("/*ROLES*/", colors.css_classes())
            .replace("<!--LINKS-->", str(len(network.pairs(systems))))
            .replace("<!--STOCK-->", stock_html(overview, overview))
            .replace("<!--OVERVIEW-->", draw(dict(overview, slug="overview", title=overview["name"]), inline=True)))


def page_hash():
    return hashlib.sha256(page_html().encode()).hexdigest()


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "build":
        build()
    elif command == "check":
        sys.exit(check())
    elif command == "door":
        sys.exit(check(at_door=True))
    elif command == "chat" and len(sys.argv) == 3:
        print(chart(sys.argv[2]))
    elif command == "page" and len(sys.argv) == 3:
        pathlib.Path(sys.argv[2]).write_text(page_html())
        print(f"page: {sys.argv[2]}")
    elif command == "stamp":
        PUBLISHED.write_text(page_hash() + "\n")
        print(f"published: {page_hash()[:12]}")
    else:
        sys.exit(__doc__)
