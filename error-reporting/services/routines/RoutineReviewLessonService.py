"""The lessons and stop-list proposals the routines report: the ones waiting for their file, and the ones seen
twice that are still not a rule."""
import collections
import datetime
import glob
import hashlib
import json
import os
import re

from RoutineReviewLedgerService import runs
from RoutineReviewStateService import HOME, REPO, SUNDAY, UNREAD, one_line, records, sh, text_of, write_lines

# LESSON: and STOP-LINE: lines not yet on main. Each stays listed until it lands or the review
# drops it (LESSON-DROPPED: <key> <why>, which run.sh files in DROPPED).
WAITING = HOME + "/routine-review/lessons-waiting.json"
DROPPED = HOME + "/routine-review/lessons-dropped.jsonl"
# Nights a lesson may wait before the run's status line raises it.
LESSON_NIGHTS = 3
LESSON_SHOWN = 30
WAITING_RAISE = "lessons waiting %d nights or more" % LESSON_NIGHTS
TWICE_RAISE = "lessons seen twice and still not a rule"
# A lesson a run says it has seen again: in its words, by evidence from two dated runs joined with a semicolon,
# or by a count of two or more tickets, pull requests or times in its brackets. Seen twice, it should be a rule
# or a check and leave its file, so the review raises it until it does.
#
# The number of tickets a line cites is not one of these. A lesson from a single incident names that incident's
# pull request, the pull request that fixed it and the ticket it was reported under, so citing two or more is
# how a well-evidenced lesson reads on its first night, not a second sighting (2026-12-17: the ship lesson
# landed hours earlier in intelligence#3398 cites sunday#367 and sunday#368 for one incident and was raised as
# seen twice in the same run that wrote it; of the ten lines the count alone had flagged since 2026-12-01, six
# were one incident each). A real second sighting is counted instead, by the runs that report it: a lesson
# reported in two runs is raised while it waits for its file, and REPEATS holds the ones reported again after
# it reached main.
SEEN_TWICE = re.compile(r"\bseen (twice|again|in (two|a second) runs?)\b|\bthe second time\b|\bdue to become a rule\b|"
                        r"\d{4}-\d{2}-\d{2}[^;()]*;[^()]*\d{4}-\d{2}-\d{2}|"
                        r"\([^()]*\b([2-9]|\d{2,}|two|three|four|five|six|seven|eight|nine|ten|several)\s+"
                        r"(tickets|issues|pull requests|PRs|times)\b[^()]*\)", re.I)
# Where a kept lesson or stop line ends up, in each repository's main and on the Pi.
LESSON_HOMES = re.compile(r"(lessons\.md|\.prompt\.md|StopList\.md)$")


def lesson_key(name, line):
    return hashlib.sha1(("%s\t%s" % (name, " ".join(line.lower().split()))).encode()).hexdigest()[:8]


def lesson_words(text):
    return set(w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 4)


def lesson_homes():
    """The text of every lessons file, prompt and stop list on main of this repository and Sunday's, and every
    lessons.md kept on the Pi. A source that cannot be read goes in Unread tonight."""
    texts = []
    for repo in (REPO, SUNDAY):
        sh("git -C %s fetch -q origin" % repo, 120)
        names = [n for n in sh("git -C %s ls-tree -r --name-only origin/main" % repo).splitlines() if LESSON_HOMES.search(n)]
        if not names:
            UNREAD.append("lessons waiting: no lessons file could be read from main of %s" % repo)
        texts += [sh("git -C %s show 'origin/main:%s'" % (repo, n)) for n in names]
    texts += [text_of(path) for path in glob.glob(HOME + "/*/lessons.md")]
    return texts


def lesson_landed(line, homes):
    """Whether a lesson's words are in one of its homes. A stop line's kind must appear whole; a lesson must share
    half its long words, and at least four, with one line of a home, since the review may reword it."""
    if line.startswith("stop-list proposal: "):
        kind = line[len("stop-list proposal: "):].strip().lower()
        return bool(kind) and any(kind in text.lower() for text in homes)
    mine = lesson_words(line)
    need = max(4, (len(mine) + 1) // 2)
    return any(len(mine & lesson_words(row)) >= need for text in homes for row in text.splitlines())


def waiting_late(waiting):
    """The waiting lessons that have waited LESSON_NIGHTS nights or more, oldest first, as (nights, key, entry).
    Whatever is given has already had the dropped and the landed taken out of it."""
    late = []
    for key, entry in sorted(waiting.items(), key=lambda kv: (kv[1]["first"], kv[1]["seen"])):
        nights = (datetime.date.today() - datetime.date.fromisoformat(entry["first"])).days
        if nights >= LESSON_NIGHTS:
            late.append((nights, key, entry))
    return late


def waiting_raise(late):
    """The one line lessons waiting too long are raised in, and "" when none are. collect writes it into the
    facts and restated says it again after the turn, so both are worded here once."""
    if not late:
        return ""
    nights, key, entry = late[0]
    return "- %d lessons have waited %d nights or more to reach their file; the oldest, %d nights: %s %s: %s" % (
        len(late), LESSON_NIGHTS, nights, key, entry["routine"], entry["line"][:80])


def lessons_reported(put, lessons):
    """Every LESSON: and STOP-LINE: line not yet in its file, from the first night it was seen. The same line from one
    routine is one entry with a count. It leaves the list once its words are on main or the review drops it."""
    try:
        state = json.loads(text_of(WAITING) or "null")
    except ValueError:
        state = None
    if not isinstance(state, dict) or not isinstance(state.get("waiting"), dict):
        # The first night, or a lost file: every run log still kept is read, so no lesson in one is missed.
        UNREAD.append("lessons waiting: %s, so every kept run log was read again" % (
            "the list was unreadable" if os.path.exists(WAITING) else "no list yet"))
        state, lessons = {"waiting": {}, "done": {}}, runs(every=True)[1] + lessons
    waiting, done = state["waiting"], state.get("done") if isinstance(state.get("done"), dict) else {}
    repeats = state.get("repeats") if isinstance(state.get("repeats"), dict) else {}
    tonight = datetime.date.today().isoformat()
    for start, name, line in sorted(lessons):
        key = lesson_key(name, line)
        if key in done:
            # A lesson a later run reported again after it reached main is one the file did not stop, so it is
            # the second sighting lessons_seen_twice raises until the line becomes a rule or a check. A lesson
            # the review dropped stays dropped: dropping it was the judgement that no rule could hold it.
            if done[key].get("how") == "landed" and start.isoformat() > done[key].get("night", ""):
                again = repeats.setdefault(key, {"line": line[:400], "count": 1, "seen": done[key].get("night", "")})
                if start.isoformat() > again["seen"]:
                    again["count"], again["seen"] = again["count"] + 1, start.isoformat()
            continue
        entry = waiting.setdefault(key, {"routine": name, "line": line[:400], "first": tonight, "count": 0, "seen": ""})
        if start.isoformat() > entry["seen"]:
            entry["count"], entry["seen"] = entry["count"] + 1, start.isoformat()
    dropped = {row.get("key"): row for row in records(DROPPED)}
    homes = lesson_homes() if waiting else []
    landed, gone = [], []
    for key, entry in list(waiting.items()):
        if key in dropped:
            gone.append("%s %s: %s (why: %s)" % (key, entry["routine"], entry["line"][:80], one_line(dropped[key].get("why"), 120)))
            done[key] = {"night": tonight, "how": "dropped"}
        elif lesson_landed(entry["line"], homes):
            landed.append("%s %s: %s" % (key, entry["routine"], entry["line"][:80]))
            done[key] = {"night": tonight, "how": "landed"}
        else:
            continue
        del waiting[key]
    # Done keys only stop a line coming back; the newest 500 are plenty for that. Repeats are read by
    # lessons_seen_twice, which only needs the ones still in a lessons file, so the newest 200 are plenty.
    state["done"] = dict(sorted(done.items(), key=lambda kv: kv[1].get("night", ""))[-500:])
    state["repeats"] = dict(sorted(repeats.items(), key=lambda kv: kv[1].get("seen", ""))[-200:])
    write_lines(WAITING, [json.dumps(state, sort_keys=True) + "\n"])
    rows = sorted(waiting.items(), key=lambda kv: (kv[1]["first"], kv[1]["seen"]))
    put("\n## Lessons reported and waiting for their file: %d, %d reached main and %d dropped tonight\n" % (
        len(rows), len(landed), len(gone)))
    put("Each line stays here every night until its words are in its file on main, or you drop it with "
        "`LESSON-DROPPED: <key> <why>` on a line of its own in the recap.\n")
    late = waiting_late(waiting)
    for key, entry in rows[:LESSON_SHOWN]:
        nights = (datetime.date.today() - datetime.date.fromisoformat(entry["first"])).days
        put("- %s, %d nights, %s: %s%s" % (key, nights, entry["routine"], entry["line"][:200],
                                           " (%d times)" % entry["count"] if entry["count"] > 1 else ""))
    if len(rows) > LESSON_SHOWN:
        put("- and %d more, newer" % (len(rows) - LESSON_SHOWN))
    if not rows:
        put("- none")
    for heading, items in (("Reached main tonight", landed), ("Dropped tonight", gone)):
        if items:
            put("\n### %s\n" % heading)
            for item in items:
                put("- " + item)
    put("\n### Raise tonight: %s\n" % WAITING_RAISE)
    put(waiting_raise(late) or "- none")


def seen_twice(line, repeats=()):
    """True when a lesson was seen at least twice: its own line says so, or a run reported it again after it
    reached main, which lessons_reported records in REPEATS."""
    if SEEN_TWICE.search(line):
        return True
    return any(lesson_landed(said, [line]) for said in repeats)


def lesson_copies(sources):
    """Every path on the Pi that only copies a lessons file already read from a repository's main, worked out
    from those files' paths in the repository. `installed.tsv` names the path each installed lessons file is
    copied to, and a skill carries a copy of the lessons file kept in the repository directory of its own name
    at `~/.claude/skills/<name>/lessons.md`. A copy is read as a source nowhere, because nothing on the Pi keeps
    one current: a lesson main has already deleted as a rule comes back from a copy every night (2026-12-15:
    three of six lessons seen twice were lines the ship and systems lessons no longer hold, read from the skill
    copies of both, #3305)."""
    copies = set()
    installed = sh("git -C %s show 'origin/main:error-reporting/constants/routines/installed.tsv'" % REPO)
    for line in installed.splitlines():
        pair = line.split("\t")
        if len(pair) == 2 and pair[0].strip().endswith("lessons.md"):
            copies.add(pair[1].strip())
    for name in sources:
        copies.add("%s/.claude/skills/%s/lessons.md" % (HOME, os.path.basename(os.path.dirname(name))))
    return copies


def lesson_files():
    """Every lessons.md on main of this repository and Sunday's, and every lessons.md kept on the Pi that no
    repository's main holds the source of, as (where, text)."""
    found, sources = [], []
    for repo in (REPO, SUNDAY):
        tree = sh("git -C %s ls-tree -r --name-only origin/main" % repo).splitlines()
        if not tree:
            UNREAD.append("lessons seen twice: main of %s could not be read" % repo)
        names = [n for n in tree if n.endswith("lessons.md")]
        sources += names
        found += [("%s:%s" % (os.path.basename(repo), n), sh("git -C %s show 'origin/main:%s'" % (repo, n))) for n in names]
    copies = lesson_copies(sources)
    for path in sorted(glob.glob(HOME + "/*/lessons.md") + glob.glob(HOME + "/.claude/skills/*/lessons.md")):
        if path not in copies:
            found.append((path.replace(HOME, "~"), text_of(path)))
    return found


def lessons_seen_twice(put):
    """Every lesson seen twice that is still a lesson, not a rule: its own line says it was seen again, or a run
    reported it again after it reached main. It is raised every night until the line leaves its file as a rule
    or a check, or the review drops it with LESSON-DROPPED and its key."""
    dropped = {row.get("key") for row in records(DROPPED)}
    try:
        state = json.loads(text_of(WAITING) or "null")
    except ValueError:
        state = None
    said_again = [entry.get("line") or "" for entry in
                  ((state.get("repeats") if isinstance(state, dict) else None) or {}).values()
                  if isinstance(entry, dict) and entry.get("line")]
    # One lesson kept in several files is one lesson: the ship and systems lessons live in this repository and
    # are installed at ~/ship/lessons.md and downloaded into each skill, so a line reads as up to four. The
    # copies are grouped by their text, the first source read stands for them all, and a lesson whose key was
    # dropped under any one of its copies stays dropped, since every copy was keyed on its own file before.
    copies = collections.OrderedDict()
    for where, text in lesson_files():
        for line in text.splitlines():
            if line.startswith("- ") and seen_twice(line, said_again):
                said = " ".join(line[2:].split())
                group = copies.setdefault(said.lower(), {"keys": [], "where": where, "line": said})
                group["keys"].append(lesson_key(where, line[2:]))
    rows = [(group["keys"][0], group["where"], group["line"]) for group in copies.values()
            if not set(group["keys"]) & dropped]
    put("\n## Lessons seen twice and still not a rule: %d\n" % len(rows))
    put("Each one becomes a rule in its skill or prompt, or a check a script runs, and its line is deleted. "
        "One no rule or script could hold you drop with `LESSON-DROPPED: <key> <why>` on a line of its own in the recap.\n")
    for key, where, line in rows:
        put("- %s, %s: %s" % (key, where, line[:200]))
    if not rows:
        put("- none")
    put("\n### Raise tonight: %s\n" % TWICE_RAISE)
    if rows:
        key, where, line = rows[0]
        put("- %d lessons seen twice are still not a rule; the first: %s %s: %s" % (len(rows), key, where, line[:80]))
    else:
        put("- none")
