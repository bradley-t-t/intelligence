"""Checks the tasks of a plan before any model sees them."""

import fnmatch
import os
import re
from pathlib import Path

from LocustCommandService import command_problems
from LocustRunService import git

BRIEF_MAX = 6000          # the model holds 64K tokens, and it has to read the files as well


def problems(plan):
    """What is wrong with the tasks before any model sees them."""
    bad, owners, ids = [], {}, set()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,50}", plan.get("name", "")):
        bad.append("name must be lowercase words joined by dashes")
    for t in plan.get("tasks") or bad.append("there are no tasks") or []:
        i = str(t.get("id", ""))
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,50}", i) or i in ids:
            bad.append("id %r is missing, repeated or not lowercase words joined by dashes" % i)
        ids.add(i)
        for key in ("brief", "check", "owns"):
            if not t.get(key):
                bad.append("%s has no %s" % (i, key))
        if len(t.get("brief", "")) > BRIEF_MAX:
            bad.append("%s has a brief over %d characters: split it" % (i, BRIEF_MAX))
        for p in t.get("owns") or []:
            if os.path.isabs(p) or ".." in Path(p).parts:
                bad.append("%s owns %s, which is not a path inside its folder" % (i, p))
            elif any(part.startswith(".") for part in Path(p).parts):
                bad.append("%s owns %s, a hidden file, which a worker is refused" % (i, p))
            if plan.get("repo"):
                for q, other in owners.items():
                    if fnmatch.fnmatch(p, q) or fnmatch.fnmatch(q, p):
                        bad.append("%s and %s both own %s" % (other, i, p))
                owners[p] = i
        bad += ["%s: %s" % (i, why) for c in t.get("commands") or [] for why in command_problems(c)]
        for p in t.get("inputs") or []:
            if not Path(p).expanduser().is_file():
                bad.append("%s has an input that is not a file: %s" % (i, p))
    if plan.get("repo"):
        try:
            if git(plan["repo"], "status", "--porcelain", "--untracked-files=no").strip():
                bad.append("the repo has uncommitted changes, which the workers would not see: commit them first")
        except (RuntimeError, OSError) as e:
            bad.append(str(e))
    return bad
