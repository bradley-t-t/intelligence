#!/usr/bin/env python3
"""Keeps the Alerts page of the Systems Index true from the Pi: `live` puts what needs the owner on it within minutes,
and `answers` carries what the owner answered back to the tickets.

`live` runs every minute. It works out which routines are not working and which tickets are alerts, and compares that
with what the page was last read back to hold. When nothing differs it ends there, with no Claude turn. When something
does, a session writes only the difference, in words that pass the check in OwnerWordsService.py. The session's verdict
on each finding is kept in live.json, so one is judged once. A routine that stays stuck is worded again once a day, so
its alert says what is wrong now.

Everything on the page is an alerts/<id> document in Systemizer's own shape. A problem only the owner can settle
(StallService.py) is alerts/<ticket>, and a routine that is not working is alerts/routine-<id>. That one is taken away
only on proof that the routine works again: a clean run newer than the failure, or its failure ticket settled. The same
failure noted a second time, or a record that is missing, proves nothing, so the alert stands.

`answers` runs every three hours. It also reads runs/<routine>, where each routine that runs off this machine writes its
own newest run, so a clean run there clears its alert and a failed or missing one raises it. `live` reads them too, as
soon as a routine's next run should have ended and again when its deadline passes, so a run that failed is on the page
within minutes of its report and not hours later.

The index keeps its data in a claude.ai artifact, and Claude Code leaves the artifact tools out of every `claude -p`
run, so the write is made by a background session (`claude --bg`), which has them. This script gathers the facts,
starts that session, waits for it to say it is done, compares the document it read back from the page with the facts,
and removes the session. The session never grades itself: the status line comes from the comparison. The real `claude`
is called by its path because the local-first one on the path only takes over `-p` calls, and the local model has no
artifact tools.

Usage: index-save.py live | answers. Prints one ROUTINE-STATUS line, or exits 75 (a skip) when a `live` pass failed
and the next minute tries again."""
import datetime
import fcntl
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.abspath(__file__)) + "/../writing"]
import OwnerWordsService as owner_words

HOME = os.path.expanduser("~")
BASE = HOME + "/index-save"
CLAUDE = "/usr/bin/claude"
MODEL = os.environ.get("ROUTINE_MODEL", "opus")
SKIP_EXIT = 75
CENTRAL = ZoneInfo("America/Chicago")
# What `live` last read back from the page, the verdict on each finding, and its failures in a row.
LIVE = BASE + "/live.json"
# A `live` pass that fails is tried again the next minute this many times, then raised and tried less often.
LIVE_TRIES = 3
LIVE_REST_MINUTES = 15
# More sessions than this in a day means a finding is changing its words, not that the world is changing.
LIVE_SESSIONS = 60
STALLS = HOME + "/bin/stalls.py"
# Every routine run, one row each: when, routine, outcome. A routine with no ok row in it for this long is judged again each day.
LEDGER = HOME + "/routine-logs/run-ledger.tsv"
NO_CLEAN_RUN = datetime.timedelta(days=2)
# The alert documents the page held after the last pass, which says what to take away on the next.
HELD = BASE + "/alerts-held.json"
# The newest run each routine off this machine wrote for itself, as `answers` last read them.
RUNS = BASE + "/runs-held.json"
# The alert-answers job's lock, so the run reports are never read by two passes at once.
ANSWERS_LOCK = HOME + "/routine-logs/alert-answers.lock"
# A run report's `by` is its next run's end plus this, and the reports are read again at most this often while one is due.
RUN_SLACK = datetime.timedelta(hours=1)
# The routines off this machine, each with the hours it may go between runs. Every one there with a max_age_hours is a
# run that reports itself to the Systems Index.
OFFBOX = HOME + "/offbox-watch/offbox.json"
RESULTS = HOME + "/job-watch/results.json"
RUNS_GAP = datetime.timedelta(minutes=15)
ROUTINE = "routine-"
# A routine still not working this long after the owner answered its alert is put to them again.
ASK_AGAIN_HOURS = 24
FIX = {"label": "Fix It", "does": "An agent finds the cause, fixes it and checks that the next run works."}
# A session follows one short prompt, so what it never uses is left out of every start. Naming the unused tools is the
# only way: `--tools`, `--strict-mcp-config` and a start without the user settings each take the artifact tools away.
LEAN = ["--settings", json.dumps({"outputStyle": "default", "autoMemoryEnabled": False, "claudeMdExcludes": [
            HOME + "/.claude/CLAUDE.md", HOME + "/.claude/memory-notes/**"]}), "--disallowedTools",
        "Agent,Workflow,Edit,NotebookEdit,WebFetch,WebSearch,ScheduleWakeup,ReportFindings,ListAgents"]
# Each session gets at most this long to write its document and read it back.
SECONDS = {"alert-answers": 600, "index-live": 420}


class Failed(Exception):
    pass


def facts(command, seconds):
    """What a facts script printed, as JSON."""
    try:
        done = subprocess.run([sys.executable] + command, capture_output=True, text=True, timeout=seconds)
        if done.returncode:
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
                       *LEAN, "--", "[SCHEDULED TASK %s]\n\n%s" % (routine, prompt))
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
            raise Failed("the session finished without a result it had read back")
    finally:
        if bell is not None:
            os.close(bell)
        if started:
            claude("stop", started)
            claude("rm", started)
        shutil.rmtree(work, ignore_errors=True)
    if isinstance(result, dict) and result.get("error"):
        raise Failed("not saved: %s" % str(result["error"])[:120])
    if not isinstance(result, dict) or not isinstance(result.get("alerts"), dict):
        raise Failed("the session finished without the alerts it had read back")
    return result


def read(path):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def keep(path, data):
    with open(path + ".tmp", "w") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(path + ".tmp", path)


def answers_carried(held):
    """Notes the alerts the page holds and carries the owner's answers to their tickets."""
    keep(HELD, held)
    given = {ident: document for ident, document in held.items() if document.get("answer")}
    done = subprocess.run([sys.executable, STALLS, "answers"], input=json.dumps(given), capture_output=True,
                          text=True, timeout=180)
    if done.returncode:
        raise Failed("an answer on the Alerts page was not carried: %s" % done.stderr.strip()[:120])
    return done.stdout.strip()


def answers():
    result = session("alert-answers", {})
    if not isinstance(result.get("runs"), dict):
        raise Failed("the runs other machines wrote did not read back")
    keep(RUNS, result["runs"])
    return answers_carried(result["alerts"])


def ledger_runs():
    """({routine: its first run}, {routine: its newest ok run}), as the ledger wrote the times."""
    first, clean = {}, {}
    try:
        with open(LEDGER, encoding="utf-8") as rows:
            for row in rows:
                cells = row.rstrip("\n").split("\t")
                if len(cells) < 3:
                    continue
                at, ident, outcome = cells[:3]
                first.setdefault(ident, at)
                if outcome == "ok":
                    clean[ident] = at
    except OSError:
        return {}, {}
    return first, clean


def no_clean_run(now, first, clean):
    """{routine: day of its newest ok run, or of its first run when it has none} for each routine with no ok run in the
    ledger for NO_CLEAN_RUN. The ledger, not a ticket, says this, so a ticket closed while the runs still fail hides
    nothing."""
    since = {}
    for ident, at in first.items():
        day = clean.get(ident, at)
        try:
            when = datetime.datetime.strptime(day[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
        if now - when >= NO_CLEAN_RUN:
            since[ident] = when.astimezone(CENTRAL).date().isoformat()
    return since


def finding(routine):
    """Names one finding, so a new one is judged and one that only counts higher is not judged again."""
    return "%s|%s|%s" % (routine["id"], routine["status"], re.sub(r"\d+", "#", routine["reason"])[:200])


def moment(text):
    """A time as written by a run anywhere, or None when it is not one."""
    try:
        at = datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", str(text)).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=datetime.timezone.utc)


def later(one, other):
    """Whether the first time is after the second. One that cannot be read is after nothing."""
    one, other = moment(one), moment(other)
    return bool(one and other and one > other)


def told(routines, reports, clean, now):
    """(routines whose own newer clean run clears them, {id: alert} for each that has gone silent, {finding: routine} for
    each whose own run says it failed). A run's own word is newer than the ledger, which hears of a run off this machine
    once a day and often notes the same run again, so a failed report gives way only to a clean run after it."""
    last = {routine["id"]: moment(routine["last_at"]) for routine in routines}
    clear, silent, failed = set(), {}, {}
    for ident, run in reports.items():
        at, by = moment(run.get("at")), moment(run.get("by"))
        if not at:
            continue
        name = str(run.get("name") or ident.replace("-", " ").title().replace("Srm", "SRM"))
        if by and now > by:
            if not last.get(ident) or last[ident] < by:
                silent[ident] = {"title": name + " has not run", "issue": "Nothing has come in from it since its last run, which "
                                 "ended at %s." % at.astimezone(CENTRAL).strftime("%-I:%M %p on %A, %B %-d")}
        elif run.get("ok") is False:
            if later(clean.get(ident), run["at"]):
                continue
            said = [str(run.get(key) or "").strip() for key in ("title", "issue")]
            failed["said|%s|%s" % (ident, run["at"])] = {
                "id": ident, "name": name, "status": "broken", "last_at": run["at"],
                "reason": ". ".join(text for text in said if text) or "Its last run did not work."}
        elif run.get("ok") is True and not (last.get(ident) and last[ident] > at):
            clear.add(ident)
    return clear, silent, failed


def recovered(ident, since, routine, report, clean):
    """Whether something since that failure shows the routine working: a clean run in the ledger, its own clean report, or
    a recap that calls it good: it ran clean, its failure ticket was settled, or it only told of other routines."""
    return bool(later(clean.get(ident), since) or report.get("ok") is True and later(report.get("at"), since)
                or routine.get("status") == "good" and routine.get("last_outcome") in ("ok", "recovered", "attention")
                and not later(since, routine.get("last_at")))


def retired(ident):
    """Whether nothing expects this routine any more: no timed job, no entry off this machine and no result names it,
    the results list's own `retired` note aside. When one of those lists cannot be read, nobody is retired."""
    try:
        jobs = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=20)
        lists = [open(OFFBOX, encoding="utf-8").read(), json.dumps({**json.load(open(RESULTS, encoding="utf-8")), "retired": {}})]
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return False
    return not jobs.returncode and not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(ident), "\n".join([jobs.stdout, *lists]))


def never_reported(reports, state, now):
    """{id: alert} for each routine meant to report its runs that has never reported one, once it has been expected for
    longer than it may go between runs. When each was first seen missing is kept in state. An entry with `reports` false
    sends none by design, so only the run ledger judges it."""
    entries = read(OFFBOX)
    meant = {entry["id"]: entry["max_age_hours"] for entry in entries if isinstance(entry, dict) and entry.get("id")
             and entry.get("how") == "note" and entry.get("max_age_hours") and entry.get("reports", True)} if isinstance(entries, list) else {}
    seen = {ident: when for ident, when in (state.get("unreported") or {}).items() if ident in meant and ident not in reports}
    silent = {}
    for ident, hours in meant.items():
        if ident in reports:
            continue
        seen.setdefault(ident, now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        first = moment(seen[ident])
        if first and now - first > datetime.timedelta(hours=hours):
            name = ident.replace("-", " ").title().replace("Srm", "SRM")
            silent[ident] = {"title": name + " has never reported a run",
                             "issue": "It should tell the Systems Index how each run went, and no report has come in from it "
                                      "since %s." % first.astimezone(CENTRAL).strftime("%-I:%M %p on %A, %B %-d")}
    state["unreported"] = seen
    return silent


def questioned(held):
    """The owner's own words when they answered this ask with nothing but a question, such as "What?": the alert was
    not plain enough to act on, so it is worded again and asked again rather than sent off as a fix."""
    words = " ".join(str(held.get("words") or "").split())
    if (held.get("answer") or "") in ("", "Fix It", "Do Nothing") or not words.endswith("?"):
        return ""
    answered, asked = moment(held.get("answered")), moment(held.get("asked"))
    # An answer from before the ask now standing was to an earlier ask, which has already been asked again.
    if held.get("answered_ask", held.get("asked")) != held.get("asked") or answered and asked and answered < asked:
        return ""
    return words


def routine_alert(ident, entry, held, now):
    """The alert for a routine that is not working. The ask keeps its time while it stands, since an answer counts only
    for the ask it was given to, and is made new when a fix the owner asked for a day ago has not worked, or at once when
    the owner answered it with a question."""
    asked = held.get("asked")
    asked_at, answer = moment(asked) if asked else None, held.get("answer")
    if not asked_at or questioned(held) or answer and answer != "Do Nothing" \
            and now - asked_at > datetime.timedelta(hours=ASK_AGAIN_HOURS):
        asked = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"system": ident, "by": "routine-alerts", "routine": ident, "problem": entry["title"], "harm": entry["issue"],
            "needs": "Choose Fix It, or say how you want it handled.",
            "choices": [FIX], "asked": asked}


def live_pass(state, now):
    """Compares the page with the world and writes what differs. Says what it did."""
    given = facts([HOME + "/bin/routine-recap.py"], 120)
    if not given["door"]["read"]:
        raise Failed("the Failure Door tickets could not be read")
    # The recap lists a routine while the ledger holds its last run, so one the results list notes as retired is left out.
    given["routines"] = [row for row in given["routines"] if row["id"] not in (read(RESULTS).get("retired") or {})]
    held, verdicts = read(HELD), state.get("verdicts") or {}
    reports = read(RUNS)
    first, clean = ledger_runs()
    clear, silent, found = told(given["routines"], reports, clean, now)
    silent.update(never_reported(reports, state, now))
    # When each failure was first seen, which a clean run has to come after. A silent routine's is the time it was due.
    failed_at = {routine["id"]: routine["last_at"] for routine in [*given["routines"], *found.values()]}
    failed_at.update({ident: (reports.get(ident) or {}).get("by") or state["unreported"].get(ident) for ident in silent})
    rows = {routine["id"]: routine for routine in given["routines"]}
    standing = {ident.removeprefix(ROUTINE): (state.get("standing") or {}).get(ident.removeprefix(ROUTINE)) or alert.get("asked")
                for ident, alert in held.items() if ident.startswith(ROUTINE)}
    standing = {ident: since for ident, since in standing.items()
                if ident not in clear and not recovered(ident, since, rows.get(ident) or {}, reports.get(ident) or {}, clean)
                and (ident in rows or ident in reports or not retired(ident))}

    def stands(documents):
        return {ident: standing.get(ident) or failed_at.get(ident) for ident in
                (name.removeprefix(ROUTINE) for name in documents if name.startswith(ROUTINE))}
    over = clear | set(silent) | {routine["id"] for routine in found.values()}
    stalls = facts([STALLS, "facts"], 120)
    want = dict(stalls["alerts"])
    # A routine with an open stall ticket has gone days without a clean run, so it is on the page whatever its newest run
    # says, and is worded again each day. One with no ok run in the ledger for two days and no ticket is judged again each
    # day with that date in front of the session, so a verdict cached under the same reason never hides it for good.
    stuck = {item["routine"]: item for item in stalls["stalls"]["items"]
             if item.get("routine") and str(item["number"]) not in want}
    stale = no_clean_run(now, first, clean)
    today = now.astimezone(CENTRAL).date().isoformat()
    for routine in given["routines"]:
        if routine["status"] == "good" or routine["id"] in over:
            continue
        if routine["id"] in standing:
            # Its alert stands until it runs clean, so the session may word it again but not judge it away.
            routine = {**routine, "status": "broken"}
        if routine["id"] in stuck:
            since = stuck[routine["id"]]["since"]
            found["stuck|%s|%s|%s" % (routine["id"], since, today)] = {**routine, "status": "broken", "no_clean_run_since": since}
        elif routine["id"] in stale:
            since = stale[routine["id"]]
            found["stale|%s|%s|%s" % (routine["id"], since, today)] = {**routine, "no_clean_run_since": since}
        else:
            found[finding(routine)] = routine
    # An alert the owner answered with a question is judged and worded again, with the question in front of the session.
    asked_back = {ident.removeprefix(ROUTINE): questioned(alert) for ident, alert in held.items() if questioned(alert)}
    verdicts = {name: verdict for name, verdict in verdicts.items()
                if not (name in found and found[name]["id"] in asked_back)}
    judge = {routine["id"]: dict(routine, owner_asked=asked_back[routine["id"]]) if routine["id"] in asked_back else routine
             for name, routine in found.items() if name not in verdicts}
    named = {routine["id"]: verdicts[name] for name, routine in found.items() if verdicts.get(name)}
    named.update(silent)
    want.update({ROUTINE + ident: routine_alert(ident, entry, held.get(ROUTINE + ident) or {}, now)
                 for ident, entry in named.items()})
    want.update({ROUTINE + ident: held[ROUTINE + ident] for ident in standing if ROUTINE + ident not in want})
    put = {ident: alert for ident, alert in want.items() if (held.get(ident) or {}).get("asked") != alert["asked"]}
    # An answer to a ticket is carried before the ticket stops being an alert, so a document that is over is done. A
    # routine still to be judged keeps the one it has.
    remove = sorted(ident for ident in held if ident not in want and ident.removeprefix(ROUTINE) not in judge)
    if not (judge or put or remove):
        state["standing"] = stands(want)
        return "the page matches %d routines and %d alerts" % (given["counts"]["total"], len(want))
    day = now.date().isoformat()
    state["sessions"] = {day: (state.get("sessions") or {}).get(day, 0) + 1}
    made = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    result = session("index-live", {"judge": sorted(judge.values(), key=lambda routine: routine["id"]), "put": put, "remove": remove,
                                    "shape": routine_alert("<id>", {"title": "<title>", "issue": "<issue>"}, {}, now), "made": made})
    judged, page = result.get("verdicts"), result["alerts"]
    if not isinstance(judged, dict) or set(judged) != set(judge):
        raise Failed("the session did not judge every routine it was given")
    for ident, entry in judged.items():
        if entry is None and judge[ident]["status"] == "broken" or entry is not None and not (entry.get("title") and entry.get("issue")):
            raise Failed("the session leaves out what is wrong with %s" % ident)
        unplain = owner_words.faults(entry or {})
        if unplain:
            raise Failed("the alert for %s is not in plain words: %s" % (ident, unplain[0]))
        if entry is not None:
            put[ROUTINE + ident] = {"problem": entry["title"], "harm": entry["issue"]}
    lost = [ident for ident, alert in put.items() if any((page.get(ident) or {}).get(key) != alert[key]
                                                          for key in ("asked", "needs", "problem") if key in alert)]
    left = [ident for ident in remove if ident in page]
    if lost or left:
        raise Failed("the page does not hold what it was given: %s" % ", ".join(lost + left))
    state["verdicts"] = {name: judged[routine["id"]] if routine["id"] in judged else verdicts.get(name)
                         for name, routine in found.items()}
    state["standing"] = stands(page)
    answers_carried(page)
    if state["sessions"][day] > LIVE_SESSIONS:
        raise Failed("the page was written %d times today, over the %d a day it should need"
                     % (state["sessions"][day], LIVE_SESSIONS))
    return "wrote %d and removed %d; the page holds %d alerts" % (len(put), len(remove), len(page))


def runs_due(now):
    """True when a routine off this machine should have reported a newer run since the reports were last read: its next
    run's end, or its deadline, has passed since then."""
    try:
        last = datetime.datetime.fromtimestamp(os.path.getmtime(RUNS), datetime.timezone.utc)
    except OSError:
        return False
    if now - last < RUNS_GAP:
        return False
    for run in read(RUNS).values():
        by = moment(run.get("by")) if isinstance(run, dict) else None
        if by and any(last < due <= now for due in (by - RUN_SLACK, by)):
            return True
    return False


def runs_read(now):
    """Reads the run reports again when one is due, unless the alert-answers job is reading them now. Says what it did."""
    if not runs_due(now):
        return ""
    with open(ANSWERS_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return ""
        return "a run report was due, so the reports were read (%s); " % answers()


def live():
    now = datetime.datetime.now(datetime.timezone.utc)
    state = read(LIVE)
    failed = int(state.get("failed") or 0)
    if failed >= LIVE_TRIES and now.minute % LIVE_REST_MINUTES:
        print("%d passes in a row failed, so the next try waits for the quarter hour" % failed)
        sys.exit(SKIP_EXIT)
    try:
        said = runs_read(now)
        said += live_pass(state, now)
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


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("live", "answers"):
        print(__doc__)
        return 2
    try:
        said = live() if mode == "live" else answers()
    except (Failed, OSError, subprocess.SubprocessError) as error:
        print("ROUTINE-STATUS: attention %s" % " ".join(str(error).split())[:200])
        return 0
    print("ROUTINE-STATUS: ok %s" % said)
    return 0


if __name__ == "__main__":
    sys.exit(main())
