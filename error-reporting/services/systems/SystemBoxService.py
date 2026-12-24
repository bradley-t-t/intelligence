"""The size of every box on a chart, what it holds, where its words and rows sit, and which of the page's switches hide it."""
import SystemColorService as colors
import SystemRingService as rings

CELL_W, CELL_H, BOX_H, BOX_MAX, PAD, TITLE_H = 300, 136, 54, 244, 24, 46
# Height of the line at the top of a box that names what the box is.
TAG_H = 15
# The valve drawn on a flow where feedback loops open or hold it: (width, height) of the space it takes on the line.
VALVE = (34, 32)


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


# What a reader can switch off on the page, by what a box is: another system, a feedback loop, a missing loop or a tool.
KINDS = (("system", "Other Systems", "var(--system)"), ("check", "Feedback Loops", "var(--loop)"),
         ("miss", "Missing Loops", "var(--miss)"), ("help", "Tools", "var(--help)"))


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
        found[name] = (["system"] * (bool(node["links"]) and boxes[name] not in ("stock", "in", "out", "miss"))
                       + [kind] * (kind in ("check", "miss") and not moves) + ["help"] * (boxes[name] == "help"))
    return found


def ring_boxes(nodes):
    """The room each loop beside a box takes between the two, by a name of its own."""
    return {f"the ring of {name}": rings.ring_box(nodes, name, box_size, head_size) for name, node in nodes.items()
            if node.get("host") and not node.get("docked")}
