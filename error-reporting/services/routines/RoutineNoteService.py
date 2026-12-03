#!/usr/bin/env python3
"""Writes one run-ledger line for a routine that runs off this host (the Mac, the PC or claude.ai).
Usage: routine-note.py <id> ok|attention|fail [reason ...]. Refuses an id not in ~/offbox-watch/offbox.json."""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REGISTRY = os.path.expanduser("~/offbox-watch/offbox.json")
OUTCOMES = {"ok": 0, "attention": 0, "fail": 1}


def main():
    args = sys.argv[1:]
    if len(args) < 2 or args[1] not in OUTCOMES or not re.fullmatch(r"[\w.-]{1,60}", args[0]):
        sys.exit("routine-note.py <id> ok|attention|fail [reason ...]")
    try:
        with open(REGISTRY) as handle:
            known = {entry["id"] for entry in json.load(handle)}
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit("routine-note: cannot read %s: %s" % (REGISTRY, error))
    if args[0] not in known:
        sys.exit("routine-note: %s is not in %s; add it there first" % (args[0], REGISTRY))
    sys.path.insert(0, HERE)
    import routine_ledger
    routine_ledger.append(args[0], args[1], OUTCOMES[args[1]], 0.0, " ".join(args[2:]))
    print("noted %s %s" % (args[0], args[1]))


if __name__ == "__main__":
    main()
