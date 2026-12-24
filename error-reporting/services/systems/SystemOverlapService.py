"""What on a laid-out chart lies on top of something else, and whether the chart holds together as one."""
import SystemArrowService as arrow_layout
import SystemNetworkService as network
from SystemBoxService import box_size, center, ring_boxes


def overlaps(nodes, edges, paths):
    """The crossings of boxes already laid out with their arrows' paths."""
    found = [f'arrow {e["from"]} to {e["to"]} runs along arrow {o["from"]} to {o["to"]}'
             for e, o in arrow_layout.beside_each_other(edges, paths)]
    held = [*((name, (center(node), box_size(node))) for name, node in nodes.items()), *ring_boxes(nodes).items()]
    for edge, path in zip(edges, paths):
        (lx, ly), half = path["label"], len(edge["label"]) * 2.85 + 6
        for name, ((cx, cy), (w, h)) in held:
            w, h = w / 2, h / 2
            if edge.get("ring") and name.startswith("the ring of "):
                continue
            if name not in (edge["from"], edge["to"]) and any(arrow_layout.meets(run, cx, cy, w, h) for run in path["segments"]):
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
