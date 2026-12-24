"""Builds the Systems Index page: the directory of systems, and a view each for the overview, the network and every system."""
import datetime
import hashlib
import html
import json
import re

import SystemColorService as colors
import SystemNetworkService as network
from SystemBoxService import KINDS, box_kinds
from SystemChartService import draw, key_html
from SystemEntryService import by_name, categories, day_of, held, load, mark, newest_prior, projects
from SystemLayoutService import views
from SystemStoredChartService import HERE

PUBLISHED = HERE / "published.txt"
# The page's styles and script, one file for each part of the page. The parts share one scope once they are joined.
PARTS = HERE / "page"
# The line in SystemsPage.html that a part takes the place of, its line end included.
PART = re.compile(r"^/\*PART (\w+\.(?:css|js))\*/\n", re.M)


def list_html(systems, found):
    """The directory: each category, the projects in it, and a card for each system in a project."""
    out = []
    for category, members in categories():
        blocks, total = [], 0
        for project in members:
            inside = by_name(systems, project)
            if not inside:
                continue
            total += len(inside)
            cards = "".join(card_html(s, category, len(found[s["slug"]])) for s in inside)
            blocks.append(f'<div class="proj" data-proj="{html.escape(project)}"><h3 class="proj-n">{html.escape(project)}</h3>'
                          f'<div class="cards">{cards}</div></div>')
        if blocks:
            out.append(f'<section class="cat" data-cat="{html.escape(category)}"><h2 class="cat-n">{html.escape(category)} '
                       f'<span class="n">{total}</span></h2>{"".join(blocks)}</section>')
    return "".join(out)


KEEP_WORDS = {"low": "Keep It Low", "high": "Keep It High", "moving": "Keep It Moving"}


def loops_of(drawing, kind):
    """The label of every loop of one kind on a chart, by box id: `check` is in place and `miss` is missing. A loop drawn
    as a row inside another box counts too."""
    kinds = {"check": ("check", "gate"), "miss": ("miss", "nogate")}.get(kind, (kind,))
    return {name: node["label"] for name, node in network.parts(drawing)[0].items() if node["kind"] in kinds}


def day_html(prior):
    day = datetime.date.fromisoformat(day_of(prior))
    return f'<time datetime="{day.isoformat()}">{day:%b} {day.day}</time>'


def facts_html(system, drawing, joined=None):
    """The facts beside a chart: its stock and its counts, and for a system (`joined` given) its links and newest redraw."""
    keep = KEEP_WORDS[system.get("keep", "low")]
    rows = [(' class="r-loop"', "Loops in Place", len(loops_of(drawing, "check"))), (' class="r-miss"', "Missing Loops", len(loops_of(drawing, "miss")))]
    gates = len(loops_of(drawing, "gate"))
    if gates:
        rows.insert(1, (' class="r-loop"', "Loops That Are Gates", gates))
    if joined is not None:
        rows.append(("", "Connected Systems", joined))
    nums = "".join(f'<div{role}><dt>{label}</dt><dd>{n}</dd></div>' for role, label, n in rows)
    prior = newest_prior(system) if joined is not None else None
    change = (f'<div class="fact-b change"><h2>Last Changed</h2><b class="tag" hidden></b>{day_html(prior)}'
              f'<p>{html.escape(prior["why"])}</p></div>') if prior else ""
    return (f'<aside class="facts" aria-label="Facts"><div class="fact-b stock"><h2>The Stock</h2>'
            f'<p class="sn">{html.escape(network.stock_name(drawing))}</p><span class="pill">{keep}</span>'
            f'<p class="sd">{html.escape(system["stock"])}</p></div><dl class="nums">{nums}</dl>{change}</aside>')


def card_html(system, category, joined):
    """A system's card in the directory: its name, its goal, and how many loops and links it has."""
    words = html.escape(f'{system["name"]} {system["slug"]} {system["project"]} {system["stock"]} {system["goal"]}'.lower())
    loops, missing = len(loops_of(system["now"], "check")), len(loops_of(system["now"], "miss"))
    facts = f'<span class="fact r-loop"><i class="dot"></i>{loops} Loop{"" if loops == 1 else "s"}</span>'
    if missing:
        facts += f'<span class="fact r-miss"><i class="dot"></i>{missing} Missing</span>'
    facts += f'<span class="fact"><i data-lucide="waypoints"></i>{joined} Link{"" if joined == 1 else "s"}</span>'
    return (f'<a class="card item" href="#{system["slug"]}" data-open="{system["slug"]}" data-mark="{mark(system)}" data-k="{words}" '
            f'data-cat="{html.escape(category)}" data-proj="{html.escape(system["project"])}" data-name="{html.escape(system["name"])}" '
            f'data-miss="{missing}"><span class="card-h"><b class="card-n">{html.escape(system["name"])}</b><b class="tag" hidden></b></span>'
            f'<span class="card-g">{html.escape(system["goal"])}</span><span class="card-f">{facts}</span></a>')


def last_change(system):
    """The boxes the newest redraw added, changed and removed, which the page marks when the reader compares charts."""
    prior = newest_prior(system)
    if not prior:
        return ""
    added, changed, removed = changes(prior, system["now"])
    ids = lambda found: html.escape(" ".join(found), quote=True)
    return (f' data-added="{ids(added)}" data-changed="{ids(changed)}" data-removed="{ids(removed)}"')


def changes(before, after):
    """The boxes a redraw added, changed and removed. A box changed when its words, its kind, the systems it points to or any
    arrow into or out of it differ; a box that only moved did not change."""
    def boxes(drawing):
        nodes, edges = drawing["nodes"], [tuple(e) for e in drawing["edges"]]
        return {n[0]: (tuple(map(str, n[1:2] + n[4:])), sorted(e for e in edges if n[0] in (e[0], e[1]) or
                                                                 any(n[0] in str(end).split(">") for end in e[:2])))
                for n in nodes}
    was, now = boxes(before), boxes(after)
    return ([k for k in now if k not in was], [k for k in now if k in was and now[k] != was[k]], [k for k in was if k not in now])


def loops_html(drawing):
    """Every feedback loop and missing loop of a chart in words."""
    out, gates = [], loops_of(drawing, "gate")
    for kind, role, heading in (("gate", "r-loop", "Gates"), ("check", "r-loop", "Loops in Place"), ("miss", "r-miss", "Missing Loops")):
        rows = []
        for name, label in loops_of(drawing, kind).items():
            if kind == "check" and name in gates:
                continue
            head, _, rest = label.partition("\n")
            rest = f'<p>{html.escape(" ".join(rest.split()))}</p>' if rest.strip() else ""
            rows.append(f'<li class="loop {role}" data-box="{html.escape(name)}"><b>{html.escape(head)}</b>{rest}</li>')
        if rows:
            out.append(f'<h2>{heading}</h2><ul class="loops">{"".join(rows)}</ul>')
    return "".join(out)


def changed_html(system, prior):
    """The note on a system's newest redraw and its chart before it, with the switch between that chart and the one now."""
    before = dict(prior, slug=f'{system["slug"]}-before', title=f'{system["name"]} Before', keep=system.get("keep", "low"))
    return (f'<p class="why">{day_html(prior)} {html.escape(prior["why"])}</p><div class="flip" role="group" aria-label="Chart Version">'
            f'<button type="button" data-flip="before" aria-pressed="false">Before</button>'
            f'<button type="button" data-flip="now" aria-pressed="true">Now</button></div>'
            f'<div class="plate was">{draw(before, inline=True)}</div>')


def switches(drawing):
    """The row above a chart on the page that hides each kind of box, with its arrows. It shows only the kinds this chart
    has, and what a reader switches off stays off on every chart. Arrow labels always show."""
    nodes, edges = network.parts(drawing)
    kinds = box_kinds(nodes, colors.roles(nodes, edges)[0])
    rows = [(key, words, hue, sum(key in held for held in kinds.values())) for key, words, hue in KINDS]
    buttons = "".join(
        f'<button type="button" class="chip" data-kind="{key}" aria-pressed="true">'
        + f'<i class="dot" style="--hue:{hue}"></i>'
        + f'{words}<span class="n">{count}</span></button>' for key, words, hue, count in rows if count)
    return f'<div class="chips" role="group" aria-label="Show on the Chart"><span class="lead"><i data-lucide="sliders-horizontal"></i>Show</span>{buttons}</div>'


def plate(drawing):
    """A chart as the page shows it, with how it lays out under every mix of switched-off kinds beside it."""
    mixes = json.dumps(views(drawing), separators=(",", ":")).replace("</", "<\\/")
    return f'{key_html(drawing)}{draw(drawing, inline=True)}<script type="application/json" class="mixes">{mixes}</script>'


def view_html(system, category, systems, found):
    """One system's view: its heading, then a tab each for its chart, loops, connections and last change."""
    slug, name, project = system["slug"], html.escape(system["name"]), html.escape(system["project"])
    now, joined, prior = system["now"], len(found[slug]), newest_prior(system)
    loops = len(loops_of(now, "check")) + len(loops_of(now, "miss"))
    chart = plate(dict(now, slug=slug, title=system["name"], keep=system.get("keep", "low")))
    panels = [("chart", "Chart", f'<div class="tools">{switches(now)}</div><div class="plate">{chart}</div>'),
              ("loops", f'Loops<span class="n">{loops}</span>', loops_html(now)),
              ("links", f'Connections<span class="n">{joined}</span>',
               f'<button type="button" class="map" data-pick="{slug}"><i data-lucide="share-2"></i>Show It in the Network</button>'
               f'{network.connections_html(slug, systems, found)}')]
    if prior:
        panels.append(("changed", "What Changed", changed_html(system, prior)))
    tabs = "".join(f'<button type="button" class="tab" role="tab" id="tab-{slug}-{key}" aria-controls="panel-{slug}-{key}" data-tab="{key}" '
                   f'aria-selected="{"true" if key == "chart" else "false"}">{label}</button>' for key, label, _ in panels)
    bodies = "".join(f'<section class="panel" role="tabpanel" id="panel-{slug}-{key}" aria-labelledby="tab-{slug}-{key}" '
                     f'data-panel="{key}">{body}</section>' for key, _, body in panels)
    return (f'<section class="view sys" id="view-{slug}" data-view="{slug}" data-cat="{html.escape(category)}" data-proj="{project}" '
            f'data-name="{name}"{last_change(system)}><header class="sys-h"><div class="sys-n"><nav class="trail" aria-label="You Are Here">'
            f'<a href="#systems">All Systems</a><span>{html.escape(category)}</span><span>{project}</span></nav></div>'
            f'<div class="sys-t"><h1 tabindex="-1">{name}</h1><button type="button" class="work" data-slug="{slug}" data-name="{name}">'
            f'<i data-lucide="square-terminal"></i>Work on This System</button></div><p class="lede">{html.escape(system["goal"])}</p></header>'
            f'<div class="tabset" role="tablist" aria-label="About {name}">{tabs}</div>'
            f'<div class="sys-b"><div class="panels">{bodies}</div>{facts_html(system, now, joined)}</div></section>')


def box_links(systems):
    """The systems each linked box stands for, by system and box, which the page's canvas draws its lanes from."""
    held = {s["slug"]: {n[0]: network.linked(n) for n in s["now"]["nodes"] if network.linked(n)} for s in systems}
    return json.dumps(held, separators=(",", ":")).replace("</", "<\\/")


def page_template():
    """The page before its values go in: SystemsPage.html, with each part of its styles and script put where it is named."""
    shell = (HERE / "SystemsPage.html").read_text()
    named = sorted(PART.findall(shell))
    kept = sorted(file.name for file in PARTS.iterdir() if file.suffix in (".css", ".js") and not file.name.startswith("."))
    if named != kept:
        raise SystemExit(f"SystemsPage.html has to name each file in page/ once: it names {sorted(set(named) - set(kept)) or 'none'} that are "
                         f"not there, leaves out {sorted(set(kept) - set(named)) or 'none'}, and names {len(named) - len(set(named))} twice")
    return PART.sub(lambda part: (PARTS / part[1]).read_text(), shell)


def page_html():
    """The Systems Index page: the directory of systems, and one view each for the overview, the network and every system."""
    systems = load()
    found = network.connections(systems)
    overview = held()["overview"]
    category = {project: name for name, members in categories() for project in members}
    views = [view_html(system, category.get(system["project"], ""), systems, found) for system in systems]
    template = page_template()
    return (template.replace("<!--LIST-->", list_html(systems, found)).replace("<!--VIEWS-->", "\n".join(views)).replace("<!--COUNT-->", str(len(systems)))
            .replace("<!--NETWORK-->", network.network(systems, projects())).replace("<!--NETSIDE-->", network.summary_html(systems, projects()))
            .replace("/*LIGHT*/", colors.css()).replace("/*DARK*/", colors.css(dark=True)).replace("/*ROLES*/", colors.css_classes())
            .replace("<!--LINKS-->", str(len(network.pairs(systems)))).replace("<!--BOXLINKS-->", box_links(systems))
            .replace("<!--STATS-->", facts_html(overview, overview)).replace("<!--SWITCHES-->", switches(overview))
            .replace("<!--OVERVIEW-->", plate(dict(overview, slug="overview", title=overview["name"]))))


def page_hash():
    return hashlib.sha256(page_html().encode()).hexdigest()
