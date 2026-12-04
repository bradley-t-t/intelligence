#!/usr/bin/env python3
"""Compare the routine list this checkout holds with the one the host's profile serves.

`ROUTINES` in services/errors/ServerFeedService.py is only live on a host whose profile leaves
`host.routines_feed` unset: where that key is set, the feed replaces the whole list with it and
says nothing. So a corrected sentence can be committed, deployed and still unserved, which is
what happened to the error-monitor row. This reads both and names every row they disagree on.

    routines-feed-check.py <path to ServerFeedService.py>   < the host's host.routines_feed JSON

Nothing on stdin means the host does not override, and the checkout's list is what it serves.
A row only the host holds is reported as an extra row, not a failure: a host that runs more
routines than the repo lists is the reason the override exists. A row both lists hold that
disagrees on any key is the failure, because one of the two copies is then describing behaviour
nothing has. A row only the checkout holds is a failure too: the host's list has dropped a
routine this repo says runs there, so nothing ever reports it missing.

Exits 0 when the two agree, 1 when they do not, and 2 when the comparison could not be made.
"""

import ast
import json
import sys


def repo_routines(path):
    """The ROUTINES list, read out of the source rather than imported: the module pulls in the
    host's profile reader, which is installed on the Pi and not in this checkout."""
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "ROUTINES":
                # The list is literal apart from arithmetic like `60 * 26`, which literal_eval
                # refuses, so the expression is compiled on its own with nothing to call.
                code = compile(ast.Expression(body=node.value), path, "eval")
                return eval(code, {"__builtins__": {}}, {})  # noqa: S307  one literal expression
    raise ValueError("no ROUTINES list in %s" % path)


def by_id(rows, whose):
    """Rows indexed on id, with a repeated or missing id reported rather than quietly collapsed."""
    index, complaints = {}, []
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            complaints.append("%s row %d is not an object" % (whose, position + 1))
            continue
        name = row.get("id")
        if not name:
            complaints.append("%s row %d has no id" % (whose, position + 1))
        elif name in index:
            complaints.append("%s holds the id '%s' twice" % (whose, name))
        else:
            index[name] = row
    return index, complaints


def disagreements(mine, theirs):
    """Every key the two copies of one row answer differently."""
    found = []
    for key in sorted(set(mine) | set(theirs)):
        if key == "id" or mine.get(key) == theirs.get(key):
            continue
        if key not in mine:
            found.append("%s is only on the Pi" % key)
        elif key not in theirs:
            found.append("%s is only in this checkout" % key)
        else:
            found.append(key)
    return found


def main(argv):
    if len(argv) != 2:
        print("  usage: routines-feed-check.py <path to ServerFeedService.py>")
        return 2
    try:
        mine = repo_routines(argv[1])
    except (OSError, SyntaxError, TypeError, ValueError) as problem:
        print("  the checkout's routine list could not be read: %s" % problem)
        return 2

    raw = sys.stdin.read().strip()
    if not raw:
        print("deploy: the Pi's profile sets no routine list, so it serves this checkout's")
        return 0
    try:
        served = json.loads(raw)
    except ValueError as problem:
        print("  the Pi's host.routines_feed is not readable JSON: %s" % problem)
        return 2
    if not isinstance(served, list):
        print("  the Pi's host.routines_feed is not a list, so the feed ignores it")
        return 2

    ours, complaints = by_id(mine, "this checkout")
    pis, theirs_complaints = by_id(served, "the Pi")
    complaints += theirs_complaints

    for name in sorted(set(ours) & set(pis)):
        keys = disagreements(ours[name], pis[name])
        if keys:
            complaints.append("'%s' disagrees on %s" % (name, ", ".join(keys)))
    for name in sorted(set(ours) - set(pis)):
        complaints.append("'%s' is in this checkout and not in the Pi's list, so the feed never reports it" % name)

    extras = sorted(set(pis) - set(ours))
    for name in extras:
        print("  %-56s only on the Pi" % name)
    if extras:
        print("deploy: the Pi's routine list carries %d row(s) this checkout does not, which is allowed" % len(extras))

    if not complaints:
        print("deploy: every routine row the Pi serves matches this checkout")
        return 0
    for line in complaints:
        print("  %s" % line)
    print("deploy: the Pi's profile serves the routine list, and it disagrees with this checkout - "
          "mtoa_config.py set host.routines_feed on the Pi is what a reader sees, "
          "so ROUTINES and that key have to be changed together")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
