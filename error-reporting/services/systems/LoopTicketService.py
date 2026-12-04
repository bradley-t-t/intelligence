#!/usr/bin/env python3
"""Keeps one open `loop` ticket for every missing loop drawn in systems.json, and counts them.

  sync [--dry-run]   open a ticket for each `miss` box that has none, and close each ticket whose box
                     is no longer a `miss` (the daily judge drew it as a feedback loop, or it left the chart)
  gap <history>      add today's count to the history file and say whether it fell since the day before;
                     exits 1 when missing loops are standing still, or when a box has no ticket

The chart stays the record of what a system lacks. The ticket is what puts that lack in front of the
Loop Builder, and its age is what the gap count reads. Only the chart closes a ticket: a builder that
says it is done changes nothing here until the judge draws the box as a feedback loop."""
import datetime
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "systems.json"
LABEL = "loop"
KEY = re.compile(r"\(loop:([\w.-]+/[\w.-]+)\)\s*$")
CHART_URL = "https://github.com/bradley-t-t/intelligence/blob/main/error-reporting/services/systems/drawings/%s.svg"
# Days the open count may stand still before the run reports it.
STILL_DAYS = 1
# Seconds between two new tickets, under GitHub's limit on how fast issues may be created.
PACE = 3


def tickets_repo():
    """The ticket queue named in the owner's profile, or this repository where none is set."""
    for path in (HERE.parents[1] / "constants" / "profiles" / "ProfileConfig.py",
                 pathlib.Path.home() / "bin" / "mtoa_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("mtoa_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            repo = module.get("github.tickets", "")
            if repo:
                return repo
    return "bradley-t-t/intelligence"


def gh(*args):
    done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError("gh %s: %s" % (" ".join(args[:3]), done.stderr.strip()[:300]))
    return done.stdout


def heading(label):
    return label.split("\n")[0].strip()


def boxes():
    """Every box on every chart as key -> (system, box id, box label, kind)."""
    found = {}
    for system in json.loads(DATA.read_text())["systems"]:
        for node in system["now"]["nodes"]:
            kind = node[4] if len(node) > 4 and node[4] else "part"
            found["%s/%s" % (system["slug"], node[0])] = (system, node[0], node[1], kind)
    return found


def open_tickets(repo):
    """Open loop tickets as key -> (number, created date, labels)."""
    rows = json.loads(gh("issue", "list", "--repo", repo, "--label", LABEL, "--state", "open", "--limit", "1000",
                         "--json", "number,title,createdAt,labels"))
    found = {}
    for row in rows:
        match = KEY.search(row["title"])
        if match:
            found[match.group(1)] = (row["number"], row["createdAt"][:10], [label["name"] for label in row["labels"]])
    return found


def body(system, label):
    lines = [line.strip() for line in label.split("\n")]
    return "\n".join([
        "**%s** is missing a loop. Its chart shows it as a dashed box:" % system["name"],
        "",
        "> **%s**" % lines[0],
        *("> %s" % line for line in lines[1:] if line),
        "",
        "The system's goal: %s" % system["goal"],
        "",
        "Chart: %s" % (CHART_URL % system["slug"]),
        "",
        "The Loop Builder builds missing loops each night, worst first. This ticket closes on its own once the "
        "daily systems judge draws this box as a feedback loop, which it does only after a real run has carried the loop's own code. "
        "A builder saying it is done does not close it.",
    ])


def sync(dry):
    repo = tickets_repo()
    drawn = boxes()
    missing = {key: value for key, value in drawn.items() if value[3] == "miss"}
    have = open_tickets(repo)
    opened = closed = 0
    for key, (system, _, label, _) in sorted(missing.items()):
        if key in have:
            continue
        title = "%s: %s (loop:%s)" % (system["name"], heading(label), key)
        print("open  %s" % title)
        if not dry:
            gh("issue", "create", "--repo", repo, "--label", LABEL, "--title", title, "--body", body(system, label))
            time.sleep(PACE)
        opened += 1
    for key, (number, _, _) in sorted(have.items()):
        if key in missing:
            continue
        now = drawn.get(key)
        if now:
            why = "The chart now draws **%s** as a %s, so this loop is no longer missing." % (heading(now[2]), now[3])
        else:
            why = "This box is no longer on the chart, so there is no missing loop left to build here."
        print("close #%d %s" % (number, key))
        if not dry:
            gh("issue", "close", str(number), "--repo", repo, "--comment", why)
        closed += 1
    print("loop tickets: %d missing loops, %d opened, %d closed" % (len(missing), opened, closed))


def gap(history):
    """Today's open count against the count a day before. The count must fall while any loop is missing.
    A ticket waiting on the owner's answer is left out of the count, since no build can move it."""
    repo = tickets_repo()
    missing = {key for key, value in boxes().items() if value[3] == "miss"}
    tickets = open_tickets(repo)
    have = {key: row for key, row in tickets.items() if "needs-owner" not in row[2]}
    today = datetime.date.today()
    oldest = max(((today - datetime.date.fromisoformat(created)).days for _, created, _ in have.values()), default=0)
    unticketed = sorted(missing - set(tickets))
    path = pathlib.Path(history)
    rows = {}
    if path.exists():
        for line in path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 3 and re.fullmatch(r"\d{4}-\d\d-\d\d", parts[0]):
                rows[parts[0]] = (int(parts[1]), int(parts[2]))
    rows[today.isoformat()] = (len(have), oldest)
    cutoff = today - datetime.timedelta(days=60)
    kept = {day: row for day, row in rows.items() if datetime.date.fromisoformat(day) >= cutoff}
    path.write_text("".join("%s %d %d\n" % (day, *kept[day]) for day in sorted(kept)))
    before = [(day, row) for day, row in sorted(kept.items()) if (today - datetime.date.fromisoformat(day)).days >= STILL_DAYS]
    then = before[-1] if before else None
    print("loops: %d open, the oldest %d days, %s; unticketed: %d"
          % (len(have), oldest, "%d on %s" % (then[1][0], then[0]) if then else "no earlier day in the history", len(unticketed)))
    for key in unticketed:
        print("unticketed %s" % key)
    standing = bool(have) and then is not None and len(have) >= then[1][0]
    if standing:
        print("standing: %d missing loops are open, and there were %d on %s" % (len(have), then[1][0], then[0]))
    return 1 if standing or unticketed else 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "sync":
        sync("--dry-run" in sys.argv[2:])
    elif command == "gap" and len(sys.argv) == 3:
        sys.exit(gap(sys.argv[2]))
    else:
        sys.exit(__doc__)
