"""The nightly routine review's own files: where each one is, how it is read and written, and the shared state
of one run."""
import datetime
import json
import os
import subprocess

HOME = os.path.expanduser("~")
LOGS = HOME + "/routine-logs"
# The review's own clone, which routine-review-run.sh keeps at origin/main. A checkout other sessions
# share can be mid-reclone or on another branch at the moment the facts are collected.
REPO = os.environ.get("ROUTINE_REVIEW_REPO", HOME + "/routine-review/intelligence")
SUNDAY = os.environ.get("ROUTINE_REVIEW_SUNDAY_REPO", HOME + "/routine-review/sunday")
HISTORY = HOME + "/routine-review/routine-history.jsonl"
CHANGES = HOME + "/routine-review/changes.jsonl"
REJECTED = HOME + "/routine-review/changes-rejected.log"
# Each routine's Claude usage on the newest day Routine Usage counted, in cents (usage-count.py).
USAGE_DAILY = HOME + "/routine-usage/usage-daily.jsonl"
NIGHTS = 60
# Every reading tonight's facts could not make. It goes in the facts under "Unread tonight", and the run
# script raises it in the run's status line, so a count that reads as unknown is told every night it does.
UNREAD = []
DAY = 86400
# The owner's private routines: checked here, never named off this machine.
PRIVATE = {"privacy-sweep"}


def sh(command, timeout=60):
    try:
        done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        return done.stdout.strip()
    except subprocess.TimeoutExpired:
        return ""


def one_line(value, cap):
    """Any value as one short line of plain text: no line breaks, no heading or fence characters."""
    return " ".join(str(value).replace("#", " ").replace("`", "'").split())[:cap]


def text_of(path):
    """A file's text with bad bytes replaced, or "" when it can't be read."""
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def records(path):
    """The JSON objects in a one-object-a-line file. A line that isn't one is skipped; the rest still count."""
    out = []
    for line in text_of(path).splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


# Every write to the review's own state goes through write_lines and the one json.dump in collect,
# so this is the one switch that decides whether a run keeps what it worked out or leaves the
# files as it found them. Every subcommand but a read-only collect writes.
WRITING = True


def write_lines(path, lines):
    """Replace a file by rename, so a crash never leaves it half written. A read-only collect skips
    it and says which file it left, because a skipped write is a fact about the run."""
    if not WRITING:
        print("read-only: left %s as it is" % path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as handle:
        handle.writelines(lines)
    os.replace(path + ".tmp", path)


def jsonl(path):
    with open(path) as handle:
        return [json.loads(line) for line in handle if line.strip()]


def keep_nights(path, row, keep=NIGHTS):
    """Put tonight's row in a one-line-a-night file, newest `keep` nights, by rename. Returns the nights before."""
    past = [h for h in records(path) if isinstance(h.get("night"), str) and h["night"] != row["night"]]
    write_lines(path, [json.dumps(h) + "\n" for h in (past + [row])[-keep:]])
    return past


def epoch(stamp):
    """Seconds since 1970 for an ISO time, or None when it isn't one."""
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def night_of(text):
    """The date a night's text names, or None."""
    try:
        return datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None
