"""Each color's one meaning on every chart, and the mark each box wears. Green helps the goal, red works against it, by the
entry's `keep`: kept low, inflows are red and outflows green; kept high, the reverse. Blue is a feedback loop, amber a missing
loop, gray a tool, teal a parameter. Every box is a raised card with its mark, a Lucide icon in a circle of its color, at its top left."""
import collections
import html

# meaning: (legend name, color on white, color on black). Each is 3:1 against its page and its card, red and green
# stay at least 20 apart for red-green color-blind readers, and the gray stays clear of the other colors.
ROLES = {
    "good": ("Helps the Goal", "#059669", "#34d399"),
    "bad": ("Works Against the Goal", "#e11d48", "#f43f5e"),
    "loop": ("A Feedback Loop", "#4f46e5", "#818cf8"),
    "miss": ("A Missing Loop", "#d97706", "#fbbf24"),
    "help": ("A Tool", "#71717a", "#a1a1aa"),
    "param": ("A Parameter", "#0e7490", "#22d3ee"),
}
# Another system's box also carries the corner arrow, so it is never told by color alone. One that adds
# to or takes from the stock keeps green or red, with this color on its edge.
SYSTEM = ("Another System", "#c026d3", "#e879f9")
LINK_FLOW = {"link-in": "Another System That Adds to the Stock", "link-out": "Another System That Takes From the Stock"}
# Which way the stock should go decides what is good. The stock itself wears the color of what fills it. A stock that
# should only keep moving, such as leads that should be won or dropped, has both its flows good and a plain gray stock.
KEEP = {"low": {"stock": "bad", "in": "bad", "out": "good"}, "high": {"stock": "good", "in": "good", "out": "bad"},
        "moving": {"stock": "help", "in": "good", "out": "good"}}
KEPT = {"low": "Keep It Low", "high": "Keep It High", "moving": "Keep It Moving"}
# The black and white every chart is drawn on, (on white, on black): the page and every stored chart take it from here.
BASE = {"ink": ("#0a0a0a", "#ededed"), "onink": ("#ffffff", "#0a0a0a"), "text": ("#0a0a0a", "#ededed"),
        "soft": ("#5c5c61", "#98989d"), "film": ("#f4f4f5", "#19191b"), "label": ("#ffffff", "#0a0a0a"),
        "box": ("#ffffff", "#232326"), "shade": ("rgba(0,0,0,.13)", "rgba(0,0,0,.6)")}
# Each box's mark, a Lucide icon (24 by 24, drawn in strokes) inlined so a chart needs no font or script: a check when it
# helps the goal, an x when it works against it, the stock, a feedback loop, a missing loop, a tool, a parameter and another system.
ICONS = {
    "good": '<path d="M20 6 9 17l-5-5"/>',
    "bad": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "stock": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5V19A9 3 0 0 0 21 19V5"/><path d="M3 12A9 3 0 0 0 21 12"/>',
    "loop": '<path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
    "miss": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    "gate": '<path d="M7 5h10l5 7-5 7H7l-5-7z"/>',
    "help": ('<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3'
             'l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>'),
    "param": '<path d="M21 5H11"/><path d="M7 5H3"/><path d="M21 12h-5"/><path d="M12 12H3"/><path d="M21 19H9"/><path d="M5 19H3"/><path d="M7 3v4"/><path d="M16 10v4"/><path d="M9 17v4"/>',
    "link": '<path d="M7 7h10v10"/><path d="M7 17 17 7"/>',
}
# What each box says it is, at its top beside its mark, so a color is never read from the legend alone.
BOX = {"stock": "The Stock", "in": "Adds to the Stock", "out": "Takes From the Stock", "loop": "A Feedback Loop",
       "miss": "A Missing Loop", "help": "A Tool", "param": "A Parameter"}
LINK = "Another System"
VALVE = "A Valve That Opens or Holds a Flow"
GATE = {"gate": "A Gate: Only a Yes Goes On", "nogate": "A Missing Gate"}
# How far a gate's two side points stand out past its long top and bottom, where its words sit.
SLANT = 26
# How much of a parameter's outer top corner is folded down, which makes it a note.
EAR = 16
LEGEND_ROW = 20


# A role comes from the arrows and the box kinds, never from an entry, so no chart can color the same thing another way.
def roles(nodes, edges):
    """(role of each box by id, role of each arrow in order). A part is `in` when flow arrows lead from it to the stock,
    `out` when it has any other flow arrow, and `help` when only feedback joins it. A `param` is one the entry names."""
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
    # A flow with gates on it still joins the two boxes at its ends.
    onward = {edge["from"]: edge["to"] for edge in edges if edge["kind"] == "flow" and nodes[edge["from"]]["kind"] in GATE}

    def past(name):
        while name in onward:
            name = onward[name]
        return name
    flows = [(edge["from"], past(edge["to"])) for edge in edges if edge["kind"] == "flow" and edge["from"] not in onward]
    beside = {start: "in" for start, end in flows if end in stocks}
    beside.update({end: "out" for start, end in flows if start in stocks})
    fixed = {"stock": "stock", "check": "loop", "gate": "loop", "miss": "miss", "nogate": "miss", "param": "param"}
    # A feedback loop the stock flows straight into or out of moves the stock itself, so it is `in` or `out`, not `loop`.
    boxes = {name: (beside.get(name) if node["kind"] == "check" else None) or fixed.get(node["kind"])
             or ("in" if name in toward else "out" if name in flowing else "help") for name, node in nodes.items()}
    arrows = [{"info": "loop", "miss": "miss"}.get(edge["kind"])
              or ("in" if edge["from"] not in stocks and edge["to"] in toward | stocks else "out") for edge in edges]
    return boxes, arrows


def paint(role, keep="low"):
    """The meaning a box or arrow of this role wears, for a system that keeps its stock `keep`."""
    return KEEP[keep].get(role, role)


def icon(name, x, y, size, hue, weight=2.2):
    """The Lucide icon `name`, `size` across and centered on (x, y), drawn in `hue`."""
    k = size / 24
    return (f'<g transform="translate({x - size / 2:.1f} {y - size / 2:.1f}) scale({k:.3f})" style="fill:none;stroke:{hue};'
            f'stroke-width:{weight};stroke-linecap:round;stroke-linejoin:round">{ICONS[name]}</g>')


def mark(name, x, y, hue, r=9.0, hollow=False):
    """A box's mark centered on (x, y): its icon in a circle tinted with its color, or, for a missing loop, a dashed ring.
    A parameter's is a square tile, since a parameter is a note and not a thing that runs."""
    if name == "param":
        return f'<rect x="{x - r:.1f}" y="{y - r:.1f}" width="{2 * r:.1f}" height="{2 * r:.1f}" rx="{r * 0.3:.1f}" style="fill:{hue};fill-opacity:.15"/>' + icon(name, x, y, r * 1.2, hue)
    ring = (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r - 0.6:.1f}" style="fill:none;stroke:{hue};stroke-width:1.2;stroke-dasharray:2.4 2"/>'
            if hollow else f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" style="fill:{hue};fill-opacity:.15"/>')
    return ring + icon(name, x, y, r * 1.2, hue)


def glyph(meaning, x, y, hue, size=1.0):
    """The check on a good box and the x on a bad one, centered on (x, y); nothing for the rest."""
    return icon(meaning, x, y, 9 * size, hue, 2.6) if meaning in ("good", "bad") else ""


def valve(x, y, hue, edge):
    """A valve on an upright flow, centered on (x, y): two triangles that meet where the checks open or hold it."""
    return (f'<rect x="{x - 15:.1f}" y="{y - 15:.1f}" width="30" height="30" rx="7" style="fill:var(--label)"/>'
            f'<path d="M{x - 11:.1f} {y - 13:.1f}L{x + 11:.1f} {y - 13:.1f}L{x:.1f} {y:.1f}ZM{x - 11:.1f} {y + 13:.1f}L{x + 11:.1f} {y + 13:.1f}'
            f'L{x:.1f} {y:.1f}Z" style="fill:{hue};fill-opacity:.35;stroke:{hue};stroke-width:1.8;stroke-linejoin:round"/>'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" style="fill:{edge}"/>')


def gate(cx, cy, w, h, look, r=7):
    """A gate's six sides, centered on (cx, cy): a long top and bottom and a point at each side, its corners softened."""
    x, y, s = w / 2, h / 2, SLANT
    points = [(-x + s, -y), (x - s, -y), (x, 0), (x - s, y), (-x + s, y), (-x, 0)]
    out = []
    for i, (px, py) in enumerate(points):
        (ax, ay), (bx, by) = points[i - 1], points[(i + 1) % 6]
        before, after = ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5, ((bx - px) ** 2 + (by - py) ** 2) ** 0.5
        out.append(f'{"L" if i else "M"}{cx + px + (ax - px) / before * r:.1f} {cy + py + (ay - py) / before * r:.1f}'
                   f'Q{cx + px:.1f} {cy + py:.1f} {cx + px + (bx - px) / after * r:.1f} {cy + py + (by - py) / after * r:.1f}')
    return f'<path class="hex" d="{"".join(out)}Z" style="{look}"/>'


def ear(x, y, right, hue):
    """The folded top corner of a parameter's note, at (x, y): the paper past the fold is cleared, and the flap is tinted."""
    way = -1 if right else 1
    a, b = f"{x + way * EAR:.1f} {y:.1f}", f"{x:.1f} {y + EAR:.1f}"
    return (f'<path d="M{x + way * (EAR + 1.6):.1f} {y - 1.6:.1f}L{x - way * 1.6:.1f} {y - 1.6:.1f}L{x - way * 1.6:.1f} {y + EAR + 1.6:.1f}Z" style="fill:var(--label)"/>'
            f'<path d="M{a}L{x + way * EAR:.1f} {y + EAR:.1f}L{b}Z" style="fill:var(--box);stroke:{hue};stroke-width:1.4;stroke-linejoin:round"/>'
            f'<path d="M{a}L{x + way * EAR:.1f} {y + EAR:.1f}L{b}Z" style="fill:{hue};fill-opacity:.3"/>')


def css(dark=False):
    return " ".join([f"--{name}: {values[1 if dark else 0]};" for name, values in BASE.items()]
                    + [f"--{role}: {values[2 if dark else 1]};" for role, values in ROLES.items()]
                    + [f"--system: {SYSTEM[2 if dark else 1]};"])


def css_classes():
    return " ".join(f".r-{role} {{ --hue: var(--{role}); }}" for role in ROLES)


def legend(width, pad, paint_of, soft, shown, stock="", keep="low", items=False):
    """(markup, height) of the legend wrapped to the width, first line at y 0. `paint_of` turns a meaning into a color,
    `stock` names the stock, `keep` the way it should go. With `items`, (markup, x, y, width) per item instead."""
    out, x, y, each = [], pad, 0, []
    for role in shown:
        if role == "link":
            words = LINK
        elif role in LINK_FLOW:
            words = LINK_FLOW[role]
        elif role == "valve":
            words = VALVE
        elif role in GATE:
            words = GATE[role]
        elif role == "stock":
            words = f"The Stock: {stock} ({KEPT[keep]})" if stock else "The Stock"
        else:
            words = ROLES[role][0]
        bare = role in ("link", "stock", "help", "param", "valve", *GATE, *LINK_FLOW)
        wide = (22 if bare else 42) + len(words) * 5.9 + 14
        if x > pad and x + wide > width - pad:
            x, y = pad, y + LEGEND_ROW
        start = len(out)
        if role == "valve":
            out.append(f'<path d="M{x + 3} {y - 10}L{x + 13} {y - 10}L{x + 8} {y - 4}ZM{x + 3} {y + 2}L{x + 13} {y + 2}L{x + 8} {y - 4}Z" '
                       f'style="fill:none;stroke:var(--text);stroke-width:1.2;stroke-linejoin:round"/>')
        elif role in GATE:
            hue = paint_of("loop" if role == "gate" else "miss")
            out.append(mark("gate", x + 8, y - 4, hue, r=7.5, hollow=role == "nogate"))
        elif role == "link":
            out.append(mark("link", x + 8, y - 4, "var(--system)", r=7.5))
        elif role in LINK_FLOW:
            # Another system that moves the stock wears the mark of what it does, ringed in the other system's color.
            meaning = KEEP[keep][role.partition("-")[2]]
            out.append(mark(meaning, x + 8, y - 4, paint_of(meaning), r=7.5)
                       + f'<circle cx="{x + 8}" cy="{y - 4}" r="7.5" style="fill:none;stroke:var(--system);stroke-width:1.8"/>')
        else:
            meaning = KEEP[keep]["stock"] if role == "stock" else role
            hue, dash = paint_of(meaning), ";stroke-dasharray:3 3" if role == "miss" else ""
            out.append(mark(role, x + 8, y - 4, hue, r=7.5, hollow=role == "miss"))
            if role == "stock":
                # The stock is the one box ringed in its color.
                out.append(f'<circle cx="{x + 8}" cy="{y - 4}" r="7.5" style="fill:none;stroke:{hue};stroke-width:1.6"/>')
            if role not in ("stock", "help", "param"):
                thick = 2.4 if role in ("good", "bad") else 1.3
                out.append(f'<path d="M{x + 19} {y - 4}L{x + 31} {y - 4}" style="fill:none;stroke:{hue};stroke-width:{thick}{dash}"/>'
                           f'<path d="M{x + 30} {y - 8}L{x + 37} {y - 4}L{x + 30} {y}z" style="fill:{hue}"/>')
        text = x + (22 if bare else 42)
        out.append(f'<text x="{text}" y="{y}" style="fill:{soft};font-size:10.5px">{html.escape(words)}</text>')
        each.append(("".join(out[start:]), x, y, wide))
        x = round(x + wide)
    # Items are for the page to set in a row of its own.
    return each if items else ("".join(out), y + LEGEND_ROW)
