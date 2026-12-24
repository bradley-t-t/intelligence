#!/usr/bin/env python3
"""Files a routine's failure as a ticket, sends one repair turn, and emails the owner only when the
machine can't fix it. Modes: <routine> <exit> <log>, --report, --clean, --sweep, --overdue, --drain."""
import datetime
import fcntl
import html
import json
import os
import re
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path


def _profile():
    """The owner's profile reader (owner_config.py): beside this file, in the checkout, or in ~/lib
    or ~/bin. Without it every setting falls back to empty: no tickets repository, no recipient."""
    import importlib.util
    here = Path(__file__).resolve().parent
    for path in (here / "owner_config.py",
                 here.parents[1] / "constants" / "profiles" / "ProfileConfig.py",
                 here.parent / "lib" / "owner_config.py",
                 Path.home() / "lib" / "owner_config.py",
                 Path.home() / "bin" / "owner_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("owner_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


def setting(key, default=None):
    """One value from the owner's profile, or the default where none is set."""
    module = _profile()
    return module.get(key, default) if module else default


# The only address this sends to: the owner's own, so a bad config edit can't mail anyone else.
RECIPIENT = setting("user.email", "")
FROM = setting("notify.mail_from", "")
RESEND = "https://api.resend.com/emails"

# Where a failure is written down. Empty when the profile names no tickets repository: then
# nothing is filed, and the repair and the email still go.
TICKETS = setting("github.tickets", "")
# Its own label, so the error routine's `auto-report` queue and this work never
# read each other. Nothing claims these; the agent is already dispatched.
TICKET_LABEL = "routine-repair"
# Put on a ticket the repair agent fixed, until the next clean run closes it.
AWAITING_LABEL = "fixed-awaiting-run"
# The most lines kept in ~/routine-logs/ticket-history.jsonl, one per close.
HISTORY_KEEP = 500
# How long gh is given. Longer than a healthy call needs by an order of
# magnitude, short enough that a GitHub outage cannot hold the repair behind it.
QUEUE_TIMEOUT = 30

# Cloudflare in front of Resend refuses urllib's default user agent with a 403 ("error code:
# 1010"); a request that names itself gets through.
USER_AGENT = "sunday-routine-deliver/1.0"

# How long the same failure stays quiet after its first send: a tight loop can't fill the inbox,
# and something still broken tomorrow says so again.
SUPPRESS_HOURS = 6

# The most times one complaint is emailed. The hold only spaces sends out, so a condition that
# lasts days would mail all day; after this, it waits for an ok run or a new complaint.
MAX_SENDS = 3

# Enough of the log to see what happened without pasting an hour of transcript.
TAIL = 4000

# Seconds: the runner stops the repair agent at REPAIR_LIMIT and reports; the sweep sends for
# any runner still silent at REPAIR_DEADLINE.
REPAIR_RUNNER = Path.home() / "bin" / "routine-repair.sh"
REPAIR_LIMIT = 3000
REPAIR_DEADLINE = 3600

# Routines no repair agent may judge: device-guard's alarms go to the owner, as an agent calling
# one fine ends the only alarm. Kept here because cron deliveries lack its unit's environment.
NO_AGENT = ("device-guard",)


def no_agent(routine):
    """True when this routine's failures go to the owner and never to a repair agent."""
    return (str(routine) in NO_AGENT
            or os.environ.get("ROUTINE_REPAIR_DISPATCH", "on") == "off")


# routine-watchdog.py's words for a run a restart cut off. Matched by words, not per routine:
# a restart cuts off whatever happened to be running.
RESTART_CUT_OFF = re.compile(r"was cut off when the machine restarted", re.I)


def restart_cut_off(reason):
    """True when the complaint is a restart taking a run down, which has no defect in it to repair.
    Why the machine restarted is the owner's to look at, and the email below says so."""
    # Nothing failed and the wrapper got no signal, so an agent can only find the plumbing working,
    # hand the words back and hold the one repair slot up to an hour while a real breakage queues.
    return bool(RESTART_CUT_OFF.search(str(reason)))


# Hours a complaint a repair handed back (not-fixed) stays the owner's: it is still emailed each
# time, but gets no new repair agent until this passes.
REPAIR_RETRY_HOURS = 168
# Hours with no failure in the ledger before a clean run closes a handed-back ticket. A day,
# because some routines raise a standing problem once a day and report ok between.
QUIET_HOURS = 24
# Hours a complaint a repair fixed gets no second repair agent, when the routine keeps reporting it.
# A fix often cannot show in the routine's own words until the thing it mended next runs, and a
# daily task's next run is up to a day out: offbox-watch said the Mac's watcher had been silent for
# 30 hours, the repair put its registration back at 01:49 on 2026-12-11, and the watcher's next pass
# was not until 12:30, so every hourly run between the two reported the same silence as a new
# complaint and started another agent on a cause already mended. Past this the fix demonstrably did
# not hold, and the complaint is new again with its own sends.
FIXED_WAIT_HOURS = 24
LOGS = Path.home() / "routine-logs"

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


def shared_hold():
    """The shared-hold module, or None where it is not installed yet. Guarded, because a routine
    that cannot read the hold still has to be able to report its own failure."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import routine_shared_hold
        return routine_shared_hold
    except Exception:
        return None


# A failure that says the Mac is off, in the wordings the routines use for it ("because the Mac does
# not answer", "trenton-mini is not answering", "trenton-mini has not answered for 30 hours"), and
# the ones with the Mac as the object ("could not be read from the Mac", "could not reach trenton-mini").
MAC_DOWN = re.compile(
    r"\b(?:the mac(?: mini)?|trenton-mini|mac)\b[^.;|]{0,40}?\b(?:does not answer|doesn't answer|did not answer|"
    r"didn't answer|is not answering|isn't answering|not answering|has not answered|hasn't answered|"
    r"is unreachable|unreachable|is off\b|is asleep|cannot be reached|can't be reached|"
    r"could not be reached|not reached)"
    r"|\b(?:could not|couldn't|cannot|can't|unable to|failed to) (?:be read from|be fetched from|"
    r"read from|reach|connect to) (?:the mac(?: mini)?|trenton-mini|mac)\b", re.I)
# The clause offbox-watch writes beside a Mac task it has not heard from.
MAC_AWAKE = re.compile(r"only runs while that computer is awake", re.I)
MAC_PROBE = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "trenton-mini", "true"]


def mac_only(reason):
    """True when every clause of the reason is the Mac not answering. A reason that also names
    something else is not folded, so a real failure beside a closed lid is still heard on its own."""
    clauses = [part.strip() for part in re.split(r"[;|]", str(reason or "")) if part.strip()]
    return bool(clauses) and all(MAC_DOWN.search(part) or MAC_AWAKE.search(part)
                                 for part in clauses)


def mac_answers():
    """Whether the Mac answers ssh from here right now. A probe that cannot run counts as an answer,
    so a broken probe never folds a failure that should be heard."""
    try:
        return subprocess.run(MAC_PROBE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=25).returncode == 0
    except subprocess.TimeoutExpired:
        return False
    except OSError:
        return True


def shared_cause(routine, reason, status, over_limit):
    """(the hold, True when this routine is the first to report the cause), or (None, False) when
    nothing shared is in play.

    A limit is recognised by its wording. Everything else is recognised by its shape: enough
    routines failing close enough together that one thing they share is down. The second needs no
    wording, which is the only way this holds for a cause nobody has met yet."""
    module = shared_hold()
    if module is None:
        return None, False
    try:
        if over_limit:
            first = module.hold("limit", routine, reason)
        elif status != 0 and module.together(routine):
            first = module.hold("together", routine, reason)
        elif mac_only(reason) and (module._read() or {}).get("cause") in (None, "mac"):
            # A Mac that is off fails each routine that needs it hours apart, too far apart for
            # the count above. The wording says it is the Mac and the probe confirms it.
            if mac_answers():
                module.drop("mac")
                return None, False
            first = module.hold("mac", routine, reason)
        else:
            return None, False
        return module.live() or {}, first
    except Exception:
        return None, False


def hold_reason(kept=None):
    """The shared cause in the owner's words, for a ticket, an email or a log line."""
    module = shared_hold()
    try:
        return module.reason(kept) if module else "a cause outside the routine"
    except Exception:
        return "a cause outside the routine"


def hold_ticket(number):
    """Keep the one ticket's number on the hold, so every routine folded onto it afterwards writes
    there instead of filing its own."""
    module = shared_hold()
    if module is None or not number:
        return
    try:
        kept = module.live()
        if kept and not kept.get("ticket"):
            kept["ticket"] = number
            module._write(kept)
    except Exception:
        pass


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


# A number inside a reason (hours, a ticket, a date) changes between runs while the complaint
# stays the same, so it is ignored when comparing.
COUNTER = re.compile(r"\d+(?:[.,:]\d+)*")


# A findings list's two wordings (how many are new, how many still stand) are one complaint: keyed
# apart, each flip closed the ticket, filed it again and started the owner's three sends over.
STANDING = re.compile(r"^\d+ (?:new|still open, none new\b[^:]*):")
# The "new" wording of the same complaint: the run found a way in that was not there before. It
# is sent even past the hold and the cap, since telling the owner the same day is the point.
FRESH = re.compile(r"^\d+ new:")


def fresh_findings(reason):
    """True when the reason reports findings this run opened, not only ones still standing."""
    return bool(FRESH.match(" ".join(str(reason or "").lower().split())))


def issue_key(reason):
    """A reason with its counters taken out: what makes two of them one issue. A routine's
    findings are one issue however many of them are new this morning."""
    text = " ".join(str(reason or "").lower().split())
    # Which wording a run uses flips as one finding appears or is cleared while the rest stay
    # unaccepted.
    return "findings new or still open" if STANDING.match(text) else COUNTER.sub("#", text)


def told_already(known, reason):
    """Whether the complaint last sent accounts for every failure this run's reason names.

    A reason that joins several failures with `;` loses and regains a clause as one of them
    clears while the rest stand, and `issue_key` keys every flip apart from the last. Each flip
    read as a new complaint and started the owner's three sends over, so disk-upkeep mailed him
    about a host that had been unreachable for a month, and dispatched a repair for it, every
    time an unrelated clause beside it came or went. Only a failure the last complaint does not
    name is new.

    Only a complaint that was already carrying several failures is read this way. A routine that
    reports one failure at a time keeps the exact key it has always had: `alike` is a word-overlap
    test, and reaching for it on every routine's single complaint would hide a genuinely different
    failure that happened to share half its words."""
    mine, theirs = complaints(reason), complaints(known)
    if len(theirs) < 2 or not mine:
        return False
    return all(any(alike(part, other) for other in theirs) for part in mine)


def record(state_path, reason):
    """The standing complaint this run repeats, or None when it is new. Only the same reason,
    counters aside, is the same complaint; a new way of failing is always sent."""
    try:
        last = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return None
    known = last.get("reason")
    if issue_key(known) != issue_key(reason):
        if not told_already(known, reason):
            return None
        # The hold keeps the wording that went out, not this run's narrower one, so what counts
        # as new stays measured against what the owner was actually told. Closing the tickets of
        # the clauses this run dropped is locked_close_gone's, off the run's own reason, and is
        # already done by the time anything here is read.
        reason = known
    # A hold written before the count was kept stands for one send.
    return {"reason": reason, "folded": int(last.get("folded", 0)),
            "at": float(last.get("at", 0)), "sent": int(last.get("sent", 1))}


# Filler words that change between rewordings of one finding. Dropping them leaves the nouns
# that say which complaint it is.
FILLER = frozenset("""
    a an and are as at be because been before but by can cannot could did do
    does every for from had has have how in into is it its of on once only or
    other over same so still than that the their them then there these this to
    under until up was were what when where whether which while who why will
    with without would yet you your about after again against all also any both
    each few more most no nor not now some such one two
""".split())


def flattened(text):
    """A reason with everything a model varies between mornings taken out."""
    words = "".join(
        c if c.isalnum() or c.isspace() else " " for c in text).lower().split()
    # Numbers and two-letter words change between mornings while the finding doesn't,
    # so they carry no weight.
    return {word for word in words
            if len(word) > 2 and not word.isdigit() and word not in FILLER}


# Two reasons are one complaint when half the shorter one's words are in the other, and at least
# four words are shared. Past repeats scored 0.54 or more; different findings stayed under 0.35.
SAME_COMPLAINT = 0.5
SAME_COMPLAINT_WORDS = 4


def alike(one, other):
    """Whether two reasons are the same complaint reworded. It compares which words they share,
    because a finding is reworded each morning and exact text would miss the repeat."""
    first, second = flattened(one), flattened(other)
    if not first or not second:
        return False
    if first == second:
        return True
    shared = first & second
    if len(shared) < SAME_COMPLAINT_WORDS:
        return False
    return len(shared) / min(len(first), len(second)) >= SAME_COMPLAINT


def complaints(reason):
    """The failures one reason carries: a wrapper like business-reports joins its steps' attention
    lines with `;`, so one reason can report two unrelated failures, each its own complaint."""
    return [part.strip() for part in re.split(r";|\n", reason or "") if part.strip()]


def covered(reason, known):
    """Whether `known` already accounts for every failure in `reason`. A failure `known` does not
    name is new even beside an old one; otherwise it stays hidden behind the old one."""
    mine, theirs = complaints(reason), complaints(known)
    if len(mine) <= 1 or not theirs:
        return alike(reason, known)
    return all(any(alike(part, other) for other in theirs) for part in mine)


def same_complaint(one, other):
    """Whether two reasons name the same failures, each one's parts accounted for by the other.
    `covered` alone reads a reason carrying a failure beside a known one as that known one."""
    # One way is right for "have I already been told about everything in this?", wrong for "is this
    # the same finding?"; asking it both ways is the second question.
    return covered(one, other) and covered(other, one)


# The most hand-backs one routine's record keeps. Age removes entries; this only caps a routine
# that hands back something new every day.
HANDED_BACK_KEEP = 20


def hand_backs(path):
    """Every complaint this routine's repairs handed back that still stands, oldest first. A file
    holding a single object is read as a list of one."""
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    entries = held if isinstance(held, list) else [held]
    now = time.time()
    return [entry for entry in entries
            if isinstance(entry, dict)
            and now - float(entry.get("at", 0)) < REPAIR_RETRY_HOURS * 3600]


def handed_back(path, reason):
    """The newest repair that gave this complaint to the owner, if it stands. Only a not-fixed
    verdict counts: a turn stopped at its limit diagnosed nothing, so it blocks no new repair."""
    for entry in reversed(hand_backs(path)):
        if covered(reason, entry.get("reason", "")):
            return entry
    return None


def fixes(path):
    """Every complaint this routine's repairs fixed inside FIXED_WAIT_HOURS, oldest first."""
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    entries = held if isinstance(held, list) else [held]
    now = time.time()
    return [entry for entry in entries
            if isinstance(entry, dict)
            and now - float(entry.get("at", 0)) < FIXED_WAIT_HOURS * 3600]


def mended(path, reason):
    """The newest repair that fixed this complaint and is still waiting for the routine's own words
    to show it, or None. While one stands the complaint reaches neither the owner nor another agent:
    the fix is already written on the ticket, which stays open until a clean run closes it."""
    for entry in reversed(fixes(path)):
        if covered(reason, entry.get("reason", "")):
            return entry
    return None


# The width the plain-text copy is wrapped to. Narrow enough that a phone and a
# terminal both hold a line without breaking it a second time.
WIDTH = 78

NUMBERS = ("zero one two three four five six seven eight nine ten eleven "
           "twelve").split()
BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
# A first word that is a name rather than a word: a domain, a path, a quoted
# command. Those keep the case they were written in.
IDENTIFIER = re.compile(r"^[`'\"]|^\S*[./_@]|^[A-Z]")
FENCE = re.compile(r"^\s*```")


def spelled(count):
    """Small numbers the way a person writes them inside a sentence."""
    return NUMBERS[count] if 0 <= count < len(NUMBERS) else str(count)


def sentence(text):
    """A quoted fragment as its own sentence: a capital and a full stop, since reasons are written
    as lowercase clauses."""
    text = " ".join(text.split())
    if not text:
        return ""
    if not IDENTIFIER.match(text):
        text = text[0].upper() + text[1:]
    return text if text[-1] in ".?!" else text + "."


def shorten(text, limit):
    """The front of a sentence, cut on a word rather than through one."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit - 3].rsplit(" ", 1)[0].rstrip(",;:.") + "..."


def paragraphs(body):
    """A block as paragraphs: hard wraps come out so a phone can wrap the text itself, blank lines
    stay, and a bulleted line keeps its break."""
    out = []
    for chunk in re.split(r"\n\s*\n", body.strip()):
        lines, current = [], []
        for line in chunk.splitlines():
            line = line.strip()
            if not line or FENCE.match(line):
                continue
            if current and BULLET.match(line):
                lines.append(" ".join(current))
                current = [line]
            else:
                current.append(line)
        if current:
            lines.append(" ".join(current))
        if lines:
            out.append(lines)
    return out


def wrap(text):
    """One paragraph at the plain-text width, never splitting a hyphenated or long word such as a
    filename."""
    return textwrap.fill(text, WIDTH, break_long_words=False,
                         break_on_hyphens=False)


def named(routine):
    """A routine's id as it reads inside a sentence: "the error monitor"."""
    words = " ".join(routine.replace("-", " ").replace("_", " ").split())
    return "the %s" % words.lower() if words else "a routine"


def title(routine):
    """A routine's id as a label: "Error monitor"."""
    words = named(routine)[4:] if named(routine).startswith("the ") else routine
    return words[:1].upper() + words[1:]


# A bracketed IP address after the thing it names. The dashboard already knows it, so on a
# phone it is noise and comes out.
BRACKETED_ADDRESS = re.compile(r"\s*\(\s*\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\s*\)")


def plain(text):
    """Prose with its code marks and bracketed addresses taken out."""
    return BRACKETED_ADDRESS.sub("", text.replace("`", ""))


def prose(body):
    """An agent's section as paragraphs, its hard wraps taken out."""
    return [" ".join(lines) for lines in paragraphs(body)]


def items(body):
    """An agent's list section as its items, numbers and bullets taken off, since the email adds
    its own."""
    return [BULLET.sub("", line) for lines in paragraphs(body) for line in lines]


# One subject for every message, so the alarms file together and a mail rule can catch them.
# What the alarm is about is the message's first line.
SUBJECT = "Error Alarm"

# The red the alarm is marked with: dark enough to read on a white page and
# light enough to read on a dark one, since the client picks the background.
ALARM_RED = "#d93025"
# Small print. A middle grey reads on either background.
QUIET = "#8a8a8a"


def alarm(headline, wrong, todo, done=(), footer=()):
    """One alarm: headline, what's wrong, the owner's steps, and what the machine did, all in plain
    English. Files, commits and logs go on the ticket."""
    return {"headline": headline, "wrong": list(wrong), "todo": list(todo),
            "done": list(done), "footer": list(footer)}


def as_text(routine, when, message):
    """The alarm for a client that shows no HTML."""
    parts = ["ERROR ALARM\n%s\n%s · %s" % (wrap(plain(message["headline"])),
                                          title(routine), when)]
    if message["wrong"]:
        parts.append("WHAT'S WRONG\n" + "\n\n".join(
            wrap(plain(para)) for para in message["wrong"]))
    if message["todo"]:
        parts.append("WHAT TO DO\n" + "\n".join(
            textwrap.fill(plain(step), WIDTH, initial_indent="%d. " % number,
                          subsequent_indent="   ", break_long_words=False,
                          break_on_hyphens=False)
            for number, step in enumerate(message["todo"], 1)))
    if message["done"]:
        parts.append("WHAT'S BEEN DONE\n" + "\n".join(
            textwrap.fill(plain(item), WIDTH, initial_indent="- ",
                          subsequent_indent="  ", break_long_words=False,
                          break_on_hyphens=False)
            for item in message["done"]))
    if message["footer"]:
        parts.append("\n".join(wrap(plain(line)) for line in message["footer"]))
    return "\n\n".join(parts) + "\n"


def as_html(routine, when, message):
    """The same alarm as HTML. It sets no background or body colour, so it reads in light and dark
    inboxes; the only colours are the alarm red and the small-print grey."""
    esc = html.escape

    def label(text, colour=QUIET, cls="label"):
        return ('<p class="%s" style="margin:0 0 8px;font-size:12px;'
                'font-weight:700;letter-spacing:.08em;text-transform:uppercase;'
                'color:%s">%s</p>' % (cls, colour, esc(text)))

    out = [
        '<!doctype html><html><head><meta charset="utf-8">',
        # Without this a phone lays the message out at desktop width and then
        # shows the reader the left seven-tenths of it.
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta name="color-scheme" content="light dark">',
        '<meta name="supported-color-schemes" content="light dark">',
        "<style>@media (prefers-color-scheme:dark){"
        ".alarm-text{color:#ff7b70!important}"
        ".alarm-edge{border-color:#ff7b70!important}}"
        "</style></head><body>",
        '<div style="max-width:600px;font-family:-apple-system,'
        "BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;"
        'font-size:15px;line-height:1.6">',
        # The headline, behind a red rule: what this alarm is about.
        '<div class="alarm-edge" style="border-left:4px solid %s;'
        'padding:2px 0 2px 16px;margin:0 0 28px">' % ALARM_RED,
        label("Error alarm", ALARM_RED, "alarm-text").replace("0 0 8px", "0 0 4px"),
        '<p style="margin:0 0 6px;font-size:22px;line-height:1.3;'
        'font-weight:700">%s</p>' % esc(plain(message["headline"])),
        '<p style="margin:0;font-size:13px;color:%s">%s &middot; %s</p>'
        % (QUIET, esc(title(routine)), esc(when)),
        "</div>",
    ]
    if message["wrong"]:
        out.append('<div style="margin:0 0 24px">')
        out.append(label("What's wrong"))
        for para in message["wrong"]:
            out.append('<p style="margin:0 0 10px">%s</p>' % esc(plain(para)))
        out.append("</div>")
    if message["todo"]:
        # The part the owner acts on, so it is the one thing outlined.
        out.append('<div class="alarm-edge" style="border:1px solid %s;'
                   'border-radius:10px;padding:16px 20px 6px;margin:0 0 24px">'
                   % ALARM_RED)
        out.append(label("What to do", ALARM_RED, "alarm-text"))
        out.append('<ol style="margin:0 0 10px;padding-left:22px">')
        for step in message["todo"]:
            out.append('<li style="margin:0 0 6px;font-weight:600">%s</li>'
                       % esc(plain(step)))
        out.append("</ol></div>")
    if message["done"]:
        out.append('<div style="margin:0 0 24px">')
        out.append(label("What's been done"))
        out.append('<ul style="margin:0;padding-left:22px">')
        for item in message["done"]:
            out.append('<li style="margin:0 0 6px">%s</li>' % esc(plain(item)))
        out.append("</ul></div>")
    for line in message["footer"]:
        out.append('<p style="margin:0 0 4px;font-size:13px;color:%s">%s</p>'
                   % (QUIET, esc(plain(line))))
    out.append("</div></body></html>")
    return "".join(out)


def send(key, routine, message):
    """Send one alarm. Every alarm has the same subject and layout, whether it is a new failure
    or a repair that could not finish."""
    when = time.strftime("%A %-d %B, %-I:%M %p", time.localtime())
    body = json.dumps({
        "from": FROM, "to": [RECIPIENT], "subject": SUBJECT,
        "text": as_text(routine, when, message),
        "html": as_html(routine, when, message),
    }).encode()

    request = urllib.request.Request(
        RESEND, data=body, method="POST",
        headers={"Authorization": "Bearer %s" % key,
                 "Content-Type": "application/json",
                 "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode()).get("id")


def key_or_die():
    if not RECIPIENT or not FROM:
        sys.exit("The profile names no user.email or notify.mail_from, so there is "
                 "nobody this may send to.")
    key = os.environ.get("RESEND_API_KEY")
    if not key:
        sys.exit("RESEND_API_KEY is not set. Pass it in with with-credential.py.")
    return key


def deliver(routine, message):
    """Send, or fail loudly. The caller decides what to say; this posts it."""
    try:
        return send(key_or_die(), routine, message)
    except urllib.error.HTTPError as err:
        # The body holds the reason: a bare status makes a Cloudflare refusal look like a
        # rejected key.
        sys.exit("not sent: HTTP %s: %s"
                 % (err.code, err.read().decode(errors="ignore")[:300]))
    except (urllib.error.URLError, OSError, ValueError) as err:
        sys.exit("not sent: %s" % err)


# A hosted queue can answer with a 502 or a 503 for a minute at a time. A read asks again rather than
# treating that minute as an answer; the pauses are short enough that no run is held behind an outage.
QUEUE_READ_TRIES = 3
QUEUE_READ_PAUSES = (2, 5)
# A 5xx, a refused connection or a timeout is the queue, not the request. A 4xx is the answer.
QUEUE_PASSING = re.compile(r"HTTP 5\d\d|timed out|timeout|connection reset|connection refused"
                        r"|temporary failure|EOF occurred|no such host|try again", re.I)


def ticket_read(*args):
    """Whether a `tickets api` call only reads, so asking again cannot file or change anything twice."""
    for flag, value in zip(args, args[1:]):
        if flag in ("--method", "-X") and value.upper() not in ("GET", "HEAD"):
            return False
    return True


def ticket_call(*args, payload=None):
    """One call to the ticket queue through `tickets`, or None if it failed. A failure is only
    printed: losing a ticket must never stop the repair. A read whose failure was the queue's own
    is asked again, because one bad minute upstream is not an answer."""
    command = ["tickets", "api", *args]
    if payload is not None:
        command += ["--input", "-"]
    tries = QUEUE_READ_TRIES if payload is None and ticket_read(*args) else 1
    for attempt in range(tries):
        passing = False
        try:
            done = subprocess.run(
                command, input=json.dumps(payload) if payload is not None else None,
                capture_output=True, text=True, timeout=QUEUE_TIMEOUT)
        except subprocess.TimeoutExpired as err:
            trouble, passing = str(err), True
        except (OSError, subprocess.SubprocessError) as err:
            trouble = str(err)
        else:
            if done.returncode == 0:
                try:
                    return json.loads(done.stdout or "null")
                except ValueError:
                    return None
            trouble = done.stderr.strip()[:300]
            passing = bool(QUEUE_PASSING.search(trouble))
        if not passing or attempt == tries - 1:
            print("tickets %s: %s" % (" ".join(args[:2]), trouble))
            return None
        print("tickets %s: %s - asking again" % (" ".join(args[:2]), trouble))
        time.sleep(QUEUE_READ_PAUSES[min(attempt, len(QUEUE_READ_PAUSES) - 1)])
    return None


def ticket_state(state_dir, routine):
    return state_dir / ("%s.ticket.json" % routine)


# Findings joined with "; " are keyed per clause, so a clause coming or going mints no new ticket.
CLAUSE = re.compile(r";\s+")


def problem_clauses(reason):
    """The problem key of each "; " clause of a reason, in the order they are said. A reason with
    no "; " in it is one clause, so this is always at least one key."""
    keys = [issue_key(part)[:200] for part in CLAUSE.split(str(reason or "")) if part.strip()]
    return keys or [issue_key(reason)[:200]]


def problem_key(reason):
    """Which standing problem a reason is, as the key its record is held under: the key of its
    first clause, so a second clause arriving or clearing leaves the record where it is."""
    # issue_key already drops the counters, so one problem keeps its key while its numbers move.
    return problem_clauses(reason)[0]


def record_at(kept):
    """When a record was last written, as a number, or 0 where it does not say."""
    try:
        return float((kept or {}).get("at") or 0)
    except (TypeError, ValueError):
        return 0.0


def stored_ticket_records(state_dir, routine):
    """Every record in `<routine>.ticket.json`, under the key it was written under."""
    try:
        found = json.loads(ticket_state(state_dir, routine).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    held = found.get("problems")
    if isinstance(held, dict):
        return {str(key): kept for key, kept in held.items()
                if isinstance(kept, dict) and kept.get("ticket")}
    # The older single-ticket shape is read as one record under its own problem's key, so a ticket
    # filed before this keeps its comments and its close.
    return {problem_key(found.get("reason")): found} if found.get("ticket") else {}


def merged_records(records):
    """`(records, duplicates)`: the records keyed by the problem each one's own reason keys to now,
    and `(stored key, older, newer)` for every pair that lands on one key. A record written under
    an older spelling of its key is read back under the key its reason gives it today, so a change
    to how reasons are keyed leaves one standing problem holding one ticket rather than two."""
    kept, stored, duplicates = {}, {}, []
    for key, held in sorted(records.items(), key=lambda pair: record_at(pair[1])):
        reason = held.get("reason")
        # A record with no reason cannot be re-keyed, so it stays where it was written.
        now = problem_key(reason) if reason else key
        standing = kept.get(now)
        kept[now], was = held, stored.get(now)
        stored[now] = key
        if standing is None:
            continue
        # Two records for one problem: the newest is the live ticket and the older one is a
        # duplicate of it, so it is closed rather than left open and tracked by nothing. The
        # older record's own stored key goes with it, which is where it belongs if it stays.
        if held.get("ticket") != standing.get("ticket"):
            duplicates.append((was, standing, held))
    return kept, duplicates


def ticket_records(state_dir, routine):
    """Every ticket the routine has open, as problem key -> record. Two standing problems at once
    each keep their own ticket, so neither is left tracked by nothing, and two records for one
    problem read as the newest of them."""
    return merged_records(stored_ticket_records(state_dir, routine))[0]


def collapse_ticket_records(state_dir, routine):
    """Close the older ticket wherever two of the routine's records key onto one standing problem,
    and write the collapsed records back. Returns the tickets closed. A close GitHub refuses
    leaves its record where it was written, so the next run tries it again."""
    records, duplicates = merged_records(stored_ticket_records(state_dir, routine))
    if not duplicates:
        return []
    try:
        lock = os.open(state_dir / ("%s.ticket.lock" % routine),
                       os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        records, duplicates = merged_records(stored_ticket_records(state_dir, routine))
        closed, left = [], dict(records)
        for key, older, newer in duplicates:
            number, live = older.get("ticket"), newer.get("ticket")
            if close_ticket(number, "Closed as a duplicate of #%s, which is this routine's open "
                                    "ticket for the same standing problem." % live):
                closed.append(number)
                remember_close(state_dir, routine, number, older)
            else:
                left[key] = older
        if closed:
            write_ticket_records(state_dir, routine, left)
        return closed
    finally:
        if lock is not None:
            os.close(lock)


def write_ticket_records(state_dir, routine, records):
    """Write `<routine>.ticket.json` by rename, so no reader sees half a file. No records left
    leaves no file, the way one closed ticket did before."""
    path = ticket_state(state_dir, routine)
    if not records:
        path.unlink(missing_ok=True)
        return
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps({"problems": records}))
    os.replace(spare, path)


def write_ticket_state(state_dir, routine, kept):
    """Put one problem's record back, leaving the routine's other problems where they are."""
    records = ticket_records(state_dir, routine)
    number = kept.get("ticket")
    key = problem_key(kept.get("reason")) if kept.get("reason") else next(
        (k for k, held in records.items() if number and held.get("ticket") == number), "")
    # The key follows the record's own reason and any other entry naming the same ticket goes, so a
    # record that gains a reason or is reworded moves rather than doubling.
    records = {k: held for k, held in records.items()
               if k != key and not (number and held.get("ticket") == number)}
    records[key] = kept
    write_ticket_records(state_dir, routine, records)


def forget_ticket(state_dir, routine, number):
    """Drop the record for one ticket, leaving the routine's other problems theirs."""
    records = ticket_records(state_dir, routine)
    left = {key: kept for key, kept in records.items() if kept.get("ticket") != number}
    if len(left) != len(records):
        write_ticket_records(state_dir, routine, left)


def remembered_ticket(state_dir, routine, reason=None):
    """The ticket this problem was last filed as, if still open. Read from the local record first,
    because GitHub's label search misses a ticket filed moments ago."""
    kept = ticket_record(state_dir, routine, reason)
    try:
        number = int(kept.get("ticket") or 0)
    except (ValueError, TypeError):
        return None
    if not number:
        return None
    issue = ticket_call("/repos/%s/issues/%s" % (TICKETS, number))
    if issue is None:
        # A failed read says nothing about the ticket, so the record stays; the label search
        # can still find it.
        return None
    if issue.get("state") == "open":
        return issue
    # Closed or gone: this problem's next failure files a fresh one. A stale number left
    # here would send every later comment to a closed ticket.
    forget_ticket(state_dir, routine, number)
    return None


def open_ticket(routine, state_dir=None, reason=None):
    """The open ticket for this problem of the routine's, if it has one. Matched on the body's
    `routine:` line, not the title, because the title names the failure and that changes."""
    if not TICKETS:
        return None
    if state_dir is not None:
        known = remembered_ticket(state_dir, routine, reason)
        if known:
            return known
    found = ticket_call("/repos/%s/issues?state=open&labels=%s&per_page=100"
               % (TICKETS, TICKET_LABEL)) or []
    for issue in found:
        if not re.search(r"^routine:\s*%s\s*$" % re.escape(routine),
                         issue.get("body") or "", re.M):
            continue
        # And on the complaint, so a second standing problem is never folded onto the first's
        # ticket: folded, a clean run closed one and the other stayed open, watched by nothing.
        if reason is None or covered(reason, kept_complaint(routine, {}, issue)):
            return issue
    return None


def folded_log(title, tail):
    """A log on a ticket, folded shut, or nothing when there is none. Four backticks, because a log
    can contain three."""
    if not tail:
        return ""
    return ("\n\n<details><summary>%s</summary>\n\n````\n%s\n````\n</details>"
            % (title, tail))


REPAIR_SAID = {
    # A repair turn has started on this one.
    "sent": "A repair agent was dispatched for this. If it fixes the cause, it posts its report "
            "here and the routine's next clean run closes this ticket. If a person has to decide "
            "something, it leaves its report here and the ticket stays open.",
    # One repair runs at a time, so this one waits for the slot and the sweep's --drain starts it.
    "queued": "A repair agent is queued for this: another repair holds the one slot, so it starts "
              "once that one ends and posts its report here. The routine's next clean run closes "
              "this ticket.",
    # The run ended on `decision`: its own work is done.
    "decision": "The routine ended on `decision`: its own work is done and what stands is yours "
                "to decide, so no repair agent was sent, and none will be. The email has gone "
                "out. This ticket stands for a day, and then the routine's first clean run closes "
                "it; for as long as the routine keeps reporting it, it stays open.",
    # A routine in NO_AGENT, whose findings are the owner's to judge and never an agent's.
    "owner": "No repair agent is sent for this routine: its findings are yours to judge, and an "
             "agent calling one of them fine would end the only alarm. Nothing is working this "
             "finding, and it stays open until you accept it or it clears.",
    # Nothing could be started this time: over the usage limit, a restart, a repair that already
    # handed this back, or no repair runner installed. The email that went out says which.
    "none": "No repair agent was sent for this. The email that went out says why nothing is "
            "fixing it, and the ticket stays open until the routine reports a clean run or you "
            "clear the cause yourself.",
}


def ticket_body(routine, reason, status, log, tail=None, repair="sent"):
    """What a new ticket says. The first line, `routine: <id>`, is the key `open_ticket` reads
    back, so nothing else in the body starts that way."""
    # Only a ticket a repair was really started for may say one was: a reader told an agent is
    # working the finding waits on a report that never comes. `repair` says which it is, and the
    # two dispatching callers are the only ones that pass "sent" or "queued".
    what = REPAIR_SAID.get(repair, REPAIR_SAID["none"])
    return ("routine: %s\n\n%s\n\nExit status: `%s`\nLog: `%s`\n\n%s%s"
            % (routine, sentence(reason), status, log, what,
               folded_log("The tail of the log", tail)))


def kept_complaint(routine, kept, standing):
    """The complaint the routine's open ticket was filed for: the record's own `reason` where it
    has one, and otherwise the ticket's own title, which is written as `<routine>: <reason>`."""
    held = " ".join(str((kept or {}).get("reason") or "").split())
    if held:
        return held
    # A missing reason must never read as "this ticket already covers every later failure": unknown
    # means nothing is covered, so the next different failure gets a ticket and repair of its own.
    title = " ".join(str((standing or {}).get("title") or "").split())
    head = "%s: " % routine
    if title.startswith(head):
        title = title[len(head):]
    if title.endswith("..."):
        title = title[:-3]
    return title.strip().rstrip(".")


def file_ticket(routine, reason, status, log, state_dir=None, tail=None,
                repair="sent"):
    """Open this routine's ticket, or add the new failure to the open one. Returns the ticket
    number, or None when there is no tickets repository or the call failed."""
    if not TICKETS:
        return None
    standing = open_ticket(routine, state_dir, reason)
    if standing:
        kept = ticket_record(state_dir, routine, reason) if state_dir is not None else {}
        mine = kept.get("ticket") == standing.get("number")
        known = kept_complaint(routine, kept if mine else {}, standing)
        if (mine and not covered(reason, known)
                and handed_to_owner(state_dir, routine, kept)):
            # A ticket a repair handed to a person stops swallowing other failures: this one gets
            # its own, and the handed-back ticket stays open for the owner.
            print("ticket #%s is waiting on you, so this failure is filed on its own"
                  % standing.get("number"))
            standing = None
    if standing:
        number = standing.get("number")
        lead = "Reported again"
        kept = ticket_record(state_dir, routine, reason) if state_dir is not None else {}
        if state_dir is not None and not kept.get("ticket"):
            # Found by the label search, so the record was gone. Writing it back lets the next
            # run find it without GitHub and lets a clean run close it.
            kept = {"ticket": number, "at": time.time(), "reason": reason}
            write_ticket_state(state_dir, routine, kept)
        if state_dir is not None and kept.get("ticket") == number and not kept.get("reason"):
            # A record from before the field existed: keep what the title says, so the next
            # different failure is read against a reason rather than against nothing.
            kept["reason"] = known
            write_ticket_state(state_dir, routine, kept)
        if kept.get("fixed_at"):
            # The repair said fixed, but the next run failed: back to plain open, and the count
            # tells the review how often a repair did not hold.
            lead = "The repair did not hold. The next run failed"
            kept.pop("fixed_at")
            kept["reopened"] = int(kept.get("reopened") or 0) + 1
            write_ticket_state(state_dir, routine, kept)
            ticket_call("--method", "DELETE", "/repos/%s/issues/%s/labels/%s"
               % (TICKETS, number, AWAITING_LABEL))
        if state_dir is not None and kept.get("ticket") == number:
            wider = merged_reason(kept.get("reason"), reason)
            if wider != kept.get("reason"):
                kept["reason"] = wider
                write_ticket_state(state_dir, routine, kept)
        note_ticket(number, "%s: %s\n\nExit status: `%s`\nLog: `%s`%s"
                            % (lead, sentence(reason), status, log,
                               folded_log("The tail of the log", tail)))
        return number
    issue = ticket_call("--method", "POST", "/repos/%s/issues" % TICKETS, payload={
        "title": "%s: %s" % (routine, shorten(sentence(reason).rstrip("."), 110)),
        "body": ticket_body(routine, reason, status, log, tail, repair),
        "labels": [TICKET_LABEL],
    })
    number = (issue or {}).get("number")
    print("filed ticket #%s" % number if number else "no ticket filed")
    if number and state_dir is not None:
        write_ticket_state(state_dir, routine,
                           {"ticket": number, "at": time.time(), "reason": reason})
        fold_older_tickets(state_dir, routine, number, reason)
    return number


# The most clauses one ticket's record carries. A ticket keeps every problem it was told about, so
# a routine that names something new each run would otherwise grow its record without end.
TICKET_CLAUSES_KEEP = 12


def same_clause(one, other):
    """Whether two "; " clauses name one problem: the same key, counters aside, or reworded."""
    return issue_key(one)[:200] == issue_key(other)[:200] or alike(one, other)


def merged_reason(held, reason):
    """A ticket's record reason with every clause of `reason` it does not already carry added,
    first clause kept first so the record stays under its key. A ticket stays open while the status
    still names any problem it was opened or commented with, so each one has to be on its record."""
    kept = [part.strip() for part in CLAUSE.split(str(held or "")) if part.strip()]
    for part in CLAUSE.split(str(reason or "")):
        part = part.strip()
        if part and not any(same_clause(part, other) for other in kept):
            kept.append(part)
    if len(kept) > TICKET_CLAUSES_KEEP:
        kept = kept[:1] + kept[1 - TICKET_CLAUSES_KEEP:]
    return "; ".join(kept)


def fold_older_tickets(state_dir, routine, number, reason):
    """When the routine files ticket `number`, end each older ticket it still has open, so a run
    that ends on attention every time keeps one ticket rather than one beside each night's. An
    older ticket a clause of `reason` still names is folded into the new one, its clauses moving
    onto the new record; one none of them names is closed as gone. Returns the new record."""
    kept = ticket_record(state_dir, routine, number=number) or {
        "ticket": number, "at": time.time(), "reason": reason}
    here = CLAUSE.split(str(reason or ""))
    for older in list(ticket_records(state_dir, routine).values()):
        other = older.get("ticket")
        held = older.get("reason")
        if not other or other == number or not held:
            continue
        if owner_call(routine, older) or handed_to_owner(state_dir, routine, older):
            # Waiting on the owner: close_gone_problems decides those, not a newer filing.
            continue
        theirs = [part for part in CLAUSE.split(held) if part.strip()]
        if any(same_clause(mine, part) for mine in here if mine.strip() for part in theirs):
            text = ("Folded into #%s, this routine's newer ticket, which carries this problem now."
                    % number)
            folded = True
        else:
            text = ("Closed: the routine no longer reports this. Its newer ticket #%s was filed for "
                    "`%s`." % (number, " ".join(str(reason).split())[:300]))
            folded = False
        if close_ticket(other, text, state_dir, routine):
            print("ticket #%s %s #%s" % (other, "folded into" if folded else "closed beside", number))
            if folded:
                kept["reason"] = merged_reason(kept.get("reason"), held)
                write_ticket_state(state_dir, routine, kept)
    return kept


def note_ticket(number, text):
    """Add what just happened to a ticket. Returns GitHub's answer, or None when nothing was
    posted."""
    if not TICKETS or not number:
        return None
    return ticket_call("--method", "POST", "/repos/%s/issues/%s/comments" % (TICKETS, number),
              payload={"body": text})


def close_ticket(number, text, state_dir=None, routine=None):
    """Post an account on a ticket and close it; True if GitHub closed it. A failed close keeps the
    record and marks `close_failed_at`, so the next clean run tries again without a second post."""
    if not TICKETS or not number:
        return False
    kept = (ticket_record(state_dir, routine, number=number)
            if state_dir is not None and routine else {})
    noted = bool(kept.get("close_noted"))
    if not noted:
        noted = note_ticket(number, text) is not None
    done = ticket_call("--method", "PATCH", "/repos/%s/issues/%s" % (TICKETS, number),
              payload={"state": "closed", "state_reason": "completed"})
    if not (isinstance(done, dict) and done.get("state") == "closed"):
        if kept and (not kept.get("close_failed_at")
                     or noted != bool(kept.get("close_noted"))):
            kept.setdefault("close_failed_at", datetime.datetime.now(
                datetime.timezone.utc).isoformat(timespec="seconds"))
            if noted:
                kept["close_noted"] = True
            write_ticket_state(state_dir, routine, kept)
        print("ticket #%s not closed: the ticket queue did not confirm it" % number)
        return False
    if state_dir is not None and routine:
        remember_close(state_dir, routine, number,
                       ticket_record(state_dir, routine, number=number))
        forget_ticket(state_dir, routine, number)
    print("closed ticket #%s" % number)
    return True


def remember_close(state_dir, routine, number, kept):
    """Add a line to ticket-history.jsonl for a closed ticket, where the nightly review reads how
    often a repair did not hold. Only the newest HISTORY_KEEP lines are kept."""
    now = datetime.datetime.now(datetime.timezone.utc)
    line = json.dumps({
        "closed_at": now.isoformat(timespec="seconds"), "routine": routine,
        "ticket": number, "reopened": int(kept.get("reopened") or 0)}) + "\n"
    path = state_dir / "ticket-history.jsonl"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
        lines = path.read_text().splitlines(keepends=True)
        if len(lines) > HISTORY_KEEP:
            spare = path.with_name(path.name + ".tmp")
            spare.write_text("".join(lines[-HISTORY_KEEP:]))
            os.replace(spare, path)
    except OSError as err:
        print("ticket history not written: %s" % err)


def ticket_record(state_dir, routine, reason=None, number=None):
    """One of the routine's records: the one naming `number`, else the one for `reason`'s problem,
    else empty. With neither given, the only record of a routine that has exactly one."""
    records = ticket_records(state_dir, routine)
    if number:
        return next((kept for kept in records.values() if kept.get("ticket") == number), {})
    if reason is not None:
        # Any clause, not only the first: joined findings come in whatever order they were found.
        for key in problem_clauses(reason):
            kept = records.get(key)
            if kept:
                return kept
        # A reason reworded between runs keeps its record, since the same complaint is read by its
        # words (`alike`) and not only by its key.
        for held in records.values():
            if covered(reason, held.get("reason") or ""):
                return held
        # A record with no stored reason is an old one and covers whatever it was filed for;
        # reading it as covering nothing would file a second ticket for a problem that has one.
        return next((held for held in records.values() if not held.get("reason")), {})
    # So a caller that knows nothing of the problem still reads it.
    return next(iter(records.values())) if len(records) == 1 else {}


def await_clean_run(number, text, state_dir, routine, reason=""):
    """Mark a repaired ticket fixed and leave it open: a repair's own verdict is not proof, so only
    the next clean run (`--clean`) closes it."""
    if not TICKETS or not number:
        return
    note_ticket(number, text)
    ticket_call("--method", "POST", "/repos/%s/issues/%s/labels" % (TICKETS, number),
       payload={"labels": [AWAITING_LABEL]})
    kept = ticket_record(state_dir, routine, number=number)
    if kept.get("ticket") != number:
        # The record names another ticket (closed by hand and refiled), so it and its counts go.
        # The reason stays: without it ticket_record reads this as an old record covering all.
        kept = {"ticket": number, "at": time.time(), "reason": reason}
    # A new fix gets its own closing account, even if an older close was refused.
    kept.pop("close_failed_at", None)
    kept.pop("close_noted", None)
    kept["fixed_at"] = datetime.datetime.now(
        datetime.timezone.utc).isoformat(timespec="seconds")
    write_ticket_state(state_dir, routine, kept)
    print("ticket #%s fixed, waiting for the next clean run" % number)


def clean(argv):
    """`--clean <routine> <log> [why]`: close the ticket after an ok run (`why` for a removed
    routine). A handed-back ticket waits until QUIET_HOURS pass with no failure."""
    if len(argv) not in (2, 3):
        sys.exit("usage: routine-deliver.py --clean <routine> <log> [why]")
    routine, log = argv[0], Path(argv[1])
    state_dir = log.parent if log.parent.name else LOGS
    # A clean run ends the queued complaint. Cron routines reach this path via routine-run.py, not
    # run()'s ok path, so the queue is cleared here too.
    if queued_path(state_dir, routine).exists():
        queued_path(state_dir, routine).unlink(missing_ok=True)
        print("quiet: dropped the queued repair for %s, since this run reported itself clean"
              % routine)
    return locked_close(routine, log, state_dir, note=argv[2] if len(argv) == 3 else None)


def close_gone_problems(routine, log, state_dir, reason):
    """Close every recorded problem the run's own status no longer names, not only on a clean run:
    a routine that always has something to say would otherwise never close anything."""
    records = ticket_records(state_dir, routine)
    if not records:
        return
    # A repair reports onto its own ticket when it ends, so nothing closes while one is running.
    if (state_dir / ("%s.repair.json" % routine)).exists():
        return
    here = set(problem_clauses(reason))
    for key, kept in list(records.items()):
        number = int(kept.get("ticket") or 0)
        held = kept.get("reason")
        if not number or not held:
            # A record from before the reason was kept cannot say what it is about, so it stays.
            continue
        # A record is only gone when no clause of the status matches it, so a reworded or
        # renumbered complaint keeps its ticket.
        if key in here or here.intersection(problem_clauses(held)) or covered(reason, held):
            continue
        stands = owner_call(routine, kept)
        if stands:
            print("quiet: ticket #%s left open: %s, so the routine no longer reporting it does "
                  "not close it" % (number, stands))
            continue
        # Another report is not the owner acting: a hand-back inside QUIET_HOURS keeps its ticket
        # until the promised day is up.
        stood = handed_to_owner(state_dir, routine, kept)
        # A problem a repair handed to the owner is the one exception: it holds its ticket for
        # QUIET_HOURS from the hand-back, as close_if_clean does, since it waits on the owner.
        if stood and not kept.get("fixed_at"):
            # The hand-back's own time, not the last failure: a routine that fails every tick
            # would otherwise push the stay back for as long as it kept failing.
            since = max(float(stood.get("at") or 0), float(kept.get("at") or 0))
            if time.time() - since < QUIET_HOURS * 3600:
                print("quiet: ticket #%s left open: a repair handed it to you, so the routine no "
                      "longer reporting it does not close it before %s"
                      % (number, time.strftime("%Y-%m-%d %H:%M UTC",
                                               time.gmtime(since + QUIET_HOURS * 3600))))
                continue
        close_ticket(number, "Closed: the routine no longer reports this. Its status at %s was "
                             "`%s` (`%s`)."
                     % (time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
                        " ".join(str(reason).split())[:300], log.name),
                     state_dir, routine)


def locked_close_gone(routine, log, state_dir, reason):
    """close_gone_problems under the routine's ticket lock, as locked_close does."""
    try:
        lock = os.open(state_dir / ("%s.ticket.lock" % routine),
                       os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        return close_gone_problems(routine, log, state_dir, reason)
    finally:
        if lock is not None:
            os.close(lock)


def locked_close(routine, log, state_dir, judged=False, note=None):
    """close_if_clean under the routine's ticket lock, so two clean runs at once close the ticket
    only once."""
    try:
        lock = os.open(state_dir / ("%s.ticket.lock" % routine),
                       os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError:
        lock = None
    try:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        return close_if_clean(routine, log, state_dir, judged, note)
    finally:
        if lock is not None:
            os.close(lock)


def last_failure(state_dir, routine):
    """When the routine last had a failing row in the run ledger, or 0. The file is read directly,
    so this still works where routine_ledger.py is not installed."""
    latest = 0.0
    try:
        with open(state_dir / "run-ledger.tsv", errors="ignore") as handle:
            for line in handle:
                parts = line.split("\t", 3)
                if (len(parts) < 3 or parts[1] != routine
                        or parts[2] not in ("fail", "attention", "missing", "died")):
                    continue
                try:
                    when = datetime.datetime.strptime(
                        parts[0], "%Y-%m-%dT%H:%M:%SZ").replace(
                            tzinfo=datetime.timezone.utc).timestamp()
                except ValueError:
                    continue
                latest = max(latest, when)
    except OSError:
        pass
    return latest


def handed_to_owner(state_dir, routine, kept):
    """The standing hand-back for this ticket, or None: one handed back after the ticket was filed,
    or one for the complaint the ticket was filed for."""
    opened = float(kept.get("at") or 0)
    for entry in reversed(hand_backs(state_dir / ("%s.tried.json" % routine))):
        if (float(entry.get("at", 0)) >= opened
                or (kept.get("reason") and alike(entry.get("reason", ""),
                                                 kept["reason"]))):
            return entry
    return None


def owner_call(routine, kept):
    """Why a ticket a routine left for the owner on `decision` stays open, or "" when it need not.
    No repair turn is ever sent for a `decision`: there is nothing in one for an agent to edit, and
    the only turn it could take is handing the same words back. So the call stands QUIET_HOURS and
    then closes on a clean run, the same as a call from a routine no agent may judge. While the
    routine is still reporting it, there is no clean run and the ticket stays open."""
    since = float((kept or {}).get("owner_call") or 0)
    if not since or kept.get("fixed_at"):
        return ""
    if time.time() - since < QUIET_HOURS * 3600:
        return "it was left for you, and it stands until %s" % time.strftime(
            "%Y-%m-%d %H:%M UTC", time.gmtime(since + QUIET_HOURS * 3600))
    return ""


def mark_owner_call(state_dir, routine, number):
    """Note on the record of ticket `number` that the routine left it for the owner on `decision`."""
    kept = ticket_record(state_dir, routine, number=number)
    if kept and not kept.get("owner_call"):
        kept["owner_call"] = time.time()
        write_ticket_state(state_dir, routine, kept)


def close_if_clean(routine, log, state_dir, judged=False, note=None):
    """Close the routine's ticket if the log proves the run was clean. `judged` means the caller
    already read the log as ok with the real exit status, a stricter test."""
    records = ticket_records(state_dir, routine)
    hold = state_dir / ("%s.deliver.json" % routine)
    mends = state_dir / ("%s.fixed.json" % routine)
    if not records and not hold.exists() and not mends.exists():
        print("quiet: no ticket waiting on a clean run")
        return 0
    if not judged:
        # The wrapper calls a run ok when it exits 0, even one that printed no
        # status line. Only a log this file would itself call ok proves the fix.
        text = log.read_text(errors="ignore") if log.exists() else ""
        kind, reason = verdict(routine, 0, text)
        if kind != "ok":
            # Said once per ticket: a routine with no status line asks this on every ok run, and
            # repeating it only fills deliver.log.
            for kept in list(records.values()):
                if kept.get("ticket") and not kept.get("unproven_noted"):
                    print("quiet: ticket #%s left open: %s, so this run does not "
                          "prove the fix" % (kept["ticket"], reason.rstrip(".")))
                    kept["unproven_noted"] = True
                    write_ticket_state(state_dir, routine, kept)
            return 0
    # This clean run is the routine's own word that the fix held, which is exactly what the fixed
    # record was waiting for, so it goes now rather than sitting out its hours.
    if mends.exists():
        mends.unlink(missing_ok=True)
        print("quiet: the clean run proves the repair's fix, so it holds nothing back now")
    # A handed-back ticket waits for QUIET_HOURS with no failure, since some routines report ok
    # between daily raises. Checked before any GitHub call, as this runs on every ok run.
    waiting = set()
    for kept in list(records.values()):
        number = int(kept.get("ticket") or 0)
        if number and not kept.get("fixed_at") and handed_to_owner(
                state_dir, routine, kept):
            quiet_since = max(last_failure(state_dir, routine),
                              float(kept.get("at") or 0))
            if time.time() - quiet_since < QUIET_HOURS * 3600:
                print("quiet: ticket #%s left open: a repair handed it to you, and "
                      "it closes on the first clean run after %s"
                      % (number, time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(
                          quiet_since + QUIET_HOURS * 3600))))
                waiting.add(number)
        stands = owner_call(routine, kept) if number else ""
        if stands and number not in waiting:
            print("quiet: ticket #%s left open: %s" % (number, stands))
            waiting.add(number)
    if records and len(waiting) == len(records):
        # Every ticket the routine has is the owner's for now, which is where a routine with one
        # standing problem stops: the send hold stays as it was until one of them can close.
        return 0
    # A clean run after a quiet day ends the send hold, so the next failure gets its own
    # MAX_SENDS. Not sooner: the hold spaces out mail for a routine that keeps failing.
    if (hold.exists() and time.time() - last_failure(state_dir, routine)
            >= QUIET_HOURS * 3600):
        hold.unlink(missing_ok=True)
        print("quiet: clean run after a quiet day, send hold cleared")
    if not records:
        return 0
    # A repair still running reports onto its ticket when it ends, so the ticket stays open
    # until the next clean run after that.
    if (state_dir / ("%s.repair.json" % routine)).exists():
        for kept in records.values():
            print("quiet: ticket #%s left open: its repair is still running" % kept["ticket"])
        return 0
    for kept in list(records.values()):
        number = int(kept.get("ticket") or 0)
        if not number or number in waiting:
            continue
        if kept.get("fixed_at"):
            # The label stays until GitHub confirms the close, so a failed close still shows as
            # waiting.
            if close_ticket(number, "Closed: %s." % note if note else "Closed by the next clean run: `%s`" % log.name,
                            state_dir, routine):
                ticket_call("--method", "DELETE", "/repos/%s/issues/%s/labels/%s"
                   % (TICKETS, number, AWAITING_LABEL))
            continue
        ran = log.stat().st_mtime if log.exists() else time.time()
        close_ticket(number, "Closed: %s." % note if note else "Closed: the routine ran clean at %s (`%s`)."
                     % (time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ran)),
                        log.name), state_dir, routine)
    return 0


def ticket_note(sections, reason, line, minutes, open_repair, tail=None):
    """The repair's report as a ticket comment: the technical record the email leaves out, with
    the log names and the rest of the log."""
    out = []
    if sections.get("HEADLINE"):
        out.append("**%s**" % plain(" ".join(sections["HEADLINE"].split())))
    out.append("**What is wrong**\n\n%s"
               % (sections.get("WHAT IS WRONG") or sentence(reason)))
    for name, heading in (("WHAT TO DO", "What to do"),
                          ("WHAT WAS DONE", "What was done"),
                          ("DETAILS", "Details")):
        if sections.get(name):
            out.append("**%s**\n\n%s" % (heading, sections[name]))
    out.append("%s The repair ran for %s minute%s. Logs: `%s` for the run, `%s` "
               "for the repair."
               % (sentence(line), spelled(minutes),
                  "" if minutes == 1 else "s",
                  open_repair.get("log", ""), open_repair.get("repair_log", "")))
    return "\n\n".join(out) + folded_log("The rest of the repair log", tail)


def pending_live(state_dir):
    """A repair already running, if there is one. Only one runs at a time, so two can't edit the
    same files; a failure meanwhile is queued, and --drain starts it once this one ends."""
    now = time.time()
    for path in sorted(state_dir.glob("*.repair.json")):
        try:
            open_repair = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if float(open_repair.get("deadline", 0)) > now:
            return open_repair
    return None


def dispatch(routine, reason, status, log, ticket=None):
    """Start one detached repair turn, so the run script can drop its lock, and return its record.
    The mail key is withheld from the unattended turn; the runner fetches its own copy after."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    state_dir = LOGS if not log.parent.name else log.parent
    open_repair = {
        "routine": routine, "reason": reason, "exit": status,
        "log": log.name, "repair_log": "%s-repair-%s.log" % (routine, stamp),
        "dispatched": time.time(), "deadline": time.time() + REPAIR_DEADLINE,
        "limit": REPAIR_LIMIT, "ticket": ticket,
    }
    path = state_dir / ("%s.repair.json" % routine)
    path.write_text(json.dumps(open_repair))

    env = {k: v for k, v in os.environ.items() if k != "RESEND_API_KEY"}
    runner_log = (state_dir / "repair-runner.log").open("a")
    try:
        subprocess.Popen(
            [str(REPAIR_RUNNER), str(path)], env=env,
            stdin=subprocess.DEVNULL, stdout=runner_log, stderr=runner_log,
            start_new_session=True, close_fds=True)
    finally:
        runner_log.close()
    return open_repair


def queued_path(state_dir, routine):
    return state_dir / ("%s.queued.json" % routine)


def queue(routine, reason, status, log, ticket, state_dir):
    """Keep a failure that came in while another repair ran, so --drain repairs it next. One per
    routine: a later failure of the same routine replaces it, keeping its place in line."""
    path = queued_path(state_dir, routine)
    try:
        first = float(json.loads(path.read_text()).get("at") or 0)
    except (OSError, ValueError):
        first = 0
    path.write_text(json.dumps({"routine": routine, "reason": reason, "exit": status,
                                "log": log.name, "ticket": ticket,
                                "at": first or time.time()}))


# How old an open repair ticket must be before the age sweep gives its complaint another repair
# turn, and the least time between two of those turns for the same ticket: a day for both. The
# second is what stops a turn being started on the hour, every hour, on something it cannot fix.
STALLED_AFTER = 86400
STALLED_EVERY = 86400
# How long a stamp is kept once its ticket is closed, so the file cannot grow without bound.
STALLED_KEEP = 7 * 86400


def stalled_stamps(state_dir):
    """Ticket number -> when the age sweep last gave it a repair turn. Kept on disk, so a restart,
    a second sweep or a crash mid-pass cannot forget it and start the same turn again."""
    try:
        held = json.loads((state_dir / "stalled.json").read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(held, dict):
        return {}
    out = {}
    for number, when in held.items():
        try:
            out[str(number)] = float(when)
        except (TypeError, ValueError):
            continue
    return out


def write_stalled_stamps(state_dir, stamps, open_tickets):
    """Write the stamps back by rename, dropping those whose ticket is neither open nor recent."""
    now = time.time()
    kept = {number: when for number, when in stamps.items()
            if number in open_tickets or now - when < STALLED_KEEP}
    path = state_dir / "stalled.json"
    spare = path.with_name(path.name + ".tmp")
    spare.write_text(json.dumps(kept))
    os.replace(spare, path)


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


def stalled(state_dir, found):
    """Queue another repair turn for every routine whose complaint is held and whose ticket has
    been open over a day. `found` is the open repair tickets the untracked pass already read, so
    this asks GitHub nothing of its own. Returns how many it queued.

    Held is the end of the line otherwise: `run()` returns at the fold before it can dispatch, the
    fold is undone only by an ok run or a new complaint, and nothing else reads an open ticket. So
    a repair that handed the owner a choice left the routine saying the same thing every run, for
    as long as he did not answer. This gives it back to an agent instead, at most once a day per
    ticket. It queues work and nothing else: the send hold, the send count and the hand-back are
    left exactly as they are, so no email comes of it.
    """
    open_at = {}
    for issue in found:
        number = int(issue.get("number") or 0)
        if not number or issue.get("pull_request"):
            continue
        try:
            open_at[str(number)] = datetime.datetime.fromisoformat(
                issue["created_at"].replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
    stamps = stalled_stamps(state_dir)
    now = time.time()
    queued = 0
    for path in sorted(state_dir.glob("*.deliver.json")):
        routine = path.name[:-len(".deliver.json")]
        try:
            standing = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        # Held means the complaint reaches nobody and nothing: the send cap is spent, or a run has
        # already been folded into it.
        if (int(standing.get("sent") or 0) < MAX_SENDS
                and int(standing.get("folded") or 0) < 1):
            continue
        reason = standing.get("reason") or ""
        # The same two exemptions dispatch has: these failures are the owner's by design.
        if no_agent(routine) or restart_cut_off(reason):
            continue
        # A repair has answered this one and the ticket is waiting for a clean run to show it. That
        # is not a stall, and queueing past it is the hourly-agent loop the hold is there to end.
        if mended(state_dir / ("%s.fixed.json" % routine), reason):
            continue
        # Its own repair is running, or a complaint of its own is already waiting: either way the
        # routine is not stalled, and a second entry would only displace the first.
        if (state_dir / ("%s.repair.json" % routine)).exists():
            continue
        if queued_path(state_dir, routine).exists():
            continue
        records = ticket_records(state_dir, routine)
        kept = records.get(problem_key(reason))
        number = str((kept or {}).get("ticket") or "")
        if number not in open_at:
            # A reason reworded since its ticket was filed moves its record's key, so fall back to
            # the routine's oldest still-open ticket rather than leave it stalled under a stale one.
            others = sorted((str(held.get("ticket")) for held in records.values()
                             if str(held.get("ticket")) in open_at),
                            key=lambda one: open_at[one])
            number = others[0] if others else ""
            # The exemptions below belong to the ticket a turn would actually be given, so the
            # fallback brings that ticket's own record with it. Reading them off the record the key
            # missed exempted nothing at all: on 2026-12-20 offbox-watch's held complaint had been
            # reworded since its ticket was filed, `kept` was None, and ticket #3429 - marked an
            # owner's call that same hour - was handed to a repair turn by age alone.
            kept = next((held for held in records.values()
                         if str(held.get("ticket")) == number), None) if number else None
        # A call the routine left for the owner on `decision` gets no repair turn, however long its
        # sends have been held: nothing in it is an agent's to edit, and owner_call() is what gives
        # it a way out, a quiet day and then a clean run.
        if (kept or {}).get("owner_call"):
            continue
        if not number or now - open_at[number] < STALLED_AFTER:
            continue
        if now - stamps.get(number, 0) < STALLED_EVERY:
            continue
        log = newest_run_log(state_dir, routine)
        if log is None:
            print("stalled: ticket #%s of %s has no run log for a repair to read" % (number, routine))
            continue
        # The run's own status line, which is the routine saying outright whose call this is, and
        # the one test no bookkeeping can drift away from: a record keyed on an older wording, a
        # ticket filed before `decision` existed, or a hand-cleared state file all leave
        # `owner_call` unset above while the routine goes on printing `decision` every hour. The
        # reason a turn would be given is read from this same log, so where it says `decision`
        # there is nothing in the turn but the same words handed back.
        if decided(log, routine):
            continue
        # The reason is taken from that log rather than from the held complaint, so the turn's
        # reason and the log it is sent to read describe one run. The ticket and its record are
        # still the held complaint's, and a log with nothing of its own leaves that complaint whole.
        queue(routine, printed_reason(log, routine) or reason, 1, log, int(number), state_dir)
        # `aged` is what lets --drain start this past the hand-back that is the stall itself.
        waiting = queued_path(state_dir, routine)
        item = json.loads(waiting.read_text())
        item["aged"] = True
        waiting.write_text(json.dumps(item))
        # Stamped before anything can start, and on disk: the cost of forgetting is a repair turn
        # every hour on one ticket, which is worse than the stall it is here to end.
        stamps[number] = now
        write_stalled_stamps(state_dir, stamps, set(open_at))
        queued += 1
        print("stalled: ticket #%s of %s has been open %s day(s) with its sends held, so its "
              "complaint is queued for another repair turn"
              % (number, routine, int((now - open_at[number]) // 86400)))
    # A call a routine left for the owner on `decision` is not queued for a repair turn, at any age.
    # No agent may land, open a pull request for or delete unmerged work, so the turn could only
    # hand the same words back, and a not-fixed hand-back sends a second email carrying a
    # synthesised exit status and a run log that holds nothing. owner_call() gives such a ticket the
    # way out instead: it stands a day, and the routine's own clean run closes it.
    write_stalled_stamps(state_dir, stamps, set(open_at))
    return queued


def reported_clean_since(routine, since):
    """True when the newest run the routine decided since `since` reported itself clean; False
    whenever the ledger cannot say, so losing it costs a wasted repair turn, not a missed one."""
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import routine_ledger
        rows = routine_ledger.read(float(since or 0))
    except Exception as problem:
        print("queued: the run ledger could not be read (%s), so %s is repaired as filed"
              % (problem, routine))
        return False
    # A skipped run (the one before it still going) decides nothing. By start, not file order: the
    # ledger is appended as a run ends, so a long run lands after the quick ones that followed it.
    decided = sorted((row for row in rows
                      if row.get("id") == routine and row.get("outcome") != "skip"),
                     key=lambda row: row.get("start") or 0)
    # Read as clean only on a plain `ok`: anything else goes to its repair as filed.
    return bool(decided) and decided[-1].get("outcome") == "ok"


def drain(state_dir):
    """`--drain <logs>`: with no repair running, start the oldest queued one, dropping a routine that
    reported itself clean since its complaint was queued and one a repair handed back to the owner."""
    waiting = []
    for path in state_dir.glob("*.queued.json"):
        try:
            waiting.append((float(json.loads(path.read_text()).get("at") or 0), path))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            print("queued: dropped unreadable %s" % path.name)
    # Prints how many still wait, so the sweep log shows the queue.
    waiting.sort()
    if not waiting:
        return 0
    if pending_live(state_dir) is not None:
        print("queued: %d waiting behind a running repair" % len(waiting))
        return 0
    if os.environ.get("ROUTINE_REPAIR_DISPATCH", "on") == "off" or not os.access(REPAIR_RUNNER, os.X_OK):
        print("queued: %d waiting, and repair dispatch is off or not installed" % len(waiting))
        return 0
    for index, (_, path) in enumerate(waiting):
        item = json.loads(path.read_text())
        path.unlink(missing_ok=True)
        routine, reason = item.get("routine") or path.name.split(".")[0], item.get("reason", "")
        if no_agent(routine) or restart_cut_off(reason):
            # Queued before this rule existed: its ticket is already filed, and the routine's next
            # failure emails the owner rather than starting an agent it is not allowed.
            print("queued: dropped %s, its failures go to the owner, not an agent" % routine)
            continue
        tried = handed_back(state_dir / ("%s.tried.json" % routine), reason)
        if tried and not item.get("aged"):
            print("queued: dropped %s, a repair already handed it back" % routine)
            continue
        if tried:
            # The age sweep queued this precisely because the hand-back is the stall: the routine
            # has said the same thing for a day with its sends held, and a hand-back is the one
            # thing nothing ages out. The repair prompt now tells a turn to decide a reversible
            # choice rather than give it back, so this one gets another turn under that rule.
            print("queued: %s was handed back a day or more ago and is still complaining, so the "
                  "age sweep is asking again" % routine)
        # Skip one a repair has answered since it was queued: the fix is on the ticket and the
        # routine's next clean run is what shows it, so a turn here would work a mended cause.
        if mended(state_dir / ("%s.fixed.json" % routine), reason):
            print("queued: dropped %s, a repair fixed this and the ticket waits for a clean run"
                  % routine)
            continue
        # Skip a queued complaint the routine stopped making: a turn costs an hour and blocks the
        # one repair slot, and a complaint that returns is filed again.
        if reported_clean_since(routine, item.get("at")):
            print("queued: dropped %s, it has reported itself clean since this was queued"
                  % routine)
            continue
        dispatch(routine, reason, item.get("exit", 1), state_dir / item.get("log", ""),
                 item.get("ticket"))
        note_ticket(item.get("ticket"),
                    "This has been open for a day or more with the routine still reporting it and "
                    "its emails held, so the repair agent has started on it again."
                    if item.get("aged") else
                    "The repair that was running has ended, so the repair agent has now started "
                    "on this one.")
        print("dispatched: the queued repair for %s (%d still waiting)"
              % (routine, len(waiting) - index - 1))
        return 0
    return 0


def repair_sections(text):
    """The sections a repair turn prints. A later copy wins, since an agent that revises a section
    means the second one."""
    found = {}
    heads = list(REPAIR_HEADS.finditer(text))
    for index, head in enumerate(heads):
        name = head.group(1).upper()
        if name == "REPAIR-STATUS":
            continue
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        body = text[head.end():end].strip()
        if body:
            found[name] = body
    return found


def unrepeated(text, sections):
    """The part of a repair log worth pasting under the report: everything above the report
    itself, which the reader has already seen."""
    if not text:
        return None
    head = REPAIR_HEADS.search(text)
    kept = (text[:head.start()] if head and sections else text).strip()
    while kept.splitlines() and FENCE.match(kept.splitlines()[-1]):
        kept = "\n".join(kept.splitlines()[:-1]).strip()
    return kept[-TAIL:] if kept else None


def report(argv):
    """Say what the repair turn did; the runner calls it once, at the end. The runner's exit
    decides first: a turn stopped at its limit fixed nothing, whatever it said."""
    if len(argv) != 2:
        sys.exit("usage: routine-deliver.py --report <pending> <exit>")
    path, status = Path(argv[0]), int(argv[1])
    try:
        open_repair = json.loads(path.read_text())
    except (OSError, ValueError) as err:
        sys.exit("no pending repair at %s: %s" % (path, err))

    routine = open_repair.get("routine", "routine")
    reason = open_repair.get("reason", "")
    repair_log = path.parent / open_repair.get("repair_log", "")
    text = repair_log.read_text(errors="ignore") if repair_log.exists() else ""

    found = list(REPAIR_LINE.finditer(text))
    # What the note says when the agent never got to write one. Each says why
    # the owner is hearing about it, since the problem itself comes first.
    if status == 124:
        fixed, line = False, ("the automatic fix ran out of time before it "
                              "finished, so this one needs you")
    elif status != 0:
        fixed, line = False, ("the automatic fix crashed before it finished, "
                              "so this one needs you")
    elif not found:
        fixed, line = False, ("the automatic fix stopped without saying "
                              "whether it worked, so this one needs you")
    else:
        last = found[-1]
        fixed = last.group(1).lower() == "fixed"
        line = continued(text, last.end()) or (
            "the automatic fix said it was fixed" if fixed
            else "the automatic fix couldn't solve this one, so it needs you")

    minutes = max(1, round((time.time() - float(open_repair.get(
        "dispatched", time.time()))) / 60))
    sections = repair_sections(text)
    ticket = open_repair.get("ticket")
    rest = unrepeated(text, sections)
    account = ticket_note(sections, reason, line, minutes, open_repair, rest)

    if fixed:
        # A fixed repair sends no email: the ticket carries the report and stays open until the
        # next clean run (`--clean`), since the owner has nothing to do.
        await_clean_run(ticket, "Fixed by the repair agent. This stays open "
                                "until the next clean run of the routine "
                                "closes it.\n\n%s" % account,
                        path.parent, routine, reason)
        sent = None
    else:
        note_ticket(ticket, "The repair agent could not finish this one.\n\n%s"
                            % account)
        # The agent's own sections make the alarm when it wrote them; otherwise the alarm names
        # the routine's problem and why it reached the owner.
        footer = ["The automatic fix worked on this for %s minute%s but "
                  "couldn't finish it." % (spelled(minutes),
                                           "" if minutes == 1 else "s")]
        if found and status == 0 and sections.get("WHAT TO DO"):
            message = alarm(
                plain(" ".join((sections.get("HEADLINE")
                                or sentence(line)).split())).rstrip("."),
                prose(sections.get("WHAT IS WRONG") or sentence(reason)),
                items(sections["WHAT TO DO"]),
                items(sections.get("WHAT WAS DONE", "")),
                footer)
        else:
            message = alarm(
                sentence(reason).rstrip("."),
                ["%s reported this, and %s." % (sentence(named(routine)).rstrip("."),
                                                line)],
                ["Look into it when you can. The problem is still there until "
                 "someone does."])
        sent = deliver(routine, message)

    # A fixed complaint drops only its own hold. Match by `same_complaint`, not `alike`: `alike`
    # scores the whole line, so fixing one clause would drop holds on clauses still with the owner.
    tried = path.parent / ("%s.tried.json" % routine)
    mends = path.parent / ("%s.fixed.json" % routine)
    if fixed or (found and status == 0):
        kept = [entry for entry in hand_backs(tried)
                if not same_complaint(entry.get("reason", ""), reason)]
        # A complaint a repair has just answered, either way, is no longer waiting on an older
        # fix of itself: the fresh verdict replaces it.
        standing = [entry for entry in fixes(mends)
                    if not same_complaint(entry.get("reason", ""), reason)]
        if fixed:
            (path.parent / ("%s.deliver.json" % routine)).unlink(missing_ok=True)
            # What `mended` reads: until the routine says otherwise, or FIXED_WAIT_HOURS passes,
            # this complaint is one already-mended cause rather than a new failure every run.
            standing.append(
                {"routine": routine, "reason": reason, "line": line,
                 "repair_log": open_repair.get("repair_log", ""),
                 "ticket": ticket, "at": time.time()})
        else:
            # Only a turn whose own verdict was "this is the owner's" holds off the next
            # dispatch.
            kept.append(
                {"routine": routine, "reason": reason, "line": line,
                 "repair_log": open_repair.get("repair_log", ""),
                 "at": time.time()})
        if kept:
            tried.write_text(json.dumps(kept[-HANDED_BACK_KEEP:]))
        else:
            tried.unlink(missing_ok=True)
        if standing:
            mends.write_text(json.dumps(standing[-HANDED_BACK_KEEP:]))
        else:
            mends.unlink(missing_ok=True)
    path.unlink(missing_ok=True)
    if fixed:
        print("quiet: fixed, and the ticket carries it: %s" % line)
    else:
        print("delivered %s to %s: not fixed: %s" % (sent, RECIPIENT, line))
    return 0


def overdue(state_dir):
    """Every dispatched repair whose deadline has passed without a word."""
    now = time.time()
    late = []
    for path in sorted(state_dir.glob("*.repair.json")):
        try:
            open_repair = json.loads(path.read_text())
        except (OSError, ValueError):
            # An unreadable record is a repair nobody can account for, so it counts as late.
            late.append((path, {}))
            continue
        if float(open_repair.get("deadline", 0)) <= now:
            late.append((path, open_repair))
    return late


def sweep(state_dir):
    """Email about a repair that never reported, and clear it. Reaching this means the runner itself
    died (a reboot, a kill), so the owner still hears within the hour."""
    for path, open_repair in overdue(state_dir):
        routine = open_repair.get("routine") or path.name.split(".")[0]
        reason = open_repair.get("reason", "an attention case with no record left")
        repair_log = path.parent / open_repair.get("repair_log", "")
        text = repair_log.read_text(errors="ignore") if repair_log.exists() else ""
        ticket = open_repair.get("ticket")
        rest = unrepeated(text, repair_sections(text))
        note_ticket(ticket, "The repair agent was dispatched for this and never "
                            "reported back, so nothing is known about what it "
                            "did. Its log, if it wrote one, is `%s`.%s"
                            % (open_repair.get("repair_log", ""),
                               folded_log("What it printed before it went "
                                          "quiet", rest)))
        started = time.strftime("%-I:%M %p", time.localtime(
            float(open_repair.get("dispatched", time.time()))))
        sent = deliver(routine, alarm(
            sentence(reason).rstrip("."),
            ["The automatic fix started on this at %s and never finished, so "
             "nobody knows what it did or whether the problem is still there."
             % started],
            ["Check whether the problem is still there, and fix it if it is."]))
        path.unlink(missing_ok=True)
        print("delivered %s to %s: the repair for %s never reported back"
              % (sent, RECIPIENT, routine))
    return 0


# How often the untracked pass asks GitHub, and how old a ticket must be before it counts as
# untracked: a ticket filed moments ago may not have its record written yet.
UNTRACKED_EVERY = 3600
UNTRACKED_AFTER = 3600
# How long the read may go on failing before it is a person's problem. The sweep asks again every
# five minutes, so a GitHub outage is ridden out quietly and a break in the setup here - a token
# that expired, a repository renamed, scopes taken away - still says so, after some forty tries.
UNTRACKED_UNREAD_GRACE = 3 * 3600


def unread_since(state_dir, failed_now):
    """How long the ticket read has been failing without a success in between, in seconds, or 0
    where it has just failed for the first time. Clears itself on the first read that works."""
    stamp = state_dir / "untracked.unread"
    if not failed_now:
        stamp.unlink(missing_ok=True)
        return 0
    if not stamp.exists():
        stamp.touch()
        return 0
    return max(0.0, time.time() - stamp.stat().st_mtime)


def untracked(state_dir):
    """Take back every open repair ticket no `<routine>.ticket.json` holds; one whose problem has
    another open ticket is closed onto it. Exit 2 when GitHub could not be read just now, and 1
    once it has been unreadable long enough that the break is in the setup here."""
    stamp = state_dir / "untracked.stamp"
    if not TICKETS or (stamp.exists() and time.time() - stamp.stat().st_mtime < UNTRACKED_EVERY):
        return 0
    found = []
    for page in range(1, 11):
        batch = ticket_call("/repos/%s/issues?state=open&labels=%s&per_page=100&page=%d"
                   % (TICKETS, TICKET_LABEL, page))
        if not isinstance(batch, list):
            unread = unread_since(state_dir, True)
            if unread < UNTRACKED_UNREAD_GRACE:
                print("untracked: the open repair tickets could not be read, failing for %d "
                      "minute(s); the next sweep asks again" % (unread / 60))
                return 2
            print("untracked: the open repair tickets could not be read for %d hour(s)"
                  % (unread / 3600))
            return 1
        found += batch
        if len(batch) < 100:
            break
    unread_since(state_dir, False)
    held = set()
    for path in state_dir.glob("*.ticket.json"):
        held |= {int(kept.get("ticket") or 0) for kept in
                 ticket_records(state_dir, path.name[:-len(".ticket.json")]).values()}
    now = datetime.datetime.now(datetime.timezone.utc)
    taken = 0
    for issue in found:
        number = int(issue.get("number") or 0)
        named_as = re.search(r"^routine:\s*([\w.-]+)\s*$", issue.get("body") or "", re.M)
        # Such a ticket lost its record (a renamed record file, a delivery cut off after filing),
        # so no clean run read it and it stayed open as a false problem.
        if issue.get("pull_request") or not number or number in held or not named_as:
            continue
        opened = datetime.datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        if (now - opened).total_seconds() < UNTRACKED_AFTER:
            continue
        routine = named_as.group(1)
        reason = kept_complaint(routine, {}, issue)
        other = ticket_records(state_dir, routine).get(problem_key(reason), {}).get("ticket")
        if other and int(other) != number:
            close_ticket(number, "Closed: no record held this ticket, so no clean run could close "
                                 "it, and #%s tracks the same problem." % other)
            print("untracked: ticket #%s of %s closed onto #%s" % (number, routine, other))
        else:
            # Its record again: the routine's next clean run, or the watchdog once the routine is
            # gone, closes it the usual way.
            write_ticket_state(state_dir, routine, {"ticket": number, "reason": reason,
                                                    "at": opened.timestamp()})
            note_ticket(number, "Tracked again: no record held this ticket, so no clean run could "
                                "close it. The next clean run of `%s` closes it." % routine)
            print("untracked: ticket #%s of %s is tracked again" % (number, routine))
        taken += 1
    # The same read answers the other way an open repair ticket waits: one whose routine is still
    # complaining with its sends held, which nothing else would ever look at again.
    queued = stalled(state_dir, found)
    stamp.touch()
    print("untracked: %d open repair ticket(s), %d had no record, %d stalled and queued again"
          % (len(found), taken, queued))
    return 0


def run(routine, status, log):
    """The path a routine's run script takes, once, at the end of a turn."""
    text = log.read_text(errors="ignore") if log.exists() else ""
    when = log.stat().st_mtime if log.exists() else time.time()
    kind, reason = verdict(routine, status, text, when)
    state_dir = log.parent if log.parent.name else LOGS
    state = state_dir / ("%s.deliver.json" % routine)

    # Before anything reads the records: a problem holding two tickets, because one of its records
    # was written under an older spelling of its key, keeps the newest and closes the other.
    for number in collapse_ticket_records(state_dir, routine):
        print("ticket #%s closed as a duplicate: one standing problem had two" % number)

    if kind == "ok":
        # An ok run sends nothing. It clears the repeat hold so the next failure is new; the
        # hand-backs stay, since they are separate decisions that age out on their own.
        state.unlink(missing_ok=True)
        queued_path(state_dir, routine).unlink(missing_ok=True)
        print("quiet: the run reported itself clean")
        # Run scripts that call this on every run close their ticket here; the wrapper's
        # --clean closes the rest. A fixed record waiting on this run is dropped there too, so
        # a routine with no open ticket still has its hold ended by its own clean word.
        if (ticket_records(state_dir, routine)
                or (state_dir / ("%s.fixed.json" % routine)).exists()):
            locked_close(routine, log, state_dir, judged=True)
        return 0

    # A failing run still ends the tickets for the findings it no longer names, before any hold
    # below can return early and leave them open behind a finding that is still there.
    locked_close_gone(routine, log, state_dir, reason)

    standing = record(state, reason)
    # A fresh finding leaves the send count as it was, so the still-open runs after it stay held.
    fresh = standing is not None and fresh_findings(reason)
    if fresh:
        print("new findings inside a standing complaint: sent past the hold, count left at %s"
              % standing["sent"])
    if standing is not None and not fresh and standing["sent"] >= MAX_SENDS:
        # Sent enough times: no email and no repair until the routine reports ok or something
        # else.
        standing["folded"] += 1
        state.write_text(json.dumps(standing))
        print("held: already sent %s times, the cap is %s (%s held since)"
              % (standing["sent"], MAX_SENDS, standing["folded"]))
        return 0
    if (standing is not None and not fresh
            and time.time() - standing["at"] < SUPPRESS_HOURS * 3600):
        # The hold keeps its first timestamp, or a fast-failing routine would stay silent forever.
        # It holds the repair too, so one failure doesn't start an agent every ten minutes.
        standing["folded"] += 1
        state.write_text(json.dumps(standing))
        print("held: same complaint inside %sh (%s so far)"
              % (SUPPRESS_HOURS, standing["folded"] + 1))
        return 0

    # A hold that has run out still knows how many it swallowed, and the message
    # that breaks the silence is the right place to say so.
    folded = standing["folded"] if standing else 0
    sends = standing["sent"] if fresh else (standing["sent"] if standing else 0) + 1

    working = pending_live(state_dir)
    tried = handed_back(state_dir / ("%s.tried.json" % routine), reason)
    # A fix the routine has had no chance to show yet is not a new failure. A fixed verdict drops
    # the send hold, so without this the next run read the same complaint as new: it filed onto the
    # ticket again, counted it reopened, and started another agent on a cause already mended. One
    # account change on the Mac was set to cost sixteen of those, an hour each, between the repair
    # that fixed it and the watcher's next pass. The fix is on the ticket, the ticket stays open,
    # and the routine's own clean run is what closes it.
    answered = mended(state_dir / ("%s.fixed.json" % routine), reason)
    if answered and not fresh:
        state.write_text(json.dumps({"reason": reason, "folded": folded + 1,
                                     "at": float((standing or {}).get("at") or time.time()),
                                     "sent": int((standing or {}).get("sent") or 0)}))
        print("held: a repair fixed this at %s and ticket #%s carries it, waiting for a clean run "
              "of the routine; it is reported again if it still stands after %s"
              % (time.strftime("%-I:%M %p", time.localtime(float(answered.get("at") or 0))),
                 answered.get("ticket") or "?",
                 time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(
                     float(answered.get("at") or 0) + FIXED_WAIT_HOURS * 3600))))
        return 0
    # Over the account's usage limit a repair turn can't start either, so the email goes straight
    # out with the reset time instead.
    over_limit = bool(LIMIT_MESSAGE.search(reason))
    # One cause outside the routine must not become one ticket, one repair turn and one email per
    # routine, which is what it was on 2026-12-10. The first routine to meet it reports it and the
    # rest are folded onto that report, and while it is held routine-run.py starts no run at all.
    shared, first = shared_cause(routine, reason, status, over_limit)
    if shared and not first:
        if shared.get("ticket"):
            note_ticket(shared["ticket"], "%s met the same cause and was folded onto this ticket, "
                                          "so it filed none of its own and sent no repair turn."
                                          % named(routine))
        state.write_text(json.dumps({"reason": reason, "folded": folded + 1,
                                     "at": time.time(), "sent": sends}))
        print("held: %s, already reported by %s"
              % (hold_reason(shared), shared.get("by", "another routine")))
        return 0
    over_limit = over_limit or bool(shared)
    # A restart changes who hears about it, the owner and not an agent, and not whether.
    restarted = restart_cut_off(reason)
    # A decision never gets an agent: nothing in it to edit, and it would hold the one repair slot.
    if (kind != "decision"
            and not no_agent(routine) and not restarted
            and os.access(REPAIR_RUNNER, os.X_OK)
            and working is None and tried is None and not over_limit):
        # Set the hold before the turn starts: a repair takes up to an hour, and a tick every
        # ten minutes would start more agents on the same failure.
        state.write_text(json.dumps({"reason": reason, "folded": 0,
                                     "at": time.time(), "sent": sends}))
        # The ticket first, so the failure is written down even if the agent
        # below never comes back to write anything itself.
        ticket = file_ticket(routine, reason, status, log.name, state_dir,
                             text[-TAIL:].strip() or None)
        open_repair = dispatch(routine, reason, status, log, ticket)
        print("dispatched: a repair turn for %s, reporting by %s"
              % (reason, time.strftime("%-I:%M %p", time.localtime(
                  open_repair["deadline"]))))
        return 0

    if (kind != "decision" and working and tried is None and not over_limit
            and not no_agent(routine) and not restarted
            and os.access(REPAIR_RUNNER, os.X_OK)):
        # Another repair holds the one slot: queue this one, and the sweep's --drain starts it
        # when that repair ends. Its repair emails the owner if it can't fix it, so none goes now.
        state.write_text(json.dumps({"reason": reason, "folded": 0,
                                     "at": time.time(), "sent": sends}))
        ticket = file_ticket(routine, reason, status, log.name, state_dir,
                             text[-TAIL:].strip() or None, repair="queued")
        queue(routine, reason, status, log, ticket, state_dir)
        note_ticket(ticket, "Queued: the repair agent is busy with %s, so it starts on this "
                            "once that repair ends." % working.get("routine", "another routine"))
        print("queued: a repair for %s, behind the running repair for %s"
              % (reason, working.get("routine", "another routine")))
        return 0

    # No repair: none is installed, one is already running, or dispatch is off. The alarm
    # says why nothing is fixing it.
    looked = time.strftime("%-d %B", time.localtime(float((tried or {}).get(
        "at", time.time()))))
    if kind == "decision":
        wrong = ["%s finished its own work and left this one for you. It is a "
                 "decision, so nothing here can make it."
                 % sentence(named(routine)).rstrip(".")]
        # The first sentence only: a routine that ends on a decision writes one plain line of its
        # own and the standing count follows it, and the count is not the thing to act on.
        todo = [sentence(shorten(reason.split(". ")[0], 160))]
    elif over_limit and (shared or {}).get("cause") == "together":
        folded_in = ", ".join(named(name) for name in (shared.get("folded") or []))
        wrong = ["%s stopped at the same moment, so one thing all of them need is "
                 "down rather than each of them being broken. Nothing is running "
                 "automatic fixes for them: every fix would meet the same cause."
                 % sentence(folded_in).rstrip("."),
                 "What they share has not been named, only counted, so this is "
                 "the one thing worth your eye."]
        todo = ["Look at what they have in common: the account, the network, the "
                "disk or the machine itself.",
                "Nothing else is needed. Each of them starts again on its own "
                "schedule once a run gets through."]
    elif over_limit and (shared or {}).get("cause") == "mac":
        wrong = ["The Mac is not answering, so every routine that needs it fails until it is "
                 "back. Each one that meets it is added to this one ticket rather than filing "
                 "its own, and no automatic fix is started, since none could reach it."]
        todo = ["Nothing for the routines: each starts again on its own schedule, and the first "
                "one that reaches the Mac ends this."]
    elif over_limit:
        wrong = ["None of the automatic checks or fixes can run until Claude's "
                 "usage limit resets."]
        todo = ["Nothing, unless this is urgent. Everything picks up again on "
                "its own once the limit resets."]
    elif restarted:
        wrong = ["Sunday restarted on its own while %s was part-way through, so that work "
                 "stopped where it was. Nothing in the work itself went wrong and it starts "
                 "again on its usual schedule, so there is nothing to put right. The restart is "
                 "the part worth a look: nobody asked for it, it leaves no record of why, and it "
                 "stops whatever else happens to be running at the time."
                 % title(routine).rstrip(".")]
        todo = ["Check that Sunday is plugged in firmly and that nothing heavy shares its power "
                "socket, which is the one cause that leaves no trace to read afterwards.",
                "If it restarts on its own again, tell me, so the two can be compared."]
    elif working:
        wrong = ["%s reported this while the automatic fix was busy with "
                 "another problem, so nothing is working on it."
                 % sentence(named(routine)).rstrip(".")]
        todo = ["Look into it when you can."]
    elif tried:
        wrong = ["%s keeps reporting this. The automatic fix already looked at "
                 "it on %s and said it needs you." %
                 (sentence(named(routine)).rstrip("."), looked)]
        todo = [sentence(shorten(tried.get("line", "Look into it"), 160))]
    else:
        wrong = ["%s reported this, and there's no automatic fix set up for "
                 "it." % sentence(named(routine)).rstrip(".")]
        todo = ["Look into it when you can."]
    footer = []
    if folded:
        footer.append(sentence("this has come up %s more time%s in the last %s "
                               "hours" % (spelled(folded),
                                          "" if folded == 1 else "s",
                                          spelled(SUPPRESS_HOURS))))

    # Nothing will fix this on its own, so it is filed: the email says what is wrong, and the
    # ticket records the work and the log.
    tail = text[-TAIL:].strip() if text.strip() else None
    # Nothing was dispatched on this path, whatever the reason, so the ticket never says one was.
    filed = file_ticket(routine, reason, status, log.name, state_dir, tail,
                        repair=("decision" if kind == "decision"
                                else "owner" if str(routine) in NO_AGENT else "none"))
    # A call left for the owner is held open past a clean run until a repair turn has looked at it.
    if kind == "decision" and filed:
        mark_owner_call(state_dir, routine, filed)
    # The one ticket for a shared cause, so every routine held behind it writes there.
    if shared:
        hold_ticket(filed)
    sent = deliver(routine, alarm(sentence(reason).rstrip("."), wrong, todo,
                                  footer=footer))
    # Written only once the message is away. A send that failed has told nobody
    # anything, and a hold over it would swallow the retry as a repeat.
    state.write_text(json.dumps({"reason": reason, "folded": 0, "at": time.time(),
                                 "sent": sends}))
    print("delivered %s to %s (send %s of %s)%s: %s"
          % (sent, RECIPIENT, sends, MAX_SENDS,
             ", your call, so no repair was sent" if kind == "decision" else "",
             reason))
    return 0


def main():
    argv = sys.argv[1:]
    if argv[:1] == ["--report"]:
        return report(argv[1:])
    if argv[:1] == ["--clean"]:
        return clean(argv[1:])
    if argv[:1] == ["--sweep"]:
        return sweep(Path(argv[1]) if len(argv) > 1 else LOGS)
    if argv[:1] == ["--untracked"]:
        return untracked(Path(argv[1]) if len(argv) > 1 else LOGS)
    if argv[:1] == ["--drain"]:
        return drain(Path(argv[1]) if len(argv) > 1 else LOGS)
    if argv[:1] == ["--overdue"]:
        late = overdue(Path(argv[1]) if len(argv) > 1 else LOGS)
        for path, open_repair in late:
            print(open_repair.get("routine") or path.name)
        return 0 if late else 1
    if len(argv) != 3:
        sys.exit("usage: routine-deliver.py <routine> <exit> <log>")
    return run(argv[0], int(argv[1]), Path(argv[2]))


if __name__ == "__main__":
    raise SystemExit(main())
