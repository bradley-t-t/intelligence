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

CELL_W, CELL_H, BOX_H, PAD, TITLE_H, LEGEND_H = 214, 104, 54, 24, 46, 34
LIGHT = {"paper": "#ffffff", "ink": "#1c2430", "soft": "#5b6675", "line": "#8a94a3",
         "stock": "#e8eef7", "check": "#0b6e63", "checkfill": "#e3f3f0", "miss": "#b4372f"}


def color(name, inline):
    return f"var(--{name})" if inline else LIGHT[name]


def box_size(node):
    lines = node["label"].split("\n")
    width = max(118, min(CELL_W - 50, int(max(len(line) for line in lines) * 6.5) + 24))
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
    """One SVG for one drawing. inline=True colors it from the page's CSS variables."""
    uid = drawing["slug"].replace("/", "-")
    nodes = {n[0]: {"id": n[0], "label": n[1], "c": n[2], "r": n[3], "kind": n[4] if len(n) > 4 else "part"}
             for n in drawing["nodes"]}
    edges = [{"from": e[0], "to": e[1], "label": e[2] if len(e) > 2 else "", "kind": e[3] if len(e) > 3 else "flow",
              "bend": e[4] if len(e) > 4 else 0} for e in drawing["edges"]]
    width = int(PAD * 2 + (max(n["c"] for n in nodes.values()) + 1) * CELL_W)
    height = int(TITLE_H + (max(n["r"] for n in nodes.values()) + 1) * CELL_H + LEGEND_H)
    ink, soft, line, paper = (color(k, inline) for k in ("ink", "soft", "line", "paper"))
    check, miss = color("check", inline), color("miss", inline)
    font = "font-family:ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="{html.escape(drawing["title"])}" style="{font};max-width:{width}px;width:100%;height:auto">']
    out.append("<defs>" + "".join(
        f'<marker id="{uid}-{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" style="fill:{fill}"/></marker>'
        for name, fill in (("flow", ink), ("info", check), ("miss", miss))) + "</defs>")
    if not inline:
        out.append(f'<rect width="{width}" height="{height}" style="fill:{paper}"/>')
    out.append(f'<text x="{PAD}" y="27" style="fill:{ink};font-size:15px;font-weight:700">'
               f'{html.escape(drawing["title"])}</text>')

    labels = []
    for edge in edges:
        kind = edge.get("kind", "flow")
        a, b = nodes[edge["from"]], nodes[edge["to"]]
        (ax, ay), (bx, by) = center(a), center(b)
        bend = edge.get("bend", 0)
        length = max(1.0, ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5)
        mx, my = (ax + bx) / 2 - (by - ay) / length * bend, (ay + by) / 2 + (bx - ax) / length * bend
        sx, sy = edge_of_box(a, (mx, my))
        ex, ey = edge_of_box(b, (mx, my))
        stroke = {"flow": ink, "info": check, "miss": miss}[kind]
        style = f"fill:none;stroke:{stroke};stroke-width:{2.2 if kind == 'flow' else 1.4}"
        if kind == "miss":
            style += ";stroke-dasharray:5 4"
        path = f"M{sx:.1f} {sy:.1f}Q{mx:.1f} {my:.1f} {ex:.1f} {ey:.1f}" if bend else f"M{sx:.1f} {sy:.1f}L{ex:.1f} {ey:.1f}"
        out.append(f'<path d="{path}" style="{style}" marker-end="url(#{uid}-{kind})"/>')
        if edge.get("label"):
            t = edge.get("at", 0.5)
            lx = (1 - t) ** 2 * sx + 2 * t * (1 - t) * mx + t * t * ex
            ly = (1 - t) ** 2 * sy + 2 * t * (1 - t) * my + t * t * ey + edge.get("dy", 0)
            labels.append((lx, ly, edge["label"], stroke if kind != "flow" else soft))

    for node in nodes.values():
        cx, cy = center(node)
        w, h = box_size(node)
        kind = node.get("kind", "part")
        fill, stroke, sw, dash = paper, line, 1.3, ""
        if kind == "stock":
            fill, stroke, sw = color("stock", inline), ink, 2.6
        elif kind == "check":
            fill, stroke, sw = color("checkfill", inline), check, 1.6
        elif kind == "miss":
            stroke, dash = miss, ";stroke-dasharray:5 4"
        elif kind == "outside":
            stroke, dash = soft, ";stroke-dasharray:2 3"
        out.append(f'<rect x="{cx - w / 2:.1f}" y="{cy - h / 2:.1f}" width="{w}" height="{h}" rx="{0 if kind == "stock" else 9}" '
                   f'style="fill:{fill};stroke:{stroke};stroke-width:{sw}{dash}"/>')
        lines = node["label"].split("\n")
        top = cy - (len(lines) - 1) * 7.5 + 4
        for i, text in enumerate(lines):
            weight = ";font-weight:700" if i == 0 else ""
            fill_text = ink if i == 0 else soft
            out.append(f'<text x="{cx:.1f}" y="{top + i * 15:.1f}" text-anchor="middle" '
                       f'style="fill:{fill_text};font-size:{12 if i == 0 else 11}px{weight}">{html.escape(text)}</text>')

    for lx, ly, text, fill in labels:
        w = len(text) * 5.7 + 10
        out.append(f'<rect x="{lx - w / 2:.1f}" y="{ly - 9:.1f}" width="{w:.1f}" height="16" rx="3" style="fill:{paper};opacity:.93"/>')
        out.append(f'<text x="{lx:.1f}" y="{ly + 3:.1f}" text-anchor="middle" style="fill:{fill};font-size:10.5px">{html.escape(text)}</text>')

    y = height - 13
    legend = [("stock", "the stock"), ("flow", "moves the stock"), ("info", "feedback"), ("miss", "loop it lacks")]
    x = PAD
    for kind, text in legend:
        if kind == "stock":
            out.append(f'<rect x="{x}" y="{y - 9}" width="16" height="11" style="fill:{color("stock", inline)};stroke:{ink};stroke-width:2"/>')
        else:
            stroke = {"flow": ink, "info": check, "miss": miss}[kind]
            dash = ";stroke-dasharray:5 4" if kind == "miss" else ""
            out.append(f'<path d="M{x} {y - 3}L{x + 22} {y - 3}" style="stroke:{stroke};stroke-width:{2.2 if kind == "flow" else 1.4}{dash}" marker-end="url(#{uid}-{kind})"/>')
        out.append(f'<text x="{x + 29}" y="{y}" style="fill:{soft};font-size:10.5px">{text}</text>')
        x += 46 + len(text) * 6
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
               dict(prior, slug=f'{system["slug"]}-{prior["until"]}', title=f'{system["name"]}, as it was until {prior["until"]}'))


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
    print(f"systems: {len(systems)} undrawn: {len(undrawn)} unchecked: {len(unchecked)} overcap: {len(overcap)}")
    for label, slugs in (("undrawn", undrawn), ("unchecked", unchecked), ("overcap", overcap)):
        for slug in slugs:
            print(f"{label} {slug}")
    return 1 if undrawn or unchecked or overcap else 0


def bullet_list(items):
    return "<ul>" + "".join(f"<li>{html.escape(item)}</li>" for item in items) + "</ul>"


def page(out_path):
    systems = load()
    template = (HERE / "SystemsPage.html").read_text()
    index, sections = [], []
    for system in systems:
        slug = system["slug"]
        now = dict(system["now"], slug=slug, title=system["name"])
        priors = system.get("prior", [])
        changed = f'<span class="pill">redrawn {html.escape(priors[-1]["until"])}</span>' if priors else ""
        index.append(f'<a class="card" href="#{slug}"><div class="thumb">{draw(dict(now, slug=slug + "-thumb"), inline=True)}</div>'
                     f'<div class="cardname">{html.escape(system["name"])}{changed}</div>'
                     f'<div class="cardstock">{html.escape(system["stock"])}</div></a>')
        figures = ""
        for prior in priors:
            drawing = dict(prior, slug=f'{slug}-{prior["until"]}', title=f'{system["name"]}, as it was until {prior["until"]}')
            figures += (f'<figure class="was"><div class="plate">{draw(drawing, inline=True)}</div>'
                        f'<figcaption><b>Until {html.escape(prior["until"])}.</b> {html.escape(prior["why"])}</figcaption></figure>')
        figures += (f'<figure><div class="plate">{draw(now, inline=True)}</div>'
                    f'<figcaption><b>As it is now.</b> {html.escape(system["caption"])}</figcaption></figure>')
        changes = "".join(f'<tr><td class="date">{html.escape(c["date"])}</td><td>{html.escape(c["caught"])}</td>'
                          f'<td>{html.escape(c["changed"])}</td><td class="ref">{html.escape(c.get("ref", ""))}</td></tr>'
                          for c in system["changes"])
        sections.append(
            f'<section id="{slug}"><h2>{html.escape(system["name"])}</h2>'
            f'<p class="lede">{html.escape(system["what"])}</p>'
            f'<dl class="facts"><div><dt>Stock</dt><dd>{html.escape(system["stock"])}</dd></div>'
            f'<div><dt>Count that says done</dt><dd>{html.escape(system["count"])}</dd></div>'
            f'<div><dt>Inflow</dt><dd>{html.escape(system["inflow"])}</dd></div>'
            f'<div><dt>Outflow</dt><dd>{html.escape(system["outflow"])}</dd></div></dl>'
            f'{figures}'
            f'<div class="loops"><div><h3>Loops it has</h3>{bullet_list(system["loops"])}</div>'
            f'<div class="lacks"><h3>Loops it lacks</h3>{bullet_list(system["missing"])}</div></div>'
            f'<h3>What the checks changed</h3><div class="scroll"><table><thead><tr><th>Date</th><th>What caught it</th>'
            f'<th>What changed</th><th>Where</th></tr></thead><tbody>{changes}</tbody></table></div></section>')
    doc = (template.replace("<!--INDEX-->", "\n".join(index)).replace("<!--SECTIONS-->", "\n".join(sections))
           .replace("<!--COUNT-->", str(len(systems)))
           .replace("<!--REDRAWN-->", str(sum(1 for s in systems if s.get("prior"))))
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
