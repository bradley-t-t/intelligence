"""The files the usage count keeps, and the run ledger it reads to know which run a session belongs to."""
import contextlib
import datetime
import fcntl
import os

HOME = os.path.expanduser("~")
STATE = HOME + "/routine-usage"
DAILY = STATE + "/usage-daily.jsonl"
LATEST = STATE + "/latest.json"
LEDGER = HOME + "/routine-logs/run-ledger.tsv"
# claude.ai task runs as Routine Watch filed them, one a line, kept KEEP days.
CLOUD = STATE + "/cloud-runs.jsonl"
ZONE = "America/Chicago"
# usage-daily.jsonl keeps one line a day for this many days.
KEEP = 30
# A session that started this long after its run's start or end still counts as that run's.
RUN_SLACK = 30


@contextlib.contextmanager
def latest_lock():
    """Held over a read and write of latest.json, which the daily count and each meter both save."""
    with open(STATE + "/latest.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def local_day(stamp):
    """The calendar day in Chicago of an ISO time."""
    from zoneinfo import ZoneInfo
    when = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return when.astimezone(ZoneInfo(ZONE)).date().isoformat()


def ledger_runs(since):
    """(start epoch, end epoch, routine, outcome) of every run since an epoch, shortest first."""
    runs = []
    try:
        lines = open(LEDGER, errors="replace").read().splitlines()
    except OSError:
        return runs
    for line in lines:
        fields = line.split("\t")
        if len(fields) < 5:
            continue
        try:
            start = datetime.datetime.fromisoformat(fields[0].replace("Z", "+00:00")).timestamp()
            seconds = float(fields[4])
        except ValueError:
            continue
        if start + seconds >= since and seconds >= 1:
            runs.append((start, start + seconds, fields[1], fields[2]))
    runs.sort(key=lambda r: r[1] - r[0])
    return runs


def run_of(session, runs):
    """The shortest run of a marked Pi session's own routine that it started inside, as (routine, outcome).
    An unmarked session is not guessed at: many routines run at once, so the time alone names the wrong one."""
    if not session.get("start") or not session.get("routine"):
        return None
    at = datetime.datetime.fromisoformat(session["start"].replace("Z", "+00:00")).timestamp()
    for start, end, routine, outcome in runs:
        if start - RUN_SLACK <= at <= end + RUN_SLACK:
            if routine == session["routine"] or routine.startswith(session["routine"] + "-"):
                return routine, outcome
    return None
