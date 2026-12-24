"""Storage Upkeep's tickets: which faults are exempt, how a ticket reads, and filing, rewriting and closing."""
import fnmatch
import json
import re

import owner_config
from StorageUpkeepConfig import DRY, TODAY
from StorageUpkeepReadService import Unreadable, run

QUOTED = 60


def exempted(conf, store, fault):
    key = "%s/%s/%s" % (store["name"], fault[0], fault[1])
    return any(fnmatch.fnmatchcase(key, pattern) for pattern in conf["exempt"])


def body_for(store, faults):
    tally = {}
    for rule, _, _ in faults:
        tally[rule] = tally.get(rule, 0) + 1
    lines = ["- **%s** `%s` %s" % f for f in faults[:QUOTED]]
    if len(faults) > QUOTED:
        lines.append("- and %d more, in `~/storage-upkeep/state.json` on Sunday" % (len(faults) - QUOTED))
    return ("The nightly storage count found %d faults in the %s database: %s.\n\n%s\n\n"
            "Each rule, and how to fix a fault without breaking the app that uses the table, is in "
            "`error-reporting/constants/storage/standard.txt`. Work the speed faults first, then shape, one table at a "
            "time with the code that uses it. A fault that should stand gets a line under `exempt` in "
            "`error-reporting/constants/storage/storage.json` with its reason. Where a line says a person decides, "
            "leave it.\n\nThe count reads the database again every night, rewrites this list, and closes the ticket at 0. "
            "Work what one turn can finish and prove, and leave the rest listed.\n"
            % (len(faults), store["name"], ", ".join("%d %s" % (n, r) for r, n in sorted(tally.items())), "\n".join(lines)))


def tickets(conf, wanted, counted):
    """One open ticket per key in `wanted`; closes the ticket of a key that was counted and has nothing left."""
    repo = owner_config.get("github.tickets")
    if not repo:
        raise Unreadable("github.tickets is not set in the profile")
    listed = json.loads(run(["tickets", "issue", "list", "-R", repo, "--state", "open", "-L", "1000", "--json", "number,title,body"]))
    standing = {m.group(1): i for i in listed for m in [re.search(r"\(storage:([^)]+)\)", i["title"])] if m}
    said = []
    for key in sorted(set(wanted) | (counted & set(standing))):
        issue = standing.get(key)
        if key not in wanted:
            said.append("closed #%d" % issue["number"])
            if not DRY:
                run(["tickets", "issue", "close", str(issue["number"]), "-R", repo, "--comment", "The count on %s found 0 faults." % TODAY])
            continue
        title, body = wanted[key]
        title = "%s (storage:%s)" % (title, key)
        if not issue:
            said.append("filed %s" % title)
            if not DRY:
                run(["tickets", "issue", "create", "-R", repo, "--label", conf["label"], "--title", title, "--body", body])
        elif issue["title"] != title or (issue["body"] or "").strip() != body.strip():
            said.append("rewrote #%d" % issue["number"])
            if not DRY:
                run(["tickets", "issue", "edit", str(issue["number"]), "-R", repo, "--title", title, "--body", body])
    return said
