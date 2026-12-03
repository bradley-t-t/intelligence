#!/usr/bin/env python3
"""Draws every system in systems.json and counts the ones whose drawing is missing or unchecked.

  SystemDrawingService.py build            write drawings/<slug>.svg and drawings/prior/<slug>-<date>.svg
  SystemDrawingService.py check            print `systems: N undrawn: N unchecked: N overcap: N`; exit 1 unless all three are 0
  SystemDrawingService.py page <out.html>  write one page holding every system's facts and drawings
"""
import datetime
import html
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "systems.json"
DRAWINGS = HERE / "drawings"
CHECK_DAYS = 30
MAX_SYSTEMS, MAX_PRIOR, MAX_CHANGES = 24, 3, 8

CELL_W, CELL_H, BOX_H, PAD, TITLE_H, LEGEND_H = 252, 122, 54, 24, 46, 34
LIGHT = {"label": "#ffffff", "ink": "#000000", "onink": "#ffffff", "text": "#0b0b0c", "soft": "#707070",
         "hair": "#d4d4d4", "film": "#f7f7f7"}


def color(name, inline):
    return f"var(--{name})" if inline else LIGHT[name]


def box_size(node):
    lines = node["label"].split("\n")
    width = max(124, min(CELL_W - 36, int(max(len(lines[0]) * 7.7, *(len(line) * 6.1 for line in lines))) + 32))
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


def draw(drawing, inline=False):
    """One SVG for one drawing, in Sunday's look: one ink, no hue. inline=True colors it from the page's CSS variables."""
    uid = drawing["slug"].replace("/", "-")
    nodes = {n[0]: {"id": n[0], "label": n[1], "c": n[2], "r": n[3], "kind": n[4] if len(n) > 4 else "part"}
             for n in drawing["nodes"]}
    edges = [{"from": e[0], "to": e[1], "label": e[2] if len(e) > 2 else "", "kind": e[3] if len(e) > 3 else "flow",
              "bend": e[4] if len(e) > 4 else 0} for e in drawing["edges"]]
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
        a, b = nodes[edge["from"]], nodes[edge["to"]]
        (ax, ay), (bx, by) = center(a), center(b)
        bend = edge["bend"]
        length = max(1.0, ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5)
        mx, my = (ax + bx) / 2 - (by - ay) / length * bend, (ay + by) / 2 + (bx - ax) / length * bend
        sx, sy = edge_of_box(a, (mx, my))
        ex, ey = edge_of_box(b, (mx, my))
        path = f"M{sx:.1f} {sy:.1f}Q{mx:.1f} {my:.1f} {ex:.1f} {ey:.1f}" if bend else f"M{sx:.1f} {sy:.1f}L{ex:.1f} {ey:.1f}"
        out.append(f'<path d="{path}" style="{line_style(kind)}" marker-end="url(#{uid}-{kind})"/>')
        if edge["label"]:
            lx = 0.25 * sx + 0.5 * mx + 0.25 * ex
            ly = 0.25 * sy + 0.5 * my + 0.25 * ey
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
    for prior in system.get("prior", []):
        yield (f'prior/{system["slug"]}-{prior["until"]}.svg',
               dict(prior, slug=f'{system["slug"]}-{prior["until"]}', title=f'{system["name"]}, As It Was Until {prior["until"]}'))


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
    if not title_cased(system["name"]):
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


def check():
    systems = load()
    today = datetime.date.today()
    undrawn = [s["slug"] for s in systems if not (DRAWINGS / f'{s["slug"]}.svg').exists()]
    unchecked = [s["slug"] for s in systems
                 if (today - datetime.date.fromisoformat(s["checked"])).days > CHECK_DAYS]
    overcap = [s["slug"] for s in systems
               if len(s.get("prior", [])) > MAX_PRIOR or len(s["changes"]) > MAX_CHANGES]
    if len(systems) > MAX_SYSTEMS:
        overcap.append("systems.json")
    unworded = [s["slug"] for s in systems if badly_worded(s)]
    print(f"systems: {len(systems)} undrawn: {len(undrawn)} unchecked: {len(unchecked)} overcap: {len(overcap)} "
          f"unworded: {len(unworded)}")
    for label, slugs in (("undrawn", undrawn), ("unchecked", unchecked), ("overcap", overcap), ("unworded", unworded)):
        for slug in slugs:
            print(f"{label} {slug}")
    return 1 if undrawn or unchecked or overcap or unworded else 0


def bullet_list(items):
    return "<ul>" + "".join(f"<li>{html.escape(item)}</li>" for item in items) + "</ul>"


CHEVRON = ('<svg class="chev" viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" '
           'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>')


def folded(name, count, inner, kind=""):
    """One closed row inside a system: its name, how many things it holds, and the content shown when it is opened."""
    return (f'<details class="sub"><summary>{CHEVRON}<span class="gname">{name}</span><span class="gcount">{count}</span></summary>'
            f'<div class="inner {kind}">{inner}</div></details>')


def page(out_path):
    systems = load()
    template = (HERE / "SystemsPage.html").read_text()
    sections = []
    for system in systems:
        slug = system["slug"]
        now = dict(system["now"], slug=slug, title=system["name"])
        priors = system.get("prior", [])
        earlier = ""
        for prior in priors:
            drawing = dict(prior, slug=f'{slug}-{prior["until"]}', title=f'{system["name"]}, As It Was Until {prior["until"]}')
            earlier += (f'<figure><div class="plate">{draw(drawing, inline=True)}</div>'
                        f'<figcaption><b>Until {html.escape(prior["until"])}.</b> {html.escape(prior["why"])}</figcaption></figure>')
        changes = "".join(f'<tr><td class="date">{html.escape(c["date"])}</td><td>{html.escape(c["caught"])}</td>'
                          f'<td>{html.escape(c["changed"])}</td><td class="ref">{html.escape(c.get("ref", ""))}</td></tr>'
                          for c in system["changes"])
        table = ('<div class="scroll"><table><thead><tr><th>Date</th><th>What Caught It</th><th>What Changed</th><th>Where</th></tr></thead>'
                 f'<tbody>{changes}</tbody></table></div>')
        meta = f'{len(system["loops"])} {"Loop" if len(system["loops"]) == 1 else "Loops"} · {len(system["missing"])} Missing'
        if priors:
            meta += f' · Redrawn {html.escape(priors[-1]["until"])}'
        words = html.escape(f'{system["name"]} {slug} {system["what"]} {system["stock"]}'.lower(), quote=True)
        sections.append(
            f'<details class="grp" id="{slug}" data-k="{words}"><summary>{CHEVRON}<span class="gname">{html.escape(system["name"])}</span>'
            f'<span class="gmeta">{meta}</span><span class="gcount">{len(system["changes"])}</span></summary><div class="body">'
            f'<p class="lede">{html.escape(system["what"])}</p>'
            f'<figure><div class="plate">{draw(now, inline=True)}</div>'
            f'<figcaption><b>As it is now.</b> {html.escape(system["caption"])}</figcaption></figure>'
            f'<dl class="facts"><div><dt>Stock</dt><dd>{html.escape(system["stock"])}</dd></div>'
            f'<div><dt>Count That Says Done</dt><dd>{html.escape(system["count"])}</dd></div>'
            f'<div><dt>Inflow</dt><dd>{html.escape(system["inflow"])}</dd></div>'
            f'<div><dt>Outflow</dt><dd>{html.escape(system["outflow"])}</dd></div></dl><div>'
            + (folded("How It Was Before", len(priors), earlier) if priors else "")
            + folded("Loops It Has", len(system["loops"]), bullet_list(system["loops"]))
            + folded("Loops It Lacks", len(system["missing"]), bullet_list(system["missing"]), "lacks")
            + folded("What the Checks Changed", len(system["changes"]), table)
            + '</div></div></details>')
    doc = (template.replace("<!--SECTIONS-->", "\n".join(sections))
           .replace("<!--COUNT-->", str(len(systems)))
           .replace("<!--LOOPS-->", str(sum(len(s["loops"]) for s in systems)))
           .replace("<!--MISSING-->", str(sum(len(s["missing"]) for s in systems)))
           .replace("<!--CHANGES-->", str(sum(len(s["changes"]) for s in systems))))
    pathlib.Path(out_path).write_text(doc)
    print(f"page: {out_path}")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "build":
        build()
    elif command == "check":
        sys.exit(check())
    elif command == "page" and len(sys.argv) == 3:
        page(sys.argv[2])
    else:
        sys.exit(__doc__)
