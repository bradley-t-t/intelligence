#!/usr/bin/env python3
"""Checks the routines in offbox.json, which run off this host where the watchdog can't see them.
A host in SILENT_HOURS that stays quiet longer than that is reported. A problem with the run itself
ends the run on `attention`, which starts a repair turn; a noted routine's own word about its work,
a noted routine whose host is not answering, and a host the tailnet says is off at its own end, end
it on `decision`, which is ticketed without one. So does a task prompt that carries rules
of its own beside the doc it should only point to."""
import json
import os
import re
import sys
import time

from RoutineOffboxCheckService import app_tasks, probe, switched_off
from RoutineOffboxHostService import answers, silent
from RoutineOffboxNoteService import answered, host_quiet, owners_call, watcher_late

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.expanduser("~/bin"))
# When each host last answered and when each noted routine was first listed.
SEEN = os.path.join(HERE, "seen.json")
# A check the connection could not carry is reported once it has failed this many runs in a row. The
# Mac answers over a userspace tailnet, where one connection in a run stalls now and then; a stall
# that outlasts three runs is the link, not a blip.
UNMADE_RUNS = 3
# Routine Watch files each tab copy every day; one read longer ago than this, or one that is a cut copy,
# leaves the chart review and the result reading judging a routine by instructions it no longer follows.
TAB_DAYS = 2
# The mark routine-prompt.py once left on a tab it cut, which it now refuses to file.
CUT_MARK = re.compile(r"\[cut by [\w.-]+ at \d+ characters\]")
# The ways that need the host awake, because each one asks it something now. A "note" reads this
# machine's own ledger instead and is checked whether the host is up or not.
LIVE_WAYS = ("probe", "account")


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


def own_rules(entry):
    """What to tell the owner when a routine whose instructions live in a doc carries rules of its own in
    its task prompt, and "" otherwise. An entry's `pointer` is the most characters such a prompt may
    hold: enough to name the doc and say follow it, too few to restate it. A second set of rules goes
    stale while the doc moves on, and a run that meets both obeys the stricter one and
    skips the step. The length is a stand-in for that conflict, and it is read from the copy Routine
    Watch files each day, so it holds before any step is skipped. Only the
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


def stale_tabs(now, grace_hours):
    """(problems, waiting): one line for each filed tab copy that is cut or was read more than TAB_DAYS
    ago. Only Routine Watch's next pass can file the tab again, so a copy filed less than grace_hours
    ago, before that pass was due, waits for it; once it was due and the copy still stands, the line is
    a problem. A late Routine Watch is reported on its own line, the way watcher_late holds its notes."""
    found = {}
    folder = os.path.join(HERE, "prompts")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name)) as handle:
                filed = json.load(handle)
            tabs = filed.get("tabs") or []
        except (OSError, ValueError, AttributeError):
            continue
        try:
            filed_at = time.mktime(time.strptime(filed["filed_at"][:16], "%Y-%m-%dT%H:%M")) - time.timezone
        except (KeyError, TypeError, ValueError):
            filed_at = 0
        due = now - filed_at >= grace_hours * 3600
        for tab in tabs:
            try:
                read = time.mktime(time.strptime(tab["read_at"][:16], "%Y-%m-%dT%H:%M")) - time.timezone
            except (KeyError, TypeError, ValueError):
                read = 0
            why = [w for w, bad in (("a cut copy", CUT_MARK.search(tab.get("text") or "")),
                                    ("read %s" % tab.get("read_at"), now - read > TAB_DAYS * 86400)) if bad]
            if why:
                held = found.setdefault(tab.get("name"), [set(), False])
                held[0].update(why)
                held[1] = held[1] or due
    lines = {True: [], False: []}
    for tab, (why, due) in sorted(found.items()):
        lines[due].append("Routine Watch's copy of the %s tab is %s; its next pass should read the tab in full"
                          " and file it%s" % (tab, " and ".join(sorted(why)), "" if due else "; that pass is not due yet"))
    return lines[True], lines[False]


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
                    said_last = "%s: %s" % (entry["id"], row.get("reason") or row["outcome"])
                    (calls if switched_off(row.get("reason")) else problems).append(said_last)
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
            if verdict == "off":
                calls.append("%s: %s" % (entry["id"], detail))
            elif verdict != "ok":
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
    tab_problems, tab_waiting = stale_tabs(now, by_id.get("mac-routine-watch", {}).get("fresh_hours", 30))
    problems += quiet_problems + tab_problems
    waiting += tab_waiting
    calls += quiet_calls
    if not dry:
        save_state(state)
    for line in waiting:
        print(line)
    for host in sorted(skipped):
        print("%s does not answer; its %d live check(s) were not made, and what each last said stands"
              % (host, skipped[host]))
    # The status line holds 600 characters, so each complaint is also printed whole: the ticket carries this log.
    for line in problems + calls:
        print("- " + line)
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
