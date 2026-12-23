"""Lays a chart out as a line, top to bottom: steps down the left in the order things happen, each feedback loop beside
its step, each missing loop beside what it fails to reach, and back-arrows up the left edge, so a loop is drawn as a loop."""
import collections

# Width of a lane, space between rows, distance between two loops on the left edge, the radius of a loop's corners,
# space between two arrows on one side of a box, and between two arrows that turn beside the same box.
# No step is under APART, the least room between two arrows that run side by side, whatever they are.
APART = 15
LANE_W, GAP_Y, LOOP_STEP, PORT, BUS = 320, 52, APART, APART, APART
# How far a gate's No runs out before it turns back, so its label fits on it, and the room that adds beside the steps.
NO_RUN, NO_ROOM = 112, 84
# How far along two arrows may run closer than APART.
BESIDE = 4
# How far back from a turn an arrow starts to round it.
BEND = 10
STEPS, CHECKS, MISSING = 0, 1, 2


# Where along a stretch a label may sit, as a share of its length: the middle first, then farther out.
SPOTS = (0.5, 0.4, 0.6, 0.3, 0.7, 0.22, 0.78, 0.15, 0.85)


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


def place(nodes, edges, line, tight=False, reach=True):
    """(lane, row) of every box. Loose: each step under every box placed so far, its feedback loops beside it. Tight: right
    under the one before, loops beside it as far as they fit. With reach, a leftover group starts beside the box it reaches."""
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
            if i and lane < MISSING and (lane + 1, row) not in taken:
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
        for lane in [MISSING] if first in misses else [CHECKS, MISSING] if reach else [CHECKS]:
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


def polyline(points):
    """An SVG path through the points: straight runs whose turns are rounded off, each corner at most BEND across and never
    more than half of either run beside it, so the path keeps its route and only softens where it turns."""
    out = [f"M{points[0][0]:.1f} {points[0][1]:.1f}"]
    for (ax, ay), (bx, by), (cx, cy) in zip(points, points[1:], points[2:]):
        before, after = abs(bx - ax) + abs(by - ay), abs(cx - bx) + abs(cy - by)
        r = min(BEND, before / 2, after / 2)
        if r < 0.5:
            out.append(f"L{bx:.1f} {by:.1f}")
            continue
        sx, sy = bx - (bx - ax) / before * r, by - (by - ay) / before * r
        ex, ey = bx + (cx - bx) / after * r, by + (cy - by) / after * r
        out.append(f"L{sx:.1f} {sy:.1f}Q{bx:.1f} {by:.1f} {ex:.1f} {ey:.1f}")
    out.append(f"L{points[-1][0]:.1f} {points[-1][1]:.1f}")
    return "".join(out)


def sampled(points, each=6):
    """Points every few pixels along a polyline, for the crossing count."""
    out = []
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        n = max(1, int((abs(bx - ax) + abs(by - ay)) / each))
        out += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(n)]
    return out + [points[-1]]


def together(one, other):
    """How far two straight runs go side by side with less than APART between them."""
    ((x1, y1), (x2, y2)), ((u1, v1), (u2, v2)) = one, other
    level, across = abs(y1 - y2) < 0.1, abs(v1 - v2) < 0.1
    if level != across or abs(y1 - v1 if level else x1 - u1) >= APART - 0.1:
        return 0
    a, b, c, d = (x1, x2, u1, u2) if level else (y1, y2, v1, v2)
    run = min(max(a, b), max(c, d)) - max(min(a, b), min(c, d))
    return run if run > BESIDE else 0


def beside_each_other(edges, paths):
    """Every two arrows that run along the same lane, so they read as one."""
    return [(e, o) for k, (e, path) in enumerate(zip(edges, paths)) for o, other in zip(edges[:k], paths)
            if any(together(s, t) for s in path["segments"] for t in other["segments"])]


def apart(paths, edges, box, frame):
    """Slides a run of an arrow that lies along another arrow's run sideways, by the least that clears it, so any two keep
    APART between them. A run that meets a box stays on that side of it; none goes through a box or out of the frame."""
    left, top, right, bottom = frame
    lines = [[path["segments"][0][0], *(end for _, end in path["segments"])] for path in paths]
    runs = lambda points: list(zip(points, points[1:]))

    def cost(i, points):
        """(how far it shares a lane, how many arrows it crosses)"""
        shared = crossed = 0
        for j, other in enumerate(lines):
            if j == i:
                continue
            for one in runs(points):
                for two in runs(other):
                    shared += together(one, two)
                    (a, b), (c, d) = (one, two) if abs(one[0][1] - one[1][1]) < 0.1 else (two, one)
                    if abs(c[0] - d[0]) < 0.1 and abs(a[1] - b[1]) < 0.1:
                        crossed += min(a[0], b[0]) < c[0] < max(a[0], b[0]) and min(c[1], d[1]) < a[1] < max(c[1], d[1])
        return shared, crossed

    def fits(i, before, points, k):
        if any(not (left <= x <= right and top <= y <= bottom) for x, y in points[k:k + 2]):
            return False
        axis = 1 if abs(before[k][1] - before[k + 1][1]) < 0.1 else 0
        for at, name in ((0, edges[i]["from"]), (len(points) - 1, edges[i]["to"])):
            if at in (k, k + 1) and abs(points[at][axis] - box[name][0][axis]) > box[name][1][axis] / 2 - 6:
                return False
        # The runs on either side keep their direction, and enough length to turn and to hold an arrowhead.
        for n in (k - 1, k + 1):
            if 0 <= n < len(points) - 1:
                was, now = before[n + 1][axis] - before[n][axis], points[n + 1][axis] - points[n][axis]
                if was * now <= 0 or abs(now) < min(abs(was), BUS):
                    return False
        return not any(abs(x - cx) < w / 2 + 4 and abs(y - cy) < h / 2 + 4 for x, y in sampled(points)
                       for name, ((cx, cy), (w, h)) in box.items() if name not in (edges[i]["from"], edges[i]["to"]))

    for _ in range(4 * len(paths)):
        best = None
        for i, points in enumerate(lines):
            now = cost(i, points)
            if not now[0]:
                continue
            for k, one in enumerate(runs(points)):
                if not any(together(one, two) for j, other in enumerate(lines)
                           if j != i for two in runs(other)):
                    continue
                axis = 1 if abs(one[0][1] - one[1][1]) < 0.1 else 0
                for by in (sign * d for d in range(1, 81) for sign in (1, -1)):
                    moved = [tuple(v + by * (n in (k, k + 1) and a == axis) for a, v in enumerate(p)) for n, p in enumerate(points)]
                    if fits(i, points, moved, k):
                        shared, crossed = cost(i, moved)
                        if shared < now[0]:
                            # A move that clears the arrow comes first, then one that crosses no more arrows, then the shortest.
                            score = (shared > 0, crossed - now[1], shared, abs(by), i, k, by)
                            if best is None or score < best[0]:
                                best = (score, i, moved)
        if best is None:
            break
        lines[best[1]] = best[2]
    for path, points in zip(paths, lines):
        path.update(d=polyline(points), points=sampled(points), segments=runs(points))


def lay(nodes, edges, box_size, top, pad, faults=lambda paths: []):
    """The chart as a line, or None when it is not one: box centers, arrow paths and label points, chart size, step numbers.
    Of each way place() knows, the one taking least room with no arrow through a box and no label on another (`faults`)."""
    # A line only when the flow arrows make one through the stock (no box has two flow arrows in or two out); any other
    # chart keeps the grid its entry gives.
    line = steps_of(nodes, edges)
    if not line:
        return None
    best = None
    for tight, reach in ((False, True), (False, False), (True, True), (True, False)):
        laid = arranged(nodes, edges, line, place(nodes, edges, line, tight, reach), box_size, top, pad)
        score = (len(faults(laid["paths"])), laid["width"] * laid["floor"])
        if best is None or score < best[0]:
            best = (score, laid)
    laid = best[1]
    for name, (x, y) in laid["centers"].items():
        nodes[name]["x"], nodes[name]["y"] = x, y
    return laid


def arranged(nodes, edges, line, slot, box_size, top, pad):
    """One layout from each box's (lane, row)."""
    # A lane or a row that holds no box, as when the page hides some, closes up, so the chart takes only the room it needs.
    lanes = {lane: i for i, lane in enumerate(sorted({lane for lane, _ in slot.values()}))}
    rows = {row: i for i, row in enumerate(sorted({row for _, row in slot.values()}))}
    slot = {name: (lanes[lane], rows[row]) for name, (lane, row) in slot.items()}
    size = {name: box_size(node) for name, node in nodes.items()}
    rows = max(r for _, r in slot.values()) + 1
    heights = [max([size[n][1] for n, (_, r) in slot.items() if r == row] or [0]) + GAP_Y for row in range(rows)]
    # An arrow back to an earlier step, past another step, returns up the left edge. The shorter loop runs closer in.
    back = [i for i, e in enumerate(edges)
            if not e.get("no") and slot[e["to"]][0] == STEPS and slot[e["to"]][1] < slot[e["from"]][1]
            and any(slot[n][0] == STEPS and slot[e["to"]][1] < slot[n][1] < slot[e["from"]][1] for n in line)]
    back.sort(key=lambda i: slot[edges[i]["from"]][1] - slot[edges[i]["to"]][1])
    gutter = max(0, LOOP_STEP * len(back) - 10)
    x0 = pad + gutter
    ys, y = [], top
    for h in heights:
        ys.append(y + h / 2)
        y += h
    # A lane is as wide as its widest box needs, so a box that holds its feedback loops keeps the gap beside it clear.
    lanes = max(lane for lane, _ in slot.values()) + 1
    wide = [max([LANE_W] + [size[n][0] + LANE_W - 216 for n, (lane_at, _) in slot.items() if lane_at == lane]) for lane in range(lanes)]
    # Every No has a lane of its own beside the steps.
    noes = sum(bool(e.get("no")) for e in edges)
    beside = NO_ROOM + (noes - 1) * BUS if noes else 0
    room = beside if lanes > 1 else 0
    xs = [x0 + sum(wide[:lane]) + wide[lane] / 2 + room * (lane > 0) for lane in range(lanes)]
    centers = {name: (xs[lane], ys[row]) for name, (lane, row) in slot.items()}
    box = {name: (centers[name], size[name]) for name in nodes}
    for name, node in nodes.items():
        node["x"], node["y"] = centers[name]
    paths = route(edges, slot, box, back, x0, heights, nodes)
    apart(paths, edges, box, (min(pad / 2, x0 - LOOP_STEP * len(back)), top - 4, x0 + sum(wide) + beside + pad, y - 4))
    labels(paths, edges, box, nodes)
    # The chart is as wide as its lanes, or as an arrow or label that runs out past them.
    reach = [x for path in paths for x, _ in path["points"]]
    reach += [path["label"][0] + len(e["label"]) * 2.85 + 6 for e, path in zip(edges, paths) if e["label"]]
    return {"width": int(max(pad * 2 + gutter + sum(wide) + room, max(reach, default=0) + pad / 2)), "floor": int(y), "paths": paths,
            "steps": numbered(nodes, line), "centers": centers}


def numbered(nodes, line):
    """The number of each step; a gate or a valve sits on the line between two steps and has none."""
    boxes = [name for name in line if nodes[name]["kind"] not in ("valve", "gate", "nogate")]
    return {name: i + 1 for i, name in enumerate(boxes)}


def route(edges, slot, box, back, x0, heights, nodes):
    """Each arrow's path: straight when its ends share a row or a lane with nothing between, up the left edge when it goes
    back past a step, and otherwise across, along and into the box from the side, turning beside the box it reaches."""
    taken = {slot[n]: n for n in nodes}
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
    # Arrows that share a side of a box would cross there unless spread.
    # Spread the arrows on each side of each box, in the order of the boxes at their other ends.
    groups = collections.defaultdict(list)
    for i, (kind, out, into) in enumerate(plans):
        groups[(edges[i]["from"], out)].append((i, edges[i]["to"]))
        groups[(edges[i]["to"], into)].append((i, edges[i]["from"]))
    offset = {}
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
            bus[i] = BUS + k * BUS
    for name in {edges[i]["to"] for i, plan in enumerate(plans) if plan[0] == "no"}:
        mine = [i for i, plan in enumerate(plans) if plan[0] == "no" and edges[i]["to"] == name]
        for k, i in enumerate(sorted(mine, key=lambda i: slot[edges[i]["from"]][1])):
            bus[i] = k * BUS
    loops = {i: x0 + 16 - k * LOOP_STEP for k, i in enumerate(back)}

    def beside(i, name, side):
        """Where an arrow runs upright to come into a box from the side: just outside it, and outside any wider box in its
        lane on the rows the arrow passes, so a box that holds its feedback loops is not run through."""
        lane, rows = slot[name][0], sorted((slot[edges[i]["from"]][1], slot[name][1]))
        near = [box[n] for n, (l, r) in slot.items() if l == lane and rows[0] <= r <= rows[1]]
        if side == "right":
            return max((cx + w / 2 + 3) for (cx, _), (w, _) in near) + bus[i]
        return min((cx - w / 2 - 3) for (cx, _), (w, _) in near) - bus[i]
    paths = []
    for i, (e, (kind, out, into)) in enumerate(zip(edges, plans)):
        a, b = e["from"], e["to"]
        start, end = port(i, a, out), port(i, b, into)
        if kind == "straight":
            # A straight arrow stays level or upright: both ends take the port of the box it reaches, when that fits the box it leaves.
            (ax, ay), (aw, ah) = box[a]
            if out in ("left", "right") and abs(end[1] - ay) < ah / 2 - 4:
                start = (start[0], end[1])
            elif out in ("top", "bottom") and abs(end[0] - ax) < aw / 2 - 4:
                start = (end[0], start[1])
            points = [start, end]
        elif kind == "no":
            mine = [slot[o["from"]][1] for o in edges if o.get("no") and o["to"] == b]
            past = [box[n] for n, (lane, row) in slot.items() if lane == slot[b][0] and slot[b][1] <= row <= max(mine)]
            x = max(max(box[o["from"]][0][0] + box[o["from"]][1][0] / 2 for o in edges if o.get("no") and o["to"] == b) + NO_RUN,
                    max(cx + w / 2 for (cx, _), (w, _) in past) + 2 * BUS) + bus[i]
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
            x = max(start[0], end[0]) + bus[i]
            points = [start, (x, start[1]), (x, end[1]), end]
        else:
            y = max(start[1], end[1]) + bus[i]
            points = [start, (start[0], y), (end[0], y), end]
        paths.append({"d": polyline(points), "points": sampled(points), "segments": list(zip(points, points[1:]))})
    return paths


def spots_of(path, half_w, half_h):
    """The points where a label may sit on one arrow, best first: the middle of its longest level stretch, then of the
    others, then points farther out toward their ends, then every few points along them, then points just beside them."""
    # A label reads best on a level stretch, so the longest level one is tried first.
    stretches = sorted(path["segments"], key=lambda s: (abs(s[1][0] - s[0][0]) < abs(s[1][1] - s[0][1]) * 0.5,
                                                        -(abs(s[1][0] - s[0][0]) + abs(s[1][1] - s[0][1]))))
    spots = [(ax + (bx - ax) * f, ay + (by - ay) * f) for f in SPOTS for (ax, ay), (bx, by) in stretches]
    # Then every few points along each stretch, so a label can still find the gap between two boxes on a long run.
    for (ax, ay), (bx, by) in stretches:
        length = abs(bx - ax) + abs(by - ay)
        spots += [(ax + (bx - ax) * k * 4 / length, ay + (by - ay) * k * 4 / length) for k in range(1, int(length // 4))]
    # Last, beside the line instead of on it: left or right of an upright stretch, above or below a level one.
    for (ax, ay), (bx, by) in stretches:
        length = abs(bx - ax) + abs(by - ay)
        shifts = [(-half_w - 3, 0), (half_w + 3, 0)] if abs(bx - ax) < abs(by - ay) else [(0, -half_h - 3), (0, half_h + 3)]
        for k in sorted(range(1, int(length // 4)), key=lambda k: abs(k * 4 - length / 2)):
            x, y = ax + (bx - ax) * k * 4 / length, ay + (by - ay) * k * 4 / length
            spots += [(x + dx, y + dy) for dx, dy in shifts]
    return spots


def labels(paths, edges, box, nodes, spots_for=spots_of):
    """Where each arrow's label sits: the first spot clear of every box, of labels already placed and of other arrows (or it
    reads as theirs). The most crowded label goes first, so it keeps room; with no spot clear, the one covering least."""
    def cut(x, y, half_w, half_h, px, py, pw, ph):
        return max(0, min(x + half_w, px + pw) - max(x - half_w, px - pw)) * max(0, min(y + half_h, py + ph) - max(y - half_h, py - ph))
    def on_box(x, y, half_w, half_h):
        return any(abs(x - cx) <= half_w + w / 2 and abs(y - cy) <= half_h + h / 2 for (cx, cy), (w, h) in box.values())
    wanted = []
    for path, e in zip(paths, edges):
        (ax, ay), (bx, by) = max(path["segments"], key=lambda s: abs(s[1][0] - s[0][0]) + abs(s[1][1] - s[0][1]))
        path["label"] = ((ax + bx) / 2, (ay + by) / 2)
        if e["label"]:
            half_w, half_h = len(e["label"]) * 2.85 + 6, 8.5
            spots = spots_for(path, half_w, half_h)
            if e.get("no"):
                # A No is read at the gate that says it, so its first run comes before any other spot.
                (ax, ay), (bx, by) = path["segments"][0]
                spots = [((ax + bx) / 2, (ay + by) / 2), *spots]
            # It is placed before the others, so none of them takes that spot.
            wanted.append(((not e.get("no"), sum(not on_box(x, y, half_w, half_h) for x, y in spots)), path, spots, half_w, half_h))
    placed = []
    for _, path, spots, half_w, half_h in sorted(wanted, key=lambda w: w[0]):
        others = [point for other in paths if other is not path for point in other["points"]]

        def on_arrow(x, y):
            return any(abs(x - px) < half_w + 2 and abs(y - py) < half_h + 2 for px, py in others)

        def clear(x, y):
            return not on_box(x, y, half_w, half_h) and all(
                abs(x - px) > half_w + pw or abs(y - py) > half_h + ph for px, py, pw, ph in placed)
        def overlap(x, y):
            # Covering another label hides words, so it costs far more than covering the edge of a box.
            return (sum(cut(x, y, half_w, half_h, *other) for other in placed) * 10
                    + sum(cut(x, y, half_w, half_h, cx, cy, w / 2, h / 2) for (cx, cy), (w, h) in box.values()))
        # A label on another arrow reads as that arrow's, so a spot clear of the other arrows comes first.
        best = (next((spot for spot in spots if clear(*spot) and not on_arrow(*spot)), None)
                or next((spot for spot in spots if clear(*spot)), None) or min(spots, key=lambda spot: overlap(*spot)))
        path["label"] = best
        placed.append((*best, half_w, half_h))
