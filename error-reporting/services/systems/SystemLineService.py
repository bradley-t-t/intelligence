"""Lays a chart out as a line, top to bottom: steps down the left in the order things happen, each feedback loop beside
its step, each missing loop beside what it fails to reach, and back-arrows up the left edge, so a loop is drawn as a loop."""
import collections
import itertools

from SystemArrowService import APART, BUS, HEAD, PORT, apart, clutter, polyline, sampled
from SystemLabelService import labels

# Width of a lane, space between rows, distance between two loops on the left edge: no step is under APART.
LANE_W, GAP_Y, LOOP_STEP = 320, 52, APART
# How far a gate's No runs out before it turns back, so its label fits on it, and the room that adds beside the steps.
NO_RUN, NO_ROOM = 112, 84
STEPS, CHECKS, MISSING = 0, 1, 2
# The width a chart is still read at with ease on a page.
READS = 1150


def steps_of(nodes, edges):
    """The steps in order: a tool read before the first step, then the boxes on the one line of flow arrows. None when the flows branch."""
    flows = [e for e in edges if e["kind"] == "flow"]
    ins, outs = collections.defaultdict(list), collections.defaultdict(list)
    for e in flows:
        outs[e["from"]].append(e["to"])
        ins[e["to"]].append(e["from"])
    stocks = [name for name, node in nodes.items() if node["kind"] == "stock"]
    if len(stocks) != 1 or any(len(v) > 1 for v in list(ins.values()) + list(outs.values())):
        return None
    line = stocks[:]
    while ins[line[0]] and ins[line[0]][0] not in line:
        line.insert(0, ins[line[0]][0])
    while outs[line[-1]] and outs[line[-1]][0] not in line:
        line.append(outs[line[-1]][0])
    if any(e["from"] not in line or e["to"] not in line for e in flows):
        return None
    first = [e["from"] for e in edges if e["to"] == line[0] and e["kind"] == "info"
             and nodes[e["from"]]["kind"] == "part" and e["from"] not in line]
    return first[:1] + line


def place(nodes, edges, line, tight=False, reach=True, narrow=False):
    """(lane, row) of every box. Loose: each step under every box placed so far, its feedback loops beside it. Tight: right
    under the one before, loops beside it as far as they fit. With reach, a leftover group starts beside the box it reaches.
    Narrow, every box off the line but a missing loop stays in the one lane beside the steps."""
    slot, taken, moved = {}, set(), []
    misses = [name for name, node in nodes.items() if node["kind"] == "miss"]

    def put(name, lane, row):
        asked = row
        while (lane, row) in taken:
            row += 1
        if row != asked and name not in misses:
            moved.append(name)
        slot[name] = (lane, row)
        taken.add((lane, row))
        return row

    def near(name):
        return [e["to"] if e["from"] == name else e["from"] for e in edges if name in (e["from"], e["to"])]

    def fed(name):
        """Whether a box off the line, other than a missing loop, sets this one going."""
        return any(e["to"] == name and e["from"] not in line and e["from"] not in misses and e["from"] != name for e in edges)

    def missing_of(name, row):
        for miss in misses:
            if miss not in slot and name in near(miss):
                put(miss, MISSING, row)

    def grow(name, lane, row):
        """Put a box, its missing loops beside it, and what it sets going below it (a second one beside it when there is room)."""
        row = put(name, lane, row)
        missing_of(name, row)
        kids = [e["to"] for e in edges if e["from"] == name and e["to"] not in line and e["to"] not in misses]
        for i, kid in enumerate(kids):
            if kid in slot:
                continue
            if i and not narrow and lane < MISSING and (lane + 1, row) not in taken:
                grow(kid, lane + 1, row)
            else:
                grow(kid, lane, row + 1)
        return row

    row = -1
    for step in line:
        row = put(step, STEPS, row + 1 if tight else max((r for _, r in slot.values()), default=-1) + 1)
        blocked = any(miss not in slot and step in near(miss) for miss in misses)
        missing_of(step, row)
        # A missing loop beside a step keeps the feedback loop lane on that row clear, so its arrow reaches the step.
        at = row + blocked
        for name in [n for n in nodes if n not in line and n not in misses and step in near(n) and not fed(n)]:
            if name not in slot:
                at = grow(name, CHECKS, at) + 1
    # A group reaching the steps only through a hidden box or one above goes beside what it reaches,
    # or as high as fits right of the steps, rather than under the whole chart.
    left = [name for name in nodes if name not in slot]
    while left:
        group, todo = set(), [left[0]]
        while todo:
            name = todo.pop()
            if name not in group:
                group.add(name)
                todo += [n for n in near(name) if n in left]
        # A group that reaches a box already placed starts from the box that reaches it, beside it. Any other starts from
        # the box nothing else in the group sets going; a feedback loop or a tool before a missing loop.
        touching = [n for n in left if n in group and any(m in slot for m in near(n))]
        if touching and reach:
            first = sorted(touching, key=lambda n: (n in misses, min(slot[m][1] for m in near(n) if m in slot)))[0]
            at_lane, at_row = min((slot[m] for m in near(first) if m in slot), key=lambda s: s[1])
        else:
            firsts = [n for n in left if n in group and not any(
                e["to"] == n and e["from"] in group and e["from"] not in misses and e["from"] != n for e in edges)]
            first = sorted(firsts or [n for n in left if n in group], key=lambda n: n in misses)[0]
            at_lane, at_row = None, min((slot[m][1] for n in group for m in near(n) if m in slot), default=0)
        bottom = max((r for _, r in slot.values()), default=-1) + 1
        # Of the places it could start, the one that adds the fewest rows, then pushes the fewest of its boxes down
        # from where they are asked to be, then sits nearest what it reaches, then highest.
        kept_slot, kept_taken, tries = dict(slot), set(taken), []
        for lane in [MISSING] if first in misses else [CHECKS, MISSING] if reach and not narrow else [CHECKS]:
            for start in range(at_row, bottom + 1):
                moved.clear()
                grow(first, lane, start)
                far = 0 if at_lane is None else abs(slot[first][0] - min(at_lane + 1, MISSING)) + abs(slot[first][1] - at_row)
                tries.append((max(r for _, r in slot.values()), len(moved), far, start, lane))
                slot.clear(), slot.update(kept_slot), taken.clear(), taken.update(kept_taken)
        _, _, _, start, lane = min(tries)
        grow(first, lane, start)
        left = [name for name in nodes if name not in slot]
    return slot


def room_of(width, height):
    """What a chart costs its reader: its area, and more once it is so wide that it shrinks to fit the page."""
    return round(width * height * max(1, width / READS) ** 3)


def lay(nodes, edges, box_size, top, pad, faults=lambda paths: [], groups=None, first=None):
    """The chart as a line, or None when it is not one: box centers, arrow paths and label points, chart size, step numbers.
    Of each way place() knows, the one costing its reader least (`room_of`) with no arrow through a box and no label on another (`faults`).
    `first` is the way to take without weighing the others when it has no fault."""
    # A line only when the flow arrows make one through the stock (no box has two flow arrows in or two out); any other
    # chart keeps the grid its entry gives.
    line = steps_of(nodes, edges)
    if not line:
        return None
    best, ways = None, list(itertools.product((False, True), (True, False), (False, True), ((True, False), (False, False), (True, True))))
    # Snug: a lane stands only as far out as the boxes on its own rows need, not as far as the widest box beside it.
    seen = []
    # Dropped: the boxes beside the steps go half a row down, so they stand under the loops beside a step, not past them.
    for way in ([first] if first else []) + ways:
        tight, reach, narrow, (snug, drop) = way
        slot = place(nodes, edges, line, tight, reach, narrow)
        if drop:
            slot = {name: (lane, 2 * row + (lane > STEPS)) for name, (lane, row) in slot.items()}
        if (slot, snug) in seen:
            continue
        seen.append((slot, snug))
        laid = arranged(nodes, edges, line, slot, box_size, top, pad, groups, snug)
        score = (len(faults(laid["paths"])), room_of(laid["width"], laid["floor"]) * (1 + clutter(edges, laid["paths"], {name: (at, box_size(nodes[name])) for name, at in laid["centers"].items()})))
        if best is None or score < best[0]:
            best = (score, {**laid, "way": way})
        if way == first and not score[0]:
            break
    laid = best[1]
    for name, (x, y) in laid["centers"].items():
        nodes[name]["x"], nodes[name]["y"] = x, y
        if groups:
            groups.measure(name, laid["sides"][name])
            groups.stand(name, x, y)
    return laid


def arranged(nodes, edges, line, slot, box_size, top, pad, groups=None, snug=False):
    """One layout from each box's (lane, row). `groups` measures and places what stands beside a box: `measure(name, sides)` is
    (left, width, right, height), `stand(name, x, y)` places it and `fixed()` is the boxes and arrows it holds."""
    # A lane or a row that holds no box, as when the page hides some, closes up, so the chart takes only the room it needs.
    lanes = {lane: i for i, lane in enumerate(sorted({lane for lane, _ in slot.values()}))}
    rows = {row: i for i, row in enumerate(sorted({row for _, row in slot.values()}))}
    slot = {name: (lanes[lane], rows[row]) for name, (lane, row) in slot.items()}
    # An arrow back to an earlier step, past another step, returns up the left edge. The shorter loop runs closer in.
    back = [i for i, e in enumerate(edges)
            if not e.get("no") and slot[e["to"]][0] == STEPS and slot[e["to"]][1] < slot[e["from"]][1]
            and any(slot[n][0] == STEPS and slot[e["to"]][1] < slot[n][1] < slot[e["from"]][1] for n in line)]
    back.sort(key=lambda i: slot[edges[i]["from"]][1] - slot[edges[i]["to"]][1])
    plans = planned(edges, slot, back)
    sides = {name: collections.Counter() for name in nodes}
    for e, (_, out, into) in zip(edges, plans):
        sides[e["from"]][out] += 1
        sides[e["to"]][into] += 1
    span = {name: groups.measure(name, sides[name]) if groups else (0, box_size(nodes[name])[0], 0, box_size(nodes[name])[1]) for name in nodes}
    size = {name: (width, height) for name, (_, width, _, height) in span.items()}
    rows = max(r for _, r in slot.values()) + 1
    heights = [max([size[n][1] for n, (_, r) in slot.items() if r == row] or [0]) + GAP_Y for row in range(rows)]
    gutter = max(0, LOOP_STEP * len(back) - 10)
    x0 = pad + gutter
    ys, y = [], top
    for h in heights:
        ys.append(y + h / 2)
        y += h
    # A lane is as wide as its widest box needs, so a box that holds its feedback loops keeps the gap beside it clear.
    lanes = max(lane for lane, _ in slot.values()) + 1
    # What stands beside a box widens its lane on that side, and the boxes of a lane keep their middles in line.
    spare = (LANE_W - 216) / 2
    halves = [[max([LANE_W / 2] + [size[n][0] / 2 + span[n][side] + spare for n, (lane_at, _) in slot.items() if lane_at == lane])
               for side in (0, 2)] for lane in range(lanes)]
    wide = [round(sum(half), 3) for half in halves]
    # Every No has a lane of its own beside the steps.
    noes = sum(bool(e.get("no")) for e in edges)
    beside = NO_ROOM + (noes - 1) * BUS if noes else 0
    room = beside if lanes > 1 else 0
    xs = [round(x0 + sum(wide[:lane]) + halves[lane][0] + room * (lane > 0), 3) for lane in range(lanes)]
    if snug:
        for lane in range(1, lanes):
            own = [(row, size[n][0] / 2 + span[n][0]) for n, (at, row) in slot.items() if at == lane]
            xs[lane] = max([xs[lane - 1] + LANE_W] + [xs[at] + size[n][0] / 2 + span[n][2] + 2 * spare + left + (room if at == 0 else 0)
                                                     for row, left in own for n, (at, on) in slot.items() if at < lane and on == row])
    right = max(xs[lane] + size[n][0] / 2 + span[n][2] for n, (lane, _) in slot.items())
    centers = {name: (xs[lane], ys[row]) for name, (lane, row) in slot.items()}
    box = {name: (centers[name], size[name]) for name in nodes}
    for name, node in nodes.items():
        node["x"], node["y"] = centers[name]
        if groups:
            groups.stand(name, *centers[name])
    paths = route(edges, slot, box, back, x0, heights, nodes, plans, span)
    if groups:
        held, rings, ways = groups.fixed()
        box, edges, paths = {**box, **held}, edges + rings, paths + ways
    apart(paths, edges, box, (min(pad / 2, x0 - LOOP_STEP * len(back)), top - 4, (right if snug else x0 + sum(wide)) + beside + pad, y - 4))
    labels(paths, edges, box, nodes)
    # The chart is as wide as its lanes, or as an arrow or label that runs out past them.
    reach = [x for path in paths for x, _ in path["points"]]
    reach += [path["label"][0] + len(e["label"]) * 2.85 + 6 for e, path in zip(edges, paths) if e["label"]]
    return {"width": int(max(right + spare + pad if snug else pad * 2 + gutter + sum(wide) + room, max(reach, default=0) + pad / 2)), "floor": int(y), "paths": paths,
            "steps": numbered(nodes, line), "centers": centers, "sides": sides}


def numbered(nodes, line):
    """The number of each step; a gate or a valve sits on the line between two steps and has none."""
    boxes = [name for name in line if nodes[name]["kind"] not in ("valve", "gate", "nogate")]
    return {name: i + 1 for i, name in enumerate(boxes)}


def planned(edges, slot, back):
    """How each arrow goes: (kind, the side it leaves by, the side it comes in by)."""
    taken = {at: n for n, at in slot.items()}
    plans = []
    for i, e in enumerate(edges):
        (la, ra), (lb, rb) = slot[e["from"]], slot[e["to"]]
        if e.get("no"):
            plans.append(("no", "right", "right"))
        elif i in back:
            # It leaves from the bottom when any box sits to its left on its own row.
            low = any((lane, ra) in taken for lane in range(STEPS, la))
            plans.append(("loop", "bottom" if low else "left", "left"))
        elif ra == rb:
            between = any((lane, ra) in taken for lane in range(min(la, lb) + 1, max(la, lb)))
            if between:
                # It dips under the box between and comes into the side of the box it reaches, clear of that box's flows.
                plans.append(("hop", "bottom", "left" if lb > la else "right"))
            else:
                plans.append(("straight", "right" if lb > la else "left", "left" if lb > la else "right"))
        elif la == lb and not any((la, r) in taken for r in range(min(ra, rb) + 1, max(ra, rb))):
            plans.append(("straight", "bottom" if rb > ra else "top", "top" if rb > ra else "bottom"))
        elif la == lb:
            plans.append(("around", "right", "right"))
        elif any((lane, ra) in taken for lane in range(min(la, lb) + 1, max(la, lb))):
            # A box between them on the row it leaves: leave from the top or bottom and cross in the gap between rows.
            plans.append(("hop", "top" if rb < ra else "bottom", "left" if lb > la else "right"))
        else:
            plans.append(("turn", "right" if lb > la else "left", "left" if lb > la else "right"))
    return plans


def route(edges, slot, box, back, x0, heights, nodes, plans, span):
    """Each arrow's path: straight when its ends share a row or a lane with nothing between, up the left edge when it goes
    back past a step, and otherwise across, along and into the box from the side, turning beside the box it reaches. An
    arrow to a side where loops or tools stand passes below them."""
    # Arrows that share a side of a box would cross there unless spread.
    # Spread the arrows on each side of each box, in the order of the boxes at their other ends.
    groups = collections.defaultdict(list)
    for i, (kind, out, into) in enumerate(plans):
        groups[(edges[i]["from"], out)].append((i, edges[i]["to"]))
        groups[(edges[i]["to"], into)].append((i, edges[i]["from"]))
    offset = {}
    blocked = lambda name, side: bool(span[name][0 if side == "left" else 2])
    edge = lambda name, side: (box[name][0][0] - box[name][1][0] / 2 - span[name][0] if side == "left"
                               else box[name][0][0] + box[name][1][0] / 2 + span[name][2])
    for (name, side), members in groups.items():
        (_, _), (w, h) = box[name]
        across = side in ("left", "right")
        members.sort(key=lambda m: (box[m[1]][0][1], box[m[1]][0][0]) if across else (box[m[1]][0][0], box[m[1]][0][1]))
        # The No from the gate farthest down turns farthest out, so it comes in highest and crosses none of the others.
        back_in = [m for m in members if plans[m[0]][0] == "no" and edges[m[0]]["to"] == name]
        turned = iter(back_in[::-1])
        members = [next(turned) if m in back_in else m for m in members]
        room = (h if across else w) / 2 - 8
        step = min(PORT, 2 * room / max(1, len(members) - 1))
        for k, (i, _) in enumerate(members):
            offset[(i, name, side)] = (k - (len(members) - 1) / 2) * step
            if across and blocked(name, side):
                offset[(i, name, side)] = h / 2 - 12 - (len(members) - 1 - k) * PORT
    def port(i, name, side):
        (cx, cy), (w, h) = box[name]
        d = offset[(i, name, side)]
        return {"left": (cx - w / 2 - 3, cy + d), "right": (cx + w / 2 + 3, cy + d),
                "top": (cx + d, cy - h / 2 - 3), "bottom": (cx + d, cy + h / 2 + 3)}[side]
    # Arrows that turn beside the same side of one box: the one from farther away turns closer in.
    turns = collections.defaultdict(list)
    for i, (kind, out, into) in enumerate(plans):
        if kind in ("turn", "around", "hop"):
            turns[(edges[i]["to"], into)].append(i)
    bus = {}
    for (name, side), members in turns.items():
        members.sort(key=lambda i: -abs(slot[edges[i]["from"]][1] - slot[name][1]))
        for k, i in enumerate(members):
            bus[i] = HEAD + k * BUS
    for name in {edges[i]["to"] for i, plan in enumerate(plans) if plan[0] == "no"}:
        mine = [i for i, plan in enumerate(plans) if plan[0] == "no" and edges[i]["to"] == name]
        for k, i in enumerate(sorted(mine, key=lambda i: slot[edges[i]["from"]][1])):
            bus[i] = k * BUS
    loops = {i: x0 + 16 - k * LOOP_STEP for k, i in enumerate(back)}

    def beside(i, name, side):
        """Where an arrow runs upright to come into a box from the side: just outside it, and outside any wider box in its
        lane on the rows the arrow passes, so a box that holds its feedback loops is not run through."""
        lane, rows = slot[name][0], sorted((slot[edges[i]["from"]][1], slot[name][1]))
        near = [n for n, (l, r) in slot.items() if l == lane and rows[0] <= r <= rows[1]]
        if side == "right":
            return max(edge(n, "right") + 3 for n in near) + bus[i]
        return min(edge(n, "left") - 3 for n in near) - bus[i]
    paths = []
    for i, (e, (kind, out, into)) in enumerate(zip(edges, plans)):
        a, b = e["from"], e["to"]
        start, end = port(i, a, out), port(i, b, into)
        if kind == "straight":
            # A straight arrow stays level or upright: both ends take the port of the box it reaches, when that fits the box it leaves.
            (ax, ay), (aw, ah) = box[a]
            if out in ("left", "right") and blocked(a, out) and not blocked(b, into) and abs(start[1] - box[b][0][1]) < box[b][1][1] / 2 - 4:
                end = (end[0], start[1])
            elif out in ("left", "right") and not blocked(a, out) and abs(end[1] - ay) < ah / 2 - 4:
                start = (start[0], end[1])
            elif out in ("top", "bottom") and abs(end[0] - ax) < aw / 2 - 4:
                start = (end[0], start[1])
            points = [start, end]
            if out in ("left", "right") and abs(start[1] - end[1]) > 0.1:
                # Two boxes whose free heights do not meet: it turns between them.
                x = (edge(a, out) + edge(b, into)) / 2
                points = [start, (x, start[1]), (x, end[1]), end]
        elif kind == "no":
            mine = [slot[o["from"]][1] for o in edges if o.get("no") and o["to"] == b]
            past = [n for n, (lane, row) in slot.items() if lane == slot[b][0] and slot[b][1] <= row <= max(mine)]
            x = max(max(edge(o["from"], "right") for o in edges if o.get("no") and o["to"] == b) + NO_RUN,
                    max(edge(n, "right") for n in past) + 2 * BUS) + bus[i]
            points = [start, (x, start[1]), (x, end[1]), end]
        elif kind == "loop":
            x = loops[i]
            if out == "bottom":
                below = box[a][0][1] + heights[slot[a][1]] / 2 - 6
                points = [start, (start[0], below), (x, below), (x, end[1]), end]
            else:
                points = [start, (x, start[1]), (x, end[1]), end]
        elif kind == "turn":
            x = beside(i, b, into)
            points = [start, (x, start[1]), (x, end[1]), end]
        elif kind == "hop":
            x = beside(i, b, into)
            gap = box[a][0][1] + (heights[slot[a][1]] / 2 - 4) * (1 if out == "bottom" else -1)
            points = [start, (start[0], gap), (x, gap), (x, end[1]), end]
        elif out == "right":
            x = beside(i, b, "right")
            points = [start, (x, start[1]), (x, end[1]), end]
        else:
            y = max(start[1], end[1]) + bus[i]
            points = [start, (start[0], y), (end[0], y), end]
        paths.append({"d": polyline(points), "points": sampled(points), "segments": list(zip(points, points[1:]))})
    return paths
