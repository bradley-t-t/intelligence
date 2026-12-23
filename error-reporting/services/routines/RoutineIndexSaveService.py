#!/usr/bin/env python3
"""Saves a routine's page of the Systems Index from the Pi: `usage` copies the plan's weekly limit to
usage/latest, keeps the Alerts view in step with the tickets both ways, and writes each routine's newest run to
runs/latest, so the page shows a routine the newest recap named as recovered once it has had a clean run since;
`recap` writes the ended day's Daily Recap to recap/<day>, each routine it names carrying its ledger id.

Alerts (StallService.py) are problems only the owner can settle. A pass puts each new one at alerts/<ticket>, the
stalls still being worked at stalls/latest, takes away an alert whose ticket is settled, and carries each answer
the owner gave on the page back to its ticket.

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
LEDGER = HOME + "/routine-logs/run-ledger.tsv"
# How far back runs/latest looks for a routine's newest run: past the oldest recap the page shows first.
RUNS_DAYS = 3
STALLS = HOME + "/bin/stalls.py"
# The alert documents the page held after the last pass, which says what to take away on the next.
HELD = BASE + "/alerts-held.json"
# An answered alert stays on the page, folded, for this long.
ANSWERED_DAYS = 30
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
    """Runs the routine's prompt in a background session and returns what it read back."""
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
    return result


def alerts_wanted():
    """What the page should hold, and which documents on it are over."""
    want = facts([STALLS, "facts"], 120)
    try:
        with open(HELD) as handle:
            held = json.load(handle)
    except (OSError, ValueError):
        held = {}
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=ANSWERED_DAYS)).date().isoformat()
    over = [ident for ident, document in held.items() if ident not in want["alerts"]
            and (not document.get("answer") or str(document.get("answered") or "") < old)]
    aged = [ident for ident in over if held[ident].get("answer")]
    return {"put": want["alerts"], "remove": sorted(set(over) - set(aged)), "remove_answered": sorted(aged),
            "stalls": want["stalls"]}


def alerts_settled(want, result):
    """Carries the owner's answers to their tickets, and says how many alerts the page holds."""
    held = result.get("alerts")
    if not isinstance(held, dict):
        raise Failed("the alerts did not read back: %s" % str(result.get("alerts_error") or "no reason given")[:120])
    with open(HELD + ".tmp", "w") as handle:
        json.dump(held, handle)
    os.replace(HELD + ".tmp", HELD)
    given = {ident: document for ident, document in held.items() if document.get("answer")}
    done = subprocess.run([sys.executable, STALLS, "answers"], input=json.dumps(given), capture_output=True,
                          text=True, timeout=180)
    if done.returncode:
        raise Failed("an answer on the Alerts view was not carried: %s" % done.stderr.strip()[:120])
    lost = [ident for ident, alert in want["put"].items()
            if any((held.get(ident) or {}).get(key) != alert[key] for key in ("asked", "needs", "problem"))]
    if lost:
        raise Failed("%d alerts did not reach the page: %s" % (len(lost), ", ".join(lost)))
    if result.get("stalls") != want["stalls"]["items"]:
        raise Failed("the list of stalls on the page is not the one it was given")
    return "%d alerts and %d stalls on the page, %s" % (len(want["put"]), len(want["stalls"]["items"]), done.stdout.strip())


def newest_runs():
    """Each routine's newest run in the ledger over the last RUNS_DAYS: {id: {"outcome": ..., "at": start}}."""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=RUNS_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = {}
    try:
        with open(LEDGER, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                field = line.rstrip("\n").split("\t")
                if len(field) < 3 or field[0] < since:
                    continue
                if field[1] not in runs or runs[field[1]]["at"] <= field[0]:
                    runs[field[1]] = {"outcome": field[2], "at": field[0]}
    except OSError as error:
        raise Failed("the run ledger could not be read: %s" % error)
    return runs


def usage():
    printed = facts([HOME + "/bin/usage-count.py", "meter"], 300, any_exit=True)
    error = printed.pop("error", None)
    data = {k: v for k, v in printed.items() if v is not None}
    # The two halves never hold each other up: each is written when it can be, and what failed is raised at the end.
    try:
        want, alerts = alerts_wanted(), ""
    except Failed as wrong:
        want, alerts = None, wrong
    try:
        runs, ran = newest_runs(), ""
    except Failed as wrong:
        runs, ran = {}, wrong
    result = session("usage-refresh", {"usage": data, "alerts": want or {}, "runs": runs})
    if runs and result.get("runs") != runs:
        ran = Failed("runs/latest does not hold the newest runs it was given")
    if want:
        try:
            alerts = alerts_settled(want, result)
        except (Failed, subprocess.TimeoutExpired) as wrong:
            alerts = wrong
    if not data:
        raise Failed(error or "the weekly limit could not be read")
    saved = result["document"]
    wrong = sorted(k for k in data if saved.get(k) != data[k])
    if wrong:
        raise Failed("usage/latest does not hold the figures it was given: %s" % ", ".join(wrong))
    if error:
        raise Failed(error)
    if isinstance(alerts, Exception):
        raise Failed("the Alerts view: %s" % alerts)
    if isinstance(ran, Exception):
        raise Failed(str(ran))
    week = data.get("limit_week") or {}
    return "routines used %s%% of the weekly limit, %s%% used in all; %s" % (week.get("routines"), week.get("used"), alerts)


def recap(day):
    try:
        with open(SAVED) as handle:
            if handle.read().strip() >= day:
                print("the recap for %s is already saved" % day)
                sys.exit(SKIP_EXIT)
    except OSError:
        pass
    given = facts([HOME + "/bin/routine-recap.py", day], 300)
    saved = session("routine-recap", given)["document"]
    named, counts = saved.get("attention"), saved.get("counts") or {}
    if saved.get("day") != day or not saved.get("summary") or not isinstance(named, list):
        raise Failed("recap/%s did not read back whole" % day)
    if any(not entry.get("name") or not entry.get("issue") for entry in named):
        raise Failed("recap/%s names a routine without saying what is wrong" % day)
    ids = {routine.get("id") for routine in given.get("routines") or []}
    if any(entry.get("id") not in ids for entry in named):
        raise Failed("recap/%s names a routine without its ledger id, so a clean run since cannot clear it" % day)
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
