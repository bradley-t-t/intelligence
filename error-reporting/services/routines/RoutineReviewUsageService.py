"""What each routine spent on Claude, and what the local model's workers did in its place."""
import collections
import datetime
import json
import os
import re
import subprocess

import RoutineReviewStateService as review_state
from RoutineReviewStateService import HOME, USAGE_DAILY, records, sh, text_of

# One line a run of the local model's workers, kept by LocustService.py: questions about long text, and lists of edits.
LOCUST_RUNS = [HOME + "/Locust/asks.jsonl", HOME + "/Locust/history.jsonl"]
# Mac mini tasks run their own workers and keep the same two files there.
MAC_LOCUST_RUNS = "~/Locust/asks.jsonl ~/Locust/history.jsonl"
CUT_TITLE = "Local Model Swarm: worker reads cut short"
CUT_MAX, CUT_CLEAN_RUNS = 1, 5      # one cut read a day is a blip; a clean day needs this many reads to count
# The review's past recaps, one "## <night>" entry each. A routine given a HANDOVER verdict in the last
# VERDICT_NIGHTS nights is left out of tonight's ask, so the ask moves on to the next costliest.
RECAPS = HOME + "/routine-review/history.md"
VERDICT_NIGHTS = 7
# A Mac task keeps its prompt on the Mac mini; the review reads it from there into this file.
MAC_PROMPT = "~/.claude/scheduled-tasks/%s/SKILL.md"
MAC_PROMPT_COPY = HOME + "/routine-review/handover-prompt.md"


def recent_verdicts():
    """The routines a recap gave a HANDOVER verdict in the last VERDICT_NIGHTS nights, with the newest night."""
    since = (datetime.date.today() - datetime.timedelta(days=VERDICT_NIGHTS)).isoformat()
    given = {}
    for night, body in re.findall(r"(?m)^## (\d{4}-\d{2}-\d{2})[^\n]*\n(.*?)(?=^## \d{4}-\d{2}-\d{2}|\Z)",
                                  text_of(RECAPS), re.S):
        if night >= since:
            for name in re.findall(r"(?m)^[\s>*_-]*HANDOVER:[*_]*\s*([\w.-]+)", body):
                given[name] = max(night, given.get(name, ""))
    return given


def mac_prompt(name):
    """Copies a Mac task's prompt from the Mac mini into MAC_PROMPT_COPY; the copy's path, or None."""
    if not re.fullmatch(r"[\w.-]+", name):
        return None
    found = sh("ssh -o BatchMode=yes -o ConnectTimeout=10 trenton-mini 'cat %s' 2>/dev/null" % (MAC_PROMPT % name),
               timeout=30)
    if not found:
        return None
    with open(MAC_PROMPT_COPY, "w") as handle:
        handle.write(found + "\n")
    return MAC_PROMPT_COPY


def mac_locust_rows():
    """The Mac mini's runs of the local model's workers; none when it does not answer."""
    found = sh("ssh -o BatchMode=yes -o ConnectTimeout=10 trenton-mini 'cat %s' 2>/dev/null" % MAC_LOCUST_RUNS,
               timeout=30)
    rows = []
    for line in found.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def usage_spent(put):
    """The newest day Routine Usage counted: what routines spent, and the most costly first."""
    rows = records(USAGE_DAILY)
    put("\n## Claude usage by routine, from Routine Usage, most costly first\n")
    if not rows:
        put("- nothing counted yet")
        return
    day = rows[-1]
    week = rows[-7:]
    put("- %s: routines spent $%.2f of $%.2f in all (%s); not named to any routine $%.2f%s" % (
        day["day"], day["routines_total"], day["total"],
        "%.0f%%" % (100 * day["share"]) if day.get("share") is not None else "share unknown",
        day.get("unmatched", 0), "; machines not read: " + ", ".join(day["machines_missing"])
        if day.get("machines_missing") else ""))
    for name, used in sorted(day["routines"].items(), key=lambda kv: -kv[1]["usd"])[:15]:
        days = [r["routines"].get(name, {}).get("usd", 0) for r in week]
        put("  - %s: $%.2f in %d sessions, $%.2f on repair turns, $%.2f on runs that did not end ok; "
            "$%.2f a day over the last %d days" % (name, used["usd"], used["sessions"], used["repair_usd"],
                                                    used["failed_usd"], sum(days) / len(days), len(days)))
    for where, usd in (day.get("unmatched_by_folder") or {}).items():
        put("  - not named to a routine, %s: $%.2f" % (where, usd))


def locust_use(put):
    """What each routine handed to the local model's workers in the last 7 days, beside what it spent on Claude."""
    since = (datetime.datetime.now() - datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    used = {}
    for row in [r for path in LOCUST_RUNS for r in records(path)] + mac_locust_rows():
        if row.get("for") and row.get("at", "") >= since:
            found = used.setdefault(row["for"], {"runs": 0, "off": 0, "tasks": 0, "through": 0, "back": 0, "chars": 0})
            found["runs"] += 1
            found["off"] += not row.get("tries") and not row.get("failed")
            found["tasks"] += row["tasks"] if row.get("tries") else 0
            found["through"] += row["through"]
            found["back"] += row["sent_back"]
            found["chars"] += row.get("chars") or 0
    spent = {}
    for day in records(USAGE_DAILY)[-7:]:
        for name, cost in day["routines"].items():
            if not cost.get("cloud"):
                spent[name] = spent.get(name, 0) + cost["usd"]
    put("\n## Work handed to the local model, last 7 days (ROUTINES.md of the locust skill)\n")
    given, asked = recent_verdicts(), None
    for name in sorted(set(used) | set(spent), key=lambda n: -spent.get(n, 0)):
        found = used.get(name)
        if found:
            said = "%d runs, %d of %d tasks passed, %d sent back, %dk characters read for it, %d runs found the PC off" % (
                found["runs"], found["through"], found["tasks"], found["back"], found["chars"] // 1000, found["off"])
        elif name in given:
            said = "handed over none of it, and was given a verdict on %s" % given[name]
        else:
            said = "nothing handed over"
            if asked is None and spent.get(name, 0) > 0:
                asked = name
        put("- %s: %s; $%.2f on Claude" % (name, said, spent.get(name, 0)))
    if asked:
        copy = mac_prompt(asked)
        if copy:
            put("  - %s is a Mac task; its prompt, read from the Mac mini: %s" % (asked, copy))


def cut_reads(put):
    """Reads the workers began and did not finish in the last day. The PC being off leaves its parts open, not
    failed, so a failed part means the model was up and the read was cut, and the routine paid Claude to read
    it instead. More than CUT_MAX opens or adds to one tooling ticket; a clean day of reads closes it."""
    since = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
    rows = [r for r in records(LOCUST_RUNS[0]) if r.get("at", "") >= since]
    cut = [r for r in rows if r.get("failed")]
    why = collections.Counter()
    for r in cut:
        try:
            state = json.load(open(os.path.join(HOME, "Locust", r["run"], "state.json")))
        except (OSError, ValueError, KeyError):
            why["its run folder is gone"] += 1
            continue
        for part in state.values():
            if isinstance(part, dict) and part.get("status") == "failed":
                why[" ".join((part.get("why") or "no reason kept").split())[:120]] += 1
    put("\n## Worker reads cut short, last 24 hours\n")
    put("- %d of %d reads cut short%s" % (len(cut), len(rows), "".join(
        "\n  - %d parts: %s" % (n, w) for w, n in why.most_common(4))))
    repo = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", repo, "-l", "tooling", "--state", "open",
                                       "--limit", "1000", "--json", "number,title"], capture_output=True, text=True,
                                      timeout=60, check=True).stdout or "[]")
    have = next((i["number"] for i in found if i["title"] == CUT_TITLE), None)
    if not review_state.WRITING:
        return
    if len(cut) > CUT_MAX:
        body = ("%d of the %d reads handed to the local model's workers in the last day were cut short while the "
                "model was up, so each routine read that text on Claude instead. By routine: %s. Reasons, by parts: %s. "
                "Find why the model stops answering mid-read (the server, the part size or the tunnel) and fix it "
                "there, so a read handed over is a read done.") % (
            len(cut), len(rows), ", ".join("%s %d" % kv for kv in collections.Counter(
                r.get("for") or "a session" for r in cut).most_common()),
            "; ".join("%d: %s" % (n, w) for w, n in why.most_common(4)))
        if have:
            subprocess.run(["tickets", "issue", "comment", str(have), "-R", repo, "--body", "Still happening. " + body],
                           capture_output=True, text=True, timeout=60, check=True)
        else:
            subprocess.run(["tickets", "issue", "create", "-R", repo, "--label", "tooling", "--title", CUT_TITLE,
                            "--body", body], capture_output=True, text=True, timeout=60, check=True)
        put("- raised in the tooling queue")
    elif have and not cut and len(rows) >= CUT_CLEAN_RUNS:
        subprocess.run(["tickets", "issue", "close", str(have), "-R", repo, "--comment",
                        "No read was cut short in the last day, out of %d, so this is closed." % len(rows)],
                       capture_output=True, text=True, timeout=60, check=True)
        put("- the open ticket was closed after a clean day")
