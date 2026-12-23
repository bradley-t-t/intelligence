"""Lays a chart out as a line, top to bottom: steps down the left in the order things happen, each feedback loop beside
its step, each missing loop beside what it fails to reach, and back-arrows up the left edge, so a loop is drawn as a loop."""
import collections
import heapq
import itertools

# Width of a lane, space between rows, distance between two loops on the left edge, the radius of a loop's corners,
# space between two arrows on one side of a box, and between two arrows that turn beside the same box.
# No step is under APART, the least room between two arrows that run side by side, whatever they are.
APART = 15
LANE_W, GAP_Y, LOOP_STEP, PORT, BUS = 320, 52, APART, 20, APART
# The straight run an arrow needs at the end it reaches: its head and some line behind it, which nothing else may cover or cross.
HEAD = 28
# How far a gate's No runs out before it turns back, so its label fits on it, and the room that adds beside the steps.
NO_RUN, NO_ROOM = 112, 84
# How far along two arrows may run closer than APART.
BESIDE = 4
# How far back from a turn an arrow starts to round it.
BEND = 10
STEPS, CHECKS, MISSING = 0, 1, 2
# The width a chart is still read at with ease on a page.
READS = 1150


# Where along a stretch a label may sit, as a share of its length: the middle first, then farther out.
SPOTS = (0.5, 0.4, 0.6, 0.3, 0.7, 0.22, 0.78, 0.15, 0.85)


def steps_of(nodes, edges):
    """The steps in order: a tool or parameter read before the first step, then the boxes on the one line of flow arrows. None when the flows branch."""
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
             and nodes[e["from"]]["kind"] in ("part", "param") and e["from"] not in line]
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


def through(starts, ends, box, frame, room=HEAD):
    """The way from one of `starts` to one of `ends`, each (point, direction out of its box), that enters no box: the fewest
    turns for its length, along lines `room` clear of every box. None when the boxes leave no way."""
    left, top, right, bottom = frame
    walls = [(cx - w / 2 - 5, cy - h / 2 - 5, cx + w / 2 + 5, cy + h / 2 + 5) for (cx, cy), (w, h) in box.values()]
    ahead = lambda point, way: (point[0] + way[0] * room, point[1] + way[1] * room)
    begins, stops = [(p, d, ahead(p, d)) for p, d in starts], [(p, d, ahead(p, d)) for p, d in ends]
    xs = sorted({x for a, _, b, _ in walls for x in (a - room, b + room) if left <= x <= right} | {q[0] for _, _, q in begins + stops})
    ys = sorted({y for _, a, _, b in walls for y in (a - room, b + room) if top <= y <= bottom} | {q[1] for _, _, q in begins + stops})
    column, line = {x: i for i, x in enumerate(xs)}, {y: i for i, y in enumerate(ys)}
    shut = lambda a, b: any(min(a[0], b[0]) < r and max(a[0], b[0]) > l and min(a[1], b[1]) < d and max(a[1], b[1]) > u for l, u, r, d in walls)
    aims = {(q, (-d[0], -d[1])): p for p, d, q in stops if not shut(q, q)}
    heap, seen = [(0, n, q, d, (p, q)) for n, (p, d, q) in enumerate(begins) if not shut(q, q)], set()
    count = len(heap)
    while heap:
        cost, _, at, way, path = heapq.heappop(heap)
        if (at, way) in seen:
            continue
        seen.add((at, way))
        if (at, way) in aims:
            points = [*path, aims[at, way]]
            # Only the turns are kept.
            return [p for i, p in enumerate(points) if i in (0, len(points) - 1)
                    or (points[i - 1][0] == p[0]) != (p[0] == points[i + 1][0])]
        for turn in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if turn == (-way[0], -way[1]):
                continue
            i, j = column[at[0]] + turn[0], line[at[1]] + turn[1]
            if 0 <= i < len(xs) and 0 <= j < len(ys):
                to = (xs[i], ys[j])
                if not shut(at, to):
                    count += 1
                    heapq.heappush(heap, (cost + abs(to[0] - at[0]) + abs(to[1] - at[1]) + 90 * (turn != way), count, to, turn, (*path, to)))
    return None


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


def meets(points, cx, cy, half_w, half_h):
    """Whether straight, square-turned runs through these points enter the box around (cx, cy)."""
    left, right, top, bottom = cx - half_w, cx + half_w, cy - half_h, cy + half_h
    ax, ay = points[0]
    for bx, by in points[1:]:
        if (ax < right or bx < right) and (ax > left or bx > left) and (ay < bottom or by < bottom) and (ay > top or by > top):
            return True
        ax, ay = bx, by
    return False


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

    def lane(run):
        """(whether it is level, where it lies, where it starts, where it ends)"""
        (ax, ay), (bx, by) = run
        return (True, ay, min(ax, bx), max(ax, bx)) if abs(ay - by) < 0.1 else (False, ax, min(ay, by), max(ay, by))
    flat = [(j, *map(lane, runs(line))) for j, line in enumerate(lines)]

    def cost(i, points):
        """(how far it shares a lane, how many arrows it crosses)"""
        shared = crossed = 0
        for one in runs(points):
            level, at, low, high = lane(one)
            for j, *others in flat:
                if j == i:
                    continue
                for way, there, near, far in others:
                    if way != level:
                        crossed += low < there < high and near < at < far
                    elif -APART + 0.1 < at - there < APART - 0.1:
                        run = min(high, far) - max(low, near)
                        shared += run if run > BESIDE else 0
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
                if was * now <= 0 or abs(now) < min(abs(was), HEAD if n == len(points) - 2 else BUS):
                    return False
        # It stays clear of a box it does not join, and moves no closer to one than 12, where it would look like the box's edge.
        return not any(meets(points, cx, cy, w / 2 + 4, h / 2 + 4)
                       or meets(points, cx, cy, w / 2 + 12, h / 2 + 12) and not meets(before, cx, cy, w / 2 + 12, h / 2 + 12)
                       for name, ((cx, cy), (w, h)) in box.items() if name not in (edges[i]["from"], edges[i]["to"]))

    for _ in range(4 * len(paths)):
        best = None
        for i, points in enumerate(lines):
            now = cost(i, points)
            # An arrow between a box and the loop beside it keeps its place; the other one moves.
            if not now[0] or edges[i].get("ring"):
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
        flat[best[1]] = (best[1], *map(lane, runs(best[2])))
    # Last, a run left close along a box its arrow does not join steps away from it, where that shares no lane and crosses nothing new.
    for i in range(len(lines)):
        strange = [spot for name, spot in box.items() if name not in (edges[i]["from"], edges[i]["to"])]
        close = lambda points: sum(meets(run, cx, cy, w / 2 + 12, h / 2 + 12) for run in runs(points) for (cx, cy), (w, h) in strange)
        if edges[i].get("ring") or not close(lines[i]):
            continue
        points, found = lines[i], []
        for k, one in enumerate(runs(points)):
            axis = 1 if abs(one[0][1] - one[1][1]) < 0.1 else 0
            for by in (sign * d for d in range(1, 25) for sign in (1, -1)):
                moved = [tuple(v + by * (n in (k, k + 1) and a == axis) for a, v in enumerate(p)) for n, p in enumerate(points)]
                if close(moved) < close(points) and fits(i, points, moved, k) and all(now <= was for now, was in zip(cost(i, moved), cost(i, points))):
                    found.append((close(moved), abs(by), k, by, moved))
        if found:
            lines[i] = min(found)[-1]
            flat[i] = (i, *map(lane, runs(lines[i])))
    for path, points in zip(paths, lines):
        path.update(d=polyline(points), points=sampled(points), segments=runs(points))


def clutter(edges, paths, boxes):
    """How hard the arrows are to follow, as a share to add to the room a layout takes: a label lying on another arrow reads as
    that arrow's, one on a piece of its own arrow too short for it hides where the arrow goes, and a crossing is one more line to tell apart.
    A line close along a box it does not join looks like that box's edge. `boxes` holds each box's center and size by name."""
    cost, wide = 0, [path["segments"][-1][1] if edge["kind"] == "flow" else None for edge, path in zip(edges, paths)]
    for i, (edge, path) in enumerate(zip(edges, paths)):
        half = len(edge["label"]) * 2.85 + 6
        turn, tip = path["segments"][-1]
        way = [(t > s) - (t < s) for s, t in zip(turn, tip)]
        mid, room = [t - 8 * w for t, w in zip(tip, way)], [8 if w else 7 for w in way]
        on_own = any(meets(run, *path["label"], 1, 1) for run in path["segments"])
        for j, other in enumerate(paths):
            if j != i and edge["label"] and any(meets(run, *path["label"], half, 8) for run in other["segments"]):
                cost += 1
            elif j != i and edge["label"] and not on_own and any(meets(run, *path["label"], half + 10, 18) for run in other["segments"]):
                # Beside its own arrow, a label this near another may be read as that one's.
                cost += 0.3
            if j > i:
                cost += 0.05 * sum(across(one, two) for one in path["segments"] for two in other["segments"])
            # Two wide heads side by side need the space of both.
            if i < j < len(wide) and wide[i] and wide[j] and abs(tip[0] - wide[j][0]) + abs(tip[1] - wide[j][1]) < 22:
                cost += 0.8
            # An arrow's head needs its last run to itself.
            if j != i and not edge.get("ring"):
                cost += 1.5 * any(meets(run, *mid, *room) for run in other["segments"][:-1])
        if len(path["segments"]) > 1 and abs(tip[0] - turn[0]) + abs(tip[1] - turn[1]) < HEAD - 2:
            cost += 0.8
        if not edge.get("ring"):
            cost += 0.4 * sum(any(meets(run, cx, cy, w / 2 + 11, h / 2 + 11) for run in path["segments"])
                              for name, ((cx, cy), (w, h)) in boxes.items() if name not in (edge["from"], edge["to"]))
        x, y = path["label"]
        if edge["label"] and not edge.get("ring") and any(
                ay == by and min(ax, bx) <= x <= max(ax, bx) and abs(y - ay) < 2 and abs(ax - bx) < 2 * half + 20 for (ax, ay), (bx, by) in path["segments"]):
            cost += 0.15
    # Rounded, so every version of Python weighs two layouts the same.
    return round(cost, 4)


def across(one, two):
    """Whether a level run and an upright one cross."""
    ((ax, ay), (bx, by)), ((cx, cy), (dx, dy)) = one, two
    if ay != by:
        ((ax, ay), (bx, by)), ((cx, cy), (dx, dy)) = two, one
    return ay == by and cx == dx and min(ax, bx) < cx < max(ax, bx) and min(cy, dy) < ay < max(cy, dy)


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


def spots_of(path, half_w, half_h):
    """The points where a label may sit on one arrow, best first: the middle of its longest level stretch, then of the
    others, then points farther out toward their ends, then every few points along them, then points just beside them."""
    # A label reads best on a level stretch, so the longest level one is tried first.
    stretches = sorted(path["segments"], key=lambda s: (abs(s[1][0] - s[0][0]) < abs(s[1][1] - s[0][1]) * 0.5,
                                                        -(abs(s[1][0] - s[0][0]) + abs(s[1][1] - s[0][1]))))
    (ax, ay), (bx, by) = path["segments"][0]
    long = abs(bx - ax) + abs(by - ay)
    if len(path["segments"]) == 1 and long < 3 * HEAD:
        # On a short straight arrow the label takes the middle of the line, not of the line and its head.
        middle = (long - HEAD / 2 + 4) / 2 / long
        stretches = [((ax, ay), (ax + (bx - ax) * middle * 2, ay + (by - ay) * middle * 2)), *stretches]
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
    wanted, placed = [], []
    for path, e in zip(paths, edges):
        if e.get("ring"):
            (ax, ay), (bx, _) = path["segments"][0]
            path["label"] = ((ax + bx) / 2, ay)
            placed.append((*path["label"], len(e["label"]) * 2.85 + 6, 8.5))
            continue
        (ax, ay), (bx, by) = max(path["segments"], key=lambda s: abs(s[1][0] - s[0][0]) + abs(s[1][1] - s[0][1]))
        path["label"] = ((ax + bx) / 2, (ay + by) / 2)
        if e["label"]:
            half_w, half_h = len(e["label"]) * 2.85 + 6, 8.5
            spots = spots_for(path, half_w, half_h)
            if e.get("no"):
                # A No is read at the gate that says it, so its first run comes before any other spot.
                (ax, ay), (bx, by) = path["segments"][0]
                spots = [((ax + bx) / 2, (ay + by) / 2), *spots]
            # On a lane at the chart's left edge it moves right until all of it is on the chart.
            spots = [(max(x, half_w + 6), y) for x, y in spots]
            # It is placed before the others, so none of them takes that spot.
            wanted.append(((not e.get("no"), sum(not on_box(x, y, half_w, half_h) for x, y in spots)), path, spots, half_w, half_h))
    tips = []
    for path, e in zip(paths, edges):
        (ax, ay), (bx, by) = path["segments"][-1]
        long, side = (17, 9) if e["kind"] == "flow" else (12, 6)
        tips.append((bx, by, bx - long * ((bx > ax) - (bx < ax)), by - long * ((by > ay) - (by < ay)), side))
    for _, path, spots, half_w, half_h in sorted(wanted, key=lambda w: w[0]):
        # The heads of all the arrows, wider than their lines, which no label may cover.
        heads = [((x1 + x2) / 2, (y1 + y2) / 2, abs(x2 - x1) / 2 + side, abs(y2 - y1) / 2 + side) for x1, y1, x2, y2, side in tips]
        others = [(min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)) for other in paths if other is not path for (ax, ay), (bx, by) in other["segments"]]

        def on_arrow(x, y):
            return any(abs(x - hx) < half_w + hw and abs(y - hy) < half_h + hh for hx, hy, hw, hh in heads) or any(x - half_w - 2 < right and x + half_w + 2 > left and y - half_h - 2 < low and y + half_h + 2 > high for left, right, high, low in others)

        def whole(x, y):
            """Whether the arrow still shows its head, its start and every turn with the label there."""
            for k, ((ax, ay), (bx, by)) in enumerate(path["segments"]):
                if not meets(((ax, ay), (bx, by)), x, y, half_w, half_h):
                    continue
                level, last = abs(ay - by) < 0.1, k == len(path["segments"]) - 1
                at, half, a, b = (x, half_w, ax, bx) if level else (y, half_h, ay, by)
                if abs(at - a) < half + 7 or abs(at - b) < half + (HEAD - 10 if last else 10):
                    return False
            return True

        def clear(x, y):
            return not on_box(x, y, half_w, half_h) and all(
                abs(x - px) > half_w + pw or abs(y - py) > half_h + ph for px, py, pw, ph in placed)
        def overlap(x, y):
            # Covering another label hides words, so it costs far more than covering the edge of a box.
            return round(sum(cut(x, y, half_w, half_h, *other) for other in placed) * 10
                         + sum(cut(x, y, half_w, half_h, cx, cy, w / 2, h / 2) for (cx, cy), (w, h) in box.values()), 3)
        def near(x, y):
            """Whether the label stands off its own arrow and close to another."""
            return (not any(meets(run, x, y, 1, 1) for run in path["segments"])
                    and any(x - half_w - 10 < right and x + half_w + 10 > left and y - half_h - 10 < low and y + half_h + 10 > high for left, right, high, low in others))
        # A label on another arrow reads as that arrow's, so a spot clear of the other arrows comes first.
        best = (next((spot for spot in spots if clear(*spot) and not on_arrow(*spot) and whole(*spot) and not near(*spot)), None)
                or next((spot for spot in spots if clear(*spot) and not on_arrow(*spot) and whole(*spot)), None)
                or next((spot for spot in spots if clear(*spot) and not on_arrow(*spot)), None)
                or next((spot for spot in spots if clear(*spot)), None) or min(spots, key=lambda spot: overlap(*spot)))
        path["label"] = best
        placed.append((*best, half_w, half_h))
