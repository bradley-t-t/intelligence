"""The cloud half's newest run: kept as Routine Watch sends it, and added to the night's facts."""
import datetime
import json
import os
import re
import sys
import time

from RoutineReviewStateService import HOME, one_line

CLOUD = HOME + "/routine-review/cloud.json"
# How the cloud half's recap says claude.ai refused its edits to scheduled tasks.
REFUSED = re.compile(r"none of my (fixes|changes|edits) went through|blocks any change|"
                     r"(fixes|changes|edits) (did not|didn't|could not|couldn't) go through|"
                     r"(refused|blocked) (my|the|its) (fixes|changes|edits)|approve it in a live conversation", re.I)
# How the cloud half's recap leaves a line for a live session: "Needs a live session: <what>", or the same
# for the owner. Each runs to the next such marker or the end of the recap.
LIVE_MARK = r"\bneeds? (?:a live (?:session|conversation)|the owner|you)\s*[:\u2014-]\s*"
LIVE = re.compile(LIVE_MARK + r"(.+?)(?=\s*" + LIVE_MARK + r"|\Z)", re.I | re.S)
# The most live-session lines raised from one recap, so a long recap cannot flood the status line.
LIVE_SHOWN = 5
# The most of a recap file-cloud keeps. A recap this long was cut here, and the slice leaves no marker,
# so the length itself is what raises it. Routine Watch sends the run's whole last message, which runs to
# about 15,000 characters, so the cap sits above that and a whole message is kept whole.
RECAP_KEPT = 16000
# How a recap says it was cut on its way to the Pi: the run log Routine Watch reads ends a long message
# with a bracketed marker saying the text was cut, naming what cut it or not - "[log cut short]",
# "[cut by the log]" as night 2026-12-14's did, "[message cut off by the harness]", "[truncated]" - or
# with a count of what it dropped, "… [+437 chars]" as night 2026-12-10's did.
# A line left for a live session past the cut can't be read, so the cut is raised.
CUT = re.compile(r"[\[(](?:log |message |text |recap )?"
                 r"(?:cut(?:\s+(?:short|off))?|truncated)"
                 r"(?:\s+(?:by|in|at)(?:\s+the)?\s+\w+)?[\])]"
                 r"|[\[(](?:\+\s*[\d,]+\s*(?:more\s+)?(?:chars?|characters?)"
                 r"|[\d,]+\s*(?:more\s+)?(?:chars?|characters?)\s+(?:more|cut|truncated|omitted))[\])]",
                 re.I)
# The titles of this script's facts sections, which a quoted recap must not be able to pass for.
FACTS_TITLES = re.compile(r"verdicts? on earlier changes|verdict:|repeats|lessons reported|open\.md|raise tonight|"
                          r"release system|runs of the last|status files|crontab|timers|cloud half|unread tonight", re.I)


def quoted(recap):
    """The cloud half's recap as its own words: fenced and indented, and any line that could pass for a heading or
    one of these facts' sections marked, so nothing in it reads as a fact of this script."""
    lines = []
    for line in recap.replace("```", "' ' '").splitlines():
        lines.append("    " + ("(cloud) " if line.lstrip().startswith("#") or FACTS_TITLES.search(line) else "") + line)
    return "Its recap, in its own words (a claim, not a fact):\n\n```\n%s\n```" % "\n".join(lines)


def claimed(value, cap):
    """One field of the cloud half's run on one line, like its recap: marked when it names a facts section."""
    text = one_line(value, cap)
    return "(cloud) " + text if FACTS_TITLES.search(text) else text


def file_cloud():
    """Keep the cloud half's newest run, sent as JSON by Routine Watch on the Mac: night, status, finished_at, recap
    and routines (a name and a status each, as claude.ai shows them). The cloud half can't reach this machine."""
    row = json.loads(sys.stdin.read(200000))
    datetime.datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
    kept = {"night": str(row["night"])[:10], "status": str(row["status"])[:40], "finished_at": str(row["finished_at"])[:40],
            "recap": str(row["recap"])[:RECAP_KEPT],
            "routines": [{"name": str(r["name"])[:60], "status": str(r["status"])[:120]} for r in row.get("routines", [])[:60]]}
    with open(os.open(CLOUD + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(kept, handle)
    os.replace(CLOUD + ".tmp", CLOUD)
    print("filed the cloud half's run of %s" % kept["night"])


def cloud(out):
    """Add the cloud half's newest run to the facts: its routines' statuses and its recap.
    No run, a run over 26 hours old, or any failure reads as "cloud half did not report"."""
    text = "cloud half did not report (Routine Watch has filed no run)"
    raise_line = ""
    live_lines = []
    cut_line = ""
    try:
        if os.path.exists(CLOUD):
            with open(CLOUD) as handle:
                row = json.load(handle)
            age = time.time() - datetime.datetime.fromisoformat(row["finished_at"].replace("Z", "+00:00")).timestamp()
            if age > 26 * 3600 or age < 0:
                text = "cloud half did not report (its newest run, night %s, finished %s)" % (
                    claimed(row["night"], 10), claimed(row["finished_at"], 25))
            else:
                tasks = "\n".join("- " + claimed("%s: %s" % (r["name"], r["status"]), 200)
                                  for r in row["routines"]) or "- none listed"
                text = "Night %s, status %s, finished %s.\n\nThe claude.ai routines, as claude.ai shows them:\n%s\n\n%s" % (
                    claimed(row["night"], 25), claimed(row["status"], 40), claimed(row["finished_at"], 40),
                    tasks, quoted(row["recap"]))
            # claude.ai refuses scheduled-task changes in unattended runs, so the cloud half's fixes
            # wait on the owner; raised every night the recap says so.
            if REFUSED.search(row.get("recap") or ""):
                raise_line = ("- The cloud half's fixes to claude.ai tasks were refused on night %s, because the "
                              "platform blocks changes during an unattended run: open a live conversation and "
                              "approve the changes its recap lists." % claimed(row["night"], 10))
            # A line the recap leaves for a live session is raised every night it stands, so the run
            # ends as attention and the Failure Door opens a ticket.
            live = [" ".join(found.split()) for found in LIVE.findall(row.get("recap") or "")]
            live_lines = ["- The cloud recap of night %s left this for a live session: %s" % (
                claimed(row["night"], 10), claimed(found, 200)) for found in live[:LIVE_SHOWN] if found]
            if len(live) > LIVE_SHOWN:
                live_lines.append("- and %d more live-session lines in the recap" % (len(live) - LIVE_SHOWN))
            # A recap cut on its way here hides whatever came after the cut, a live-session line included,
            # so the cut is raised every night it stands.
            recap = row.get("recap") or ""
            if CUT.search(recap[-300:]) or len(recap) >= RECAP_KEPT:
                cut_line = ("- The cloud recap of night %s reached the Pi cut short after %d characters, so any line "
                            "it left for a live session past the cut was never read." % (claimed(row["night"], 10),
                                                                                        len(recap)))
    except Exception as error:  # noqa: BLE001  a failed read never fails the run
        text = "cloud half did not report (the read failed: %s)" % str(error)[:150]
    with open(out, "a") as handle:
        handle.write("\n## The cloud half's last recap\n\n%s\n" % text)
        if raise_line:
            handle.write("\n### Raise tonight: cloud fixes waiting on approval\n\n%s\n" % raise_line)
        if live_lines:
            handle.write("\n### Raise tonight: lines the cloud recap left for a live session\n\n%s\n"
                         % "\n".join(live_lines))
        if cut_line:
            handle.write("\n### Raise tonight: the cloud recap was cut short\n\n%s\n" % cut_line)
