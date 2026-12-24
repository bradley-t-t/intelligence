"""What the review left open in open.md, and how many nights each line has stood."""
import datetime
import hashlib
import json
import os
import re

from RoutineReviewCountService import JUDGED_FOR
from RoutineReviewStateService import HOME, REPO, SUNDAY, night_of, sh, text_of, write_lines

OPEN = HOME + "/routine-review/open.md"
AGES = HOME + "/routine-review/open-ages.json"
OPEN_RAISE = "open 7 nights or more"
# Nights a line may sit in open.md before the run's status line raises it.
OPEN_NIGHTS = 7
# A date in brackets, like a (since 2026-12-02) tag, is not part of what a line of open.md says.
DATE_TAG = re.compile(r"\s*\([^)]*\d{4}-\d{2}-\d{2}[^)]*\)")


def open_key(line):
    """A line of open.md and the key open-ages.json holds its first night under: its words, with any date tag off."""
    words = " ".join(DATE_TAG.sub("", line.lstrip("- ")).split())
    return hashlib.sha1(words.encode()).hexdigest()[:16], words


def open_raise(nights, words):
    """The one wording a line of open.md is listed and raised in."""
    return "- %d nights: %s" % (nights, words[:100])


def landed_since(first, words):
    """Up to 3 commits on main of either repository since `first` whose subject names what this line of
    open.md is about, newest first. A line quoting no failure count and asking for no remedy -- an
    observation, like "X is not confirmed" or "nothing retries Y" -- is falsified by nothing else in the
    facts, so it sits until a person is raised for a defect fixed days earlier (intelligence#3086: two such
    lines sat 8 nights past the fixes that landed on Dec 11 and Dec 12). The change that answers a line is
    the one thing that can retire it, so it is collected beside the line the night the line is raised."""
    label = " ".join(re.findall(r"\w+", words.split(":")[0].lower()))
    if len(label) < 5:
        return []
    found = []
    # From the midnight before the line's first night, spelled out: a bare date fills the time of day from
    # now, which hides a change that landed earlier today, and a line is often written the same day its fix
    # landed. The time is always given in full for the same reason.
    since = (first - datetime.timedelta(days=1)).isoformat() + "T00:00:00"
    for repo in (REPO, SUNDAY):
        log = sh("git -C %s log origin/main --no-merges --since=%s --pretty=%%h%%x1f%%s --max-count=300"
                 % (repo, since), 60)
        for record in log.splitlines():
            sha, _, subject = record.partition("\x1f")
            if sha and label in " ".join(re.findall(r"\w+", subject.lower())):
                found.append("  landed since: %s %s %s" % (os.path.basename(repo), sha, subject[:110]))
    return found[:3]


def open_late(ages):
    """The lines open.md holds now that have been open OPEN_NIGHTS nights or more, in the words they are raised in.
    A line with no night of its own is one the turn has just written, so tonight is its first."""
    tonight = datetime.date.today()
    late = []
    for line in text_of(OPEN).splitlines():
        if not line.strip():
            continue
        key, words = open_key(line)
        entry = ages.get(key) if isinstance(ages, dict) else None
        first = night_of(entry.get("first")) if isinstance(entry, dict) else None
        nights = (tonight - (first or tonight)).days
        if nights >= OPEN_NIGHTS:
            late.append(open_raise(nights, words))
    return late


def left_open(put):
    """open.md's line count and each line's age (open-ages.json). A removed line keeps its night for 7 more nights,
    and a new line sharing 60% of its words takes that night over, so rewording never resets an age."""
    lines = [l for l in text_of(OPEN).splitlines() if l.strip()]
    try:
        seen = json.loads(text_of(AGES) or "{}")
    except ValueError:
        seen = {}
    seen = {k: v for k, v in (seen.items() if isinstance(seen, dict) else ()) if isinstance(v, dict)
            and night_of(v.get("first")) and isinstance(v.get("words"), str)}
    tonight = datetime.date.today()
    current = {}
    for line in lines:
        key, words = open_key(line)
        current[key] = words
    gone = {k: v for k, v in seen.items() if k not in current
            and (tonight - (night_of(v.get("gone")) or tonight)).days <= JUDGED_FOR}
    tokens = lambda text: set(re.findall(r"\w+", text.lower()))  # noqa: E731
    ages, late = {}, []
    put("\n## open.md: %d lines, cap 40%s, %d taken out tonight\n" % (
        len(lines), " (OVER CAP)" if len(lines) > 40 else "", sum(1 for v in gone.values() if not v.get("gone"))))
    for key, words in current.items():
        first = night_of(seen[key]["first"]) if key in seen else tonight
        for entry in gone.values():
            # Measured against the shorter line, so a short line that gains a progress note keeps its night,
            # and both halves of a split line keep it. Three shared words at least, so "the vault" alone is not it.
            mine, theirs = tokens(words), tokens(entry["words"])
            shared = len(mine & theirs)
            if key not in seen and shared >= 3 and shared >= 0.6 * min(len(mine), len(theirs)):
                first = min(first, night_of(entry["first"]))
        first = min(first, tonight)
        ages[key] = {"first": first.isoformat(), "words": words}
        nights = (tonight - first).days
        put(open_raise(nights, words))
        if nights >= OPEN_NIGHTS:
            late.append((open_raise(nights, words), first, words))
    if not lines:
        put("- empty")
    for old, entry in gone.items():
        ages[old] = dict(entry, gone=entry.get("gone") or tonight.isoformat())
    write_lines(AGES, [json.dumps(ages, sort_keys=True) + "\n"])
    put("\n### Raise tonight: %s\n" % OPEN_RAISE)
    if not late:
        put("- none")
    for line, first, words in late:
        put(line)
        # Only for a line this old: it has outlived every other test the review makes, and the change that
        # answers it is the last thing that can take it out before a person is raised for work already done.
        for landed in landed_since(first, words):
            put(landed)
