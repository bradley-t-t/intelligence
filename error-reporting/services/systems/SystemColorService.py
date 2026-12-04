"""The one meaning each color has on every chart: what a box or an arrow does to the system's stock.

The page stays black and white and the stock stays the one filled box. A role is worked out from the arrows and the
box kinds, never written in an entry, so no chart can color the same thing another way.
"""
import collections
import html

# role: (what the legend calls it, color on white, color on black). The four hues pass the palette check on both.
ROLES = {
    "stock": ("The Stock", "#0a0a0a", "#ededed"),
    "in": ("Adds to the Stock", "#00b894", "#27b35a"),
    "out": ("Takes From the Stock", "#e88a00", "#d28e05"),
    "loop": ("A Check and Its Feedback", "#1b64be", "#338ced"),
    "miss": ("A Missing Loop", "#c92a6b", "#e24d8b"),
    "help": ("A Helper", "#8a8a8f", "#7c7c80"),
}
# The black and white every chart is drawn on, (on white, on black): the page and every stored chart take it from here.
BASE = {"ink": ("#0a0a0a", "#ededed"), "onink": ("#ffffff", "#0a0a0a"), "text": ("#0a0a0a", "#ededed"),
        "soft": ("#5c5c61", "#98989d"), "film": ("#f4f4f5", "#19191b"), "label": ("#ffffff", "#0a0a0a")}
LINK = "Another System"
LEGEND_ROW = 20


def roles(nodes, edges):
    """(role of each box by id, role of each arrow in order). A part is `in` when flow arrows lead from it to the stock,
    `out` when it has any other flow arrow, and `help` when only feedback joins it."""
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
    fixed = {"stock": "stock", "check": "loop", "miss": "miss"}
    boxes = {name: fixed.get(node["kind"]) or ("in" if name in toward else "out" if name in flowing else "help")
             for name, node in nodes.items()}
    arrows = [{"info": "loop", "miss": "miss"}.get(edge["kind"])
              or ("in" if edge["from"] not in stocks and edge["to"] in toward | stocks else "out") for edge in edges]
    return boxes, arrows


def css(dark=False):
    return " ".join([f"--{name}: {values[1 if dark else 0]};" for name, values in BASE.items()]
                    + [f"--{role}: {values[2 if dark else 1]};" for role, values in ROLES.items()])


def css_classes():
    return " ".join(f".r-{role} {{ --hue: var(--{role}); }}" for role in ROLES)


def legend(width, pad, paint, soft, shown, stock=""):
    """(markup, height) of the legend, wrapped to the width; its first line sits at y 0. `paint` turns a role into a color
    and `stock` is the name of the chart's stock."""
    out, x, y = [], pad, 0
    for role in shown:
        words = LINK if role == "link" else ROLES[role][0] + (f": {stock}" if role == "stock" and stock else "")
        wide = (22 if role in ("link", "stock", "help") else 42) + len(words) * 5.9 + 14
        if x > pad and x + wide > width - pad:
            x, y = pad, y + LEGEND_ROW
        if role == "link":
            out.append(f'<path d="M{x + 3} {y - 1}L{x + 10} {y - 8}M{x + 4.6} {y - 8}L{x + 10} {y - 8}L{x + 10} {y - 2.6}" '
                       f'style="fill:none;stroke:{paint("stock")};stroke-width:1.2"/>')
        else:
            hue, dash = paint(role), ";stroke-dasharray:3 3" if role == "miss" else ""
            solid = 1 if role == "stock" else 0 if role in ("miss", "help") else 0.16
            out.append(f'<rect x="{x}" y="{y - 10}" width="16" height="12" rx="4" '
                       f'style="fill:{hue};fill-opacity:{solid};stroke:{hue};stroke-width:1.3{dash}"/>')
            if role not in ("stock", "help"):
                thick = 2.4 if role in ("in", "out") else 1.3
                out.append(f'<path d="M{x + 19} {y - 4}L{x + 31} {y - 4}" style="fill:none;stroke:{hue};stroke-width:{thick}{dash}"/>'
                           f'<path d="M{x + 30} {y - 8}L{x + 37} {y - 4}L{x + 30} {y}z" style="fill:{hue}"/>')
        text = x + (22 if role in ("link", "stock", "help") else 42)
        out.append(f'<text x="{text}" y="{y}" style="fill:{soft};font-size:10.5px">{html.escape(words)}</text>')
        x = round(x + wide)
    return "".join(out), y + LEGEND_ROW
