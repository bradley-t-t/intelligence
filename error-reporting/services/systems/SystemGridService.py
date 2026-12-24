"""Lays a chart out on the grid its entry gives, when its flows do not make one line."""
import collections

import SystemArrowService as arrow_layout
import SystemLabelService as label_layout
import SystemLineService as line_layout
from SystemBoxService import CELL_H, CELL_W, PAD, TITLE_H, box_size, center, head_size
from SystemOverlapService import overlaps

# The least room kept clear beside a box (across, down) on the grid, half of the least gap between two boxes, so arrows and
# their labels always have space between them.
GAP = (32, 26)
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
        mess = arrow_layout.clutter(edges + held.edges, laid[2], places())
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
    arrow_layout.apart(paths, edges, box, (PAD / 2, TITLE_H - 4, right + PAD / 2, bottom - 4))
    # A label sits on its arrow, on the longest level run first, and never on a box or another label.
    label_layout.labels(paths, edges, box, nodes)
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
                found += arrow_layout.meets(points, cx, cy, w / 2 - 1, h / 2 - 1)
            else:
                found += arrow_layout.meets(points, cx, cy, w / 2 + 4, h / 2 + 4)
        return found

    def stubby(points):
        """Whether the last run is too short to show the arrow's head and some line behind it."""
        (x1, y1), (x2, y2) = points[-2:]
        return abs(x2 - x1) + abs(y2 - y1) < arrow_layout.HEAD

    def tight(points):
        """How many boxes it does not join it runs close along, where it would look like their edge."""
        return sum(arrow_layout.meets(points, cx, cy, w / 2 + 12, h / 2 + 12) for name, ((cx, cy), (w, h)) in box.items() if name not in (edge["from"], edge["to"]))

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
                if y1 == y2 and v1 == v2 and abs(y1 - v1) < arrow_layout.APART:
                    along_ += max(0, min(max(x1, x2), max(u1, u2)) - max(min(x1, x2), min(u1, u2)))
                elif x1 == x2 and u1 == u2 and abs(x1 - u1) < arrow_layout.APART:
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
        best = arrow_layout.through(doors(ax, ay, a0, a1), doors(bx, by, b0, b1), box, frame) or best
    return {"d": arrow_layout.polyline(best), "points": arrow_layout.sampled(best), "segments": list(zip(best, best[1:])), "ends": best}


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
        step = min(arrow_layout.PORT, ((h if across else w) - 24) / (len(members) - 1))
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
        path.update(d=arrow_layout.polyline(pts), points=arrow_layout.sampled(pts), segments=list(zip(pts, pts[1:])))
