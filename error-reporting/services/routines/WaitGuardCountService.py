#!/usr/bin/env python3
"""Keeps one `tooling` ticket per routine with LIMIT or more wait-guard refusals in the past week, for the
Error Monitor to change its prompt. Usage: wait-guard-count.py [--dry]. Prints one ROUTINE-STATUS line; exits 0."""
import datetime
import glob
import json
import os
import re
import subprocess
import sys

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.expanduser("~/bin")]
import owner_config  # noqa: E402

LOG = os.path.expanduser(os.environ.get("WAIT_GUARD_LOG", "~/.claude/state/no-timed-waits/blocks.log"))
# One refused wait is a slip a turn corrects itself; three in a week is the prompt asking for it.
LIMIT = 3
WEEK = datetime.timedelta(days=7)
LABEL = "tooling"
TAG = re.compile(r"\(wait-guard:([^)]+)\)")
DRY = "--dry" in sys.argv[1:]


def refusals():
    """Each refusal made under a routine, as (when, routine, why)."""
    found = []
    try:
        lines = open(LOG, errors="replace").read().splitlines()
    except OSError:
        return found
    for line in lines:
        parts = line.split("\t")
        # ~/.claude/hooks/NoTimedWaitsService.py writes one line per refused wait to blocks.log; a refusal
        # made under routine-run.py names the routine in a fifth column.
        if len(parts) < 5 or not parts[4].strip():
            continue
        try:
            found.append((datetime.datetime.fromisoformat(parts[0]), parts[4].strip(), parts[2]))
        except ValueError:
            continue
    return found


def tickets(repo, state):
    done = subprocess.run(["tickets", "issue", "list", "-R", repo, "--state", state, "--label", LABEL, "-L", "1000",
                           "--json", "number,title,closedAt"], capture_output=True, text=True, timeout=120, check=True)
    return json.loads(done.stdout)


def prompt_of(routine):
    """The routine's installed prompt file, when one is named for it."""
    named = sorted(glob.glob(os.path.expanduser("~/*/%s.prompt.md" % routine)))
    return named[0] if named else ""


def body_for(routine, count, since, whys):
    prompt = prompt_of(routine)
    where = ("Its prompt is `%s` on the Pi; change it at its source in this repository (`error-reporting/constants/routines/installed.tsv` "
             "names it)." % prompt) if prompt else (
            "Find the prompt it runs from its line in the Pi's crontab (`routine-run.py %s -- ...`) and its "
            "run script, and change it at its source in this repository." % routine)
    return ("The wait guard refused %d timed waits in the `%s` routine since %s:\n\n%s\n\n"
            "Each refusal is a turn spent on a sleep or a polling loop the hook would not run. The prompt is "
            "still telling the run to wait on a timer, so it needs a line saying how this routine waits on "
            "the work itself instead: `gh pr checks <n> --watch`, `gh run watch <id> --exit-status`, "
            "`flock <lock> true`, `tail --pid=<pid> -f /dev/null`, or a command run in the background whose "
            "completion is read. The refused commands are in `%s` on the Pi, in the lines ending in `%s`.\n\n"
            "%s\n\nThe check runs each morning. It closes this ticket once the routine has gone a week with "
            "no refusal, and it counts only refusals after this ticket closes when it decides whether to open "
            "another.\n" % (count, routine, since.isoformat(timespec="minutes"),
                            "\n".join("- %d: %s" % (n, why) for why, n in sorted(whys.items(), key=lambda w: -w[1])),
                            LOG.replace(os.path.expanduser("~"), "~"), routine, where))


def main():
    now = datetime.datetime.now().astimezone()
    try:
        repo = owner_config.get("github.tickets")
        if not repo:
            raise ValueError("github.tickets is not set in the profile")
        standing = {m.group(1): i["number"] for i in tickets(repo, "open") for m in [TAG.search(i["title"])] if m}
        closed = {}
        for issue in tickets(repo, "closed"):
            m = TAG.search(issue["title"])
            if m and issue.get("closedAt"):
                when = datetime.datetime.fromisoformat(issue["closedAt"].replace("Z", "+00:00"))
                closed[m.group(1)] = max(closed.get(m.group(1), when), when)
    except (ValueError, subprocess.SubprocessError, OSError) as error:
        print("wait guard: %s" % error)
        print("ROUTINE-STATUS: attention the wait guard count could not read the ticket queue: %s" % error)
        return 0
    counts, whys, since = {}, {}, {}
    for when, routine, why in refusals():
        # Refusals from before a closed ticket for the routine are not counted again.
        start = max(now - WEEK, closed.get(routine, now - WEEK))
        if when < start:
            continue
        counts[routine] = counts.get(routine, 0) + 1
        seen = whys.setdefault(routine, {})
        seen[why] = seen.get(why, 0) + 1
        since[routine] = start
    filed, held, closing, failed = [], [], [], []
    for routine, count in sorted(counts.items()):
        print("%s: %d refused waits since %s" % (routine, count, since[routine].isoformat(timespec="minutes")))
        if count < LIMIT:
            continue
        if routine in standing:
            held.append("#%d" % standing[routine])
            continue
        # The week's count reaches a new session only, so without a ticket a polling prompt never changes.
        title = "The %s routine keeps waiting on a timer (wait-guard:%s)" % (routine, routine)
        if DRY:
            print("  would file: %s" % title)
            continue
        done = subprocess.run(["tickets", "issue", "create", "-R", repo, "--label", LABEL, "--title", title, "--body",
                               body_for(routine, count, since[routine], whys[routine])],
                              capture_output=True, text=True, timeout=120)
        (filed if done.returncode == 0 else failed).append(done.stdout.strip() or "%s: %s" % (routine, done.stderr.strip()[-200:]))
    # An open ticket closes once the routine has gone a week with no refusal.
    for routine, number in sorted(standing.items()):
        if counts.get(routine) or DRY:
            continue
        done = subprocess.run(["tickets", "issue", "close", str(number), "-R", repo, "--comment",
                               "The `%s` routine has had no refused wait for a week, so this is closed." % routine],
                              capture_output=True, text=True, timeout=120)
        (closing if done.returncode == 0 else failed).append("#%d" % number)
    print("wait guard: %d routines with refusals; tickets filed: %s; still open: %s; closed: %s" % (
        len(counts), ", ".join(filed) or "none", ", ".join(held) or "none", ", ".join(closing) or "none"))
    if failed:
        print("ROUTINE-STATUS: attention the wait guard count could not file or close %d tickets: %s" % (
            len(failed), "; ".join(failed)[:600]))
    else:
        print("ROUTINE-STATUS: ok %d routines at %d or more refused waits this week, each on its own ticket" % (
            sum(1 for c in counts.values() if c >= LIMIT), LIMIT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
