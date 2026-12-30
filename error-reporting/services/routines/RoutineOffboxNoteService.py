"""Judges what a noted routine's word, or its silence, asks for: a repair turn here, the owner, or
more time."""
import re

from RoutineOffboxHostService import answers

# Faults a repair turn here can put right, in the words Routine Watch's task prompt writes
# (~/.claude/scheduled-tasks/routine-watch/SKILL.md on the Mac). A run that broke off, ran late or left work
# undone is left out: nothing here can start or hurry a run on another machine.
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


# The computer the task is bound to was away when it fired. The words also match RUN_FAULT, but claude.ai answers
# this host 401 and only the owner can turn such a task back on, so no repair turn is sent.
DEVICE_ABSENT = re.compile(r"\bdevice_absent\b", re.I)

# claude.ai fires and switches its own tasks and answers this host 401, so a note about one sends a repair turn
# only for these faults, whose cause sits on this host.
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

# SRM Extension Sync holding files back on purpose: `10 files changed on both sides, so they were left alone
# and not synced`. Only the owner can say which side is right, and the files are on the work computer. The
# words are taken out before the lists above are read, so any other fault in the same note keeps its repair turn.
HELD_CLASH = re.compile(r"\bchanged on both sides\b[^;.]*?\bleft (?:them )?alone\b[^;.]*?\bnot synced\b", re.I)


def owners_call(row, entry=None):
    """True when a note is the routine's own word about the work it did, a run that went late, files held
    back because both sides changed, or a claude.ai task that did not run, none of which a repair turn
    here can act on. A `fail` note is the watcher calling the routine broken, so it is never one."""
    reason = HELD_CLASH.sub("", RAN_LATE.sub("", row.get("reason") or ""))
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
    on one cause."""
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
    owner's call too whenever off_at_its_end can show the far machine is the one that is off."""
    return not answers(entry["host"], up)
