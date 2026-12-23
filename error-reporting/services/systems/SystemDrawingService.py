#!/usr/bin/env python3
"""Draws every system in systems.json, builds the Systems Index page and counts what is out of date.

  SystemDrawingService.py build            write drawings/<slug>.svg, drawings/overview.svg and drawings/prior/<slug>-<date>.svg
  SystemDrawingService.py chat <name>      print one stored chart (a slug, overview, or a prior's file name) exactly as its file
                                           holds it; exit 1 when the file is not what systems.json gives, and print what `main`
                                           holds when this checkout has fallen behind it
  SystemDrawingService.py png <name>       make the chart `chat` prints a PNG and print its path, for showing in the chat
  SystemDrawingService.py check            print `systems: N undrawn: N undated: N unchecked: N overcap: N unordered: N unworded: N undefined: N crossed: N unlinked: N
                                           unowned: N unpublished: N stale: N untested: N` on one line; exit 1 unless every count but untested is 0
  SystemDrawingService.py door             the counts a pull request must leave at 0, the ones its own change can break, and
                                           `selfchecked` (a chart the change both edits and dates) and `unrecorded` (a system that works
                                           differently with no new prior, or a box reworded in `now` alone), both compared with
                                           SYSTEMS_BASE (default: where the branch left origin/main)
  SystemDrawingService.py page <out.html>  write the Systems Index page: the directory of systems, and a view each for the overview, the network and every system
  SystemDrawingService.py stamp            record that the page as it builds now is the one published
"""
import collections
import concurrent.futures
import datetime
import hashlib
import html
import itertools
import json
import os
import pathlib
import re
import subprocess
import sys

import SystemColorService as colors
import SystemLineService as line_layout
import SystemNetworkService as network
import SystemPictureService as pictures
import SystemRegistryService as register
import SystemRingService as rings

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "systems.json"
DRAWINGS = HERE / "drawings"
# Charts that name a private system: they are kept out of the repository, at the path they would have in it.
PRIVATE_DRAWINGS = register.PRIVATE / DRAWINGS.relative_to(register.REPO)
# Days a chart may go undated: the judge compares each one twice a day, and one whose Mac files it cannot read waits.
CHECK_DAYS = 15
PUBLISHED = HERE / "published.txt"
MAX_PRIOR, MAX_APART = 3, 2
# Feedback loops one chart may hold, so a new one replaces the weakest rather than piling up beside it.
MAX_CHECKS = 8
# Gates stand on the line itself rather than beside it, so they have a cap of their own.
MAX_GATES = 4
# What a chart says. A change to any of these needs a second reader before its `checked` date moves.
CHART_FIELDS = ("now", "goal", "stock", "keep")
REPO = HERE.parents[2]
# Checkouts of the other repos an entry may name as <repo>:<path>, on the Mac or the Pi.
CHECKOUTS = {"sunday": [pathlib.Path(p).expanduser() for p in ("~/Development/GitHub/AI/sunday", "~/work/sunday")]}
# A `files` path that a run writes, so it may not exist yet: "<path> (made by a run)".
RUN_MADE = " (made by a run)"
# What an entry writes in front of a path the Pi holds, and the note some paths carry after them.
PI_HELD = "pi:"
ANNOTATION = re.compile(r" \(.*\)$")

CELL_W, CELL_H, BOX_H, BOX_MAX, PAD, TITLE_H = 300, 136, 54, 244, 24, 46
# The most a tool's ends are rounded: on a tall one a full half circle would cut off its first and last words.
ROUND = 56
# Height of the line at the top of a box that names what the box is.
TAG_H = 15
# The valve drawn on a flow where feedback loops open or hold it: (width, height) of the space it takes on the line.
VALVE = (34, 32)
# What the page cuts off the top of a chart: it heads each chart with the system's name, so the chart does not repeat it.
HEAD = 30


def theme(uid):
    """A stored chart's own colors, the page's on white or on black by the viewer's theme, so it reads the same in a chat as on the page."""
    light, dark, own = colors.css(), colors.css(dark=True), f".chart-{uid}"
    return (f"<style>{own} {{ {light} }} @media (prefers-color-scheme: dark) {{ {own} {{ {dark} }} }} "
            f"[data-mode=light] {own}, [data-theme=light] {own} {{ {light} }} "
            f"[data-mode=dark] {own}, [data-theme=dark] {own} {{ {dark} }}</style>")


def loop_size(loop):
    """(width, height) of a feedback loop drawn as a row inside the box it points at, with any loop it holds in turn."""
    lines = loop["label"].split("\n")
    inner = [loop_size(held) for held in loop["loops"]]
    width = max(len(lines[0]) * 7.0, *(len(line) * 5.7 for line in lines), len(loop["tag"]) * 5.5 + 28) + 24
    width = max([width] + [w + 16 for w, _ in inner])
    return width, 24 + 15 + 13.5 * (len(lines) - 1) + 8 + sum(h + ROW_GAP for _, h in inner)


def head_size(node):
    lines, tag = node["label"].split("\n"), node.get("tag", "")
    if node.get("pill"):
        # A tool is wide and low: its mark at one round end, its words beside it from the left.
        words = max(len(lines[0]) * 7.2, len(tag) * 5.9, *(len(line) * 5.7 for line in lines))
        return int(words) + rings.MARK_ROOM + rings.END_ROOM, 48 + 14 * (len(lines) - 1)
    width = max(124, int(len(tag) * 6 + 46), min(BOX_MAX, int(max(len(lines[0]) * 7.7, *(len(line) * 6.1 for line in lines))) + 32))
    height = BOX_H if len(lines) <= 2 else BOX_H + 15 * (len(lines) - 2)
    return width, height + TAG_H * bool(tag)


def row_block(node):
    """(width, height, cells) of the rows in a box, one under another in run order, each as wide as the widest. Each cell is
    (row, dx, dy, width, height) from the corner of the block."""
    loops = node.get("loops", [])
    if not loops:
        return 0, 0, []
    sizes = [loop_size(loop) for loop in loops]
    wide = max(w for w, _ in sizes)
    cells, y = [], 0
    for loop, (_, tall) in zip(loops, sizes):
        cells.append((loop, 0, y, wide, tall))
        y += tall + ROW_GAP
    return wide, y, cells


def box_size(node):
    if node["kind"] == "valve":
        return VALVE
    width, height = head_size(node)
    block_w, block_h, _ = row_block(node)
    if block_w:
        # A tool's round ends take more room beside its rows and under them.
        width, height = max(width, block_w + 20 + 40 * bool(node.get("pill"))), height + block_h + 4 + 10 * bool(node.get("pill"))
    if node["kind"] in colors.GATE:
        # Its words sit between its long top and bottom, with a point out past them at each side.
        width, height = width + 2 * colors.SLANT, max(height, node.get("tall", 0))
    return int(max(width, node.get("wide", 0))), int(max(height, node.get("stretch", 0)))


def words_at(node):
    """How far below a box's top the middle of its words is. A box taller than what it holds, for the loops beside it, keeps
    its words and its rows together in its middle."""
    height, head = box_size(node)[1], head_size(node)[1]
    if not node.get("loops"):
        return height / 2
    return head / 2 + max(0, height - box_size(dict(node, stretch=0))[1]) / 2


def loop_kinds(loop):
    """The kinds a row answers to on the page's switches, as a box would (KINDS)."""
    return ["system"] * bool(loop["links"]) + [loop["kind"]]


def prune(loops, hide):
    """The rows left once the kinds in `hide` are switched off: a hidden row takes the rows inside it with it."""
    return [dict(loop, loops=prune(loop["loops"], hide)) for loop in loops if not hide & set(loop_kinds(loop))]


def rows_of(node):
    """Every row inside a box, nested ones too: (row, x, top, width, height), from the box's place and size."""
    found = []
    (cx, cy), (w, h) = center(node), box_size(node)

    def walk(loops, x, y, width):
        for loop in loops:
            height = loop_size(loop)[1]
            found.append((loop, x, y, width, height))
            inside(loop, x, y, width)
            y += height + ROW_GAP

    def inside(loop, x, y, width):
        walk(loop["loops"], x + 8, y + 24 + 15 + 13.5 * (len(loop["label"].split("\n")) - 1) + ROW_GAP, width - 16)
    block_w, _, cells = row_block(node)
    left, top = cx - block_w / 2, cy - h / 2 + words_at(node) + head_size(node)[1] / 2
    for loop, dx, dy, width, height in cells:
        found.append((loop, left + dx, top + dy, width, height))
        inside(loop, left + dx, top + dy, width)
    return found


ROW_GAP = 6


def fold(nodes, edges, roles):
    """Each missing loop whose arrows all point at one box becomes a numbered row in it, and its arrow goes: it does not go
    round, so it has no place beside the box. Rows follow the entry's loop order, the order they would run."""
    order = {name: i for i, name in enumerate(nodes)}
    while True:
        # An arrow that aims at a valve, or a loop that points at more than one box, stays an arrow.
        leaf = next((name for name, node in nodes.items() if node["kind"] == "miss"
                     and not any(e["to"] == name for e in edges)
                     and len({e["to"] for e in edges if e["from"] == name}) == 1
                     and all(e["kind"] in ("info", "miss") for e in edges if e["from"] == name)
                     and nodes[next(e["to"] for e in edges if e["from"] == name)]["kind"] != "valve"), None)
        if leaf is None:
            break
        edge = next(e for e in edges if e["from"] == leaf)
        node = nodes.pop(leaf)
        edges.remove(edge)
        held = nodes[edge["to"]].setdefault("loops", [])
        held.append(dict(node, role=roles[leaf], verb=edge["label"], loops=node.get("loops", [])))
        held.sort(key=lambda loop: order[loop["id"]])
    def number(loops):
        for i, loop in enumerate(loops, 1):
            loop["tag"] = f"{i} · {colors.BOX.get(loop['role'], 'A Feedback Loop')} · {loop['verb']}"
            number(loop["loops"])
    for node in nodes.values():
        number(node.get("loops", []))
    return nodes, edges


def center(node):
    if "x" in node:
        return node["x"], node["y"]
    return PAD + node["c"] * CELL_W + CELL_W / 2, TITLE_H + node["r"] * CELL_H + CELL_H / 2


# What a reader can switch off on the page, by what a box is: another system, a feedback loop, a missing loop, a tool or a parameter.
KINDS = (("system", "Other Systems", "var(--system)"), ("check", "Feedback Loops", "var(--loop)"),
         ("miss", "Missing Loops", "var(--miss)"), ("help", "Tools", "var(--help)"),
         ("param", "Parameters", "var(--param)"))


def box_kinds(nodes, boxes):
    """Each box's kinds a reader can switch off. A box can be two at once, such as a feedback loop that is another system.
    The stock and the boxes that add to or take from it never switch off, so the main line always reads end to end."""
    found = {}
    for name, node in nodes.items():
        kind, moves = node["kind"], boxes[name] in ("in", "out")
        if kind in colors.GATE:
            # A gate stands on the main line, so no switch hides it.
            found[name] = []
            continue
        found[name] = (["system"] * (bool(node["links"]) and boxes[name] not in ("stock", "in", "out", "miss", "param"))
                       + [kind] * (kind in ("check", "miss") and not moves) + [boxes[name]] * (boxes[name] in ("help", "param")))
    return found


# The least room kept clear beside a box (across, down) on the grid, half of the least gap between two boxes, so arrows and
# their labels always have space between them.
GAP = (32, 26)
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
            paths.append({"d": line_layout.polyline(ends), "points": line_layout.sampled(ends), "segments": [tuple(ends)], "ends": ends})
        held = {name: (center(node), box_size(node)) for name, node in self.nodes.items() if node.get("host")}
        return {**held, **ring_boxes(self.nodes)}, self.edges, paths


def ring_boxes(nodes):
    """The room each loop beside a box takes between the two, by a name of its own."""
    return {f"the ring of {name}": rings.ring_box(nodes, name, box_size, head_size) for name, node in nodes.items()
            if node.get("host") and not node.get("docked")}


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


def lay_out_all():
    """Lays out every stored chart on all the machine's cores before they are asked for one at a time."""
    # The page has the switches of each system's chart and of the one before it, so those two need every mix.
    drawings = [(drawing, age < 2) for system in load() for age, (_, drawing) in enumerate(drawings_of(system))] + [(overview_drawing(), True)]
    # Without the private systems a chart loses its links to them, which can change its layout.
    drawings += [(drawing, False) for drawing in public_charts().values() if (drawing, True) not in drawings and (drawing, False) not in drawings]
    with concurrent.futures.ProcessPoolExecutor() as pool:
        for laid, ways in pool.map(lay_out, drawings, chunksize=2):
            LAID.update(laid)
            WAYS.update(ways)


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


# The ways a grid can fold, each as (the column a box goes to, how far down its row it drops) from the column its entry gives:
# as given, columns dropping by turns so they stand under the ones beside them, and two columns into one.
LEVEL = 0
# The clutter past which a grid is cramped, and the heights it then tries adding between its rows.
CRAMPED, AIR = 0.58, (36, 60)
FOLDS = ((lambda c: c, lambda c: 0), (lambda c: c, lambda c: int(c) % 2), (lambda c: c, lambda c: (int(c) + 1) % 2), (lambda c: c, lambda c: int(c) // 2),
         (lambda c: c, lambda c: int(c)), (lambda c: int(c) // 2, lambda c: int(c) % 2), (lambda c: (int(c) + 1) // 2, lambda c: int(c) % 2),
         (lambda c: min(int(c), 3 - int(c)) if c < 4 else 2, lambda c: int(c) // 2))


def grid(nodes, edges, held, first=None):
    """The grid laid out each way `gridded` knows, by whichever crosses least and then costs its reader the least room, and which
    way that is. `first` is the way to take without weighing the others when it has no fault."""
    asked, best = {name: (node["c"], node["r"]) for name, node in nodes.items()}, None

    def way(fold, snug, air):
        across, drop = FOLDS[fold]
        keys = {name: (r, drop(c)) for name, (c, r) in asked.items()}
        rows = {key: i for i, key in enumerate(sorted(set(keys.values())))}
        columns = {c: i for i, c in enumerate(sorted({across(c) for c, _ in asked.values()}))}
        for name, node in nodes.items():
            node["c"], node["r"] = asked[name] if fold == LEVEL else (columns[across(asked[name][0])], rows[keys[name]])
        return gridded(nodes, edges, held, snug, air)
    places = lambda: {name: (center(node), box_size(node)) for name, node in held.nodes.items() if not node.get("docked")}
    ways = [(LEVEL, True, 0), (LEVEL, False, 0)] + [(fold, True, 0) for fold in range(1, len(FOLDS))]
    if any(node["kind"] == "valve" for node in nodes.values()):
        ways = ways[:2]
    ways[:0] = [first] if first else []
    for one in ways:
        laid = way(*one)
        mess = line_layout.clutter(edges + held.edges, laid[2], places())
        score = (len(overlaps(held.nodes, edges + held.edges, laid[2])), line_layout.room_of(*laid[:2]) * (1 + mess))
        if best is None or score < best[0]:
            best = (score, one, mess)
        if one == first and not score[0]:
            break
        if one == ways[-1] and not one[2] and best[2] > CRAMPED:
            # Even the best of them is cramped, so it tries them again with more height between the rows.
            ways += [(fold, snug, more) for more in AIR for fold, snug, _ in ways[bool(first):]]
    # The boxes keep the places of the layout made last, so the best one is made again.
    if one != best[1]:
        laid = way(*best[1])
    for name, node in nodes.items():
        node["c"], node["r"] = asked[name]
    return *laid, best[1]


def gridded(nodes, edges, held, snug, air=0):
    """(width, floor, paths) of a chart on the grid its boxes' columns and rows give. A column or row is as wide or tall as
    its biggest box needs, so a box that holds its feedback loops keeps the room around it a smaller box would have.
    `air` is height added between the rows, for arrows that need it to turn and carry their labels."""
    # Two boxes side by side leave no room for more than the Yes on the arrow between them.
    for edge in edges:
        if edge.get("made") and edge["label"].startswith("Yes"):
            edge["label"] = "Yes"
    reach = {name: held.measure(name) for name in nodes}
    size = {name: (width, height) for name, (_, width, _, height) in reach.items()}

    def axis(key, cell, box, start):
        whole = sorted({int(node[key]) for node in nodes.values() if node[key] == int(node[key])})
        # Every box keeps at least GAP clear on each side of it, so an arrow and its label fit between any two.
        span = {i: max([cell + max([0] + [size[n][box] - head_size(node)[box] for n, node in nodes.items()
                                          if node[key] == i and node["kind"] != "valve"])]
                       + [size[n][box] + 2 * GAP[box] for n, node in nodes.items() if node[key] == i and node["kind"] != "valve"])
                for i in range(int(max(whole)) + 1)}
        mids, at = {}, start
        for i in range(int(max(whole)) + 1):
            # What stands beside a box widens its column on that side, and the boxes of a column keep their middles in line.
            before, after = [max([span[i] / 2] + [size[n][0] / 2 + reach[n][side] + GAP[0] for n, node in nodes.items()
                                                  if box == 0 and node[key] == i and (reach[n][0] or reach[n][2])]) for side in (0, 2)]
            mids[i] = at + before
            if box == 0 and snug and i:
                # A column stands only as far out as the boxes on its own rows need.
                mids[i] = max([mids[i - 1] + cell] + [mids[int(o["c"])] + size[m][0] / 2 + reach[m][2] + 2 * GAP[0] + size[n][0] / 2 + reach[n][0]
                                                      for n, node in nodes.items() if node["c"] == i for m, o in nodes.items()
                                                      if o["c"] < i and o["c"] == int(o["c"]) and o["r"] == node["r"]])
            at = max(at if snug else 0, mids[i] + after) + air * box
        # A valve sits between two whole places, so it takes the point between their centers.
        place = lambda v: mids[int(v)] if v == int(v) else mids[int(v)] + (mids[int(v) + 1] - mids[int(v)]) * (v - int(v))
        return place, at
    across, right = axis("c", CELL_W, 0, PAD)
    down, bottom = axis("r", CELL_H, 1, TITLE_H)
    for node in nodes.values():
        node["x"], node["y"] = across(node["c"]), down(node["r"])
    for name, node in nodes.items():
        held.stand(name, node["x"], node["y"])
    inside, ringed, ways = held.fixed()
    box = {**{name: (center(node), size[name]) for name, node in nodes.items()}, **inside}
    paths, taken = [], [run for way in ways for run in way["segments"]]
    for edge in edges:
        paths.append(orthogonal(edge, box, (48, TITLE_H - 4, right + PAD - 48, bottom - 4), taken))
        taken += paths[-1]["segments"]
    spread(paths, edges, box)
    edges, paths = edges + ringed, paths + ways
    line_layout.apart(paths, edges, box, (PAD / 2, TITLE_H - 4, right + PAD / 2, bottom - 4))
    # A label sits on its arrow, on the longest level run first, and never on a box or another label.
    line_layout.labels(paths, edges, box, nodes)
    return int(right + PAD), int(bottom), paths


def orthogonal(edge, box, frame, taken=()):
    """An arrow on the grid in straight runs and square turns: straight across or down when the boxes face each other,
    else one turn, else two, else round the outside."""
    (ax, ay), (aw, ah) = box[edge["from"]]
    (bx, by), (bw, bh) = box[edge["to"]]
    a0, a1, b0, b1 = (ax - aw / 2 - 3, ay - ah / 2 - 3), (ax + aw / 2 + 3, ay + ah / 2 + 3), (bx - bw / 2 - 3, by - bh / 2 - 3), (bx + bw / 2 + 3, by + bh / 2 + 3)
    ways = []
    # Straight, where the two boxes share a stretch of height or of width.
    lo, hi = max(a0[1], b0[1]) + 10, min(a1[1], b1[1]) - 10
    if lo <= hi and (b0[0] > a1[0] or b1[0] < a0[0]):
        y = min(max((ay + by) / 2, lo), hi)
        ways.append([(a1[0] if bx > ax else a0[0], y), (b0[0] if bx > ax else b1[0], y)])
    lo, hi = max(a0[0], b0[0]) + 10, min(a1[0], b1[0]) - 10
    if lo <= hi and (b0[1] > a1[1] or b1[1] < a0[1]):
        x = min(max((ax + bx) / 2, lo), hi)
        ways.append([(x, a1[1] if by > ay else a0[1]), (x, b0[1] if by > ay else b1[1])])
    side_a = a1[0] if bx > ax else a0[0]
    side_b = b0[0] if bx > ax else b1[0]
    end_a = a1[1] if by > ay else a0[1]
    end_b = b0[1] if by > ay else b1[1]
    # One turn: out of a side and down into the top or bottom, or out of the top or bottom and into a side.
    ways.append([(side_a, ay), (bx, ay), (bx, end_b)])
    ways.append([(ax, end_a), (ax, by), (side_b, by)])
    # Two turns: across, down at a point between them, across again; or down, across, down.
    for f in (0.5, 0.3, 0.7, 0.15, 0.85):
        x = side_a + (side_b - side_a) * f
        ways.append([(side_a, ay), (x, ay), (x, by), (side_b, by)])
        y = end_a + (end_b - end_a) * f
        ways.append([(ax, end_a), (ax, y), (bx, y), (bx, end_b)])
    # Round the outside: out the same side of both boxes and back in, farther out each time.
    for d in range(24, 276, 24):
        top, bottom = min(a0[1], b0[1]) - d, max(a1[1], b1[1]) + d
        left, right = min(a0[0], b0[0]) - d, max(a1[0], b1[0]) + d
        ways += [[(ax, a0[1]), (ax, top), (bx, top), (bx, b0[1])], [(ax, a1[1]), (ax, bottom), (bx, bottom), (bx, b1[1])],
                 [(a0[0], ay), (left, ay), (left, by), (b0[0], by)], [(a1[0], ay), (right, ay), (right, by), (b1[0], by)]]
    # Round a box standing in the band between the two ends: out of a side, along the clear lane above or below
    # that box, past it, and back in.
    for name, ((cx, cy), (cw, ch)) in box.items():
        if name in (edge["from"], edge["to"]):
            continue
        # Only a box the arrow has to get past: one standing across the width between the ends and level with them.
        if cx + cw / 2 <= min(ax, bx) or cx - cw / 2 >= max(ax, bx):
            continue
        if cy + ch / 2 + 4 < min(a0[1], b0[1]) or cy - ch / 2 - 4 > max(a1[1], b1[1]):
            continue
        # Rounding the outside only ever goes straight up or down from each end's middle, so a box directly above
        # or below either end shut every way round one in the middle, and the arrow was drawn through it.
        near, far = (cx - cw / 2, cx + cw / 2) if bx > ax else (cx + cw / 2, cx - cw / 2)
        x1, x2 = (side_a + near) / 2, (far + side_b) / 2
        for out in (0.5, 1, 1.5):
            for lane in (cy - ch / 2 - GAP[1] * out, cy + ch / 2 + GAP[1] * out):
                # Out of a side and back into a side; or out of the top or bottom at one end and into a side.
                ways.append([(side_a, ay), (x1, ay), (x1, lane), (x2, lane), (x2, by), (side_b, by)])
                ways.append([(ax, end_a), (ax, lane), (x2, lane), (x2, by), (side_b, by)])
                ways.append([(side_a, ay), (x1, ay), (x1, lane), (bx, lane), (bx, end_b)])

    def hits(points):
        found = 0
        for name, ((cx, cy), (w, h)) in box.items():
            if name in (edge["from"], edge["to"]):
                # The ends may touch their own boxes only where they leave and arrive.
                found += line_layout.meets(points, cx, cy, w / 2 - 1, h / 2 - 1)
            else:
                found += line_layout.meets(points, cx, cy, w / 2 + 4, h / 2 + 4)
        return found

    def stubby(points):
        """Whether the last run is too short to show the arrow's head and some line behind it."""
        (x1, y1), (x2, y2) = points[-2:]
        return abs(x2 - x1) + abs(y2 - y1) < line_layout.HEAD

    def tight(points):
        """How many boxes it does not join it runs close along, where it would look like their edge."""
        return sum(line_layout.meets(points, cx, cy, w / 2 + 12, h / 2 + 12) for name, ((cx, cy), (w, h)) in box.items() if name not in (edge["from"], edge["to"]))

    def length(points):
        # Rounded, so two ways of one length tie on every version of Python and the first of them is taken.
        return round(sum(abs(x2 - x1) + abs(y2 - y1) for (x1, y1), (x2, y2) in zip(points, points[1:])), 3)
    # A way that leaves the chart's frame is no way at all.
    ways = [w for w in ways if all(frame[0] <= x <= frame[2] and frame[1] <= y <= frame[3] for x, y in w)] or ways
    def shared(points):
        """How far the way runs along an arrow already drawn, and how many it crosses."""
        along_, across = 0, 0
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            for (u1, v1), (u2, v2) in taken:
                if y1 == y2 and v1 == v2 and abs(y1 - v1) < line_layout.APART:
                    along_ += max(0, min(max(x1, x2), max(u1, u2)) - max(min(x1, x2), min(u1, u2)))
                elif x1 == x2 and u1 == u2 and abs(x1 - u1) < line_layout.APART:
                    along_ += max(0, min(max(y1, y2), max(v1, v2)) - max(min(y1, y2), min(v1, v2)))
                elif y1 == y2 and u1 == u2:
                    across += min(x1, x2) < u1 < max(x1, x2) and min(v1, v2) < y1 < max(v1, v2)
                elif x1 == x2 and v1 == v2:
                    across += min(u1, u2) < x1 < max(u1, u2) and min(y1, y2) < v1 < max(y1, y2)
        return along_ > 8, across
    # Of the ways through no box, the fewest turns and crossings, then the shortest, off the runs of arrows already drawn;
    # with none clear, the one through the fewest boxes.
    best = min(ways, key=lambda points: (hits(points), *(lambda o, c: (o, c + len(points) + 2 * stubby(points) + 2 * tight(points)))(*shared(points)), length(points)))
    if hits(best):
        # None of the plain ways is clear, so it finds one between the boxes.
        doors = lambda cx, cy, lo, hi: [((lo[0], cy), (-1, 0)), ((hi[0], cy), (1, 0)), ((cx, lo[1]), (0, -1)), ((cx, hi[1]), (0, 1))]
        best = line_layout.through(doors(ax, ay, a0, a1), doors(bx, by, b0, b1), box, frame) or best
    return {"d": line_layout.polyline(best), "points": line_layout.sampled(best), "segments": list(zip(best, best[1:])), "ends": best}


def spread(paths, edges, box):
    """Arrows that leave or reach the same side of a box are spread along it in the order of their other ends, so none
    lie on top of each other there."""
    def side(name, end):
        (cx, cy), (w, h) = box[name]
        x, y = end
        return min((abs(x - (cx - w / 2 - 3)), "left"), (abs(x - (cx + w / 2 + 3)), "right"),
                   (abs(y - (cy - h / 2 - 3)), "top"), (abs(y - (cy + h / 2 + 3)), "bottom"))[1]
    groups = collections.defaultdict(list)
    for i, (edge, path) in enumerate(zip(edges, paths)):
        pts = path["ends"]
        groups[(edge["from"], side(edge["from"], pts[0]))].append((i, 0, pts[1]))
        groups[(edge["to"], side(edge["to"], pts[-1]))].append((i, -1, pts[-2]))
    for (name, where), members in groups.items():
        if len(members) < 2:
            continue
        (cx, cy), (w, h) = box[name]
        across = where in ("left", "right")
        members.sort(key=lambda m: m[2][1] if across else m[2][0])
        step = min(line_layout.PORT, ((h if across else w) - 24) / (len(members) - 1))
        for k, (i, at, _) in enumerate(members):
            pts = paths[i]["ends"]
            shift = (k - (len(members) - 1) / 2) * step
            near = 1 if at == 0 else -2
            axis = 1 if across else 0
            base = cy if across else cx
            # The end and the corner beside it move together, so the run into the box stays square.
            # A straight arrow moves whole, so it stays straight.
            for j in ((0, 1) if len(pts) == 2 else (at, near)):
                p = list(pts[j])
                p[axis] = base + shift
                pts[j] = tuple(p)
    for path in paths:
        pts = path["ends"]
        path.update(d=line_layout.polyline(pts), points=line_layout.sampled(pts), segments=list(zip(pts, pts[1:])))


def crossings(drawing, hide=frozenset()):
    """Every arrow that runs through a box it does not join or along another arrow, every arrow label that sits on a box, and
    every label that covers another, on the whole chart or with the kinds in `hide` switched off."""
    nodes, edges, _, _, paths, _ = geometry(drawing, hide)
    return overlaps(nodes, edges, paths)


def overlaps(nodes, edges, paths):
    """The crossings of boxes already laid out with their arrows' paths."""
    found = [f'arrow {e["from"]} to {e["to"]} runs along arrow {o["from"]} to {o["to"]}'
             for e, o in line_layout.beside_each_other(edges, paths)]
    held = [*((name, (center(node), box_size(node))) for name, node in nodes.items()), *ring_boxes(nodes).items()]
    for edge, path in zip(edges, paths):
        (lx, ly), half = path["label"], len(edge["label"]) * 2.85 + 6
        for name, ((cx, cy), (w, h)) in held:
            w, h = w / 2, h / 2
            if edge.get("ring") and name.startswith("the ring of "):
                continue
            if name not in (edge["from"], edge["to"]) and any(line_layout.meets(run, cx, cy, w, h) for run in path["segments"]):
                found.append(f'arrow {edge["from"]} to {edge["to"]} runs through {name}')
            if edge["label"] and abs(lx - cx) < w + half and abs(ly - cy) < h + 8:
                found.append(f'label "{edge["label"]}" sits on {name}')
    shown = [(edge["label"], path["label"], len(edge["label"]) * 2.85 + 6) for edge, path in zip(edges, paths) if edge["label"]]
    for k, (words, (x, y), half) in enumerate(shown):
        for other, (ox, oy), other_half in shown[k + 1:]:
            if abs(x - ox) < half + other_half and abs(y - oy) < 16:
                found.append(f'label "{words}" covers label "{other}"')
    return found


def pieces(drawing):
    """The groups of boxes on a chart that no arrow joins to each other: more than one reads as two systems."""
    nodes, edges = network.parts(drawing)
    near = {name: set() for name in nodes}
    for e in edges:
        near[e["from"]].add(e["to"])
        near[e["to"]].add(e["from"])
    groups, seen = [], set()
    for name in nodes:
        if name not in seen:
            group, todo = [], [name]
            while todo:
                at = todo.pop()
                if at not in seen:
                    seen.add(at)
                    group.append(at)
                    todo += near[at]
            groups.append(group)
    return groups


def keyed(nodes, boxes):
    """What a chart's key names: the stock, the six meanings, the valve when the chart has one, another system, and
    another system that adds to the stock or takes from it when the chart has one."""
    moving = [f"link-{role}" for role in ("in", "out") if any(node["links"] and boxes[name] == role for name, node in nodes.items())]
    return ["stock", *colors.ROLES, *[kind for kind in (*colors.GATE, "valve") if any(node["kind"] == kind for node in nodes.values())], "link", *moving]


def key_html(drawing):
    """The key above a chart on the page: each item a small drawing of its own, so the row wraps to the page's width."""
    nodes, edges = network.parts(drawing)
    hues = {role: f"var(--{role})" for role in colors.ROLES}
    items = colors.legend(10 ** 6, 0, hues.get, "var(--soft)", keyed(nodes, colors.roles(nodes, edges)[0]), network.stock_name(drawing),
                          drawing.get("keep", "low"), items=True)
    return '<div class="key">' + "".join(
        f'<svg viewBox="{x} {y - 14} {wide - 10:.0f} 20" width="{(wide - 10) * 1.15:.0f}" height="23">{markup}</svg>'
        for markup, x, y, wide in items) + "</div>"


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


def ring_mark(node, x, y):
    """A feedback loop's number between its two arrows, so the ring they make is named in its middle."""
    wide = len(node["turn"]) * 5.9 + 32
    return (f'<g><rect x="{x - wide / 2:.1f}" y="{y - 10:.1f}" width="{wide:.1f}" height="20" rx="10" '
            f'style="fill:var(--label);stroke:var(--loop);stroke-width:1.2"/>' + colors.mark("loop", x - wide / 2 + 12, y, "var(--loop)", r=7)
            + f'<text x="{x - wide / 2 + 23:.1f}" y="{y + 3.6:.1f}" style="fill:var(--text);font-size:10px;font-weight:600">{node["turn"]}</text></g>')


def pill_words(node, cx, cy, w, hue, other, first, second):
    """A tool's or a parameter's mark at its end and its words beside it. A docked one wears its mark where it meets its box."""
    out, icon, lines = [], "param" if node["kind"] == "param" else "link" if other else "help", node["label"].split("\n")
    left, text = cx - w / 2, cx - w / 2 + rings.MARK_ROOM
    if node.get("docked"):
        right = node["side"] == "right"
        joint = left + rings.TUCK if right else left + w - rings.TUCK
        text = left + rings.MARK_ROOM if right else left + rings.END_ROOM
        node["joint"] = (joint, cy, icon, hue)
    else:
        out.append(colors.mark(icon, left + 26, cy, hue, r=13))
    top = cy - (len(lines) * 14 + 13) / 2 + 9
    out.append(f'<text x="{text:.1f}" y="{top:.1f}" style="fill:{second};font-size:10.5px;font-weight:600;letter-spacing:.02em">{html.escape(node["tag"])}</text>')
    for i, line in enumerate(lines):
        style = f"fill:{first};font-size:12px;font-weight:600" if i == 0 else f"fill:{second};font-size:11px"
        out.append(f'<text x="{text:.1f}" y="{top + 14.5 + i * 14:.1f}" style="{style}">{html.escape(line)}</text>')
    return out


def draw(drawing, inline=False):
    """One SVG for one drawing: black and white, with a hue only where SystemColorService.py gives it a meaning.
    It is colored from CSS variables: a stored chart carries its own, and inline=True takes the page's and leaves its title to the page."""
    uid = drawing["slug"].replace("/", "-")
    nodes, edges, width, floor, paths, steps = geometry(drawing)
    boxes, arrows = colors.roles(nodes, edges)
    kinds = box_kinds(nodes, boxes)
    keep = drawing.get("keep", "low")

    def marked(names, *more):
        """The class that lets the page fade a box or an arrow of a kind the reader switched off."""
        found = list(more) + [f"t-{k}" for k in dict.fromkeys(k for name in names for k in kinds.get(name, []))]
        return f' class="{" ".join(found)}"' if inline and found else ""
    text, soft, label = (f"var(--{k})" for k in ("text", "soft", "label"))
    hues = {role: f"var(--{role})" for role in colors.ROLES}
    key, key_h = colors.legend(width, PAD, hues.get, soft, keyed(nodes, boxes), network.stock_name(drawing), keep)
    # The key is read first, under the title, and the chart starts below it. On the page the key sits above the chart in a
    # row of its own (key_html), so it keeps the page's width when the chart closes up.
    drop = 0 if inline else key_h + 6
    height = floor + drop + 14
    # On the page a chart is set in the page's own type; a stored chart names its own, since a chat gives it none.
    font = "" if inline else "font-family:'SF Pro Text',system-ui,-apple-system,'Segoe UI',sans-serif;"
    own = "" if inline else f' class="chart-{uid}"'
    out = [f'<svg xmlns="http://www.w3.org/2000/svg"{own} viewBox="0 {HEAD * inline} {width} {height - HEAD * inline}" role="img" '
           f'aria-label="{html.escape(drawing["title"])}" style="{font}max-width:{width}px;width:100%;height:auto">']
    if not inline:
        out.append(theme(uid))
    out.append("<defs>" + "".join(
        f'<marker id="{uid}-{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" style="fill:{fill}"/></marker>'
        for name, fill in hues.items())
        # Every box is a card raised on a soft shadow; the shadow takes its strength from the theme.
        + f'<filter id="{uid}-lift" x="-20%" y="-25%" width="140%" height="170%"><feDropShadow dx="0" dy="3" stdDeviation="5" '
          f'style="flood-color:var(--shade)"/></filter>' + "</defs>")
    if not inline:
        out.append(f'<rect width="{width}" height="{height}" style="fill:{label}"/>')
    if not inline:
        out.append(f'<text x="{PAD}" y="27" style="fill:{text};font-size:15px;font-weight:700;letter-spacing:-.01em">'
                   f'{html.escape(drawing["title"])}</text>')
    if inline:
        out.append(f'<g data-head="{HEAD}">')
    else:
        out.append(f'<g transform="translate(0 {TITLE_H + 6})">{key}</g><g transform="translate(0 {drop})">')

    def line_style(kind, hue):
        if kind == "miss":
            return f"fill:none;stroke:{hue};stroke-width:1.3;stroke-dasharray:4 4"
        return f"fill:none;stroke:{hue};stroke-width:{2.4 if kind == 'flow' else 1.6}"

    def corner(x, y, stroke):
        return (f'<path d="M{x:.1f} {y + 7:.1f}L{x + 7:.1f} {y:.1f}M{x + 1.6:.1f} {y:.1f}L{x + 7:.1f} {y:.1f}L{x + 7:.1f} {y + 5.4:.1f}" '
                f'style="fill:none;stroke:{stroke};stroke-width:1.2"/>')

    def row_marks(node):
        """The missing loops drawn as rows inside a box."""
        marks = []
        for loop, x, y, width, rh in rows_of(node):
            meaning = colors.paint(loop["role"], keep)
            hue = hues[meaning]
            held = f' data-n="{html.escape(loop["id"])}" data-in="{html.escape(node["id"])}"'
            # A row sits flat inside its card, tinted with its color; a missing one is a dashed outline.
            if loop["kind"] == "miss":
                look = f"fill:none;stroke:{hue};stroke-width:1.2;stroke-dasharray:4 4"
            elif loop["links"]:
                look, hue = "fill:var(--system);fill-opacity:.09", "var(--system)"
            else:
                look = f"fill:{hue};fill-opacity:.09"
            if inline and loop["links"]:
                go = loop["links"][0] if len(loop["links"]) == 1 else drawing["slug"]
                marks.append(f'<g class="row"{held} data-{"open" if len(loop["links"]) == 1 else "pick"}="{go}" role="link" tabindex="0">')
            elif inline:
                marks.append(f'<g class="row"{held}>')
            marks.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{rh:.1f}" rx="11" style="{look}"/>')
            sign = meaning if meaning in ("good", "bad") else "miss" if loop["kind"] == "miss" else "link" if loop["links"] else "loop"
            marks.append(colors.mark(sign, x + 13, y + 12.5, hue, r=7.5, hollow=loop["kind"] == "miss"))
            marks.append(f'<text x="{x + 25:.1f}" y="{y + 16:.1f}" style="fill:{soft};font-size:9.5px;font-weight:600;'
                       f'letter-spacing:.02em">{html.escape(loop["tag"])}</text>')
            if loop["links"] and sign != "link":
                marks.append(corner(x + width - 15, y + 6, "var(--system)"))
            for i, line in enumerate(loop["label"].split("\n")):
                style = f"fill:{text};font-size:11.5px;font-weight:600" if i == 0 else f"fill:{soft};font-size:10.5px"
                marks.append(f'<text x="{x + width / 2:.1f}" y="{y + 34 + i * 13.5:.1f}" text-anchor="middle" style="{style}">'
                           f'{html.escape(line)}</text>')
            if inline:
                marks.append("</g>")
        return marks

    labels = []
    for at, (edge, role, path) in enumerate(zip(edges, arrows, paths)):
        meaning = colors.paint(role, keep)
        # The half of a flow that runs into its valve is pipe, with no head; the half that leaves it carries the arrow.
        head = "" if edge.get("pipe") else f' marker-end="url(#{uid}-{meaning})"'
        ends = (edge["from"], edge["to"])
        # The page's flow animation reads which boxes an arrow joins and whether it is a flow, feedback or a missing loop's.
        which = (f' data-e="{at}" data-from="{html.escape(ends[0])}" data-to="{html.escape(ends[1])}" data-way="{edge["kind"]}"'
                 if inline else "")
        out.append(f'<path{marked(ends)}{which} d="{path["d"]}" style="{line_style(edge["kind"], hues[meaning])}"{head}/>')
        if edge["label"]:
            labels.append((*path["label"], edge["label"], text, ends, at))

    # A docked tool reaches in behind its box, so it is drawn first.
    for node in sorted(nodes.values(), key=lambda n: not n.get("docked")):
        cx, cy = center(node)
        w, h = box_size(node)
        kind = node["kind"]
        meaning = colors.paint(boxes[node["id"]], keep)
        which = f' data-n="{html.escape(node["id"])}"' if inline else ""
        if kind == "valve":
            out.append((f"<g{which}>" if inline else "") + colors.valve(cx, cy, hues[meaning], text) + ("</g>" if inline else ""))
            continue
        hue, first, second = hues[meaning], text, soft
        # A box that is another system wears that color; its mark keeps the meaning of what it does here. One that adds to
        # the stock or takes from it keeps the green or red of that, with the other system's color on a heavier edge.
        other = bool(node["links"]) and kind not in ("stock", "miss", "param")
        moves = other and boxes[node["id"]] in ("in", "out")
        # Every box is a plain card on a soft shadow; its color is in its mark. The stock is ringed in the color of what
        # fills it, a missing loop is edged with a dashed line, and another system that moves the stock is ringed in that
        # system's color.
        look = f"fill:var(--box);filter:url(#{uid}-lift)"
        if kind in colors.GATE:
            look += f";stroke:{hue};stroke-width:2" + ";stroke-dasharray:5 4" * (kind == "nogate")
        elif kind == "stock":
            look += f";stroke:{hue};stroke-width:2.6"
        elif kind == "miss":
            look += f";stroke:{hue};stroke-width:1.4;stroke-dasharray:4 4"
        elif moves:
            look += ";stroke:var(--system);stroke-width:2.4"
        elif node.get("pill"):
            look += f";stroke:var(--{boxes[node['id']]});stroke-width:1.4"
        if other and not moves:
            hue = "var(--system)"
        if node["links"] and inline:
            # A box for one system opens it; a box for several shows this system's own connections.
            go = node["links"][0] if len(node["links"]) == 1 else drawing["slug"]
            out.append(f'<g{marked([node["id"]], "go")}{which} data-{"open" if len(node["links"]) == 1 else "pick"}="{go}" role="link" tabindex="0">')
        elif inline:
            out.append(f'<g{marked([node["id"]], "box")}{which}>')
        out.append(colors.gate(cx, cy, w, h, look) if kind in colors.GATE else
                   f'<rect x="{cx - w / 2:.1f}" y="{cy - h / 2:.1f}" width="{w}" height="{h}" rx="{5 if kind == "param" else min(h / 2, head_size(node)[1] / 2 + 6, ROUND):.1f}" style="{look}"/>' if node.get("pill") else
                   f'<rect x="{cx - w / 2:.1f}" y="{cy - h / 2:.1f}" width="{w}" height="{h}" rx="14" style="{look}"/>')
        if kind in colors.GATE:
            # The words keep to the width of its long sides.
            w -= 2 * colors.SLANT
        if kind == "param":
            # A parameter is a note: square corners, with the outer top one folded down. The end behind its box stays whole.
            right = not node.get("docked") or node["side"] == "right"
            edge = cx + w / 2 if right else cx - w / 2
            out.append(colors.ear(edge, cy - h / 2, right, hue))
            if node["links"]:
                out.append(corner(edge - 17 if right else edge + 9, cy - h / 2 + colors.EAR + 8, "var(--system)"))
        if node.get("pill"):
            words = pill_words(node, cx, cy - h / 2 + words_at(node), w, hue, other, first, second)
            out += ['<g class="mid">', *words, "</g>"] if inline else words
            if inline:
                out.append("</g>")
            out += row_marks(node)
            continue
        # The box names what it is beside its mark: a check when it helps the goal, an x when it works against it, else
        # the icon of its kind, as on the key. Another system that does neither carries the arrow of a link.
        mx, my = cx - w / 2 + 18, cy - h / 2 + 15
        flows = kind != "stock" and meaning in ("good", "bad")
        icon = ("gate" if kind in colors.GATE else meaning if flows else "stock" if kind == "stock" else "link" if other
                else "miss" if kind == "miss" else "help" if boxes[node["id"]] == "help" else "loop")
        out.append(colors.mark(icon, mx, my, hue, hollow=kind in ("miss", "nogate")))
        tag = html.escape(node["tag"])
        if inline:
            # The step number sits apart, so the page can renumber the steps when a hidden box leaves the line.
            step, _, rest = node["tag"].rpartition(" · ") if node["tag"].startswith("Step ") else ("", "", node["tag"])
            tag = f'<tspan class="st">{html.escape(step + " · " if step else "")}</tspan>{html.escape(rest)}'
        out.append(f'<text x="{cx - w / 2 + 32:.1f}" y="{cy - h / 2 + 18.6:.1f}" style="fill:{second};font-size:10.5px;font-weight:600;'
                   f'letter-spacing:.02em">{tag}</text>')
        if node["links"] and icon != "link":
            out.append(corner(cx + w / 2 - 16, cy - h / 2 + 7, "var(--system)" if other else first))
        lines = node["label"].split("\n")
        hy = cy - h / 2 + words_at(node)
        # Words in the middle of a box that opens for the loops beside it move with its middle on the page.
        if inline:
            out.append('<g class="mid">')
        top = hy - (len(lines) - 1) * 7.5 + 4 + TAG_H / 2
        for i, line in enumerate(lines):
            style = f"fill:{first};font-size:12px;font-weight:600" if i == 0 else f"fill:{second};font-size:11px"
            out.append(f'<text x="{cx:.1f}" y="{top + i * 15:.1f}" text-anchor="middle" style="{style}">{html.escape(line)}</text>')
        if inline:
            out.append("</g>")
        if node.get("host"):
            out.append(ring_mark(node, cx - w / 2 - nodes[node["host"]]["gap"] / 2, cy - h / 2 + head_size(node)[1] / 2))
        if inline:
            out.append("</g>")
        out += row_marks(node)

    for node in nodes.values():
        # The mark where a docked tool meets its box lies over both.
        if node.get("joint"):
            x, y, icon, hue = node["joint"]
            if inline:
                out.append(f'<g{marked([node["id"]])} data-n="{html.escape(node["id"])}">')
            ring = f'style="fill:var(--label);stroke:var(--{boxes[node["id"]]});stroke-width:1.4"/>'
            out.append((f'<rect x="{x - 12:.1f}" y="{y - 12:.1f}" width="24" height="24" rx="4" {ring}' if icon == "param" else
                        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="12" {ring}') + colors.mark(icon, x, y, hue, r=11))
            if inline:
                out.append("</g>")

    for lx, ly, words, fill, ends, at in labels:
        w = len(words) * 5.7 + 12
        if inline:
            out.append(f'<g{marked(ends, "lbl")} data-l="{at}">')
        out.append(f'<rect x="{lx - w / 2:.1f}" y="{ly - 9:.1f}" width="{w:.1f}" height="17" rx="8.5" style="fill:{label}"/>')
        out.append(f'<text x="{lx:.1f}" y="{ly + 3.5:.1f}" text-anchor="middle" style="fill:{fill};font-size:10.5px">{html.escape(words)}</text>')
        if inline:
            out.append("</g>")

    out.append("</g></svg>")
    return "\n".join(out)


# A pull request is judged on what the repository alone holds, whichever computer the door runs on.
SCOPE = {"private": True}


def held():
    """The register this run reads: the private part too, except at the door."""
    return register.registry(SCOPE["private"])


def load():
    return held()["systems"]


def categories():
    """The list's top level: [name, [projects]] pairs in the order the list shows them."""
    return held()["categories"]


def projects():
    """Every project in list order, read from the categories so each project sits in exactly one."""
    return [project for _, members in categories() for project in members]


def by_name(systems, project):
    """A project's systems in order of name."""
    return sorted((s for s in systems if s.get("project") == project), key=lambda s: s["name"].lower())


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


def moment(prior):
    """When a redraw happened, as one value that sorts. `until` is a day, and a day and a time where two redraws share a day."""
    return prior["until"] if "T" in prior["until"] else prior["until"] + "T00:00"


def day_of(prior):
    """The day a prior's `until` names, for a file name, a heading or the page's date."""
    return prior["until"][:10]


def newest_prior(system):
    """A system's newest prior, which is the first in its list. `unordered` counts a list that is in any other order, so
    nothing here has to guess between two redraws that share a day."""
    return (system.get("prior") or [None])[0]


def misordered(system):
    """The priors of a system whose list is not newest first, as one line, or nothing when it is."""
    priors = system.get("prior", [])
    if all(moment(older) < moment(newer) for newer, older in zip(priors, priors[1:])):
        return []
    return [f'{system["slug"]} priors are not newest first: {", ".join(p["until"] for p in priors)}']


def drawings_of(system):
    """(file path relative to drawings/, drawing) for the current drawing and each prior one."""
    now = dict(system["now"], slug=system["slug"], title=system["name"], keep=system.get("keep", "low"))
    yield f'{system["slug"]}.svg', now
    seen = {}
    for prior in system.get("prior", []):
        # Two priors from the same day get -2, -3 on the older ones, so neither overwrites the other.
        seen[day_of(prior)] = seen.get(day_of(prior), 0) + 1
        name = f'{system["slug"]}-{day_of(prior)}' + (f'-{seen[day_of(prior)]}' if seen[day_of(prior)] > 1 else "")
        yield (f'prior/{name}.svg', dict(prior, slug=name, title=f'{system["name"]}, As It Was Until {day_of(prior)}',
                                         keep=system.get("keep", "low")))


def overview_drawing():
    overview = held()["overview"]
    return dict(overview, slug="overview", title=overview["name"])


def stored():
    """Every stored chart as (file path relative to drawings/, drawing): each system's, its priors, and the overview."""
    for system in load():
        yield from drawings_of(system)
    yield "overview.svg", overview_drawing()


def public_charts():
    """The charts the repository's own register gives, by file path."""
    was, SCOPE["private"] = SCOPE["private"], False
    try:
        return dict(stored())
    finally:
        SCOPE["private"] = was


def place(name, drawing, public):
    """Where a chart is kept: in the repository when its own register gives exactly this chart, else in the private folder."""
    return (DRAWINGS if public.get(name) == drawing else PRIVATE_DRAWINGS) / name


def out_of_date(target, drawing):
    return not target.exists() or target.read_text() != draw(drawing) + "\n"


# The path of this directory inside the repository, for naming a blob to `git show`.
SYSTEMS_PATH = "error-reporting/services/systems"
# A network fetch needs longer than a local git command, and `chat` waits on it only once per call.
FETCH_SECONDS = 10


def git_out(*args, timeout=4):
    """The stdout of a git command in this checkout, or None when it fails. Nothing here writes to the checkout."""
    try:
        done = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    return done.stdout if done.returncode == 0 else None


def from_main(path):
    """The drawing `main` holds at drawings/<path>, when this checkout is behind main and its own file differs. Any
    failure (offline, no remote, a detached worktree) returns None, which leaves the checkout's own behaviour."""
    blob = f"{SYSTEMS_PATH}/drawings/{path}"
    mine = (DRAWINGS / path).read_text().strip() if (DRAWINGS / path).exists() else None
    # A checkout behind main passes every local check while printing an old chart. Main is trusted: the landing check
    # fails a pull request whose drawings are not what systems.json gives.
    for ref in ("origin/main", "FETCH_HEAD"):
        if ref == "FETCH_HEAD" and git_out("fetch", "--quiet", "origin", "main", timeout=FETCH_SECONDS) is None:
            return None
        head = (git_out("rev-parse", "HEAD") or "").strip()
        theirs = (git_out("rev-parse", "--verify", f"{ref}^{{commit}}") or "").strip()
        if not head or not theirs or head == theirs:
            continue
        # An ancestor of the ref is behind it; anything else is a branch of its own and keeps its own files.
        if git_out("merge-base", "--is-ancestor", head, theirs) is None:
            continue
        drawn = git_out("show", f"{ref}:{blob}")
        if drawn and drawn.strip() != mine:
            return drawn.strip()
    return None


def chart(name):
    """One stored chart exactly as its file holds it, once the file is what systems.json gives. Only this goes in the chat, as a PNG."""
    found = dict(stored())
    path = next((p for p in (f"{name}.svg", f"prior/{name}.svg") if p in found), None)
    if path is None:
        sys.exit(f"No stored chart is named {name}. A name is a slug in systems.json, overview, or a file name in drawings/prior.")
    target = place(path, found[path], public_charts())
    # A checkout behind main holds an old chart and no local check can see it, so print what main holds instead.
    current = from_main(path) if target.is_relative_to(DRAWINGS) else None
    if current is not None:
        return current
    if out_of_date(target, found[path]):
        sys.exit(f"drawings/{path} is not the chart systems.json gives. Run build first.")
    return target.read_text().strip()


def build():
    public = public_charts()
    wanted = {DRAWINGS / name: drawing for name, drawing in public.items()}
    wanted.update((place(name, drawing, public), drawing) for name, drawing in stored())
    for target, drawing in wanted.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(draw(drawing) + "\n")
    for stale in {*DRAWINGS.rglob("*.svg"), *PRIVATE_DRAWINGS.rglob("*.svg")} - set(wanted):
        stale.unlink()
    print(f"drawings: {len(wanted)}")


# A system's name is only what it is: no brackets and no slash command such as /ship.
NAME_NOISE = re.compile(r"[()\[\]{}]|(^|\s)/\w")

SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "off", "on", "or", "the", "to", "with"}


def title_cased(words):
    parts = words.split()
    return all(not part[0].isalpha() or part[0].isupper() or (index and part in SMALL_WORDS)
               for index, part in enumerate(parts))


# An arrow says what the box it leaves does, in the present tense: "Counts", "Opens a ticket", "Is read".
# The arrow of a missing loop says what does not happen: "Not counted", "No ticket", "Never pruned".
MISSING_WORDS = ("Not", "No", "Never")

# One act has one label on every chart (SYSTEMS.md, Wording). The Failure Door is the box headed
# "Failure Door"; the many boxes that only link to `routine-failure-door` stand for something else
# in their own chart (a watchdog, a sign-in helper, a ticket list) and keep their own labels.
DOOR_HEADING = "Failure Door"
DOOR_LABEL = "Fails"
TICKET_LABEL = "Opens a ticket"
# A label that means opening a ticket: a verb for making one, and the ticket it makes.
OPENS_A_TICKET = re.compile(r"^(Opens|Files|Raises|Mints|Creates|Writes|Adds|Logs|Reports)\b.*\btickets?\b")


def arrow_fault(label, kind, into=None):
    """Why an arrow label breaks the one grammar every chart uses, or None. `into` is the box the
    arrow points at, whose heading decides the two labels that are fixed."""
    if not label:
        return "has no label"
    if not label[0].isupper() or any(mark in label for mark in ".?:;!"):
        return "is not a phrase that starts with a capital and has no stop, colon or question mark"
    first = label.split()[0]
    if kind == "miss":
        return None if first in MISSING_WORDS else 'does not say what does not happen, starting "Not", "No" or "Never"'
    if first in MISSING_WORDS or not (first.endswith("s") or first == "Are"):
        return "does not say what the box it leaves does, starting with a verb such as Counts or Is"
    if door(into) and label != DOOR_LABEL:
        return f'into the {DOOR_HEADING} does not say "{DOOR_LABEL}", the one label for that act'
    if OPENS_A_TICKET.match(label) and label != TICKET_LABEL:
        return f'says a ticket is opened in its own words, not "{TICKET_LABEL}", the one label for that act'
    return None


# What a gate does with a thing it says no to, the only three words its arrow may carry.
GATE_SAYS = ("Refuses", "Sends back", "Holds")


def gate_faults(drawing):
    """Every gate that does not stand on exactly one flow or says no in its own words, and every other loop drawn on a flow."""
    kinds = {n[0]: n[4] if len(n) > 4 else "part" for n in drawing["nodes"]}
    found, on = [], collections.Counter()
    for start, end, label in (e[:3] for e in drawing["edges"]):
        if ">" not in end:
            continue
        on[start] += 1
        if kinds[start] == "gate" and label not in GATE_SAYS:
            found.append(f'gate {start} says "{label}", not one of {", ".join(GATE_SAYS)}')
        elif kinds[start] not in ("gate", "miss"):
            found.append(f"box {start} points at a flow and is not a gate")
    return found + [f"gate {name} stands on {on[name]} flows, not one" for name, kind in kinds.items() if kind == "gate" and on[name] != 1]


def door(node):
    """Whether a box is the Routine Failure Door: the heading every chart gives it, and the link
    that says which system it is, where the chart carries one."""
    if not node:
        return False
    heading = str(node.get("label", "")).partition("\n")[0].strip()
    return heading == DOOR_HEADING or (
        "routine-failure-door" in (node.get("links") or []) and heading.endswith(DOOR_HEADING))


# The newest prior's why is the note the page shows at the top of a system as What Changed, read by the owner. It says what
# the system now does differently, in plain words, and never describes the chart itself.
NOTE_LIMIT = 200
NOTE_JARGON = re.compile(r"#\d|\b[0-9a-f]{7,40}\b|\bUTC\b|\w\.(py|json|md|sh|tsv|svg|yml|txt)\b|\bsunday#", re.I)
NOTE_CHART = re.compile(r"\bbox(es)?\b|\blabels?\b|\bnow says\b|\bno longer says\b|\bis drawn\b|\bredrawn\b", re.I)


def update_note_fault(why):
    """Why an update note is not a short plain-English note for the owner, or None."""
    if len(why) > NOTE_LIMIT:
        return f"is {len(why)} characters, over {NOTE_LIMIT}"
    if len(re.findall(r"[.!?](\s|$)", why)) > 2:
        return "is more than two sentences"
    if NOTE_JARGON.search(why):
        return "names a ticket, commit, file or UTC time"
    if NOTE_CHART.search(why):
        return "describes the chart instead of what the system does"
    if not re.search(r"\bbecause\b", why, re.I):
        return 'gives no reason: say what changed, "because" why, "so" what it means'
    if not re.search(r"\bso\b", why, re.I):
        return 'gives no outcome: say what changed, "because" why, "so" what it means'
    return None


# A box says what its part does in few words, and never how it has fared so far: a run's history goes stale and tells the
# owner nothing about how the system works. SYSTEMS.md, Wording, gives both rules.
BOX_LIMIT = 110
BOX_SENTENCES = 2
BOX_HISTORY = re.compile(r"(^|[.!?] )(It|That|This|They|None|Nothing|Its \w+|The drain|No \w+) (has|have) (not|never|been|\w+ed|caught|held|undone|taken|put|begun)\b|\byet\b|\bso far\b|\b20\d\d-\d\d", re.I)


def box_faults(text):
    """Why the words under a box's heading are more than a reader needs, one line each."""
    words = " ".join(text.split())
    found = [f"has {len(words)} characters under its heading, over {BOX_LIMIT}"] * (len(words) > BOX_LIMIT)
    found += [f"has more than {BOX_SENTENCES} sentences"] * (len(re.findall(r"[.!?](\s|$)", words)) > BOX_SENTENCES)
    found += ["says how it has fared so far instead of what it does"] * bool(BOX_HISTORY.search(words))
    return found


def wording_faults(system):
    """Every name, goal, box and arrow that breaks the wording rules in SYSTEMS.md, one line each."""
    slug, found = system["slug"], []
    if not title_cased(system["name"]):
        found.append(f'{slug} name "{system["name"]}" is not in Title Case')
    if NAME_NOISE.search(system["name"]):
        found.append(f'{slug} name "{system["name"]}" carries brackets or a command; a name says what the system is, and its files say how it is run')
    if not system.get("goal", "").endswith("."):
        found.append(f"{slug} goal does not end with a period")
    newest = newest_prior(system)
    if newest and update_note_fault(newest["why"]):
        found.append(f"{slug} update note {update_note_fault(newest['why'])}")
    for which, drawing in [("now", system["now"])] + [(p["until"], p) for p in system.get("prior", [])]:
        nodes, edges = network.parts(drawing)
        for node in nodes.values():
            heading, _, rest = node["label"].partition("\n")
            if not title_cased(heading):
                found.append(f'{slug} {which} box "{heading}" is not in Title Case')
            if rest and not rest.endswith("."):
                found.append(f'{slug} {which} box "{heading}" does not end its sentence with a period')
            # The page shows the chart now and the newest prior beside it, so both are held to the same length.
            if drawing is system["now"] or drawing is newest:
                found += [f'{slug} {which} box "{heading}" {fault}' for fault in box_faults(rest)]
        # A prior is the record of how a chart was; it meets the arrow grammar once it is copied from a `now` that does.
        # The arrows a gate makes on its flow are worded by the drawing, so its own arrow is read from the entry.
        if which == "now":
            found += [f"{slug} now {line}" for line in gate_faults(drawing)]
        for edge in [e for e in edges if not e.get("pipe") and not e.get("made")] if which == "now" else []:
            fault = arrow_fault(edge["label"], edge["kind"], nodes.get(edge["to"]))
            if fault:
                found.append(f'{slug} {which} arrow "{edge["label"]}" from {edge["from"]} to {edge["to"]} {fault}')
    return found


def undefined(system):
    """What keeps a reader from knowing what the system keeps track of, as one line each."""
    nodes, edges = network.parts(system["now"])
    stocks = {name for name, node in nodes.items() if node["kind"] == "stock"}
    found = [f'{system["slug"]} has no sentence that defines its stock'] * (not system.get("stock", "").endswith("."))
    found += [f'{system["slug"]} does not say whether to keep its stock {", ".join(colors.KEEP)}'] * (system.get("keep") not in colors.KEEP)
    found += [f'{system["slug"]} has {len(stocks)} stocks, not one'] * (len(stocks) != 1)
    for end, words in (("to", "adds to"), ("from", "takes from")):
        if not any(e["kind"] == "flow" and e[end] in stocks for e in edges):
            found.append(f'{system["slug"]} has nothing that {words} its stock')
    found += [f'{system["slug"]} parameter {name} is on a flow; a box that moves the stock is not a parameter' for name, node in nodes.items()
              if node["kind"] == "param" and any(e["kind"] == "flow" and name in (e["from"], e["to"]) for e in edges)]
    return found


def stale_paths(systems):
    """(stale, untested): entries' `files` paths that are gone, and the ones this machine can't test.
    A path is never passed untested: what can't be looked up here, or is RUN_MADE, counts as untested."""
    def tracked(root, ref):
        if root not in listed:
            # Another repo's checkout keeps origin/main only as fresh as its last fetch, so a file merged there since
            # reads as gone. A fetch that fails leaves the last one, which still names what was there then.
            if root != REPO:
                try:
                    subprocess.run(["git", "-C", str(root), "fetch", "--quiet", "origin", "main"],
                                   capture_output=True, timeout=FETCH_SECONDS)
                except Exception:
                    pass
            out = subprocess.run(["git", "-C", str(root)] + (["ls-files"] if root == REPO else
                                 ["ls-tree", "-r", "--name-only", ref]), capture_output=True, text=True)
            listed[root] = set(out.stdout.split()) if out.returncode == 0 else None
            if root == REPO and listed[root] is not None:
                listed[root] |= set(register.tracked())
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


def charts_and_dates(data):
    """Each chart's fields and its `checked` date, by slug, the overview included."""
    found = {s["slug"]: ({k: s.get(k) for k in CHART_FIELDS}, s.get("checked")) for s in data["systems"]}
    overview = data.get("overview", {})
    found["overview"] = ({k: v for k, v in overview.items() if k != "checked"}, overview.get("checked"))
    return found


def base_register():
    """(the public register this change starts from, None), or (None, why it could not be read)."""
    git = ["git", "-C", str(REPO)]
    base = os.environ.get("SYSTEMS_BASE") or subprocess.run(git + ["merge-base", "HEAD", "origin/main"],
                                                            capture_output=True, text=True).stdout.strip()
    shown = subprocess.run(git + ["show", f"{base}:{DATA.relative_to(REPO)}"], capture_output=True, text=True) if base else None
    if not shown or shown.returncode:
        return None, f"systems.json could not be read at {base or 'the base'} to compare with"
    return json.loads(shown.stdout), None


def self_checked():
    """Charts this change both edits and dates as checked. Only a turn that did not make an edit may date it, so the
    edit waits for a second reader (the judge's next pass) instead of reaching the index as checked on one reading."""
    base, fault = base_register()
    if fault:
        return [fault]
    before, after = charts_and_dates(base), charts_and_dates(json.loads(DATA.read_text()))
    return [f"{slug} is edited and dated {date} in one change; leave the date for a turn that did not make the edit"
            for slug, (chart, date) in after.items() if slug in before and chart != before[slug][0] and date != before[slug][1]]


def workings(system):
    """What a chart says the system does, apart from its words: its boxes, which loops are missing, its flows and its aim."""
    now = system["now"]
    return ({(n[0], len(n) > 4 and n[4] == "miss") for n in now["nodes"]},
            {tuple(e[:2]) for e in now["edges"] if len(e) < 4 or e[3] == "flow"}, system.get("keep"))


def unrecorded():
    """Edits the page would tell the owner wrongly about: a system that works differently with no new prior, which is never
    tagged Updated, and a box only reworded whose twin in the newest prior keeps the old words, which is marked Changed."""
    base, fault = base_register()
    if fault:
        return [fault]
    was, found = {s["slug"]: s for s in base["systems"]}, []
    for system in json.loads(DATA.read_text())["systems"]:
        old = was.get(system["slug"])
        if not old or mark(old) != mark(system):
            continue
        if workings(old) != workings(system):
            found.append(f'{system["slug"]} works differently and has no new prior that says why')
        labels = lambda drawing: {n[0]: n[1] for n in (drawing or {}).get("nodes", [])}
        before, now = labels(old["now"]), labels(system["now"])
        twin, kept = labels(newest_prior(old)), labels(newest_prior(system))
        found += [f'{system["slug"]} box {name} is reworded in now and not in the newest prior, which had the same words'
                  for name in now if name in before and now[name] != before[name] and twin.get(name) == before[name] != now[name]
                  and kept.get(name) != now[name]]
    return found


def read_date(system):
    """The day a reader last compared the entry with its files, or None when it carries no date at all."""
    try:
        return datetime.date.fromisoformat(system.get("checked") or "")
    except ValueError:
        return None


def counts(at_door=False):
    """Every count as name -> its lines. At the door (a pull request) only the ones a change itself can break."""
    SCOPE["private"] = not at_door
    systems, public = load(), public_charts()
    overview = dict(held()["overview"], slug="overview", goal=".")
    overview["now"] = overview
    found = {"undrawn": [f"drawings/{name} is missing or is not the chart systems.json gives" for name, drawing in stored()
                         if out_of_date(place(name, drawing, public), drawing)],
             "overcap": [s["slug"] for s in systems if len(s.get("prior", [])) > MAX_PRIOR or len(s.get("apart", [])) > MAX_APART
                         or any(sum(1 for node in s["now"]["nodes"] if len(node) > 4 and node[4] == kind) > most
                                for kind, most in (("check", MAX_CHECKS), ("gate", MAX_GATES)))],
             "unworded": [line for s in systems + [overview] for line in wording_faults(s)],
             "undefined": [line for s in systems + [overview] for line in undefined(s)],
             # Every mix of switched-off kinds is a chart the page shows, so each one is counted too.
             "crossed": [f'{s["slug"]}{f" without {mix}" if mix else ""} {line}' for s in systems + [overview]
                         for _, now in itertools.islice(drawings_of(s), 1) for mix in views(now) for line in crossings(now, frozenset(filter(None, mix.split(","))))],
             "split": [f'{s["slug"]} {" / ".join(", ".join(group) for group in groups)}' for s in systems + [overview]
                       for groups in [pieces(s["now"])] if len(groups) > 1],
             "unordered": [line for s in systems for line in misordered(s)],
             "unlinked": network.unlinked(systems, projects())}
    # The overview is compared too, so it carries a date like every system.
    dated = systems + [overview]
    found["undated"] = [f'{s["slug"]} has no `checked` date; an entry is dated the day its chart is drawn'
                        for s in dated if read_date(s) is None]
    if at_door:
        found["selfchecked"] = self_checked()
        found["unrecorded"] = unrecorded()
        return found
    today = datetime.date.today()
    found["unchecked"] = [s["slug"] for s in dated
                          if read_date(s) is None or (today - read_date(s)).days > CHECK_DAYS]
    found["unpublished"] = [] if PUBLISHED.exists() and PUBLISHED.read_text().strip() == page_hash() else ["the page"]
    found["stale"], found["untested"] = stale_paths(systems)
    # A `pi:` path is a file on the Pi, so the Pi is the computer asked for it. Without that every one of them
    # counted as untested, and a path for one computer written as another's went by with nothing printing it.
    on_pi = {}
    for system in systems:
        for name in system["files"]:
            if name.startswith(PI_HELD) and not name.startswith(network.JOB) and not name.endswith(RUN_MADE):
                on_pi.setdefault(ANNOTATION.sub("", name[len(PI_HELD):]), []).append(f'{system["slug"]} {name}')
    gone, unread = network.pi_missing(list(on_pi))
    found["misplaced"] = [f"{line} is not on the Pi; name the computer the file is really kept on"
                          for path in gone for line in on_pi[path]]
    found["untested"] += [line for path in unread for line in on_pi[path]]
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
    shown = [name for name in ("undrawn", "undated", "unchecked", "overcap", "unordered", "unworded", "undefined", "crossed", "split", "unlinked", "unowned", "misplaced",
                               "unpublished", "stale", "selfchecked", "unrecorded", "untested") if name in found]
    print(" ".join([f"systems: {len(load())}"] + [f"{name}: {len(found[name])}" for name in shown]))
    bad = [(name, line) for name in shown if name not in ("unpublished", "untested") for line in found[name]]
    for name, line in bad:
        print(f"{name} {line}")
    return 1 if bad or found.get("unpublished") else 0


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


def mark(system):
    """When what the system does last changed: its newest prior's `until`. The page tags a system Updated when this differs from
    the one it kept the last time that reader opened the chart, so new wording or a new look tags nothing."""
    prior = newest_prior(system)
    return prior["until"] if prior else "first"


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


def page_html():
    """The Systems Index page: the directory of systems, and one view each for the overview, the network and every system."""
    systems = load()
    found = network.connections(systems)
    overview = held()["overview"]
    category = {project: name for name, members in categories() for project in members}
    views = [view_html(system, category.get(system["project"], ""), systems, found) for system in systems]
    template = (HERE / "SystemsPage.html").read_text()
    return (template.replace("<!--LIST-->", list_html(systems, found)).replace("<!--VIEWS-->", "\n".join(views)).replace("<!--COUNT-->", str(len(systems)))
            .replace("<!--NETWORK-->", network.network(systems, projects())).replace("<!--NETSIDE-->", network.summary_html(systems, projects()))
            .replace("/*LIGHT*/", colors.css()).replace("/*DARK*/", colors.css(dark=True)).replace("/*ROLES*/", colors.css_classes())
            .replace("<!--LINKS-->", str(len(network.pairs(systems)))).replace("<!--BOXLINKS-->", box_links(systems))
            .replace("<!--STATS-->", facts_html(overview, overview)).replace("<!--SWITCHES-->", switches(overview))
            .replace("<!--OVERVIEW-->", plate(dict(overview, slug="overview", title=overview["name"]))))


def page_hash():
    return hashlib.sha256(page_html().encode()).hexdigest()


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command in ("build", "check", "door", "page", "stamp"):
        lay_out_all()
    if command == "build":
        build()
    elif command == "check":
        sys.exit(check())
    elif command == "door":
        sys.exit(check(at_door=True))
    elif command == "chat" and len(sys.argv) == 3:
        print(chart(sys.argv[2]))
    elif command == "png" and len(sys.argv) == 3:
        print(pictures.picture(chart(sys.argv[2]), sys.argv[2]))
    elif command == "page" and len(sys.argv) == 3:
        pathlib.Path(sys.argv[2]).write_text(page_html())
        print(f"page: {sys.argv[2]}")
    elif command == "stamp":
        PUBLISHED.write_text(page_hash() + "\n")
        print(f"published: {page_hash()[:12]}")
    else:
        sys.exit(__doc__)
