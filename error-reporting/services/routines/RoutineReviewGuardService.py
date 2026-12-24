"""Copies of the files the review's verdicts are counted from, and putting back what the turn changed in them."""
import datetime
import glob
import json
import os
import re
import subprocess
import time

from RoutineReviewStateService import LOGS, epoch, text_of, write_lines

# The files the review's verdicts are counted from. Other routines append to the first two and
# routine-deliver.py writes the records while the turn runs, so they are checked row by row, not by copy.
GUARD_ROWS = ("run-ledger.tsv", "ticket-history.jsonl")
# The ledger is trimmed to 8 days of rows; a row cut from its front younger than this was not trimmed.
TRIM_AGE = 7 * 86400


def guard_take(folder):
    """Copies what the turn must not change into folder, with the time from before the first copy: a delivery that
    writes while the copies are made then counts as later than them."""
    at = time.time()
    os.makedirs(folder + "/tickets", exist_ok=True)
    for name in GUARD_ROWS:
        if os.path.exists(LOGS + "/" + name):
            with open(LOGS + "/" + name, "rb") as source, open(folder + "/" + name, "wb") as copy:
                copy.write(source.read())
    for path in glob.glob(LOGS + "/*.ticket.json"):
        with open(path, "rb") as source, open(folder + "/tickets/" + os.path.basename(path), "wb") as copy:
            copy.write(source.read())
    with open(folder + "/at", "w") as handle:
        handle.write(str(at))


def row_start(name, line):
    """When a row was written, as epoch seconds, or None when it cannot be read."""
    try:
        if name == "run-ledger.tsv":
            return epoch(line.split("\t", 1)[0])
        return datetime.datetime.fromisoformat(json.loads(line)["closed_at"]).timestamp()
    except (ValueError, KeyError, TypeError, IndexError):
        return None


def file_rows(path):
    """A file's rows, the last one ended even where it was cut short, as the next append leaves it."""
    if not os.path.exists(path):
        return []
    with open(path, "rb") as handle:
        rows = handle.read().decode("utf-8", "replace").splitlines(True)
    return rows[:-1] + [rows[-1].rstrip("\n") + "\n"] if rows else []


def kept_rows(name, before, now, at):
    """(rows the file should hold, rows put back, rows taken out). A row before held that now lacks is
    put back, unless a trim cut it from the front."""
    held = set(before)
    shared = [i for i, line in enumerate(now) if line in held]
    if not shared:
        tail, start = now, 0
    else:
        # A row now holds above the last row it shares with before was made or edited by the turn and is
        # taken out; rows below that were appended, and stay.
        tail, start = now[shared[-1] + 1:], before.index(now[shared[0]])
        cut = before[:start]
        trimmed = all((row_start(name, line) or at) < at - TRIM_AGE for line in cut) if name == "run-ledger.tsv" \
            else len(cut) <= len(tail)
        start = start if trimmed else 0
    rows = before[start:] + tail
    there, kept = set(now), set(rows)
    return rows, sum(1 for line in rows if line not in there), sum(1 for line in now if line not in kept)


def ticket_open(number):
    """True or False for a ticket's state on GitHub, or None when it cannot be read."""
    try:
        state = subprocess.run(["tickets", "issue", "view", str(number), "--repo", "bradley-t-t/intelligence",
                                "--json", "state", "--jq", ".state"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {"OPEN": True, "CLOSED": False}.get(state.stdout.strip()) if state.returncode == 0 else None


def copied_tickets(kept):
    """The ticket numbers in a copied record file, in today's shape or the older single-ticket one."""
    try:
        found = json.loads(kept)
        held = found.get("problems")
        return [one["ticket"] for one in (held.values() if isinstance(held, dict) else [found]) if one.get("ticket")]
    except (ValueError, AttributeError):
        return []


def written_since(routine, at):
    """True when a delivery wrote the routine's records after `at`. Its lines reach deliver.log only
    after it ends, while the lock file already holds the time of its write."""
    return float(text_of(LOGS + "/" + routine + ".records.lock") or 0) >= at


def guard_check(folder):
    """Puts back every guarded row and ticket record the turn changed, and prints one line saying what,
    or nothing when the turn changed none. A record routine-deliver.py touched during the turn is its own."""
    import fcntl
    try:
        at = float(text_of(folder + "/at"))
    except ValueError:
        print("the copies taken before the turn are missing, so the run ledger and tickets were not checked")
        return
    said = []
    for name in GUARD_ROWS:
        if not os.path.exists(folder + "/" + name):
            continue
        before = file_rows(folder + "/" + name)
        lock = os.open(LOGS + "/" + name + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            # Every append to the file takes this lock, so none lands between the read and the rename.
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = LOGS + "/" + name
            now = file_rows(path)
            rows, back, out = kept_rows(name, before, now, at)
            if rows != now:
                write_lines(path, rows)
                said.append("%s: %d rows put back, %d taken out" % (name, back, out))
        finally:
            os.close(lock)
    delivered = [line for line in text_of(LOGS + "/deliver.log").splitlines()[-5000:]
                 if ((epoch(line.split()[0]) if line.split() else None) or 0) >= at]
    # Every deliver.log line carries in its second field the id the writer ran as: `<routine>` for
    # the routine itself and `<routine>-repair` for a repair turn of it, which marks its ticket fixed
    # while this turn is still running. The line's words are read below as well, but they cannot see
    # that: a name inside a longer id is not a mention of it, so a repair's own line reads as nobody's.
    wrote = {line.split()[1] for line in delivered if len(line.split()) > 1}
    for copy in sorted(glob.glob(folder + "/tickets/*.ticket.json")):
        name = os.path.basename(copy)
        routine = name[:-len(".ticket.json")]
        path = LOGS + "/" + name
        kept = open(copy, "rb").read()
        if os.path.exists(path) and open(path, "rb").read() == kept:
            continue
        if routine in wrote or routine + "-repair" in wrote:
            continue
        if any(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(routine), line) for line in delivered):
            continue
        if written_since(routine, at):
            continue
        if not os.path.exists(path):
            states = [ticket_open(number) for number in copied_tickets(kept)]
            if states and all(state is False for state in states):
                continue
            if True not in states:
                said.append("%s removed, and whether its ticket is still open could not be read" % name)
                continue
        # Asked again under the writer's own lock, since GitHub may have taken a minute to answer.
        lock = os.open(LOGS + "/" + routine + ".records.lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if written_since(routine, at):
                continue
            with open(path + ".tmp", "wb") as handle:
                handle.write(kept)
            os.replace(path + ".tmp", path)
        finally:
            os.close(lock)
        said.append("%s put back" % name)
    if said:
        print("the review changed the files its verdicts are counted from: " + "; ".join(said))
