"""Every ticket and verdict an error's fingerprint has had, kept in history.json for its next ticket."""

import json
import os
import threading
import time

from ErrorReporterConfig import BASE

# Every verdict a fingerprint's tickets reached, kept while it keeps arriving and written into the
# ticket body: the count is what tells a real defect from a one-off network blip.
HISTORY_PATH = os.path.join(BASE, "history.json")
HISTORY_LOCK = threading.Lock()
# How long a lost file seen by one visitor waits for a second before the count starts over.
SECOND_VISITOR_SECONDS = 14 * 86400
# How many prior tickets to name before the list stops being worth reading.
HISTORY_LIST_CAP = 12


def read_history():
    try:
        with open(HISTORY_PATH) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def write_history(history):
    tmp_path = HISTORY_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(history, handle, indent=2)
    os.replace(tmp_path, HISTORY_PATH)


def note_report(fingerprint):
    """Counts one arrival of this error, filed or held back. Call once per report on the dispatch
    path, so the total is how often visitors really meet it."""
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        entry["reports"] = entry.get("reports", 0) + 1
        entry["last_seen"] = time.time()
        entry.setdefault("first_seen", entry["last_seen"])
        entry.setdefault("filings", [])
        write_history(history)


def first_visitor(fingerprint, visitor):
    """Whether only one visitor has met this error in SECOND_VISITOR_SECONDS. `visitor` is a keyed hash of the
    address, never the address, and it is dropped once a second one arrives."""
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        seen, now = entry.get("visitor") or {}, time.time()
        alone = seen.get("id") == visitor or now - (seen.get("at") or 0) > SECOND_VISITOR_SECONDS
        if alone:
            entry["visitor"] = {"id": visitor, "at": now}
        else:
            entry.pop("visitor", None)
        write_history(history)
    return alone


def note_filing(fingerprint, issue_number):
    """Records that this fingerprint produced a ticket."""
    if not issue_number:
        return
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        filings = entry.setdefault("filings", [])
        if not any(filing.get("issue") == issue_number for filing in filings):
            filings.append({"issue": issue_number, "at": time.time(), "verdict": None})
        # Restart the report count, so the next ticket carries reports since the last verdict.
        entry["reports_at_filing"] = entry.get("reports", 0)
        write_history(history)


def note_verdict(fingerprint, issue_number, verdict):
    """Records what a ticket concluded, creating the fingerprint's history if it has none, so the
    verdict sweep can backfill from the tickets alone."""
    if not issue_number:
        return
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        filings = entry.setdefault("filings", [])
        for filing in filings:
            if filing.get("issue") == issue_number:
                if filing.get("verdict") != verdict:
                    filing["verdict"] = verdict
                    write_history(history)
                return
        filings.append({"issue": issue_number, "at": time.time(), "verdict": verdict})
        filings.sort(key=lambda filing: filing.get("issue") or 0)
        write_history(history)


def note_release(fingerprint):
    """Records that the recurrence threshold let this error file again."""
    with HISTORY_LOCK:
        history = read_history()
        entry = history.setdefault(fingerprint, {})
        entry["released"] = entry.get("released", 0) + 1
        write_history(history)


def history_note(fingerprint):
    """The prior tickets on this fingerprint, as a block for the ticket body.
    Empty for a first sighting."""
    with HISTORY_LOCK:
        entry = read_history().get(fingerprint) or {}
    filings = [filing for filing in entry.get("filings", []) if filing.get("issue")]
    if not filings:
        return ""

    numbers = [filing["issue"] for filing in filings]
    shown = numbers[-HISTORY_LIST_CAP:]
    listed = ", ".join("#%d" % number for number in shown)
    if len(numbers) > len(shown):
        listed = "%s, and %d older" % (listed, len(numbers) - len(shown))

    lines = ["## Previously",
             "",
             "This error has been filed %d time%s before: %s."
             % (len(numbers), "" if len(numbers) == 1 else "s", listed)]

    tally = {}
    for filing in filings:
        verdict = filing.get("verdict") or "still open"
        tally[verdict] = tally.get(verdict, 0) + 1
    counted = ", ".join("%d %s" % (count, verdict)
                        for verdict, count in sorted(tally.items(), key=lambda item: -item[1]))
    lines.append("Those closed: %s." % counted)

    since = entry.get("reports", 0) - entry.get("reports_at_filing", 0)
    if since > 0:
        # A floor: the rate limit, cooldown and cap turn reports away before they are counted.
        lines.append("Reports of it since the last of those was filed: %d, and that is a floor "
                     "- a burst from one visitor counts once and the rate limits drop the rest."
                     % since)

    fixed = [filing["issue"] for filing in filings if filing.get("verdict") == "resolved"]
    if fixed:
        lines.append("")
        if len(fixed) == 1:
            shipped = "A fix shipped in #%d and was verified live" % fixed[0]
            read = "its conclusion"
        else:
            shipped = ("%d separate tickets shipped a fix and verified it live, most recently #%d"
                       % (len(fixed), fixed[-1]))
            read = "their conclusions"
        lines.append("This has been fixed before and has come back. %s. Whatever is wrong now, "
                     "the answer is not that fix again: read %s and find out why it did not "
                     "hold." % (shipped, read))

    dismissed = [filing for filing in filings if filing.get("verdict") == "no-defect"]
    if dismissed:
        lines.append("")
        lines.append("%d earlier ticket%s closed no-defect, so the transient explanation has "
                     "already been tried and the error came back anyway. Repeats are the "
                     "evidence a single report cannot carry: these are separate visitors on "
                     "separate connections meeting the same file, and a blip does not choose "
                     "one file and stay on it. Closing this no-defect again needs an "
                     "explanation of why this asset in particular keeps failing while the site "
                     "is correct - not that it answers when you fetch it now."
                     % (len(dismissed), "" if len(dismissed) == 1 else "s"))

    return "\n".join(lines) + "\n"
