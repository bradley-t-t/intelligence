#!/usr/bin/env python3
"""Fail a pull request that ties a routine or a skill to one Opus version, or puts a routine back on a model the
owner has moved every routine off. Claude Code reads the plain name `opus` as the newest Opus, so a version written
into a file is one that falls behind at the next release.

`superseded` in constants/usage/prices.json maps each such model to the one that replaced it. The map is read
from the base branch as well as from this one, so a pull request cannot pass by deleting an entry: one missing
here fails too. The price table keeps the old model's row, to price turns already run.

Usage: RoutineModelService.py <root> <base ref>. Exits 0 when clean, 1 naming each line, 2 when it could
not read a map."""

import json
import re
import subprocess
import sys

PRICES = "error-reporting/constants/usage/prices.json"


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True)


def main():
    root, base = sys.argv[1], sys.argv[2]
    shown = git(root, "show", "%s:%s" % (base, PRICES))
    try:
        if shown.returncode:
            raise ValueError(shown.stderr.strip())
        before = json.loads(shown.stdout).get("superseded", {})
        with open("%s/%s" % (root, PRICES)) as handle:
            now = json.load(handle).get("superseded", {})
    except (OSError, ValueError) as error:
        print("could not read superseded: %s" % error)
        return 2
    wrong = ["%s: superseded no longer lists %s" % (PRICES, model) for model in before if model not in now]
    for model in sorted({**before, **now}):
        # A longer id that starts the same way, such as the successor's, is a different model.
        found = git(root, "grep", "-nP", re.escape(model) + r"(?!-?\d)", "--", "error-reporting", ":!" + PRICES,
                    ":!error-reporting/services/systems", ":!*.md", ":!*.prompt.txt")
        if found.returncode > 1:
            print("could not search for %s: %s" % (model, found.stderr.strip()))
            return 2
        wrong += ["%s (use %s)" % (line, now.get(model) or before.get(model)) for line in found.stdout.splitlines()]
    pinned = git(root, "grep", "-nP", r"claude-opus-\d", "--", "error-reporting", ".skills", ":!" + PRICES,
                 ":!error-reporting/services/systems")
    if pinned.returncode > 1:
        print("could not search for an Opus version: %s" % pinned.stderr.strip())
        return 2
    wrong += ["%s (use opus)" % line for line in pinned.stdout.splitlines() if "%s (use opus)" % line not in wrong]
    for line in wrong:
        print(line)
    print("superseded models: %d, lines to fix: %d" % (len({**before, **now}), len(wrong)))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
