#!/usr/bin/env python3
"""Saves a routine's page of the Systems Index from the Pi: `usage` copies the plan's weekly limit to
usage/latest, and `recap` writes the ended day's Daily Recap to recap/<day>.

The index keeps its data in a claude.ai artifact, and Claude Code leaves the artifact tools out of every
`claude -p` run, so the write is made by a background session (`claude --bg`), which has them. This script
gathers the facts, starts that session, waits for it to say it is done, compares the document it read back
from the page with the facts, and removes the session. The session never grades itself: the status line comes
from the comparison.

The real `claude` is called by its path because the local-first one (RoutineLocalFirstService.py) only takes
over `-p` calls, and the local model has no artifact tools.

Usage: index-save.py usage | recap [YYYY-MM-DD]. Prints one ROUTINE-STATUS line, or exits 75 (a skip) when the
day's recap is already saved."""
import datetime
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

HOME = os.path.expanduser("~")
BASE = HOME + "/index-save"
SAVED = BASE + "/recap-saved"
CLAUDE = "/usr/bin/claude"
MODEL = os.environ.get("ROUTINE_MODEL", "claude-opus-5-5")
SKIP_EXIT = 75
# Each session gets at most this long to write its document and read it back.
SECONDS = {"usage-refresh": 600, "routine-recap": 1500}


class Failed(Exception):
    pass


def facts(command, seconds, any_exit=False):
    """What a facts script printed, as JSON."""
    try:
        done = subprocess.run([sys.executable] + command, capture_output=True, text=True, timeout=seconds)
        if done.returncode and not any_exit:
            raise ValueError("exit %d" % done.returncode)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Failed("%s gave no facts: %s" % (os.path.basename(command[0]), str(error)[:80]))


def claude(*args):
    # Without the unattended sign-in, which has no artifact tools and would hide the stored one that does.
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")}
    return subprocess.run([CLAUDE, *args], capture_output=True, text=True, timeout=120, cwd=BASE,
                          env=env, stdin=subprocess.DEVNULL)


def session(routine, given):
    """Runs the routine's prompt in a background session and returns the document it read back."""
    with open("%s/%s.prompt.md" % (BASE, routine)) as handle:
        prompt = handle.read()
    work = tempfile.mkdtemp(prefix=routine + "-", dir=BASE)
    started = bell = None
    try:
        paths = {name: "%s/%s" % (work, name.lower()) for name in ("FACTS", "RESULT", "DONE")}
        with open(paths["FACTS"], "w") as handle:
            json.dump(given, handle, indent=1, sort_keys=True)
        # The session's last step writes to this pipe, which is what ends the wait. Opened for both ends, so
        # neither side blocks on the other.
        os.mkfifo(paths["DONE"])
        bell = os.open(paths["DONE"], os.O_RDWR | os.O_NONBLOCK)
        for name, path in paths.items():
            prompt = prompt.replace("{{%s}}" % name, path)
        begun = claude("--bg", "--name", routine, "--model", MODEL, "--dangerously-skip-permissions",
                       "[SCHEDULED TASK %s]\n\n%s" % (routine, prompt))
        found = re.search(r"backgrounded\W+([0-9a-f]{6,})", re.sub(r"\x1b\[[0-9;]*m", "", begun.stdout))
        if begun.returncode or not found:
            raise Failed("no background session started: %s" % (begun.stderr or begun.stdout).strip()[-120:])
        started = found.group(1)
        if not select.select([bell], [], [], SECONDS[routine])[0]:
            print(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", " ", claude("logs", started).stdout)[-1500:])
            raise Failed("the session did not finish in %d minutes" % (SECONDS[routine] // 60))
        try:
            with open(paths["RESULT"]) as handle:
                result = json.load(handle)
        except (OSError, ValueError):
            raise Failed("the session finished without a document it had read back")
    finally:
        if bell is not None:
            os.close(bell)
        if started:
            claude("stop", started)
            claude("rm", started)
        shutil.rmtree(work, ignore_errors=True)
    if isinstance(result, dict) and result.get("error"):
        raise Failed("not saved: %s" % str(result["error"])[:120])
    if not isinstance(result, dict) or not isinstance(result.get("document"), dict):
        raise Failed("the session finished without a document it had read back")
    return result["document"]


def usage():
    printed = facts([HOME + "/bin/usage-count.py", "meter"], 300, any_exit=True)
    error = printed.pop("error", None)
    data = {k: v for k, v in printed.items() if v is not None}
    if not data:
        raise Failed(error or "the weekly limit could not be read")
    saved = session("usage-refresh", data)
    wrong = sorted(k for k in data if saved.get(k) != data[k])
    if wrong:
        raise Failed("usage/latest does not hold the figures it was given: %s" % ", ".join(wrong))
    if error:
        raise Failed(error)
    week = data.get("limit_week") or {}
    return "routines used %s%% of the weekly limit, %s%% used in all" % (week.get("routines"), week.get("used"))


def recap(day):
    try:
        with open(SAVED) as handle:
            if handle.read().strip() >= day:
                print("the recap for %s is already saved" % day)
                sys.exit(SKIP_EXIT)
    except OSError:
        pass
    given = facts([HOME + "/bin/routine-recap.py", day], 300)
    saved = session("routine-recap", given)
    named, counts = saved.get("attention"), saved.get("counts") or {}
    if saved.get("day") != day or not saved.get("summary") or not isinstance(named, list):
        raise Failed("recap/%s did not read back whole" % day)
    if any(not entry.get("name") or not entry.get("issue") for entry in named):
        raise Failed("recap/%s names a routine without saying what is wrong" % day)
    if counts.get("attention") != len(named) or counts.get("good") != counts.get("total", 0) - len(named):
        raise Failed("the counts in recap/%s do not add up" % day)
    with open(SAVED, "w") as handle:
        handle.write(day + "\n")
    if not given["door"]["read"]:
        raise Failed("Failure Door tickets could not be read, so verdicts were not checked against them")
    return "recap for %s saved, %d of %d routines need attention" % (day, len(named), counts["total"])


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("usage", "recap"):
        print(__doc__)
        return 2
    try:
        if mode == "usage":
            said = usage()
        else:
            yesterday = datetime.datetime.now(ZoneInfo("America/Chicago")).date() - datetime.timedelta(days=1)
            said = recap(sys.argv[2] if len(sys.argv) > 2 else yesterday.isoformat())
    except (Failed, OSError, subprocess.SubprocessError) as error:
        print("ROUTINE-STATUS: attention %s" % " ".join(str(error).split())[:200])
        return 0
    print("ROUTINE-STATUS: ok %s" % said)
    return 0


if __name__ == "__main__":
    sys.exit(main())
