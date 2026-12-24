"""Tonight's counts for each routine: its runs, tickets, Claude usage and results, kept a night a line."""
import collections
import datetime
import json
import os
import subprocess

from RoutineReviewLedgerService import ledger_counts, steps
from RoutineReviewStateService import HISTORY, HOME, UNREAD, USAGE_DAILY, keep_nights, records, sh

# Nights a change waits for its routine to run before it is printed as never judged.
JUDGED_FOR = 7
# The counts only the run ledger can give.
RUN_COUNTS = ["runs", "failures", "attention", "missing"]
# Each routine's results: how much of its goal was due and met over the day (routine_result.py beside this
# file). A trim, a change that should lower a routine's usage or runs, holds only while every night after it
# shows met equal to due, and a routine with no results count cannot have a trim held at all.
RESULTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routine_result.py")


def tickets():
    """routine-repair tickets opened in the last day, by the routine named in each title."""
    repo = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    if not repo:
        raise RuntimeError("no tickets repository")
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", repo, "-l", "routine-repair", "--state", "all",
                       "--search", "updated:>=" + since[:10], "--limit", "200", "--json", "title,createdAt"],
                       capture_output=True, text=True, timeout=60, check=True).stdout)
    opened = collections.Counter()
    for issue in found:
        opened[issue["title"].split(":")[0]] += issue["createdAt"] >= since
    return opened


def night_counts(cron_found):
    """Tonight's line of routine-history.jsonl: each routine's counts, and which counts were unknown tonight.
    Runs, failures, attention and missing come from the run ledger only; a routine it doesn't cover gets none."""
    unknown = []
    try:
        opened = tickets()
    except Exception as error:  # noqa: BLE001  tickets unknown tonight; the run counts still go in
        opened = collections.Counter()
        unknown.append("tickets_opened")
        UNREAD.append("routine-repair tickets opened: %s" % str(error)[:150])
    try:
        counted = ledger_counts(cron_found)
        if counted is None:
            UNREAD.append("run counts from the ledger: it does not cover the whole day")
    except Exception as error:  # noqa: BLE001  no ledger, or it can't be read: tonight's run counts are unknown
        counted = None
        UNREAD.append("run counts from the ledger: %s" % str(error)[:150])
    if counted is None:
        counted = {}
        unknown += RUN_COUNTS
    routines = {}
    for name in sorted(set(counted) | set(opened)):
        found = counted.get(name)
        routines[name] = {"tickets_opened": opened[name]}
        if found is not None:
            routines[name].update({"runs": sum(found[o] for o in ("ok", "attention", "fail", "died")),
                                   "failures": sum(found[o] for o in ("attention", "fail", "died")),
                                   "attention": found["attention"], "missing": found["missing"]})
    try:
        spent = records(USAGE_DAILY)[-1]
        if (datetime.date.today() - datetime.date.fromisoformat(spent["day"])).days > 2:
            raise ValueError("the newest day counted is %s" % spent["day"])
        parent = steps(cron_found)
        for name, used in spent["routines"].items():
            found = routines.setdefault(parent.get(name, name), {"tickets_opened": 0})
            found["usage"] = found.get("usage", 0) + int(round(used["usd"] * 100))
    except Exception as error:  # noqa: BLE001  usage unknown tonight; the other counts still go in
        unknown.append("usage")
        UNREAD.append("Claude usage by routine (%s): %s" % (USAGE_DAILY, str(error)[:150]))
    for name, got in results().items():
        found = routines.setdefault(name, {"tickets_opened": 0})
        if "unknown" in got:
            found["results_unknown"] = got["unknown"]
        else:
            found.update({"results_met": got["met"], "results_due": got["due"], "results_missed": got["misses"]})
    row = {"night": datetime.date.today().isoformat(), "routines": routines, "unknown": unknown,
           "counted_by": "ledger"}
    # A change is judged on the 7 nights up to it and the 7 after it, so no older night is kept.
    return row, keep_nights(HISTORY, row, 2 * JUDGED_FOR + 1)


def results_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("routine_result", RESULTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def results():
    """Tonight's results by routine. A count that cannot run leaves every routine's results unknown tonight."""
    try:
        return results_module().results()
    except Exception as error:  # noqa: BLE001  unknown results fail every trim waiting on tonight
        UNREAD.append("routine results (%s): %s" % (RESULTS, str(error)[:150]))
        return {}


def covered():
    """The routines that have a results count, or an empty set when routine_result.py cannot be read."""
    try:
        return set(results_module().COUNTS)
    except Exception:  # noqa: BLE001  read as none covered, so no trim can be held
        return set()
