"""Lays a chart out, whole or with some kinds of box switched off, and keeps each layout so it is made once."""
import itertools
import json

import SystemArrowService as arrow_layout
import SystemColorService as colors
import SystemLineService as line_layout
import SystemNetworkService as network
import SystemRingService as rings
from SystemBoxService import KINDS, PAD, TITLE_H, box_kinds, box_size, center, fold, head_size, prune, ring_boxes, rows_of, words_at
from SystemGridService import grid
from SystemOverlapService import overlaps


class Groups:
    """What stands beside the boxes of one chart, for the layouts to measure and place with them (SystemRingService.py)."""
    def __init__(self, nodes, edges):
        self.nodes, self.edges = nodes, [e for e in edges if e.get("ring")]

    def measure(self, name, sides=None):
        return rings.measure(self.nodes, self.edges, name, box_size, sides)

    def stand(self, name, x, y):
        rings.stand(self.nodes, name, x, y, box_size)

    def fixed(self):
        """(place and size of each box in a group, their arrows, the arrows' paths)."""
        paths = []
        for edge in self.edges:
            ends = rings.ring_path(self.nodes, edge, box_size, head_size)
            paths.append({"d": arrow_layout.polyline(ends), "points": arrow_layout.sampled(ends), "segments": [tuple(ends)], "ends": ends})
        held = {name: (center(node), box_size(node)) for name, node in self.nodes.items() if node.get("host")}
        return {**held, **ring_boxes(self.nodes)}, self.edges, paths


def apart_from_groups(nodes, edges):
    """The boxes the layout places itself, and the arrows it draws between them."""
    return {name: node for name, node in nodes.items() if not node.get("host")}, [e for e in edges if not e.get("ring")]


LAID = {}
# How each whole chart came to be laid out, so a mix of switches keeps that way and its boxes move least.
WAYS = {}


def geometry(drawing, hide=frozenset()):
    """The chart laid out (`laid_out`), once for each chart and mix of hidden kinds however often it is asked for."""
    chart = json.dumps([drawing["nodes"], drawing["edges"], drawing.get("keep", "low")])
    key = chart, frozenset(hide)
    if hide and chart not in WAYS:
        geometry(drawing)
    if key not in LAID:
        *LAID[key], way = laid_out(drawing, hide, WAYS.get(chart))
        WAYS.setdefault(chart, way)
    return LAID[key]


def lay_out(work):
    """One chart laid out, with every mix of its switches when asked, as what LAID and WAYS then hold."""
    drawing, mixes = work
    LAID.clear()
    WAYS.clear()
    if mixes:
        views(drawing)
    else:
        geometry(drawing)
    return LAID, WAYS


def laid_out(drawing, hide, first=None):
    """(boxes, arrows, width, floor, paths, steps, way): the chart laid out as a line when its flows make one (SystemLineService.py),
    otherwise on the grid its entry gives. Each path is its SVG `d`, its label point and points along it.
    `first` is the way to try before the others, and `way` the one taken."""
    nodes, edges = network.parts(drawing)
    for node in nodes.values():
        node["label"] = rings.folded(node["label"])
    nodes, edges = fold(nodes, rings.close(nodes, edges), colors.roles(nodes, edges)[0])
    edges = rings.attach(nodes, edges, colors.roles(nodes, edges)[0])
    # `hide` names kinds of box the page has switched off (KINDS): those boxes and their arrows are left out, with any
    # box they leave cut off from the stock, and the rest close up.
    if hide:
        for node in nodes.values():
            if node.get("loops"):
                # It keeps its width, so the rows left keep theirs; only its height closes up.
                node["wide"] = box_size(node)[0]
                if node["kind"] in colors.GATE:
                    node["tall"] = box_size(node)[1]
                node["loops"] = prune(node["loops"], hide)
    boxes, _ = colors.roles(nodes, edges)
    kept = colors.KEPT[drawing.get("keep", "low")]
    free, main = apart_from_groups(nodes, edges)
    steps = line_layout.numbered(nodes, line_layout.steps_of(free, main) or [])
    turn = itertools.count(1)
    for name, node in nodes.items():
        if node["kind"] == "valve":
            continue
        if node["kind"] in colors.GATE:
            node["tag"] = "A Gate" if node["kind"] == "gate" else "A Missing Gate"
            continue
        node["tag"] = ((f"Step {steps[name]} · " if name in steps else "") + colors.BOX[boxes[name]]
                       + (f": {kept}" if boxes[name] == "stock" else "") + (f' · {node["says"]}' if node.get("docked") else ""))
        if boxes[name] == "loop":
            # A loop beside its box wears its number inside the ring its arrows make; any other says it in its heading.
            node["turn"] = f"Loop {next(turn)}"
            if not node.get("host"):
                node["tag"] = node["tag"].replace(colors.BOX["loop"], f'{node["turn"]} · {colors.BOX["loop"]}')
    # Every box keeps its words; the page slides a box whose rows a switch hides, and its rows, to their new places.
    if hide:
        gone = {name for name, held in box_kinds(nodes, boxes).items() if hide & set(held)}
        nodes = {name: node for name, node in nodes.items() if name not in gone}
        edges = [e for e in edges if e["from"] not in gone and e["to"] not in gone]
        # A box the hidden ones leave with no way along the arrows to the stock is hidden too, so nothing stands alone.
        kept, todo = set(), [name for name, node in nodes.items() if node["kind"] == "stock"]
        while todo:
            name = todo.pop()
            if name not in kept:
                kept.add(name)
                todo += [e["to"] if e["from"] == name else e["from"] for e in edges if name in (e["from"], e["to"])]
                todo += [n for n, node in nodes.items() if node.get("docked") and node["host"] == name]
        nodes = {name: node for name, node in nodes.items() if name in kept}
        edges = [e for e in edges if e["from"] in kept and e["to"] in kept]
    free, main = apart_from_groups(nodes, edges)
    held = Groups(nodes, edges)
    # The arrows of the groups come last, in the order their paths do.
    edges = main + held.edges
    laid = line_layout.lay(free, main, box_size, TITLE_H, PAD, lambda paths: overlaps(nodes, edges, paths), held, first)
    if laid:
        return nodes, edges, laid["width"], laid["floor"], laid["paths"], laid["steps"], laid["way"]
    if not hide:
        *laid, way = grid(free, main, held)
        return (nodes, edges, *laid, {}, way)
    # On the grid, the columns and rows left with no box close up, unless that sends an arrow through a box or a label
    # onto one: then only the rows close, or only the columns, or neither.
    where = {name: (node["c"], node["r"]) for name, node in free.items()}
    for axes in (("c", "r"), ("r",), ("c",), ()):
        for name, node in free.items():
            node["c"], node["r"] = where[name]
        for axis in axes:
            at = {v: i for i, v in enumerate(sorted({node[axis] for node in free.values()}))}
            for node in free.values():
                node[axis] = at[node[axis]]
        width, floor, paths, way = grid(free, main, held, first)
        if not overlaps(nodes, edges, paths):
            break
    return nodes, edges, width, floor, paths, {}, way


def crossings(drawing, hide=frozenset()):
    """Every arrow that runs through a box it does not join or along another arrow, every arrow label that sits on a box, and
    every label that covers another, on the whole chart or with the kinds in `hide` switched off."""
    nodes, edges, _, _, paths, _ = geometry(drawing, hide)
    return overlaps(nodes, edges, paths)


def edge_key(edge):
    return edge["from"], edge["to"], edge["label"], edge["kind"]


def views(drawing):
    """How the chart lays out under every mix of switched-off kinds it has, for the page to move to as the reader switches.
    Per mix: width, floor, kept boxes' places, kept arrows' paths and label points by place on the whole chart, step numbers."""
    nodes, edges = network.parts(drawing)
    held = box_kinds(nodes, colors.roles(nodes, edges)[0])
    # A kind this chart has no box of makes no mix of its own.
    have = [key for key, _, _ in KINDS if any(key in kinds for kinds in held.values())]
    # An arrow's number is the one draw() gives it: its place once the loops are folded into their boxes, not before.
    place = {edge_key(e): i for i, e in enumerate(geometry(drawing)[1])}
    whole = {name: box_size(node)[1] for name, node in geometry(drawing)[0].items()}
    whole.update({loop["id"]: height for node in geometry(drawing)[0].values() for loop, _, _, _, height in rows_of(node)})
    middle = {name: words_at(node) for name, node in geometry(drawing)[0].items()}
    found = {}
    for size in range(len(have) + 1):
        for hide in itertools.combinations(have, size):
            laid, ways, width, floor, paths, steps = geometry(drawing, frozenset(hide))
            # A box is placed by its top, so its heading and rows keep their place in it when it shrinks; a row by its corner.
            rows = [row for node in laid.values() for row in rows_of(node)]
            tall = {name: box_size(node)[1] for name, node in laid.items()}
            tall.update({loop["id"]: height for loop, _, _, _, height in rows})
            found[",".join(hide)] = {
                "w": width, "f": floor,
                "n": {**{name: [round(center(node)[0], 1), round(center(node)[1] - tall[name] / 2 + whole[name] / 2, 1)]
                         for name, node in laid.items()},
                      **{loop["id"]: [round(x, 1), round(y, 1)] for loop, x, y, _, _ in rows}},
                "h": {name: round(h, 1) for name, h in tall.items() if abs(h - whole[name]) > 0.5},
                "m": {name: round(words_at(node) - middle[name], 1) for name, node in laid.items() if abs(words_at(node) - middle[name]) > 0.5},
                "e": {place[edge_key(e)]: [path["d"], round(path["label"][0], 1), round(path["label"][1], 1)]
                      for e, path in zip(ways, paths)},
                "s": steps}
    return found
