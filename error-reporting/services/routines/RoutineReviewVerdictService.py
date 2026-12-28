"""The verdict on each change the review made earlier, from the counts alone, and the undo a failed one gets."""
import datetime
import json
import re

from RoutineReviewCountService import JUDGED_FOR, RUN_COUNTS, covered
from RoutineReviewStateService import (
    CHANGES, DAY, HISTORY, REJECTED, night_of, one_line, records, text_of, write_lines,
)

# How run.sh marks a CHANGES line it refused because no verdict could judge it.
UNJUDGED = "(no verdict can judge it) "
# The counts a change record may name, each kept per routine per night in routine-history.jsonl.
COUNTS = ("failures", "attention", "missing", "tickets_opened", "runs", "usage")
TRIMS = (("usage", "down"), ("runs", "down"))


def change_key(change):
    """What makes two CHANGES lines the same change, so a change filed again is known for the same one. A pull
    request is its repository and number, a file its path, a crontab line the pair of lines; anything else is its
    `what` with a trailing note like "(refiled)" taken off."""
    kind = change.get("kind")
    if kind == "pr" and change.get("pr") is not None:
        return ("pr", str(change.get("repo")), str(change.get("pr")))
    if kind == "file" and change.get("path"):
        return ("file", str(change.get("path")))
    if kind == "crontab":
        return ("crontab", str(change.get("before")), str(change.get("after")))
    what = " ".join(str(change.get("what", "")).split())
    return ("what", re.sub(r"\s*\([^()]*\)$", "", what).strip().lower())


def unrefiled():
    """Print the changes no verdict can judge that tonight's turn has not filed again, in the words the facts raise
    them in, and nothing at all when it filed every one. The facts are collected before the turn, so the item they
    raise is always the state before it; run.sh asks this after the turn instead, because the review is the only
    thing that can file a change again, and an item it has already put right is not the owner's to do. A reject whose
    line cannot be read back as a change counts as still open, so a doubt is raised and never swallowed."""
    nights = sorted({h["night"] for h in records(HISTORY) if isinstance(h.get("night"), str)})
    # The same window judge() reads the rejects over: the recap before tonight's onwards.
    last = nights[-2] if len(nights) > 1 else ""
    filed = {change_key(c) for c in records(CHANGES)}
    still = []
    for line in text_of(REJECTED).splitlines():
        night, _, said = line.partition("\t")
        if night < last or not said.startswith(UNJUDGED):
            continue
        item = said[len(UNJUDGED):]
        try:
            change = json.loads(item)
        except ValueError:
            change = None
        if not isinstance(change, dict) or change_key(change) not in filed:
            still.append(" ".join(item.split()))
    if still:
        print("%d changes last night named no routine the run ledger counts or no count it keeps, so none can be "
              "judged; file each again under a counted routine; the first: %s" % (len(still), still[0][:150]))


def results_short(name, rows, made, tonight):
    """Why a trim of this routine cannot hold, or "" while every night since it met its whole goal."""
    if name not in covered():
        return "no results count for %s in routine_result.py, so nothing proves the trim kept its results" % name
    last = datetime.date.fromisoformat(tonight)
    for gap in range(1, min(JUDGED_FOR, (last - made).days) + 1):
        night = (made + datetime.timedelta(days=gap)).isoformat()
        routines = (rows.get(night) or {}).get("routines")
        found = routines.get(name) if isinstance(routines, dict) else None
        if not isinstance(found, dict) or not isinstance(found.get("results_due"), int):
            why = found.get("results_unknown") if isinstance(found, dict) else None
            return "its results were not counted on %s%s" % (night, " (%s)" % why[:100] if why else "")
        if found.get("results_met") != found["results_due"]:
            return "it met %s of %d on %s: %s" % (found.get("results_met"), found["results_due"], night,
                                                  "; ".join(found.get("results_missed") or [])[:200])
    return ""


def value(row, name, count):
    """A routine's count on one night, or None if that count is unknown. Run counts are known only on a night
    the run ledger counted that routine; rows written from log files before it say nothing about runs."""
    if not isinstance(row, dict) or count in (row.get("unknown") if isinstance(row.get("unknown"), list) else ()):
        return None
    if count in RUN_COUNTS and row.get("counted_by") != "ledger":
        return None
    routines = row.get("routines")
    found = routines.get(name) if isinstance(routines, dict) else None
    if not isinstance(found, dict):
        return None if count in RUN_COUNTS else 0
    number = found.get(count, None if count in RUN_COUNTS else 0)
    return number if isinstance(number, int) else None


def verdict(change, rows, tonight, period):
    """(verdict, before, after) for one change, from the counts alone. Before is the count and runs over the 7
    nights up to the change; after is the same over the nights since, which must cover the routine's own period."""
    name, count, expect = change.get("routine"), change.get("count"), change.get("expect")
    if not isinstance(name, str) or not isinstance(count, str) or not isinstance(expect, str):
        return "no count: unreadable", None, None
    if count not in COUNTS or expect not in ("down", "up"):
        return "no count", None, None
    made = datetime.date.fromisoformat(change["night"])
    # A trim that cost a result undoes at once, whatever the counts say: doing less is not a saving.
    if (count, expect) in TRIMS:
        short = results_short(name, rows, made, tonight)
        if short:
            return "did not hold: " + short, None, None

    def window(first, last, which=count):
        # A night counts only when both the count and the runs are known for it.
        total = runs = nights = 0
        for night, row in rows.items():
            gap = (datetime.date.fromisoformat(night) - made).days
            if first <= gap <= last and value(row, name, which) is not None \
                    and value(row, name, "runs") is not None:
                total += value(row, name, which)
                runs += value(row, name, "runs") + (value(row, name, "missing") or 0)
                nights += 1
        return total, runs, nights
    before, after = window(1 - JUDGED_FOR, 0), window(1, JUDGED_FOR)
    if before[2] < JUDGED_FOR:
        return "no count: the run ledger counted %d of the 7 nights before" % before[2], None, None
    if expect == "down" and before[0] < 2:
        return "no count", before, None
    # Runs cannot rise past the schedule: a routine that already ran every time it was due on each night
    # before (a once-a-day one at 1 in 1) can never be judged held, so every such change would be undone.
    if count == "runs" and expect == "up" and before[0] >= before[2] * max(1, DAY // max(1, period)):
        return "no count: it already ran every time it was due", before, None
    waited = (datetime.date.fromisoformat(tonight) - made).days
    if not after[1] or waited < min(JUDGED_FOR, max(1, -(-period // DAY))):
        return "not run yet", before, after
    if expect == "up":
        return ("held" if after[0] * before[2] > before[0] * after[2] else "did not hold"), before, after
    if count == "runs":
        # Runs are compared a night: a run always holds exactly one run, so that rate could never fall.
        return ("held" if after[0] * before[2] < before[0] * after[2] else "did not hold"), before, after
    if after[0] * before[1] >= before[0] * after[1]:
        return "did not hold", before, after
    if count == "usage":
        # Less usage is a saving only while the routine still does its work: one more failure a run undoes it.
        failed_before, failed_after = (window(1 - JUDGED_FOR, 0, "failures"), window(1, JUDGED_FOR, "failures"))
        if failed_after[0] * failed_before[1] > failed_before[0] * failed_after[1]:
            return "did not hold", before, after
    # Zero after is only telling once there have been as many runs as the routine used to need for one failure.
    if not after[0] and after[1] * before[0] < before[1]:
        return "not run yet", before, after
    return "held", before, after


def undo(change):
    """The exact undo a change record allows, or "cannot undo: raise it" when the record lacks it."""
    kind, old, new = change.get("kind"), change.get("before"), change.get("after")
    if kind == "crontab" and isinstance(old, str) and isinstance(new, str) and (old or new):
        if not old:
            return "remove only the crontab line `%s`" % new
        return "replace only the crontab line `%s` with `%s`" % (new, old) if new else \
            "put back only the crontab line `%s`" % old
    path, archive = change.get("path"), change.get("archive")
    if kind == "file" and isinstance(path, str) and isinstance(archive, str) and path and archive:
        return "restore `%s` from its archive copy `%s`, only what this change touched" % (path, archive)
    number, repo = change.get("pr"), change.get("repo")
    if kind == "pr" and (isinstance(number, int) or str(number).isdigit()) and isinstance(repo, str) and "/" in repo:
        return "revert pull request %s#%s" % (repo, number)
    return "cannot undo: raise it"


def judge(put, tonight, past, every):
    """A verdict for each earlier change, from the counts. A judged change leaves changes.jsonl, so it is judged
    once; one still "not run yet" after 7 nights is printed once as "never judged". Only a change this review made
    is judged, which run.sh marks `by`: any other is work the owner asked for, and a verdict on it would undo the
    owner's decision."""
    changes = records(CHANGES)
    rows = {h["night"]: h for h in past + [tonight] if night_of(h["night"])}
    today = datetime.date.fromisoformat(tonight["night"])
    put("\n## Verdicts on earlier changes, decided by the script from the counts\n")
    waiting, shown = [], 0
    for c in changes:
        if c.get("by") != "review":
            put("- %s: %s. Not a change this review made, so it is not judged and stays." % (
                one_line(c.get("routine", "?"), 60), one_line(c.get("what", "?"), 200)))
            shown += 1
            continue
        made = night_of(c.get("night")) if re.match(r"\d{4}-\d{2}-\d{2}$", str(c.get("night"))) else None
        if made and made >= today:
            waiting.append(c)
            continue
        # A malformed line of any shape is judged "no count: unreadable" once and dropped; the others go on.
        try:
            age = (today - made).days
            name = c.get("routine")
            said, before, after = verdict(c, rows, tonight["night"], (isinstance(name, str) and every.get(name)) or DAY)
            if said == "not run yet" and age >= JUDGED_FOR:
                said = "never judged"
            counts = ""
            if before:
                counts = " %s should go %s: %d in %d runs over the 7 nights before, %s." % (
                    c["count"], c["expect"], before[0], before[1],
                    "%d in %d runs since" % after[:2] if after else "nothing to compare")
            line = "- made %s, %s: %s.%s Verdict: %s.%s" % (
                c["night"], one_line(c.get("routine", "?"), 60), one_line(c.get("what", "?"), 200), counts, said,
                " Undo: " + undo(c) if said.startswith("did not hold") else "")
        except Exception:  # noqa: BLE001  one bad line never costs the others their verdicts
            said = "no count: unreadable"
            line = "- made %s, %s: %s. Verdict: %s." % (one_line(c.get("night", "?"), 10),
                                                      one_line(c.get("routine", "?"), 60),
                                                      one_line(c.get("what", "?"), 200), said)
        put(line)
        shown += 1
        if said == "not run yet":
            waiting.append(c)
    if not shown:
        put("- none waiting for a verdict")
    write_lines(CHANGES, [json.dumps(c) + "\n" for c in waiting])
    # Lines run.sh could not read from the recaps since the last collect, so no change drops out unseen.
    last = past[-1]["night"] if past else ""
    bad = [l.split("\t", 1)[-1] for l in text_of(REJECTED).splitlines() if l.split("\t", 1)[0] >= last]
    if bad:
        put("- %d CHANGES lines of the last recap could not be read (changes-rejected.log), first: %s" % (
            len(bad), bad[0][:150]))
    # A change refused at the door for naming no counted routine can never be judged or undone by a verdict.
    unjudged = [l for l in bad if l.startswith(UNJUDGED)]
    # A routine short of its goal is raised every night it is, trim or no trim, so a result lost to any cause
    # reaches the owner instead of waiting for a verdict.
    put("\n### Raise tonight: routines short of their goal\n")
    short = []
    for name, found in sorted((tonight.get("routines") or {}).items()):
        if "results_unknown" in found:
            short.append("%s: results could not be counted: %s" % (name, found["results_unknown"][:120]))
        elif isinstance(found.get("results_due"), int) and found.get("results_met") != found["results_due"]:
            short.append("%s met %s of %d of its goal: %s" % (name, found.get("results_met"), found["results_due"],
                                                            "; ".join(found.get("results_missed") or [])[:160]))
    put("\n".join("- " + s for s in short) if short else "- none")
    put("\n### Raise tonight: changes no verdict can judge\n")
    put("- %d changes last night named no routine the run ledger counts or no count it keeps, so none can be "
        "judged; file each again under a counted routine; the first: %s" % (
            len(unjudged), unjudged[0][len(UNJUDGED):][:150]) if unjudged else "- none")
