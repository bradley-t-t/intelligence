"""The result check: every system's real result looked at from outside it, on one list, by one set of rules.

results.json says for each system what a person would see when it worked and how that is looked at: by a script here, or
by the reviewer that reads the results no script can judge. A failed look opens a ticket and only the same look closes
it. Nothing here asks a system whether it worked."""
import json
import os
import sqlite3
import subprocess
import time

from JobWatchConfig import DRY
from JobWatchReadService import Unreadable
from JobWatchResultLookService import LOOKS
from JobWatchResultTicketService import settle

# The Pi installs the rules under another name than the repository gives them.
try:
    from JobWatchResultRuleService import RULES, faults, systems
except ImportError:
    from JobWatchResultRule import RULES, faults, systems

BASE = os.path.dirname(os.path.abspath(__file__))
LIST = next(p for p in (os.path.join(BASE, "results.json"),
                        os.path.join(BASE, os.pardir, os.pardir, "constants", "jobs", "results.json")) if os.path.isfile(p))
STATE = os.path.expanduser("~/job-watch/results-state.json")
READINGS = os.path.expanduser("~/job-watch/readings.json")
FAILURES = (Unreadable, subprocess.SubprocessError, OSError, KeyError, TypeError, ValueError, sqlite3.Error)


def held(path, empty):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return empty


def keep(path, value):
    with open(path + ".new", "w") as handle:
        json.dump(value, handle, indent=1)
    os.replace(path + ".new", path)


def listed():
    with open(LIST) as handle:
        return json.load(handle)


def look(one, slug, readings):
    """What is wrong with one result now, an empty list when nothing is. Raises when it could not be looked at."""
    if one.get("read"):
        read = readings.get(slug)
        if not read or read["verdict"] == "unreadable":
            raise Unreadable(read["saw"] if read else "no reviewer has read it yet")
        return RULES["reading"](read)
    return RULES[one["rule"]](LOOKS[one["look"]](one.get("with") or {}))


def results(conf, notes):
    """One pass over every result. Returns what is wrong with the list itself."""
    book, state, readings, now = listed(), held(STATE, {}), held(READINGS, {}), time.time()
    every, fresh, judged = book["results"], {}, {}
    broken = faults(every, systems(every))
    for slug, one in sorted(every.items()):
        was = state.get(slug) or {"seen": now, "fails": 0}
        at = (readings.get(slug) or {}).get("at", 0) if one.get("read") else now
        try:
            wrong = look(one, slug, readings)
            fails = was["fails"] + 1 if wrong else 0
            fresh[slug] = {"seen": max(at, was["seen"]) if one.get("read") else now, "fails": fails, "wrong": wrong}
            # A script reads one moment, so it has to be wrong twice running. A reviewer weighed what it saw.
            if not wrong or one.get("read") or fails >= book["times"]:
                judged[slug] = (one, wrong)
        except FAILURES as error:
            fresh[slug] = dict(was, unread=str(error)[:300])
        quiet = (now - fresh[slug]["seen"]) / 3600
        if quiet > (book["read_hours"] if one.get("read") else book["look_hours"]):
            # A check that cannot see is no better than a wrong result, so it is raised the same way.
            judged[slug] = (one, ["nothing has been able to see this result for %d hours: %s"
                                  % (quiet, fresh[slug].get("unread", "no new reading"))])
    done = settle(judged, conf["ticket_cap"], conf["label"], book.get("retired", {}))
    if not DRY:
        keep(STATE, fresh)
    wrong = [slug for slug, one in fresh.items() if one.get("wrong")]
    notes.append("results: %d systems, %d right, %d wrong (%s), %d not looked at yet" % (
        len(every), sum(1 for one in fresh.values() if one.get("wrong") == []), len(wrong), ", ".join(wrong) or "none",
        sum(1 for one in fresh.values() if "unread" in one)))
    notes.append("results: tickets %s" % ", ".join("%d %s" % (count, name) for name, count in done.items()))
    return broken


def look_now(slug):
    """One look, for whoever fixed it and for the ticket's own door. Exit 0 only when the result is right."""
    one = listed()["results"].get(slug)
    if not one:
        print("no result is listed for %s" % slug)
        return 2
    try:
        wrong = look(one, slug, held(READINGS, {}))
    except FAILURES as error:
        print("%s could not be looked at: %s" % (slug, error))
        return 2
    print("%s: %s" % (slug, "; ".join(wrong) or "right. " + one["shows"]))
    return 1 if wrong else 0


def due(most):
    """The results the reviewer reads next: up to three it called wrong, to see whether they are right again, then the
    longest unread. The three are a cap, or a run of failures would keep every other result from being read. Up to two
    that could not be seen last time are added on top of `most`, so they take no other result's place: at the back of
    the line they would wait days, and a computer that was only shut twice would be filed as a wrong result."""
    every, readings = listed()["results"], held(READINGS, {})
    oldest = sorted((slug for slug, one in every.items() if one.get("read")),
                    key=lambda slug: ((readings.get(slug) or {}).get("at", 0), slug))
    again = [slug for slug in oldest if (readings.get(slug) or {}).get("verdict") == "fail"][:3]
    asked = (again + [slug for slug in oldest if slug not in again])[:most]
    asked += [slug for slug in oldest if slug not in asked
              and (readings.get(slug) or {}).get("verdict") == "unreadable"][:2]
    given = {slug: {key: every[slug][key] for key in ("name", "shows", "read")} for slug in asked}
    for slug in asked:
        # What stood in the way last time goes back to the reviewer, so it does not take the same closed way again.
        if (readings.get(slug) or {}).get("verdict") == "unreadable":
            given[slug]["last"] = readings[slug]["saw"]
    print(json.dumps(given, indent=1))
    return 0


def take(path, asked_path):
    """Keeps the reviewer's verdicts. One that names nothing it saw is refused, and it or a skipped one is due first next time."""
    given, asked, readings, refused = held(path, {}), held(asked_path, {}), held(READINGS, {}), []
    for slug in asked:
        one = given.get(slug) if isinstance(given, dict) else None
        saw = " ".join(str((one or {}).get("saw") or "").split()) if isinstance(one, dict) else ""
        if not saw or one.get("verdict") not in ("pass", "fail", "unreadable") or len(saw) < 40:
            refused.append(slug)
        else:
            readings[slug] = {"verdict": one["verdict"], "saw": saw[:900], "at": time.time()}
    keep(READINGS, readings)
    print("%d results read, %d refused%s" % (len(asked) - len(refused), len(refused), ": " + " ".join(refused) if refused else ""))
    return 1 if len(refused) == len(asked) else 0
