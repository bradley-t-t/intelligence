#!/usr/bin/env python3
"""Saves a routine's page of the Systems Index from the Pi: `usage` copies the plan's weekly limit to
usage/latest and carries the owner's answers back, and starts no Claude turn when the figures match what it last
saved under USAGE_REST_HOURS ago; `live` keeps the Alerts view within minutes of the truth;
`recap` writes the ended day's Daily Recap to recap/<day>, each routine it names carrying its ledger id.

`live` runs every minute. It works out which routines are failing or raised something, which alerts and stalls
are open, and compares that with what the page was last read back to hold. When nothing differs it ends there,
with no Claude turn. When something does, a session writes only the difference: health/latest holds the routines
that are not working now, and the session's verdict on each finding is kept in live.json, so one is judged once.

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

Usage: index-save.py usage | live | recap [YYYY-MM-DD]. Prints one ROUTINE-STATUS line, or exits 75 (a skip) when
the day's recap is already saved, or when a `live` pass failed and the next minute tries again."""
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
# What `live` last read back from the page, the verdict on each finding, and its failures in a row.
LIVE = BASE + "/live.json"
# A `live` pass that fails is tried again the next minute this many times, then raised and tried less often.
LIVE_TRIES = 3
LIVE_REST_MINUTES = 15
# More sessions than this in a day means a finding is changing its words, not that the world is changing.
LIVE_SESSIONS = 60
STALLS = HOME + "/bin/stalls.py"
# The alert documents the page held after the last pass, which says what to take away on the next.
HELD = BASE + "/alerts-held.json"
# The weekly limit figures usage/latest was last given, and when. A pass whose figures match them (metered_at
# aside) skips its Claude turn unless the last save is this many hours old, so the owner's answers on the Alerts
# view are still carried at least that often.
USAGE_HELD = BASE + "/usage-held.json"
USAGE_REST_HOURS = 6
# Each session gets at most this long to write its document and read it back.
SECONDS = {"usage-refresh": 600, "index-live": 240, "routine-recap": 1500}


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
    over = {ident for ident in held if ident not in want["alerts"]}
    # An answer is carried before its ticket stops being an alert, so an answered document that is over is done.
    answered = {ident for ident in over if held[ident].get("answer")}
    return {"put": want["alerts"], "remove": sorted(over - answered), "remove_answered": sorted(answered),
            "stalls": want["stalls"]}


def keep(path, data):
    with open(path + ".tmp", "w") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(path + ".tmp", path)


def answers_carried(result):
    """Notes the alerts the page holds and carries the owner's answers to their tickets."""
    held = result.get("alerts")
    if not isinstance(held, dict):
        raise Failed("the alerts did not read back: %s" % str(result.get("alerts_error") or "no reason given")[:120])
    keep(HELD, held)
    given = {ident: document for ident, document in held.items() if document.get("answer")}
    done = subprocess.run([sys.executable, STALLS, "answers"], input=json.dumps(given), capture_output=True,
                          text=True, timeout=180)
    if done.returncode:
        raise Failed("an answer on the Alerts view was not carried: %s" % done.stderr.strip()[:120])
    return done.stdout.strip()


def usage():
    printed = facts([HOME + "/bin/usage-count.py", "meter"], 300, any_exit=True)
    error = printed.pop("error", None)
    data = {k: v for k, v in printed.items() if v is not None}
    figures = {k: v for k, v in data.items() if k != "metered_at"}
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        with open(USAGE_HELD) as handle:
            held = json.load(handle)
        age = now - datetime.datetime.fromisoformat(held["at"])
    except (OSError, ValueError, KeyError, TypeError):
        held, age = {}, None
    if figures and not error and held.get("figures") == figures and age is not None \
            and age < datetime.timedelta(hours=USAGE_REST_HOURS):
        print("the weekly limit figures are the ones usage/latest was given %d minutes ago" % (age.total_seconds() // 60))
        sys.exit(SKIP_EXIT)
    result = session("usage-refresh", {"usage": data})
    # The two halves never hold each other up: what failed is raised once both are done.
    try:
        carried, unread = answers_carried(result), None
    except (Failed, subprocess.TimeoutExpired) as wrong:
        carried, unread = "", wrong
    if not data:
        raise Failed(error or "the weekly limit could not be read")
    saved = result["document"]
    wrong = sorted(k for k in data if saved.get(k) != data[k])
    if wrong:
        raise Failed("usage/latest does not hold the figures it was given: %s" % ", ".join(wrong))
    if error:
        raise Failed(error)
    if unread:
        raise Failed("the Alerts view: %s" % unread)
    keep(USAGE_HELD, {"at": now.isoformat(), "figures": figures})
    week = data.get("limit_week") or {}
    return "routines used %s%% of the weekly limit, %s%% used in all; %s" % (week.get("routines"), week.get("used"), carried)


def finding(routine):
    """Names one finding, so a new one is judged and one that only counts higher is not judged again."""
    return "%s|%s|%s" % (routine["id"], routine["status"], re.sub(r"\d+", "#", routine["reason"])[:200])


def held_live():
    try:
        with open(LIVE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def live_pass(state, now):
    """Compares the page with the world and writes what differs. Says what it did."""
    given = facts([HOME + "/bin/routine-recap.py"], 120)
    if not given["door"]["read"]:
        raise Failed("the Failure Door tickets could not be read")
    want = alerts_wanted()
    try:
        with open(HELD) as handle:
            held = json.load(handle)
    except (OSError, ValueError):
        held = {}
    verdicts = state.get("verdicts") or {}
    found = {finding(routine): routine for routine in given["routines"] if routine["status"] != "good"}
    judge = [routine for name, routine in found.items() if name not in verdicts]
    # A routine noted from off this machine carries when it was noted, so its own later clean run clears it on the page.
    for name, routine in found.items():
        if verdicts.get(name) and routine["noted"]:
            verdicts[name] = dict(verdicts[name], at=routine["last_at"])
    known = [verdicts[name] for name in sorted(found) if verdicts.get(name)]
    work = {}
    if judge or known != state.get("attention"):
        work["health"] = {"known": known, "judge": judge, "total": given["counts"]["total"],
                          "made": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    put = {ident: alert for ident, alert in want["put"].items() if (held.get(ident) or {}).get("asked") != alert["asked"]}
    if put or want["remove"] or want["remove_answered"]:
        work["alerts"] = {"put": put, "remove": want["remove"], "remove_answered": want["remove_answered"]}
    if want["stalls"]["items"] != state.get("stalls"):
        work["stalls"] = want["stalls"]
    if not work:
        return "the page matches %d routines, %d alerts and %d stalls" % (
            given["counts"]["total"], len(want["put"]), len(want["stalls"]["items"]))
    day = now.date().isoformat()
    state["sessions"] = {day: (state.get("sessions") or {}).get(day, 0) + 1}
    result = session("index-live", work)
    named = result["document"].get("attention")
    if not isinstance(named, list):
        raise Failed("health/latest did not read back whole")
    if "health" in work:
        by_id = {entry.get("id"): entry for entry in named if isinstance(entry, dict)}
        if [entry for entry in known if entry not in named] or set(by_id) - {r["id"] for r in found.values()}:
            raise Failed("health/latest does not hold the routines it was given")
        silent = [r["id"] for r in judge if r["status"] == "broken" and r["id"] not in by_id]
        if silent or any(not entry.get("title") or not entry.get("issue") for entry in named):
            raise Failed("health/latest leaves out what is wrong with %s" % (", ".join(silent) or "a routine"))
        undated = [r["id"] for r in judge if r["noted"] and r["id"] in by_id and by_id[r["id"]].get("at") != r["last_at"]]
        if undated:
            raise Failed("health/latest does not say when %s was noted" % ", ".join(undated))
        fresh = {finding(routine): by_id.get(routine["id"]) for routine in judge}
        state["verdicts"] = {name: fresh.get(name, verdicts.get(name)) for name in found}
        state["attention"] = [state["verdicts"][name] for name in sorted(found) if state["verdicts"][name]]
    answers_carried(result)
    page = result["alerts"]
    lost = [ident for ident, alert in put.items()
            if any((page.get(ident) or {}).get(key) != alert[key] for key in ("asked", "needs", "problem"))]
    if lost:
        raise Failed("%d alerts did not reach the page: %s" % (len(lost), ", ".join(lost)))
    if "stalls" in work:
        if result.get("stalls") != want["stalls"]["items"]:
            raise Failed("the list of stalls on the page is not the one it was given")
        state["stalls"] = want["stalls"]["items"]
    if state["sessions"][day] > LIVE_SESSIONS:
        raise Failed("the page was written %d times today, over the %d a day it should need"
                     % (state["sessions"][day], LIVE_SESSIONS))
    return "wrote %s: %d routines not working, %d alerts, %d stalls" % (
        " and ".join(sorted(work)), len(named), len(want["put"]), len(want["stalls"]["items"]))


def live():
    now = datetime.datetime.now(datetime.timezone.utc)
    state = held_live()
    failed = int(state.get("failed") or 0)
    if failed >= LIVE_TRIES and now.minute % LIVE_REST_MINUTES:
        print("%d passes in a row failed, so the next try waits for the quarter hour" % failed)
        sys.exit(SKIP_EXIT)
    try:
        said = live_pass(state, now)
    except (Failed, OSError, subprocess.SubprocessError) as error:
        state["failed"] = failed + 1
        keep(LIVE, state)
        if state["failed"] < LIVE_TRIES:
            print("try %d failed, and the next minute tries again: %s" % (state["failed"], error))
            sys.exit(SKIP_EXIT)
        raise
    state["failed"] = 0
    keep(LIVE, state)
    return said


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
    if mode not in ("usage", "live", "recap"):
        print(__doc__)
        return 2
    try:
        if mode == "usage":
            said = usage()
        elif mode == "live":
            said = live()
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
