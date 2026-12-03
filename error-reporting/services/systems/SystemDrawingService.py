#!/usr/bin/env python3
"""Draws every system in systems.json, builds the Systems Index page and counts what is out of date.

  SystemDrawingService.py build            write drawings/<slug>.svg and drawings/prior/<slug>-<date>.svg
  SystemDrawingService.py check            print `systems: N undrawn: N unchecked: N overcap: N unworded: N crossed: N unpublished: N stale: N untested: N`;
                                           exit 1 unless every count but untested is 0
  SystemDrawingService.py page <out.html>  write the Systems Index page: every system's chart with its goal under it
  SystemDrawingService.py stamp            record that the page as it builds now is the one published
"""
import datetime
import hashlib
import html
import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "systems.json"
DRAWINGS = HERE / "drawings"
CHECK_DAYS = 2
PUBLISHED = HERE / "published.txt"
MAX_SYSTEMS, MAX_PRIOR = 24, 3
REPO = HERE.parents[2]
# Checkouts of the other repos an entry may name as <repo>:<path>, on the Mac or the Pi.
CHECKOUTS = {"sunday": [pathlib.Path(p).expanduser() for p in ("~/Development/GitHub/AI/sunday", "~/work/sunday")]}
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"

CELL_W, CELL_H, BOX_H, BOX_MAX, PAD, TITLE_H, LEGEND_H = 300, 122, 54, 216, 24, 46, 34
LIGHT = {"label": "#ffffff", "ink": "#000000", "onink": "#ffffff", "text": "#0b0b0c", "soft": "#707070",
         "hair": "#d4d4d4", "film": "#f7f7f7"}


def color(name, inline):
    return f"var(--{name})" if inline else LIGHT[name]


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


def parts(drawing):
    """The drawing's boxes by id, and its arrows."""
    nodes = {n[0]: {"id": n[0], "label": n[1], "c": n[2], "r": n[3], "kind": n[4] if len(n) > 4 else "part"}
             for n in drawing["nodes"]}
    edges = [{"from": e[0], "to": e[1], "label": e[2] if len(e) > 2 else "", "kind": e[3] if len(e) > 3 else "flow",
              "bend": e[4] if len(e) > 4 else 0} for e in drawing["edges"]]
    return nodes, edges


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
    nodes, edges = parts(drawing)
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
    """One SVG for one drawing, in Sunday's look: one ink, no hue. inline=True colors it from the page's CSS variables."""
    uid = drawing["slug"].replace("/", "-")
    nodes, edges = parts(drawing)
    width = int(PAD * 2 + (max(n["c"] for n in nodes.values()) + 1) * CELL_W)
    height = int(TITLE_H + (max(n["r"] for n in nodes.values()) + 1) * CELL_H + LEGEND_H)
    ink, onink, text, soft, hair, film, label = (color(k, inline) for k in ("ink", "onink", "text", "soft", "hair", "film", "label"))
    font = "font-family:'SF Pro Text',system-ui,-apple-system,'Segoe UI',sans-serif"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="{html.escape(drawing["title"])}" style="{font};max-width:{width}px;width:100%;height:auto">']
    out.append("<defs>" + "".join(
        f'<marker id="{uid}-{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" style="fill:{fill}"/></marker>'
        for name, fill in (("flow", ink), ("info", ink), ("miss", soft))) + "</defs>")
    if not inline:
        out.append(f'<rect width="{width}" height="{height}" style="fill:{label}"/>')
    out.append(f'<text x="{PAD}" y="27" style="fill:{text};font-size:15px;font-weight:700;letter-spacing:-.01em">'
               f'{html.escape(drawing["title"])}</text>')

    def line_style(kind):
        if kind == "flow":
            return f"fill:none;stroke:{ink};stroke-width:2.4"
        if kind == "info":
            return f"fill:none;stroke:{ink};stroke-width:1"
        return f"fill:none;stroke:{soft};stroke-width:1.1;stroke-dasharray:4 4"

    def dot(x, y, solid):
        if solid:
            return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" style="fill:{ink}"/>'
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" style="fill:none;stroke:{soft};stroke-width:1.3"/>'

    labels = []
    for edge in edges:
        kind = edge["kind"]
        (sx, sy), (mx, my), (ex, ey) = route(edge, nodes)
        path = f"M{sx:.1f} {sy:.1f}Q{mx:.1f} {my:.1f} {ex:.1f} {ey:.1f}" if edge["bend"] else f"M{sx:.1f} {sy:.1f}L{ex:.1f} {ey:.1f}"
        out.append(f'<path d="{path}" style="{line_style(kind)}" marker-end="url(#{uid}-{kind})"/>')
        if edge["label"]:
            lx, ly = along(((sx, sy), (mx, my), (ex, ey)), 0.5)
            labels.append((lx, ly, edge["label"], text if kind == "info" else soft))

    for node in nodes.values():
        cx, cy = center(node)
        w, h = box_size(node)
        kind = node["kind"]
        fill, stroke, sw, dash, first, second = film, hair, 1, "", text, soft
        if kind == "stock":
            fill, stroke, first, second = ink, ink, onink, onink
        elif kind == "check":
            stroke, sw = ink, 1.3
        elif kind == "miss":
            fill, stroke, dash = "none", soft, ";stroke-dasharray:4 4"
        out.append(f'<rect x="{cx - w / 2:.1f}" y="{cy - h / 2:.1f}" width="{w}" height="{h}" rx="16" '
                   f'style="fill:{fill};stroke:{stroke};stroke-width:{sw}{dash}"/>')
        if kind in ("check", "miss"):
            out.append(dot(cx - w / 2 + 10, cy - h / 2 + 10, kind == "check"))
        lines = node["label"].split("\n")
        top = cy - (len(lines) - 1) * 7.5 + 4
        for i, line in enumerate(lines):
            style = f"fill:{first};font-size:12px;font-weight:600" if i == 0 else f"fill:{second};font-size:11px"
            if i and kind == "stock":
                style += ";opacity:.72"
            out.append(f'<text x="{cx:.1f}" y="{top + i * 15:.1f}" text-anchor="middle" style="{style}">{html.escape(line)}</text>')

    for lx, ly, words, fill in labels:
        w = len(words) * 5.7 + 12
        out.append(f'<rect x="{lx - w / 2:.1f}" y="{ly - 9:.1f}" width="{w:.1f}" height="17" rx="8.5" style="fill:{label}"/>')
        out.append(f'<text x="{lx:.1f}" y="{ly + 3.5:.1f}" text-anchor="middle" style="fill:{fill};font-size:10.5px">{html.escape(words)}</text>')

    y, x = height - 13, PAD
    out.append(f'<rect x="{x}" y="{y - 10}" width="18" height="12" rx="6" style="fill:{ink}"/>')
    out.append(f'<text x="{x + 25}" y="{y}" style="fill:{soft};font-size:10.5px">The Stock</text>')
    x += 92
    for kind, words in (("flow", "A Flow of the Stock"), ("info", "Feedback")):
        out.append(f'<path d="M{x} {y - 4}L{x + 22} {y - 4}" style="{line_style(kind)}" marker-end="url(#{uid}-{kind})"/>')
        out.append(f'<text x="{x + 29}" y="{y}" style="fill:{soft};font-size:10.5px">{words}</text>')
        x += 46 + len(words) * 6
    out.append(dot(x + 4, y - 4, True) + f'<text x="{x + 14}" y="{y}" style="fill:{soft};font-size:10.5px">A Check</text>')
    x += 72
    out.append(dot(x + 4, y - 4, False) + f'<text x="{x + 14}" y="{y}" style="fill:{soft};font-size:10.5px">A Missing Loop</text>')
    out.append("</svg>")
    return "\n".join(out)


def load():
    return json.loads(DATA.read_text())["systems"]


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


def build():
    wanted = set()
    for system in load():
        for name, drawing in drawings_of(system):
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


def badly_worded(system):
    if not title_cased(system["name"]) or not system.get("goal", "").endswith("."):
        return True
    for drawing in [system["now"]] + system.get("prior", []):
        for node in drawing["nodes"]:
            heading, _, rest = node[1].partition("\n")
            if not title_cased(heading) or (rest and not rest.endswith(".")):
                return True
        for edge in drawing["edges"]:
            if len(edge) > 2 and edge[2] and not edge[2][0].isupper():
                return True
    return False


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


def check():
    systems = load()
    today = datetime.date.today()
    undrawn = [s["slug"] for s in systems if not (DRAWINGS / f'{s["slug"]}.svg').exists()]
    unchecked = [s["slug"] for s in systems
                 if (today - datetime.date.fromisoformat(s["checked"])).days > CHECK_DAYS]
    overcap = [s["slug"] for s in systems
               if len(s.get("prior", [])) > MAX_PRIOR]
    if len(systems) > MAX_SYSTEMS:
        overcap.append("systems.json")
    overview = json.loads(DATA.read_text())["overview"]
    unworded = [s["slug"] for s in systems + [dict(overview, slug="overview", goal=".", now=overview)] if badly_worded(s)]
    crossed = [f'{s["slug"]} {line}' for s in systems + [dict(overview, slug="overview", now=overview)] for line in crossings(s["now"])]
    unpublished = 0 if PUBLISHED.exists() and PUBLISHED.read_text().strip() == page_hash() else 1
    stale, untested = stale_paths(systems)
    print(f"systems: {len(systems)} undrawn: {len(undrawn)} unchecked: {len(unchecked)} overcap: {len(overcap)} "
          f"unworded: {len(unworded)} crossed: {len(crossed)} unpublished: {unpublished} stale: {len(stale)} untested: {len(untested)}")
    for label, slugs in (("undrawn", undrawn), ("unchecked", unchecked), ("overcap", overcap), ("unworded", unworded), ("crossed", crossed),
                         ("stale", stale)):
        for slug in slugs:
            print(f"{label} {slug}")
    return 1 if undrawn or unchecked or overcap or unworded or crossed or unpublished or stale else 0


def page_html():
    """The Systems Index page: one closed row for each system, holding its chart with its goal under it."""
    systems = load()
    template = (HERE / "SystemsPage.html").read_text()
    chevron = ('<svg class="chev" viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" '
               'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    rows = []
    overview = json.loads(DATA.read_text())["overview"]
    for system in systems:
        slug = system["slug"]
        words = html.escape(f'{system["name"]} {slug} {system["goal"]}'.lower(), quote=True)
        rows.append(
            f'<details class="grp" id="{slug}" data-k="{words}"><summary>{chevron}<span class="gname">{html.escape(system["name"])}</span>'
            f'</summary><div class="body"><div class="plate">{draw(dict(system["now"], slug=slug, title=system["name"]), inline=True)}</div>'
            f'<p class="goal"><b>Goal.</b> {html.escape(system["goal"])}</p></div></details>')
    return (template.replace("<!--SECTIONS-->", "\n".join(rows)).replace("<!--COUNT-->", str(len(systems)))
            .replace("<!--OVERVIEW-->", draw(dict(overview, slug="overview", title=overview["name"]), inline=True)))


def page_hash():
    return hashlib.sha256(page_html().encode()).hexdigest()


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "build":
        build()
    elif command == "check":
        sys.exit(check())
    elif command == "page" and len(sys.argv) == 3:
        pathlib.Path(sys.argv[2]).write_text(page_html())
        print(f"page: {sys.argv[2]}")
    elif command == "stamp":
        PUBLISHED.write_text(page_hash() + "\n")
        print(f"published: {page_hash()[:12]}")
    else:
        sys.exit(__doc__)
