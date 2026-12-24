"""Reads skip.txt: what the setup pass leaves alone, removes and keeps as one machine's own."""

import fnmatch
import os
import re

from ClaudeSyncStateService import BASE, SETUP_SIDES

SKIP_PATH = os.path.join(BASE, "skip.txt")
SKIP_CAP = 15
# At most this many CLAUDE.md headings may be kept as one machine's own with an "own" line.
OWN_CAP = 12
REMOVE_CAP = 10
# Hours a remove line may have nothing left to remove on every machine it names before each run
# asks for it to be cut, so a thing that comes back within a day keeps its line.
SPENT_HOURS = 24
# A remove line names exactly one thing, with no wildcard anywhere: one file in one of
# the folders the sync carries, or one hook entry as hook:<event>:<matcher>:<script>. "pi:" or "pi,pc:" may come first.
REMOVE_FILES = re.compile(r"^(?:(?:mac|mini|pi|pc)(?:,(?:mac|mini|pi|pc))*:)?(?:skills|hooks|output-styles|commands|agents)/(?:[^*?\[\]/]+/)*[^*?\[\]/]+$")
REMOVE_HOOK = re.compile(r"^(?:(?:mac|mini|pi|pc)(?:,(?:mac|mini|pi|pc))*:)?hook:[^*?\[\]:]+:[^*?\[\]:]*:[^*?\[\]:/]+$")
MACHINE_PREFIX = re.compile(r"^((?:mac|mini|pi|pc)(?:,(?:mac|mini|pi|pc))*):(.*)$")


def read_skiplist(path):
    """Reads the skip list: (mode, skips, removals, shared sections, notes, reasons apply cannot
    run, own headings as side -> list), or None. Only "mode: apply" applies."""
    try:
        with open(path) as handle:
            raw = handle.read().splitlines()
    except OSError:
        return None
    mode, skip, remove, sections, notes, own = "report", [], [], [], [], {}
    modes, ended = 0, False
    for number, line in enumerate(raw, 1):
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        if ended:
            notes.append("skip.txt line %d comes after the end line, so it was left out: %s" % (number, line[:80]))
        elif line == "end":
            ended = True
        elif line in ("mode: report", "mode: apply"):
            modes += 1
            mode = line[len("mode: "):]
        elif line.startswith("sections:"):
            sections = [name.strip() for name in line[len("sections:"):].split(";") if name.strip()]
        elif re.match(r"^own (mac|mini|pi|pc):", line):
            side, names = line[len("own "):].split(":", 1)
            own.setdefault(side, []).extend(name.strip() for name in names.split(";") if name.strip())
        elif re.match(r"^remove \S+$", line):
            pattern = line[len("remove "):]
            if REMOVE_FILES.match(pattern) or REMOVE_HOOK.match(pattern):
                remove.append(pattern)
            else:
                notes.append("skip.txt line %d removes more than named files or one hook, so it was left out: %s" % (
                    number, line[:80]))
        elif re.match(r"^\S+$", line) and not line.lower().startswith("mode"):
            skip.append(line)
        else:
            notes.append("skip.txt line %d isn't a mode, a remove line or a pattern, so it was left out: %s" % (
                number, line[:80]))
    # A file missing its last "end" line is never trusted.
    unsure = [why for why, bad in (("it has no skip lines", not skip), ("it has no mode line", not modes),
                                   ("it has %d mode lines, so which one counts is unclear" % modes, modes > 1),
                                   ("it doesn't end with the end line", not ended),
                                   ("it has %d remove lines, over the cap of %d" % (len(remove), REMOVE_CAP),
                                    len(remove) > REMOVE_CAP)) if bad]
    return mode, skip, remove, sections, notes, unsure, own


def unlisted_sections(headings, shared, own, labels):
    """The drift check: a CLAUDE.md section neither shared nor on an "own" line, or an own line naming a
    heading the machine no longer has, is raised every run until skip.txt or the machine is put right."""
    out = []
    # The own lines past OWN_CAP are raised too.
    count = sum(len(names) for names in own.values())
    if count > OWN_CAP:
        out.append("skip.txt has %d own CLAUDE.md headings, over the cap of %d: share a rule or drop one" % (
            count, OWN_CAP))
    # headings holds only the machines read this run.
    for side, have in sorted(headings.items()):
        label = labels[side]
        loose = [h for h in have if h not in shared and h not in own.get(side, [])]
        if loose:
            out.append("CLAUDE.md on the %s has %d section%s that %s neither shared nor on an own line in skip.txt, "
                       "so %s: %s" % (label, len(loose), "s" if len(loose) > 1 else "",
                                      "are" if len(loose) > 1 else "is",
                                      "no other machine follows them" if len(loose) > 1 else
                                      "no other machine follows it", "; ".join(h[:60] for h in loose)))
        spent = [h for h in own.get(side, []) if h not in have]
        if spent:
            out.append("skip.txt has own line%s for the %s naming a CLAUDE.md section it no longer has, so cut "
                       "%s: %s" % ("s" if len(spent) > 1 else "", label, "them" if len(spent) > 1 else "it",
                                   "; ".join(spent)))
    return out


def for_machine(patterns, side):
    """The patterns that apply to one machine, with any machine prefix taken off."""
    out = []
    for pattern in patterns:
        found = MACHINE_PREFIX.match(pattern)
        if not found:
            out.append(pattern)
        elif side in found.group(1).split(","):
            out.append(found.group(2))
    return out


def matches(name, patterns):
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def removal(name, patterns):
    """Whether a remove line names this file or hook. A remove line is a literal name, so
    it matches only itself and can never take in a folder."""
    return name in patterns


def spent_removes(remove, extras, state, now):
    """Remove lines with nothing left to remove for SPENT_HOURS on every machine they name. extras holds
    only machines compared now: one asleep keeps its last state, one never compared counts as holding it."""
    record = state.setdefault("setup", {}).setdefault("removes", {})
    for line in list(record):
        if line not in remove:
            del record[line]
    out = []
    for line in remove:
        found = MACHINE_PREFIX.match(line)
        name = found.group(2) if found else line
        sides = [side for side in (found.group(1).split(",") if found else SETUP_SIDES) if side in SETUP_SIDES]
        entry = record.setdefault(line, {})
        for side in sides:
            if side in extras:
                entry[side] = name in extras[side]
        if any(entry.get(side, True) for side in sides):
            entry.pop("spent_at", None)
            continue
        entry.setdefault("spent_at", now)
        if now - entry["spent_at"] >= SPENT_HOURS * 3600:
            out.append(line)
    return out
