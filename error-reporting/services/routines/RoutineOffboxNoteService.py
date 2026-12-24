"""Judges what a noted routine's word, or its silence, asks for: a repair turn here, the owner, or
more time."""
import re

from RoutineOffboxHostService import answers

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
