#!/usr/bin/env python3
"""Checks the routines in offbox.json, which run off this host where the watchdog can't see them.
A host in SILENT_HOURS that stays quiet longer than that is reported. A problem with the run itself
ends the run on `attention`, which starts a repair turn; a noted routine's own word about its work,
a noted routine whose host is not answering, and a host the tailnet says is off at its own end, end
it on `decision`, which is mailed and ticketed without one. So does a task prompt that carries rules
of its own beside the doc it should only point to."""
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.expanduser("~/bin"))
# When each host last answered and when each noted routine was first listed, and how long a host
# may stay quiet before that is a problem. The Mac mini is always on, so its second missed hourly
# run in a row is reported. The MacBook may stay closed for good, so its silence never is.
SEEN = os.path.join(HERE, "seen.json")
SILENT_HOURS = {"trenton-mini": 1.5}
# One connection per host for the whole run: the aliveness check opens it and every probe to that
# host rides it, so a run makes two connections rather than one per entry. ControlPersist lets it
# close itself once the run is over.
CONTROL = os.path.expanduser("~/routine-logs/offbox-ssh-%h")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ControlMaster=auto",
       "-o", "ControlPath=" + CONTROL, "-o", "ControlPersist=30"]
# Each try waits this long for the host to answer the command.
TRY_SECONDS = 40
# A check the connection could not carry is reported once it has failed this many runs in a row. The
# Mac answers over a userspace tailnet, where one connection in a run stalls now and then; a stall
# that outlasts three runs is the link, not a blip.
UNMADE_RUNS = 3
# The ways that need the host awake, because each one asks it something now. A "note" reads this
# machine's own ledger instead and is checked whether the host is up or not.
LIVE_WAYS = ("probe", "account")
# Read on the host by an "account" entry, and printed as one JSON line: the account and organisation
# the Claude app is signed in to, and every scheduled task registered under any of them. The app
# fires only the signed-in account's tasks, so a task written under another account is listed,
# enabled, and never runs: on 2026-12-10 the app changed account, Routine Watch stayed registered
# under the old one, missed its 12:30 pass, and the six routines it writes notes for were all the Pi
# heard about it, 30 hours later. The cron comes back with each task because registered and enabled
# is not the whole of a task being right: it also has to be set to run when it is meant to.
# Judging is done on this machine; this only gathers.
APP_TASK_READER = """
import json, glob, os, time
base = os.path.expanduser("~/Library/Application Support/Claude/claude-code-sessions")
cfg = os.path.expanduser("~/Library/Application Support/Claude/config.json")
out = {"account": "", "org": "", "tasks": []}
try:
    live = json.load(open(cfg))
    out["account"] = live.get("lastKnownAccountUuid") or ""
    out["org"] = live.get("lastActiveOrgUuid") or ""
except Exception as problem:
    out["error"] = "the signed-in account could not be read (%s)" % problem
for path in glob.glob(os.path.join(base, "*", "*", "scheduled-tasks.json")):
    parts = path.split(os.sep)
    held = None
    for attempt in range(5):
        try:
            held = json.load(open(path))
            break
        except Exception:
            time.sleep(0.5)
    if held is None:
        out.setdefault("unreadable", []).append(os.sep.join(parts[-3:]))
        continue
    rows = held.get("scheduledTasks") if isinstance(held, dict) else held
    if not isinstance(rows, list):
        continue
    for row in rows:
        if isinstance(row, dict) and row.get("id"):
            out["tasks"].append({"account": parts[-3], "org": parts[-2], "id": row["id"],
                                 "enabled": bool(row.get("enabled")),
                                 "cron": row.get("cronExpression") or ""})
print(json.dumps(out))
"""
# Which of a noted routine's complaints this machine has anything to repair. A note about the run -
# it never started, it broke off part way, it is stuck, it is suspended, it is unlisted, it is
# registered under an account the app has left, its log could not be read - names
# something here to put right, and ends the run on `attention` so a repair turn comes. A note about
# the work a run did - a report not built, an order nobody answered, a site signed out, a picture
# that never went out - names nothing on this machine: the routine ran, and what is left belongs to
# the owner and to that routine's own system. Those ended the run on `attention` too, so every
# workday from at least 9 December sent a repair turn after a cause no turn here can touch (an
# unanswered order, a site signed out on another computer), which could only hand
# the words back an hour later. They end the run on `decision` now: the same ticket and the same
# email to the owner, in the routine's own words and at once, and no agent.
# The wording below is the Routine Watch task's own, from its instructions on the Mac
# (~/.claude/scheduled-tasks/routine-watch/SKILL.md), which writes every note offbox.json reads. Only
# this half is a bounded list - what a run says about its own work is not - so it is the half that is
# matched, and a reason naming both halves keeps its repair turn. Neither reading loses a complaint:
# one read as work still reaches the owner, and the sweep hands a call left standing a day to a
# repair turn anyway.
# A run that started at the other end and then broke off is not in the list either, for the same
# reason. Nothing here can start, re-run or unblock a run on another machine: the Claude app's
# tasks fire on the Mac, and claude.ai's answer 401 to this host, which Routine Watch's own
# instructions say outright. What a turn here can read and put right is registration, schedule,
# enablement, suspension, listing and a note that did not reach the Pi - not a run that failed
# part way through its own work. On 2026-12-18 `the 9:07 AM resend run stopped after 1s with an
# error` matched `run stopped` and sent a repair turn after a claude.ai run and an email to
# Alyssa that only Morning Reports and the owner can put right. A run stopped on the usage or
# spend limit is still matched below, because that one does have a cause on this host.
# A run that merely ran late is not in the list, and that is the point of it. A noted routine is a
# Claude app scheduled task on another machine; nothing here schedules it, delays it or hurries it,
# and when it starts late the reason is always off this host - the Mac asleep at 7 AM, a site signed
# out so the early pass built nothing and a hand pass had to follow. The app fired it as soon as it
# could, so there is no defect here to repair, only a cause the owner clears. Matching lateness cost
# a repair turn on 13, 14 and 16 December that could do nothing but hand the words back: on the 16th
# `finished 7:50` and `run started 8:29` were the whole of why two notes read as faults, while both
# runs had in fact run. What the run half still matches is a run that did not happen, broke off, or
# is stuck or misregistered - each of which a turn here can read and put right over ssh once the
# host is back. If the Pi is ever given a way to wake that host for its schedule, lateness becomes
# repairable from here and belongs back in this list.
RUN_FAULT = re.compile(
    r"\bnever (?:started|ran|fired)\b"
    r"|\bdid ?n[o']?t (?:start|run|fire)\b"
    r"|\bno (?:\w+ ){0,3}run\b"
    r"|\bstill running\b"
    r"|\bstart_failed\b"
    r"|\bnot enabled\b"
    r"|\bsuspend"
    r"|\bunlisted\b"
    r"|\bwatchdog\b"
    r"|\b(?:could ?n[o']?t|can ?not) be read\b|\bnot be read\b"
    r"|\bdid not reach the Pi\b"
    r"|\bnot (?:synced|copied|filed)\b"
    r"|\b(?:usage|spend) limit\b",
    re.I)


# A claude.ai task bound to a computer is suspended `device_absent` when that computer, or the
# Claude app on it, is not there when it fires, and claude.ai may switch it off after enough misses.
# The words match `suspend` and `never ran` above, but nothing here can put either right: the
# computer it is bound to is the Work Desktop, which is not on the tailnet, this host's token gets
# 401 from the trigger API, and a device-bound task can only be turned back on or rebound from a
# session the owner is at. On 2026-12-22 an hourly task's 8 to 11 AM passes went that way and
# sent a repair turn that could only hand the words back; on 2026-12-07 Morning Reports did the same.
DEVICE_ABSENT = re.compile(r"\bdevice_absent\b", re.I)

# The same reasoning covers every claude.ai task, bound or not, once a note stops naming why: its
# runs fire, fail and are switched on or off at claude.ai, which answers this host 401, so a pass
# that `failed or never ran` or a task left `suspended` is the owner's to clear there. Only the
# faults whose cause sits on this host still send a repair turn for one. On 2026-12-23 SRM Email
# Manager's note dropped the `device_absent` it carried the day before and kept `never ran`, and
# that alone sent a repair turn.
PI_FAULT = re.compile(
    r"\bwatchdog\b"
    r"|\b(?:could ?n[o']?t|can ?not) be read\b|\bnot be read\b"
    r"|\bdid not reach the Pi\b"
    r"|\bnot (?:synced|copied|filed)\b"
    r"|\b(?:usage|spend) limit\b",
    re.I)
CLAUDE_AI = re.compile(r"\bclaude\.ai\b", re.I)

# A deadline the run missed but then ran to: `no Morning Reports run started by 7:45 AM on Wed Dec
# 23, it started 7:49 AM and finished 8:25 AM`. That is lateness, which the list above leaves out on
# purpose, worded so `no ... run` matches it. The clause is taken out before the list is read, so
# any other fault in the same note still keeps its repair turn.
RAN_LATE = re.compile(
    r"\bno (?:\w+ ){0,3}run (?:started|ran|fired) by\b[^;]*?\b(?:it|the run) (?:started|ran|fired)\b"
    r"[^;,]*",
    re.I)


def owners_call(row, entry=None):
    """True when a note is the routine's own word about the work it did, a run that went late, or a
    claude.ai task that did not run, none of which a repair turn here can act on. A `fail` note is
    the watcher calling the routine broken, so it is never one."""
    reason = RAN_LATE.sub("", row.get("reason") or "")
    if row["outcome"] != "attention":
        return False
    if DEVICE_ABSENT.search(reason):
        return True
    if entry and CLAUDE_AI.search(entry.get("what") or ""):
        return not PI_FAULT.search(reason)
    return not RUN_FAULT.search(reason)


# The two clauses a watcher writes for an unwatched task; any other reason is never answered by
# offbox.json.
UNLISTED = re.compile(r"^unlisted tasks?:\s*([^,;]+)", re.I)
ADD_IT = re.compile(r"^add (?:it|them|those) to offbox\.json\.?$", re.I)


def drop_master(host):
    """Close the shared connection to a host, so the next try opens a fresh one."""
    try:
        subprocess.run(SSH + ["-O", "exit", host], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        pass


def carried(host, command, feed=None):
    """(result, "") once ssh carried the command to the host and the host answered it, or
    (None, why) when the connection itself never got it there. ssh's own 255 with nothing from the
    command is the connection failing rather than an answer about the job, so it is tried once more
    over a fresh connection: a stalled banner on one connection says nothing about the job."""
    why = "the connection timed out"
    for _ in (1, 2):
        try:
            done = subprocess.run(SSH + [host, command], input=feed, capture_output=True,
                                  text=True, timeout=TRY_SECONDS)
        except subprocess.TimeoutExpired:
            why = "the connection timed out"
        else:
            if done.returncode != 255 or done.stdout.strip():
                return done, ""
            why = said(done)
        drop_master(host)
    return None, why


def answers(host, cache):
    """True when the host takes an ssh connection. Asked once per host."""
    if host not in cache:
        done, _ = carried(host, "echo up")
        cache[host] = done is not None and done.stdout.strip().endswith("up")
    return cache[host]


def load_state():
    """{"hosts": {host: epoch}, "listed": {id: epoch}} from SEEN, whatever shape it is in."""
    try:
        with open(SEEN) as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    # Before the first-word clock, the file was host -> epoch at the top level.
    if "hosts" not in state and "listed" not in state and "unmade" not in state:
        state = {"hosts": {k: v for k, v in state.items() if isinstance(v, (int, float))}}
    for key in ("hosts", "listed", "unmade"):
        if not isinstance(state.get(key), dict):
            state[key] = {}
    return state


def save_state(state):
    with open(SEEN + ".tmp", "w") as handle:
        json.dump(state, handle)
    os.replace(SEEN + ".tmp", SEEN)


def off_at_its_end(host):
    """True when the tailnet itself says this host is not on it while this machine's own link is
    working, so the host is off or asleep at its end and nothing here can wake it. A Mac asleep with
    its lid shut takes no ssh, holds no address on the home network, and refuses a wake over the
    network outright, so a repair turn sent after its silence can only hand the words back - which is
    what the 30-hour silence from 2026-12-20 05:40 UTC cost on 21 December.
    The link is counted as working only when tailscaled is Running and some other machine on the
    tailnet is online, because tailscaled keeps answering from its last netmap after this machine
    loses the network: without that clause a fault on this end would read as the far end sleeping.
    False whenever that cannot be shown, and false for a host the tailnet calls online, which is a
    machine that is awake and refusing this one - a fault with a cause here and worth a turn."""
    try:
        done = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True,
                              timeout=TRY_SECONDS)
        state = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    peers = list((state.get("Peer") or {}).values())
    if state.get("BackendState") != "Running" or not any(peer.get("Online") for peer in peers):
        return False
    short = host.split(".")[0].lower()
    for peer in peers:
        names = [peer.get("HostName") or "", (peer.get("DNSName") or "").split(".")[0]]
        if short in [name.lower() for name in names if name]:
            return peer.get("Online") is False
    # A host the tailnet has never heard of is not explained by sleep.
    return False


def silent(up, now, state):
    """(problems, calls) for each host in SILENT_HOURS that has not answered within its limit: the
    owner's call when the tailnet says it is off at its own end, and this machine's problem
    otherwise."""
    # Only a host in SILENT_HOURS is asked about, so only those keep a line.
    seen = state["hosts"] = {host: at for host, at in state["hosts"].items() if host in SILENT_HOURS}
    problems, calls = [], []
    for host, limit in sorted(SILENT_HOURS.items()):
        if answers(host, up):
            seen[host] = now
            continue
        # A host with no record yet starts its clock now.
        quiet = (now - seen.setdefault(host, now)) / 3600
        if quiet > limit:
            if off_at_its_end(host):
                calls.append("%s has not answered for %d hours; it is off or asleep at its own end,"
                             " and nothing here can wake it" % (host, quiet))
            else:
                problems.append("%s has not answered for %d hours" % (host, quiet))
    return problems, calls


def said(done):
    """One readable line of what a failed probe saw: whitespace collapsed and repeated lines dropped
    (schtasks prints a task once per trigger), so the state stays visible."""
    raw = done.stdout.strip() or done.stderr.strip()
    if not raw:
        return "no output"
    seen, rows = set(), []
    for line in raw.splitlines():
        line = " ".join(line.split())
        if line and line not in seen:
            seen.add(line)
            rows.append(line)
    return " | ".join(rows)[:200]


def answered(reason, entries):
    """The tasks an "unlisted task" complaint named, when offbox.json lists every one of them now.
    Only the stale repeat stops; fresh_hours and the "wrote no word for it" rule still apply."""
    named = []
    for clause in (reason or "").split(";"):
        clause = " ".join(clause.split())
        if not clause or ADD_IT.match(clause):
            continue
        found = UNLISTED.match(clause)
        # A reason that says anything besides this one complaint is still a problem, whole.
        if not found:
            return []
        name = " ".join(found.group(1).split()).strip(" .")
        # A name still missing from the file is still a problem.
        if not name or not any(name.lower() in entry["what"].lower() for entry in entries):
            return []
        named.append(name)
    return named


def probe(entry):
    """(verdict, detail) for one probe: "ok", "no" when the host answered and the check did not
    match, or "unreachable" when ssh never carried the command there and so nothing is known."""
    done, why = carried(entry["host"], entry["command"])
    if done is None:
        return "unreachable", "could not be checked (%s)" % why
    if re.search(entry["expect"], done.stdout):
        return "ok", ""
    return "no", "not running (%s)" % said(done)


def app_tasks(entry):
    """(verdict, detail) for the Claude app's scheduled tasks on a host: "ok" when every task the
    entry names is registered and enabled under the account the app is signed in to and on the
    schedule the entry's `crons` gives it, "no" naming the ones that are not, or "unreachable" when
    nothing came back. This is the door the 30-hour silence came through: a task registered under an
    account the app has left is quietly never run, and until this check the only sign of it was its
    notes going missing a day later."""
    done, why = carried(entry["host"], "python3 -I -", feed=APP_TASK_READER)
    if done is None:
        return "unreachable", "could not be checked (%s)" % why
    try:
        state = json.loads((done.stdout.strip().splitlines() or [""])[-1])
    except ValueError:
        return "unreachable", "could not be checked (no task list came back: %s)" % said(done)
    if state.get("error"):
        return "no", state["error"]
    # The app rewrites its task file whenever a task changes, and a read that lands mid-write gets
    # half a file. Skipping it silently read as no tasks at all: on 2026-12-22 the 4:35 PM pass
    # caught the file at the second it was rewritten and reported all four tasks unregistered, while
    # the same read a minute later found every one registered, on and on schedule. A file that will
    # not parse after the reader's retries proves nothing about what is in it, so it is counted like
    # a connection that did not carry, and a file that stays unreadable for UNMADE_RUNS runs is
    # still reported.
    if state.get("unreadable"):
        return "unreachable", ("could not be checked (the task list would not parse: %s)"
                               % ", ".join(state["unreadable"]))
    live = (state.get("account") or "", state.get("org") or "")
    if not live[0] or not live[1]:
        return "no", "the app names no signed-in account"
    missing = [want for want in entry["tasks"]
               if not any(task["enabled"] and (task["account"], task["org"]) == live
                          for task in state["tasks"] if task["id"] == want)]
    if missing:
        return "no", ("not registered and on under the signed-in account %s: %s"
                      % (live[0][:8], ", ".join(missing)))
    # A task set to run at the wrong time is as quiet as one that is not registered at all, and the
    # entry's `crons` is what it is meant to be set to. On 2026-12-17 Schedule Screenshots was
    # registered, enabled and set to fire once, at 4:45 PM. That run was cut short by a network
    # error, nothing was scheduled to pick it up, and a workday's schedules reached the plants only
    # because the task was run by hand at 6:45 PM. The 5:45 and 6:45 passes were added that evening
    # and live in the app's own store, which no repo holds: the account the app left on 2026-12-10
    # still carries a copy of the task on the old 4:45-only line, so restoring it, or an edit, takes
    # the retries away again with nothing to show for it until another workday ends with no
    # schedules out. Holding the line here catches that within the hour instead.
    wrong = []
    for want, cron in sorted((entry.get("crons") or {}).items()):
        on = [task["cron"] for task in state["tasks"]
              if task["id"] == want and (task["account"], task["org"]) == live]
        if on and on[0] != cron:
            wrong.append("%s is on %s, not %s" % (want, on[0] or "no schedule", cron))
    if wrong:
        return "no", "registered on the wrong schedule: " + "; ".join(wrong)
    return "ok", ""


def own_rules(entry):
    """What to tell the owner when a routine whose instructions live in a doc carries rules of its own in
    its task prompt, and "" otherwise. An entry's `pointer` is the most characters such a prompt may
    hold: enough to name the doc and say follow it, too few to restate it. A second set of rules goes
    stale while the doc moves on, and a run that meets both obeys the stricter one: from 2026-12-17 to
    2026-12-21 Morning Reports built every report and emailed none, because its prompt still left out
    the email after the doc had added it. The length is a stand-in for that conflict, and it is
    read from the copy Routine Watch files each day, so it holds before any step is skipped. Only the
    owner can change a prompt bound to a computer, so this is always their call."""
    limit = entry.get("pointer")
    if not limit:
        return ""
    try:
        with open(os.path.join(HERE, "prompts", entry["id"] + ".json")) as handle:
            held = len(json.load(handle).get("prompt") or "")
    except (OSError, ValueError, AttributeError):
        return "%s: its task prompt could not be read, so nothing checks it against its doc" % entry["id"]
    if held <= limit:
        return ""
    return ("%s: Needs you: its task prompt holds more than %d characters of its own rules, which can overrule its"
            " instructions doc and make a run skip a step. Replace the prompt with one that only points"
            " to the doc, in the Claude app on the computer it runs on" % (entry["id"], limit))


def watcher_late(entry, by_id, newest, now):
    """The name of the watcher that writes this entry's notes, when that watcher is itself overdue,
    and "" otherwise. A watcher's notes cannot be fresher than the watcher, so once it is overdue the
    silence of every entry it writes is the same one fault: its own line says it, and the entries it
    writes wait rather than each reporting it. One dead watcher reported six ways is six repair turns
    on one cause, which is what the 2026-12-10 account change cost."""
    name = entry.get("noted_by")
    watcher = by_id.get(name)
    if watcher is None:
        return ""
    row = newest.get(name)
    if row is None or (now - row["start"]) / 3600 > watcher["fresh_hours"]:
        return name
    return ""


def host_quiet(entry, up):
    """True when the entry's host is not answering, so an overdue note is that computer being asleep
    rather than the routine being broken. A noted routine is a scheduled task on another machine: the
    app there fires it, and a machine that is off or asleep fires nothing. Nothing on this host can
    start it, re-run it or move its schedule, so the silence is the owner's call and not a repair.
    The host's own silence is still reported on its own clock, in SILENT_HOURS, so a machine that
    never comes back is reported once, as itself, rather than once for every routine it was meant to
    run - the same reason watcher_late holds a watcher's entries, one level up. That line is the
    owner's call too whenever off_at_its_end can show the far machine is the one that is off.
    On 2026-12-19 the Mac stopped answering just before midnight, Routine Recap's four passes between
    00:15 and 03:15 never fired, and 30 hours after its last word that silence was read as a fault
    here and sent a repair turn which could check nothing: the live checks on that same host were
    skipped in the same run, for the same reason, and the turn could only hand the words back."""
    return not answers(entry["host"], up)


def main():
    dry = "--dry-run" in sys.argv
    import routine_ledger
    with open(os.path.join(HERE, "offbox.json")) as handle:
        entries = json.load(handle)
    now = time.time()
    newest = {}
    for row in routine_ledger.read(now - 9 * 86400):
        newest[row["id"]] = row
    state = load_state()
    # The first-word clock keeps one line per noted routine and no more: an id dropped from
    # offbox.json leaves the file with it.
    noted = {entry["id"] for entry in entries if entry["how"] == "note"}
    state["listed"] = {id: at for id, at in state["listed"].items() if id in noted}
    by_id = {entry["id"]: entry for entry in entries}
    probed = {entry["id"] for entry in entries if entry["how"] in LIVE_WAYS}
    state["unmade"] = {id: n for id, n in state["unmade"].items() if id in probed}
    up, problems, calls, waiting, skipped = {}, [], [], [], {}
    for entry in entries:
        host = entry["host"]
        if entry["how"] in LIVE_WAYS:
            # Only a live check needs the host. An asleep host leaves the last answer standing, so sleep
            # never lets a clean `ok` close a ticket.
            if not answers(host, up):
                # Its probes wait until it is back, since a sleeping host proves nothing fixed.
                skipped[host] = skipped.get(host, 0) + 1
                row = newest.get(entry["id"])
                if row is not None and row["outcome"] != "ok":
                    problems.append("%s: %s" % (entry["id"], row.get("reason") or row["outcome"]))
                continue
            verdict, detail = probe(entry) if entry["how"] == "probe" else app_tasks(entry)
            # A connection that never carried the command proves nothing about the job, so it writes
            # no ledger row: the last real word stands and this run's complaint is not repeated next
            # hour as though the job itself had failed.
            if verdict == "unreachable":
                runs = state["unmade"][entry["id"]] = state["unmade"].get(entry["id"], 0) + 1
                if runs >= UNMADE_RUNS:
                    problems.append("%s: %s on the last %d runs" % (entry["id"], detail, runs))
                else:
                    waiting.append("%s: %s; trying again next run" % (entry["id"], detail))
                continue
            state["unmade"].pop(entry["id"], None)
            if not dry:
                routine_ledger.append(entry["id"], "ok" if verdict == "ok" else "attention", 0, 0.0,
                                      detail)
            if verdict != "ok":
                problems.append("%s: %s" % (entry["id"], detail))
            continue
        # A note entry reads the Pi's own ledger, so it is checked whether or not the host is awake.
        row = newest.get(entry["id"])
        # The note's watcher runs on its own clock: silence counts from the first time this host
        # could have seen a note, by the same fresh_hours.
        listed = state["listed"].setdefault(entry["id"], now)
        if row is None:
            quiet = (now - listed) / 3600
            # Ends early once the noted_by watcher has reported without this id: the ids likely
            # differ.
            watcher = newest.get(entry.get("noted_by") or "")
            if watcher and watcher["start"] > listed:
                problems.append("%s: %s has reported since it was listed and wrote no word for it"
                                % (entry["id"], entry["noted_by"]))
            # A routine just added to offbox.json has had no chance to be noted yet.
            elif quiet <= entry["fresh_hours"]:
                waiting.append("%s: listed %.1f hours ago, waiting for its first word (up to %d)"
                               % (entry["id"], quiet, entry["fresh_hours"]))
            elif watcher_late(entry, by_id, newest, now):
                waiting.append("%s: no word in the %d hours since it was listed, and %s, which"
                               " writes its notes, is overdue too; waiting on that"
                               % (entry["id"], quiet, entry["noted_by"]))
            elif host_quiet(entry, up):
                calls.append("%s: no word since it was listed %d hours ago, and %s is not answering;"
                             " a task there only runs while that computer is awake"
                             % (entry["id"], quiet, host))
            else:
                problems.append("%s: no word in the ledger in the %d hours since it was listed"
                                % (entry["id"], quiet))
            continue
        age = (now - row["start"]) / 3600
        if age > entry["fresh_hours"]:
            if watcher_late(entry, by_id, newest, now):
                waiting.append("%s: no word in %d hours, and %s, which writes its notes, is overdue"
                               " too; waiting on that" % (entry["id"], age, entry["noted_by"]))
            elif host_quiet(entry, up):
                calls.append("%s: no word in %d hours, and %s is not answering; a task there only"
                             " runs while that computer is awake" % (entry["id"], age, host))
            else:
                problems.append("%s: no word in %d hours" % (entry["id"], age))
        elif row["outcome"] != "ok":
            reason = row.get("reason") or row["outcome"]
            named = answered(reason, entries)
            # A watcher's word stands until it speaks again, so a complaint offbox.json now answers
            # waits for its next word rather than being relayed every hour for the rest of the day.
            if named:
                waiting.append("%s: said %s unlisted %.1f hours ago, and offbox.json lists %s now;"
                               " waiting for its next word"
                               % (entry["id"], ", ".join(named), age,
                                  "them" if len(named) > 1 else "it"))
            elif owners_call(row, entry):
                calls.append("%s: %s" % (entry["id"], reason))
            else:
                problems.append("%s: %s" % (entry["id"], reason))
    # Asked first, so the 600 characters of the status line never cut it off.
    calls = [said_so for said_so in map(own_rules, entries) if said_so] + calls
    quiet_problems, quiet_calls = silent(up, now, state)
    problems += quiet_problems
    calls += quiet_calls
    if not dry:
        save_state(state)
    for line in waiting:
        print(line)
    for host in sorted(skipped):
        print("%s does not answer; its %d live check(s) were not made, and what each last said stands"
              % (host, skipped[host]))
    print("%d listed, %d problem(s)%s"
          % (len(entries), len(problems),
             ", %d left for the owner" % len(calls) if calls else ""))
    # A repair turn reads the whole status line, so a call rides along with a problem rather than
    # waiting for its own run: one turn then sees everything the hour found.
    if problems:
        print("ROUTINE-STATUS: attention " + "; ".join(problems + calls)[:600])
    elif calls:
        print("ROUTINE-STATUS: decision " + "; ".join(calls)[:600])
    else:
        print("ROUTINE-STATUS: ok")


if __name__ == "__main__":
    main()
