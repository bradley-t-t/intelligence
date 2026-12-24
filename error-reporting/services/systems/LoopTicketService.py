#!/usr/bin/env python3
"""Keeps one open `loop` ticket for every missing loop drawn in systems.json, and counts them.

  sync [--dry-run] [--receipt <path>]
                     open a ticket for each `miss` box that has none, and close each ticket whose box
                     is no longer a `miss` (the systems judge drew it as a feedback loop, or it left the chart)
  gap <history> [--receipt <path>]
                     add today's count to the history file and say whether any missing loop has been
                     built since the count before; exits 1 when none has, when one nobody has started is
                     older than UNBUILT_DAYS, or when a box has no ticket

The chart stays the record of what a system lacks. The ticket is what puts that lack in front of the
Loop Builder, and its age is what the gap count reads. Only the chart closes a ticket: a builder that
says it is done changes nothing here until the judge draws the box as a feedback loop.

The receipt is how `gap` learns what `sync` did seconds earlier. A list read right after a write
can be behind it, and a gap count that read one reported a missing loop as unticketed when its ticket
already existed. `sync` writes the ticket it found or opened for every missing loop to
the receipt, and `gap` reads a receipt less than RECEIPT_FRESH old as the open tickets instead of the
list, naming every key the two disagree on. An older receipt, or none, masks nothing: `gap` falls back
to the list, so a ticket closed by hand still reads as unticketed the next day.

One ticket per box needs two things of `sync`, because two routines call it from their own checkouts
under their own locks - the systems judge, which syncs once its turn has ended, and the Loop Builder every ten minutes, which syncs as it starts. Nothing in either lock keeps
them off each other, and on 2026-12-09 at 01:00 they both read the list before either had written and
each opened a ticket for all four missing boxes. So `sync` and `gap` hold one machine-wide lock, SYNC_DIR
/ "lock", for as long as they run; and `sync` records every ticket it opens in SYNC_DIR / "created.json",
which the next `sync` reads as open alongside the list. An entry older than RECEIPT_FRESH is dropped, so a ticket closed by hand is opened again
within the hour exactly as before."""
import contextlib
import datetime
import fcntl
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import SystemRegistryService as register  # noqa: E402
LABEL = "loop"
KEY = re.compile(r"\(loop:([\w.-]+/[\w.-]+)\)\s*$")
CHART_URL = "https://github.com/bradley-t-t/intelligence/blob/main/error-reporting/services/systems/drawings/%s.svg"
# Days back the count is read against: the drain has to have moved since then. A built loop can wait days
# for the event that proves it, so a day with nothing closed is not a stop.
STILL_DAYS = 7
# Days a missing loop may wait with nobody on it before the run reports it. A ticket labelled `built`
# waits on the judge's proof instead, which is the system working, so its age is not counted here.
UNBUILT_DAYS = 3
LABEL_BUILT = "built"
# Seconds between two new tickets, under GitHub's limit on how fast issues may be created.
PACE = 3
# Seconds a sync receipt may stand in for what GitHub's issue list has not caught up with.
RECEIPT_FRESH = 3600
# Where the one lock on this machine lives, with the record of what the last syncs opened beside it.
# Every caller shares it whatever checkout it runs from. The environment names another only for a test.
# It is kept under the home folder, not the temp folder: the Pi empties /tmp at boot, and built-seen.json
# lost there would count every loop the judge sent back from the day it was opened again.
SYNC_DIR = pathlib.Path(os.environ.get("LOOP_TICKET_SYNC_DIR") or
                        pathlib.Path.home() / ".local" / "state" / "loop-ticket-sync")


@contextlib.contextmanager
def held():
    """One sync or gap at a time on this machine, whichever routine and checkout calls it. It waits only on
    the other run finishing, so a caller never has to know another routine shares this script."""
    SYNC_DIR.mkdir(parents=True, exist_ok=True)
    path = SYNC_DIR / "lock"
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another loop ticket sync holds %s; waiting for it to finish" % path)
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def created(repo):
    """Every ticket a sync here opened within RECEIPT_FRESH, as key -> (number, created date). GitHub's
    `issue list` lags a write by seconds, so a sync reads its own kind's new tickets here instead."""
    found = {}
    try:
        rows = json.loads((SYNC_DIR / "created.json").read_text())
    except (OSError, ValueError):
        return found
    now = time.time()
    for key, row in (rows if isinstance(rows, dict) else {}).items():
        if not isinstance(row, dict) or row.get("repo") != repo or not row.get("number"):
            continue
        if now - row.get("at", 0) <= RECEIPT_FRESH:
            found[key] = (int(row["number"]), str(row.get("day", "")))
    return found


def remember(repo, key, number, day):
    """Keep a ticket this sync opened, for the next sync to read before GitHub's list catches up."""
    path = SYNC_DIR / "created.json"
    try:
        rows = json.loads(path.read_text())
    except (OSError, ValueError):
        rows = {}
    rows = rows if isinstance(rows, dict) else {}
    rows[key] = {"repo": repo, "number": number, "day": day, "at": int(time.time())}
    now = time.time()
    rows = {name: row for name, row in rows.items()
            if isinstance(row, dict) and now - row.get("at", 0) <= RECEIPT_FRESH}
    SYNC_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")


def tickets_repo():
    """The ticket queue named in the owner's profile, or this repository where none is set."""
    for path in (HERE.parents[1] / "constants" / "profiles" / "ProfileConfig.py",
                 pathlib.Path.home() / "bin" / "owner_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("owner_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            repo = module.get("github.tickets", "")
            if repo:
                return repo
    return "bradley-t-t/intelligence"


def tickets(*args):
    done = subprocess.run(["tickets", *args], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError("tickets %s: %s" % (" ".join(args[:3]), done.stderr.strip()[:300]))
    return done.stdout


def heading(label):
    return label.split("\n")[0].strip()


def boxes():
    """Every box on every chart as key -> (system, box id, box label, kind)."""
    found = {}
    for system in register.registry()["systems"]:
        for node in system["now"]["nodes"]:
            kind = node[4] if len(node) > 4 and node[4] else "part"
            found["%s/%s" % (system["slug"], node[0])] = (system, node[0], node[1], kind)
    return found


def requeued(repo, listed):
    """Each open ticket's last day seen labelled `built`, as key -> date, kept in SYNC_DIR / "built-seen.json".
    The judge takes `built` off a loop it finds cannot be proven, which puts it back in the builder's queue
    that day; counting its wait from the day it was opened reported a loop requeued minutes earlier as one
    nobody had started for a week. Every sync and gap records what it sees, so the wait runs from the
    last day anyone saw it built. A ticket never seen built still counts from the day it was opened."""
    path = SYNC_DIR / "built-seen.json"
    try:
        rows = json.loads(path.read_text())
    except (OSError, ValueError):
        rows = {}
    rows = rows if isinstance(rows, dict) else {}
    seen = {key: row["day"] for key, row in rows.items()
            if isinstance(row, dict) and row.get("repo") == repo and key in listed
            and row.get("number") == listed[key][0] and isinstance(row.get("day"), str)}
    today = datetime.date.today().isoformat()
    for key, (_, _, labels) in listed.items():
        if LABEL_BUILT in labels:
            seen[key] = today
    SYNC_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({key: {"repo": repo, "number": listed[key][0], "day": day}
                                for key, day in sorted(seen.items())}, indent=1, sort_keys=True) + "\n")
    return seen


def closed_since(repo, day):
    """The loop tickets closed after `day`: the drain, which is what the gap count grades. GitHub reads
    the date in UTC and the history's days are this machine's, so a ticket closed within the offset of
    midnight can fall either side of it; a few lenient hours once a day beat a false alarm."""
    rows = json.loads(tickets("issue", "list", "--repo", repo, "--label", LABEL, "--state", "closed",
                         "--search", "closed:>%s" % day, "--limit", "200", "--json", "number,title"))
    return sorted(row["number"] for row in rows if KEY.search(row["title"] or ""))


def open_tickets(repo):
    """Open loop tickets as key -> (number, created date, labels)."""
    rows = json.loads(tickets("issue", "list", "--repo", repo, "--label", LABEL, "--state", "open", "--limit", "1000",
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
        "Chart: %s" % (CHART_URL % system["slug"] if (HERE / "drawings" / (system["slug"] + ".svg")).exists()
                       else "`SystemDrawingService.py chat %s`" % system["slug"]),
        "",
        "The Loop Builder builds missing loops each night, worst first. This ticket closes on its own once the "
        "systems judge draws this box as a feedback loop, which it does only after a real run has carried the loop's own code. "
        "A builder saying it is done does not close it.",
    ])


def number_of(url):
    """The ticket number in what `tickets issue create` prints, or 0 when it cannot be read."""
    match = re.search(r"/(\d+)\s*$", url.strip())
    return int(match.group(1)) if match else 0


def write_receipt(path, repo, found):
    """What sync knows about every missing loop's ticket, for the gap count that follows it."""
    pathlib.Path(path).write_text(json.dumps(
        {"written": int(time.time()), "repo": repo, "tickets": found}, indent=1, sort_keys=True) + "\n")


def sync(dry, receipt):
    with held():
        synced(dry, receipt)


def synced(dry, receipt):
    repo = tickets_repo()
    drawn = boxes()
    missing = {key: value for key, value in drawn.items() if value[3] == "miss"}
    have = open_tickets(repo)
    requeued(repo, have)
    # What a sync opened seconds ago counts as open even where the list does not show it yet, so no box
    # gets a second ticket. Only what the list really shows open is ever closed below.
    known = dict(have)
    for key, (number, day) in sorted(created(repo).items()):
        if key not in known:
            known[key] = (number, day, [LABEL])
            print("have  #%d %s, opened by the last sync and not in the list yet" % (number, key))
    today = datetime.date.today().isoformat()
    kept = {}
    opened = closed = 0
    for key, (system, _, label, _) in sorted(missing.items()):
        if key in known:
            kept[key] = [known[key][0], known[key][1]]
            continue
        title = "%s: %s (loop:%s)" % (system["name"], heading(label), key)
        print("open  %s" % title)
        if not dry:
            number = number_of(tickets("issue", "create", "--repo", repo, "--label", LABEL, "--title", title,
                                  "--body", body(system, label)))
            kept[key] = [number, today]
            if number:
                remember(repo, key, number, today)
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
            tickets("issue", "close", str(number), "--repo", repo, "--comment", why)
        closed += 1
    print("loop tickets: %d missing loops, %d opened, %d closed" % (len(missing), opened, closed))
    if receipt and not dry:
        write_receipt(receipt, repo, kept)


def read_receipt(path, repo):
    """Every open loop ticket a recent sync of this queue left behind, as key -> (number, created, labels).
    A sync opens one for every missing loop and closes every other, so its receipt is the whole open set."""
    found = {}
    try:
        written = json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return found
    if written.get("repo") != repo or time.time() - written.get("written", 0) > RECEIPT_FRESH:
        return found
    for key, row in written.get("tickets", {}).items():
        found[key] = (int(row[0]), str(row[1]), [LABEL])
    return found


def gap(history, receipt):
    """Today's open count, written beside the count before it, and the two things that have to hold
    while any loop is missing: a loop has been built since that day, and nobody is sitting on one that
    has never been started. Every open ticket counts: no loop may wait on the owner, so none is left out."""
    with held():
        return counted(history, receipt)


def counted(history, receipt):
    repo = tickets_repo()
    missing = {key for key, value in boxes().items() if value[3] == "miss"}
    listed = open_tickets(repo)
    seen = requeued(repo, listed)
    kept = read_receipt(receipt, repo) if receipt else {}
    # The receipt keeps both sides of the list's lag out of the count: a ticket created seconds ago that
    # the list has not shown, and one closed seconds ago that it still shows.
    have = kept or listed
    for key in sorted(set(kept) - set(listed)):
        print("from the receipt #%d %s, which the ticket list has not shown yet" % (kept[key][0], key))
    for key in sorted(set(listed) - set(kept)) if kept else []:
        print("left out #%d %s, which the sync just closed and the list still shows open" % (listed[key][0], key))
    today = datetime.date.today()

    def days_old(created):
        try:
            return (today - datetime.date.fromisoformat(created)).days
        except ValueError:
            return 0

    oldest = max((days_old(created) for _, created, _ in have.values()), default=0)
    unticketed = sorted(missing - set(have))
    path = pathlib.Path(history)
    rows = {}
    if path.exists():
        for line in path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 3 and re.fullmatch(r"\d{4}-\d\d-\d\d", parts[0]):
                rows[parts[0]] = (int(parts[1]), int(parts[2]))
    rows[today.isoformat()] = (len(have), oldest)
    cutoff = today - datetime.timedelta(days=60)
    days = {day: row for day, row in rows.items() if datetime.date.fromisoformat(day) >= cutoff}
    path.write_text("".join("%s %d %d\n" % (day, *days[day]) for day in sorted(days)))
    before = [(day, row) for day, row in sorted(days.items()) if (today - datetime.date.fromisoformat(day)).days >= STILL_DAYS]
    then = before[-1] if before else None
    print("loops: %d open, the oldest %d days, %s; unticketed: %d"
          % (len(have), oldest, "%d on %s" % (then[1][0], then[0]) if then else "no earlier day in the history", len(unticketed)))
    for key in unticketed:
        print("unticketed %s" % key)
    # The level is not the grade. The judge's own pass finds missing loops as it charts systems it
    # has just taken on, and that inflow is the good half of its job: on 2026-12-09 it closed thirteen
    # tickets, drew nine new missing loops across eight systems it had added, and the count read as a
    # rise, which asked the owner to act on work nobody could do. What has to keep happening is the
    # drain, and what nobody may sit on is a missing loop that has never been started.
    drained = closed_since(repo, then[0]) if have and then else []
    standing = bool(have) and then is not None and not drained
    if drained:
        print("drained since %s: %d closed, newest %s"
              % (then[0], len(drained), ", ".join("#%d" % number for number in drained[-5:])))
    if standing:
        print("standing: nothing has been built since %s, with %d missing loops open, the oldest %d days"
              % (then[0], len(have), oldest))
    # The labels come from the list, which carries them. The receipt stands in only for a ticket written
    # seconds ago, and one that new is younger than UNBUILT_DAYS whatever the receipt says of it.
    # A loop the judge sent back counts from the day it was sent back, not the day it was opened.
    def waited(key):
        return days_old(max(have[key][1], seen.get(key, "")))

    unstarted = sorted(key for key in have
                       if LABEL_BUILT not in (listed.get(key) or have[key])[2] and waited(key) > UNBUILT_DAYS)
    for key in unstarted:
        print("standing: nobody has started %s, open %d days, waiting %d" % (key, days_old(have[key][1]), waited(key)))
    return 1 if standing or unstarted or unticketed else 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    rest = sys.argv[2:]
    path = ""
    if "--receipt" in rest:
        at = rest.index("--receipt")
        if at + 1 >= len(rest):
            sys.exit("--receipt needs a path to write the sync's tickets to")
        path = rest[at + 1]
        rest = rest[:at] + rest[at + 2:]
    plain = [arg for arg in rest if not arg.startswith("--")]
    if command == "sync" and not plain:
        sync("--dry-run" in rest, path)
    elif command == "gap" and len(plain) == 1:
        sys.exit(gap(plain[0], path))
    else:
        sys.exit(__doc__)
