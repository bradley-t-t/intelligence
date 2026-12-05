"""The one meaning each color has on every chart: whether a box or an arrow helps the system reach its goal.

Green helps the goal and red works against it, judged by which way the system wants its stock to go (an entry's `keep`):
when it keeps the stock low, whatever adds to it is red and whatever takes from it is green, and the other way round when
it keeps the stock high. Blue is a feedback loop, amber is a loop that is missing and gray is a tool. A role is worked out from
the arrows and the box kinds, never written in an entry, so no chart can color the same thing another way.
"""
import collections
import html

# meaning: (what the legend calls it, color on white, color on black). The four hues pass every palette check on both pages
# (red and green stay at least 8 apart for a reader who cannot tell them apart), each stands at least 3:1 against its page,
# and the gray is far enough from all four. A good or bad box also carries a tick or a cross, so no meaning rests on color.
ROLES = {
    "good": ("Helps the Goal", "#00a383", "#2ab593"),
    "bad": ("Works Against the Goal", "#c42b3a", "#dc3b4a"),
    "loop": ("A Feedback Loop", "#1b64be", "#338ced"),
    "miss": ("A Missing Loop", "#c47f00", "#d28e05"),
    "help": ("A Tool", "#6e6e73", "#7c7c80"),
}
# A box that is another system wears its own color, so what this system does itself stands apart from what it leans on.
# Its mark and arrows keep the meaning of what it does. The color passes every palette check against the five above, and
# the box also carries the corner arrow that opens the other system, so it is never told by color alone. A box that is
# another system and also adds to the stock or takes from it keeps the green or red of what it does, with this color on its
# edge, so another system that drains the stock still reads as a drain.
SYSTEM = ("Another System", "#a02f9a", "#cf5fbc")
LINK_FLOW = {"link-in": "Another System That Adds to the Stock", "link-out": "Another System That Takes From the Stock"}
# Which way the stock should go decides what is good. The stock itself wears the color of what fills it. A stock that
# should only keep moving, such as leads that should be won or dropped, has both its flows good and a plain gray stock.
KEEP = {"low": {"stock": "bad", "in": "bad", "out": "good"}, "high": {"stock": "good", "in": "good", "out": "bad"},
        "moving": {"stock": "help", "in": "good", "out": "good"}}
KEPT = {"low": "Keep It Low", "high": "Keep It High", "moving": "Keep It Moving"}
# The black and white every chart is drawn on, (on white, on black): the page and every stored chart take it from here.
BASE = {"ink": ("#0a0a0a", "#ededed"), "onink": ("#ffffff", "#0a0a0a"), "text": ("#0a0a0a", "#ededed"),
        "soft": ("#5c5c61", "#98989d"), "film": ("#f4f4f5", "#19191b"), "label": ("#ffffff", "#0a0a0a")}
# What each box says it is, at its top beside its mark, so a color is never read from the legend alone.
BOX = {"stock": "The Stock", "in": "Adds to the Stock", "out": "Takes From the Stock", "loop": "A Feedback Loop",
       "miss": "A Missing Loop", "help": "A Tool"}
LINK = "Another System"
VALVE = "A Valve That Opens or Holds a Flow"
LEGEND_ROW = 20


def roles(nodes, edges):
    """(role of each box by id, role of each arrow in order). A part is `in` when flow arrows lead from it to the stock,
    `out` when it has any other flow arrow, and `help` when only feedback joins it. A feedback loop the stock flows straight
    into or out of moves the stock itself, so it is `in` or `out` too, not `loop`."""
    back = collections.defaultdict(list)
    for edge in edges:
        if edge["kind"] == "flow":
            back[edge["to"]].append(edge["from"])
    stocks = {name for name, node in nodes.items() if node["kind"] == "stock"}
    toward, queue = set(), list(stocks)
    while queue:
        for name in back[queue.pop()]:
            if name not in toward | stocks:
                toward.add(name)
                queue.append(name)
    flowing = {edge[end] for edge in edges if edge["kind"] == "flow" for end in ("from", "to")}
    beside = {edge["from"]: "in" for edge in edges if edge["kind"] == "flow" and edge["to"] in stocks}
    beside.update({edge["to"]: "out" for edge in edges if edge["kind"] == "flow" and edge["from"] in stocks})
    fixed = {"stock": "stock", "check": "loop", "miss": "miss"}
    boxes = {name: (beside.get(name) if node["kind"] == "check" else None) or fixed.get(node["kind"])
             or ("in" if name in toward else "out" if name in flowing else "help") for name, node in nodes.items()}
    arrows = [{"info": "loop", "miss": "miss"}.get(edge["kind"])
              or ("in" if edge["from"] not in stocks and edge["to"] in toward | stocks else "out") for edge in edges]
    return boxes, arrows


def paint(role, keep="low"):
    """The meaning a box or arrow of this role wears, for a system that keeps its stock `keep`."""
    return KEEP[keep].get(role, role)


def glyph(meaning, x, y, hue, size=1.0):
    """The tick on a good box and the cross on a bad one, centered on (x, y); a plain dot for the rest."""
    k = size
    if meaning == "good":
        return (f'<path d="M{x - 3.4 * k:.1f} {y + 0.2 * k:.1f}L{x - 1 * k:.1f} {y + 2.6 * k:.1f}L{x + 3.6 * k:.1f} {y - 2.6 * k:.1f}" '
                f'style="fill:none;stroke:{hue};stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round"/>')
    if meaning == "bad":
        return (f'<path d="M{x - 2.7 * k:.1f} {y - 2.7 * k:.1f}L{x + 2.7 * k:.1f} {y + 2.7 * k:.1f}M{x + 2.7 * k:.1f} {y - 2.7 * k:.1f}'
                f'L{x - 2.7 * k:.1f} {y + 2.7 * k:.1f}" style="fill:none;stroke:{hue};stroke-width:1.8;stroke-linecap:round"/>')
    return ""


def valve(x, y, hue, edge):
    """A valve on an upright flow, centered on (x, y): two triangles that meet where the checks open or hold it."""
    return (f'<rect x="{x - 15:.1f}" y="{y - 15:.1f}" width="30" height="30" rx="7" style="fill:var(--label)"/>'
            f'<path d="M{x - 11:.1f} {y - 13:.1f}L{x + 11:.1f} {y - 13:.1f}L{x:.1f} {y:.1f}ZM{x - 11:.1f} {y + 13:.1f}L{x + 11:.1f} {y + 13:.1f}'
            f'L{x:.1f} {y:.1f}Z" style="fill:{hue};fill-opacity:.35;stroke:{hue};stroke-width:1.8;stroke-linejoin:round"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" style="fill:{edge}"/>')


def css(dark=False):
    return " ".join([f"--{name}: {values[1 if dark else 0]};" for name, values in BASE.items()]
                    + [f"--{role}: {values[2 if dark else 1]};" for role, values in ROLES.items()]
                    + [f"--system: {SYSTEM[2 if dark else 1]};"])


def css_classes():
    return " ".join(f".r-{role} {{ --hue: var(--{role}); }}" for role in ROLES)


def legend(width, pad, paint_of, soft, shown, stock="", keep="low", items=False):
    """(markup, height) of the legend, wrapped to the width; its first line sits at y 0. `paint_of` turns a meaning into a
    color, `stock` is the name of the chart's stock and `keep` the way the system wants it to go. With `items`, a list of
    (markup, x, y, width) instead, one per item, for the page to set in a row of its own."""
    out, x, y, each = [], pad, 0, []
    for role in shown:
        if role == "link":
            words = LINK
        elif role in LINK_FLOW:
            words = LINK_FLOW[role]
        elif role == "valve":
            words = VALVE
        elif role == "stock":
            words = f"The Stock: {stock} ({KEPT[keep]})" if stock else "The Stock"
        else:
            words = ROLES[role][0]
        bare = role in ("link", "stock", "help", "valve", *LINK_FLOW)
        wide = (22 if bare else 42) + len(words) * 5.9 + 14
        if x > pad and x + wide > width - pad:
            x, y = pad, y + LEGEND_ROW
        start = len(out)
        if role == "valve":
            out.append(f'<path d="M{x + 3} {y - 10}L{x + 13} {y - 10}L{x + 8} {y - 4}ZM{x + 3} {y + 2}L{x + 13} {y + 2}L{x + 8} {y - 4}Z" '
                       f'style="fill:none;stroke:var(--text);stroke-width:1.2;stroke-linejoin:round"/>')
        elif role == "link":
            out.append(f'<rect x="{x}" y="{y - 10}" width="16" height="12" rx="4" '
                       f'style="fill:var(--system);fill-opacity:0.16;stroke:var(--system);stroke-width:1.3"/>'
                       f'<path d="M{x + 5} {y - 1.5}L{x + 11} {y - 7.5}M{x + 6.6} {y - 7.5}L{x + 11} {y - 7.5}L{x + 11} {y - 3.1}" '
                       f'style="fill:none;stroke:var(--system);stroke-width:1.2"/>')
        elif role in LINK_FLOW:
            meaning = KEEP[keep][role.partition("-")[2]]
            hue = paint_of(meaning)
            out.append(f'<rect x="{x}" y="{y - 10}" width="16" height="12" rx="4" '
                       f'style="fill:{hue};fill-opacity:0.16;stroke:var(--system);stroke-width:2"/>' + glyph(meaning, x + 8, y - 4, hue, 0.8))
        else:
            meaning = KEEP[keep]["stock"] if role == "stock" else role
            hue, dash = paint_of(meaning), ";stroke-dasharray:3 3" if role == "miss" else ""
            solid = 0.3 if role == "stock" else 0 if role in ("miss", "help") else 0.16
            out.append(f'<rect x="{x}" y="{y - 10}" width="16" height="12" rx="4" '
                       f'style="fill:{hue};fill-opacity:{solid};stroke:{hue};stroke-width:{2.2 if role == "stock" else 1.3}{dash}"/>')
            if role in ("good", "bad"):
                out.append(glyph(role, x + 8, y - 4, hue, 0.8))
            if role not in ("stock", "help"):
                thick = 2.4 if role in ("good", "bad") else 1.3
                out.append(f'<path d="M{x + 19} {y - 4}L{x + 31} {y - 4}" style="fill:none;stroke:{hue};stroke-width:{thick}{dash}"/>'
                           f'<path d="M{x + 30} {y - 8}L{x + 37} {y - 4}L{x + 30} {y}z" style="fill:{hue}"/>')
        text = x + (22 if bare else 42)
        out.append(f'<text x="{text}" y="{y}" style="fill:{soft};font-size:10.5px">{html.escape(words)}</text>')
        each.append(("".join(out[start:]), x, y, wide))
        x = round(x + wide)
    return each if items else ("".join(out), y + LEGEND_ROW)
