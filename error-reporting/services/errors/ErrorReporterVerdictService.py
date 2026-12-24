"""Holds back errors whose ticket ruled them out, and keeps that ledger in step with the tickets."""

import json
import os
import re
import threading
import time

import tickets
from ErrorReporterConfig import BASE, CONFIG
from ErrorReporterHistoryService import note_release, note_verdict

DISMISSED_PATH = os.path.join(BASE, "dismissed.json")
DISMISSED_LOCK = threading.Lock()
# Errors already judged not the site's fault are held back, and let through again only if they
# recur often enough to deserve another look.
RECUR_THRESHOLD = 10
RECUR_WINDOW = 86400
# An entry only ever leaves when its ticket is reopened or relabelled, so without this the ledger
# only grows, and the whole of it is read on every report. A verdict on an error nobody has met for
# three months is holding nothing back: it goes, and the error files fresh if it ever returns. The
# verdicts themselves are not lost with it - history.json keeps every one, and that is what writes
# the `## Previously` block. Disk Upkeep's caps.json carries the matching row for this file.
DISMISSED_MAX_AGE = 90 * 86400


def read_dismissed():
    try:
        with open(DISMISSED_PATH) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def prune_dismissed(ledger):
    """Drops the verdict on every error nobody has met in DISMISSED_MAX_AGE, in place. Returns how
    many went. An entry's age is the later of its ruling and its last recurrence, so one that keeps
    arriving is never dropped while it does."""
    cutoff = time.time() - DISMISSED_MAX_AGE
    stale = [fingerprint for fingerprint, entry in ledger.items()
             if max(entry.get("at") or 0, entry.get("first_recurrence") or 0) < cutoff]
    for fingerprint in stale:
        del ledger[fingerprint]
    return len(stale)


def write_dismissed(ledger):
    # Every change to the ledger comes through here, so this is the one place the pruning has to be
    # for the file to shrink at all: a cap row on a file nothing prunes is half a fix.
    dropped = prune_dismissed(ledger)
    tmp_path = DISMISSED_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(ledger, handle, indent=2)
    os.replace(tmp_path, DISMISSED_PATH)
    if dropped:
        print("dropped %d hold-back verdict(s) on errors not seen in %d days"
              % (dropped, DISMISSED_MAX_AGE // 86400))


def fingerprint_of(title):
    match = re.search(r"\(fp:([0-9a-f]+)\)", title or "")
    return match.group(1) if match else None


def record_verdict(issue):
    """Keeps the ledger in step with the tickets: a no-defect close adds the fingerprint, and a
    reopen, fix or relabel takes it back out."""
    fingerprint = fingerprint_of(issue.get("title"))
    if not fingerprint:
        return
    labels = {label.get("name") for label in issue.get("labels", [])}

    # Keep every verdict: a fix that did not hold matters as much as a wrong dismissal.
    for name in ("resolved", "no-defect", "unresolved"):
        if name in labels:
            note_verdict(fingerprint, issue.get("number"), name)
            break
    else:
        note_verdict(fingerprint, issue.get("number"), None)

    dismissed = issue.get("state") == "closed" and "no-defect" in labels
    with DISMISSED_LOCK:
        ledger = read_dismissed()
        if dismissed:
            entry = ledger.get(fingerprint, {})
            if entry.get("issue") == issue.get("number"):
                # Already recorded; rewriting it every sweep would bury the verdicts that changed.
                return
            entry.update({"issue": issue.get("number"), "at": time.time()})
            entry.setdefault("recurrences", 0)
            ledger[fingerprint] = entry
            write_dismissed(ledger)
            print("fp:%s ruled out by issue #%s" % (fingerprint, issue.get("number")))
        elif fingerprint in ledger:
            del ledger[fingerprint]
            write_dismissed(ledger)
            print("fp:%s no longer ruled out" % fingerprint)


# The webhook is a hand-made repo setting no rebuild restores, so verdicts are also read on a timer;
# the hook is only the fast path.
VERDICT_SWEEP_SECONDS = 300
VERDICT_SWEEP_LOOKBACK = 14 * 86400


def sweep_verdicts(since):
    """Records the verdict on every ticket touched since `since`; returns how many it read."""
    repo = CONFIG["errors_repo"]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))
    read = 0
    for page in range(1, 6):
        # Oldest first, so where one fingerprint carries several tickets the
        # newest verdict is the one that ends up on the ledger.
        batch = tickets.request("GET", "/repos/%s/issues?state=all&since=%s&sort=updated"
                               "&direction=asc&per_page=100&page=%d" % (repo, stamp, page))
        for issue in batch:
            if "pull_request" in issue:
                continue
            record_verdict(issue)
            read += 1
        if len(batch) < 100:
            break
    return read


def keep_verdicts_current():
    """Walks the ticket repository for closures the hook never delivered."""
    since = time.time() - VERDICT_SWEEP_LOOKBACK
    while True:
        started = time.time()
        try:
            read = sweep_verdicts(since)
            # The next window overlaps this one, so a ticket closed while the
            # sweep was running is read again rather than stepped over.
            since = started - VERDICT_SWEEP_SECONDS
            print("verdict sweep read %d ticket(s)" % read)
            # A quiet stretch writes the ledger at no other point, so the sweep compacts it too and
            # the file cannot sit over its cap waiting for the next no-defect close.
            with DISMISSED_LOCK:
                ledger = read_dismissed()
                if prune_dismissed(ledger):
                    write_dismissed(ledger)
        except Exception as error:
            print("verdict sweep failed: %s" % error)
        time.sleep(VERDICT_SWEEP_SECONDS)


def held_back(fingerprint):
    """True when this error was ruled out and has not earned a second look. It writes: each call
    counts a recurrence, and RECUR_THRESHOLD in RECUR_WINDOW drops the entry. Call once per report."""
    released = False
    with DISMISSED_LOCK:
        ledger = read_dismissed()
        entry = ledger.get(fingerprint)
        if not entry:
            return False
        now = time.time()
        first = entry.get("first_recurrence")
        if not first or now - first > RECUR_WINDOW:
            entry["first_recurrence"] = now
            entry["recurrences"] = 1
        else:
            entry["recurrences"] = entry.get("recurrences", 0) + 1
        if entry["recurrences"] >= RECUR_THRESHOLD:
            # Often enough for another look: let it through once and restart the count.
            # Only the hold-back entry goes; the history stays for the new ticket.
            del ledger[fingerprint]
            released = True
        else:
            ledger[fingerprint] = entry
        write_dismissed(ledger)

    # Outside the ledger lock, so the two files are never held at once and the
    # order they are taken in cannot matter.
    if released:
        note_release(fingerprint)
        print("fp:%s recurred %d times since it was ruled out; filing again"
              % (fingerprint, RECUR_THRESHOLD))
        return False
    print("fp:%s held back (ruled out in #%s, %d recurrence(s) since)"
          % (fingerprint, entry.get("issue"), entry["recurrences"]))
    return True
