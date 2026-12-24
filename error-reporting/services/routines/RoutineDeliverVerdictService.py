"""Reads what a run was from its exit status, its log and, for a refused turn, its transcript."""
import json
import re
import time
from pathlib import Path

from RoutineDeliverProseUtility import FENCE, named

# Over the usage limit, `claude -p` prints only a zero-width space and exits 1; the reason is only
# in its session transcript, so a blank turn's transcript is read for it.
BLANK = re.compile(r"\A[\s\u200b\u200c\u200d\ufeff]*\Z")
# Every wording the account's own limits are refused in. The monthly spend limit was missing on
# 2026-12-10 and five routines read one limit as five broken routines, each with its own repair turn
# hitting the same wall; a limit is one cause whatever period it is counted over.
LIMIT_MESSAGE = re.compile(
    r"(hit your ((weekly|monthly|daily|session)\s+)?((usage|spend)\s+)?limit"
    r"|(usage|spend) limit reached|out of (usage|spend) limit)", re.I)
# How much of a turn's own output is read for that message. A limit that lands part-way through a
# turn is the last thing printed, while a routine that merely writes about limits - the error
# monitor quoting a ticket - writes it anywhere, and reading only the end keeps the two apart.
LIMIT_TAIL = 1500
TRANSCRIPTS = Path.home() / ".claude" / "projects"
# How far either side of the log the transcript may sit and still be that
# turn's. A refused turn writes both inside a couple of seconds.
BLOCKED_WINDOW = 300

# `decision`: the routine's work is done and only the owner can act. Mailed and ticketed like
# attention but starts no repair agent; anything a repair could act on is attention.
STATUS_LINE = re.compile(r"^ROUTINE-STATUS:\s*(ok|attention|decision)\b", re.I | re.M)
REPAIR_LINE = re.compile(r"^REPAIR-STATUS:\s*(fixed|not-fixed)\b", re.I | re.M)
REPAIR_HEADS = re.compile(
    r"^(HEADLINE|WHAT IS WRONG|WHAT TO DO|WHAT WAS DONE|DETAILS|REPAIR-STATUS):",
    re.I | re.M)


def continued(text, start):
    """A status line and the lines its sentence wrapped onto, joined into one, up to the blank
    line that ends it: agents wrap at about eighty columns."""
    out = []
    for line in text[start:].splitlines():
        line = line.strip()
        if not line or FENCE.match(line) or REPAIR_HEADS.match(line):
            break
        out.append(line)
    return " ".join(out)


def blocked(when):
    """What `claude -p` refused with, for a turn that printed nothing: the last API error in the
    newest transcript near the run. Empty when none is found, so the exit status speaks."""
    # Every transcript written around this run, newest first, and not only the newest of all: a
    # dozen routines write transcripts here at once, so the newest is usually somebody else's and
    # reading only it reported no refusal while the refusal sat in the next file down.
    try:
        near = [path for path in TRANSCRIPTS.glob("*/*.jsonl")
                if abs(path.stat().st_mtime - when) <= BLOCKED_WINDOW]
        near.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    except (OSError, ValueError):
        return ""
    for path in near:
        try:
            lines = path.read_text(errors="ignore").splitlines()[-40:]
        except (OSError, ValueError):
            continue
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not entry.get("isApiErrorMessage"):
                continue
            content = (entry.get("message") or {}).get("content") or []
            said = " ".join(part.get("text", "") for part in content
                            if isinstance(part, dict))
            said = " ".join(said.split())
            if said:
                return said
    return ""


def verdict(routine, status, text, when=None):
    """What this run was, and the one line that says so. A bad exit is attention whatever the turn
    printed, so the exit is checked first."""
    who = named(routine)
    if status == 124:
        # timeout(1)'s own status. Naming it beats "exit 124" in a subject line.
        return "attention", "%s ran out of time and was stopped" % who
    if status != 0:
        # What `claude -p` refused with, where it refused before the turn began. Read for every bad
        # exit and not only a blank one: the limit can land part-way through a turn that has already
        # printed, and then the exit alone reads as a routine that crashed.
        said = blocked(when if when is not None else time.time())
        # A run the limit stopped is held by one cause outside the routine, so it is named for that
        # cause and gets no repair turn: every repair turn would meet the same wall, as nine of them
        # did on 2026-12-10. `over_limit` downstream reads this line.
        limit = LIMIT_MESSAGE.search(said or "") or LIMIT_MESSAGE.search(text[-LIMIT_TAIL:])
        if limit:
            return "attention", ("Claude's usage limit is used up, so nothing can run: %s"
                                 % " ".join((said or limit.group(0)).split()))
        if not BLANK.match(text):
            return "attention", "%s crashed before it finished" % who
        # Nothing on stdout at all. The turn never got as far as its own work,
        # so the exit status is the least of what is known about it.
        if said:
            return "attention", "%s couldn't start: %s" % (who, said)
        return "attention", "%s couldn't start" % who

    found = list(STATUS_LINE.finditer(text))
    if not found:
        return "attention", "%s stopped before it finished" % who
    last = found[-1]
    said = last.group(1).lower()
    if said == "ok":
        return "ok", ""
    if said == "decision":
        return "decision", (continued(text, last.end())
                            or "%s left something that is yours to decide" % who)
    return "attention", (continued(text, last.end())
                         or "%s said a step didn't finish" % who)


def newest_run_log(state_dir, routine):
    """The routine's newest run log, or None. A repair's own log is not a run log."""
    found = [path for path in state_dir.glob("%s*.log" % routine)
             if "-repair" not in path.name]
    return max(found, key=lambda path: path.stat().st_mtime) if found else None


def printed_reason(log, routine):
    """The complaint the given run log printed itself, or "" when it printed none that can be read.
    A `.deliver.json` keeps a complaint as it stood when the sends ran out, which can be days older
    than the newest run log: on 2026-12-13 offbox-watch's aged turn was handed a Dec 11 reason over
    a Dec 13 log, and the two named different routines, two of them long past. A repair turn reads
    the reason as the failure and the log as its evidence, so the two have to be one run."""
    try:
        text = Path(log).read_text(errors="replace")
    except OSError:
        return ""
    # No status line means nothing of the run's own to prefer, so the held complaint stands.
    if not STATUS_LINE.search(text):
        return ""
    outcome, said = verdict(routine, 0, text)
    return said if outcome != "ok" else ""


def decided(log, routine):
    """True when the given run log's own status line is `decision`: the routine saying the run ends
    on something that is the owner's to decide. No repair turn is ever sent for one, on the hour it
    happens or a week later, so this is read wherever a turn would otherwise be started."""
    try:
        text = Path(log).read_text(errors="replace")
    except OSError:
        return False
    return verdict(routine, 0, text)[0] == "decision"
