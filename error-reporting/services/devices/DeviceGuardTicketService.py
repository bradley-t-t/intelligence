"""Hands findings that have stood too long, and that a reviewer may pass, to the ticket queue."""

import re
import subprocess

from DeviceGuardFindingUtility import LABELS

# A finding that has stood this long, and that safe.reviewed's rules let a reviewer pass, is handed to a
# reviewer outside the guard: one `tooling` ticket in the queue the Error Monitor works, which lands a
# known-safe line by pull request or says on the ticket why the finding is the owner's to judge. While
# its cause stands, nothing else but the owner's accept closes one, and old vendor tasks would hide a real
# new way in. A day is four runs, so what comes and goes by itself is not handed over, and a reviewer has
# it before three days without a clean run make the guard itself a stalled routine.
REVIEW_AFTER_SECONDS = 24 * 3600
TICKETS = "bradley-t-t/intelligence"

# What safe.reviewed lets a reviewer pass: a Windows program under Program Files (WindowsApps included,
# where the folder carries the publisher id) and a Mac app signed with a team id. Never an alert, a
# changed protection, an unsigned or ad-hoc app, or a path a user account can write; those stay the
# owner's alone.
REVIEWABLE = {
    "auto-services": re.compile(r'.+ -> "?C:\\Program Files( \(x86\))?\\.+'),
    "scheduled-tasks": re.compile(r'.+ -> "?C:\\Program Files( \(x86\))?\\.+'),
    "run-keys": re.compile(r'.+ -> "?C:\\Program Files( \(x86\))?\\.+'),
    "apps": re.compile(r"Applications/.+\.app \([A-Z0-9]{10}\)"),
}


def moved_job(key, finding, findings):
    """True when a new item carries the name of a job on jobs.reviewed that the device no longer has, in the
    same list: one of the owner's own programs that starts another way now, or something that took its name.
    It stays raised either way, and a reviewer is asked which it is."""
    list_name = key.split(":")[1]
    name, arrow, _ = finding.get("text", "").partition(": ")[2].partition(" -> ")
    gone = "names a %s this device no longer has: %s -> " % (LABELS.get(list_name, list_name), name)
    return bool(arrow) and any(k.startswith("job-gone:") and gone in f.get("text", "")
                               for k, f in findings.items())


def reviewable(key, finding, findings, now):
    """True when a finding has stood REVIEW_AFTER_SECONDS and its item is of a kind REVIEWABLE names or is a
    moved job. `findings` is every open finding on its device."""
    parts = key.split(":")
    if parts[0] != "new" or len(parts) < 3 or now - finding.get("since", now) < REVIEW_AFTER_SECONDS:
        return False
    pattern = REVIEWABLE.get(parts[1])
    item = finding.get("text", "").partition(": ")[2]
    return bool(pattern and pattern.fullmatch(item)) or moved_job(key, finding, findings)


def ask_review(state, config, now):
    """Opens one `tooling` ticket naming each reviewable finding no ticket has named yet, or comments the
    new ones on the ticket still open, and remembers what it asked so a finding is handed over once.
    Returns the text of a problem when the ticket could not be written, which the run raises."""
    devices = state.get("devices", {})
    review = state.setdefault("review", {"ticket": 0, "asked": []})
    current = {"%s|%s" % (name, key) for name, entry in devices.items() for key in entry.get("findings", {})}
    # A finding that cleared or was accepted is forgotten, so the list holds only what is open.
    review["asked"] = [k for k in review.get("asked", []) if k in current]
    due = sorted("%s|%s" % (name, key) for name, entry in devices.items()
                 for key, finding in entry.get("findings", {}).items()
                 if reviewable(key, finding, entry["findings"], now)
                 and "%s|%s" % (name, key) not in review["asked"])
    if not due:
        return None
    lines = []
    for ref in due:
        name, key = ref.split("|", 1)
        finding = devices[name]["findings"][key]
        lines.append("- %s, %d days: `%s`" % (name, (now - finding["since"]) // 86400, finding["text"]))
    tickets = config.get("tickets", TICKETS)
    open_ticket = 0
    if review.get("ticket"):
        seen = subprocess.run(["tickets", "issue", "view", str(review["ticket"]), "--repo", tickets, "--json",
                               "state", "--jq", ".state"], capture_output=True, text=True, timeout=60)
        if seen.returncode == 0 and seen.stdout.strip() == "OPEN":
            open_ticket = review["ticket"]
    body = ("These Device Guard findings have stood for over a day, and each is of a kind a reviewer "
            "may pass:\n\n%s\n\nFor each, decide whether it is safe by the rules at the top "
            "of `error-reporting/constants/devices/safe.reviewed`: pass a publisher only by a path or a "
            "signature a stranger cannot take, let a version number vary, and keep the list under its cap, "
            "with a new line replacing the weakest. An item that carries the name of a job on "
            "`error-reporting/constants/devices/jobs.offpi` the device no longer has goes there instead, in "
            "that job's place, and only once the program on the device is proved to be the owner's own build: "
            "the same files as the project's release, or signed with the owner's team id. "
            "Land the lines for the safe ones in one pull request. "
            "For any that is not plainly safe, add no line and say on this ticket why it is left for the "
            "owner. The guard asks about each finding once; the next run after the pull request installs "
            "prints each one as passed by the known-safe list.\n" % "\n".join(lines))
    if open_ticket:
        done = subprocess.run(["tickets", "issue", "comment", str(open_ticket), "--repo", tickets,
                               "--body-file", "-"], input=body, capture_output=True, text=True, timeout=60)
    else:
        title = "Device Guard: %d finding(s) standing over a day need a reviewer" % len(due)
        done = subprocess.run(["tickets", "issue", "create", "--repo", tickets, "--label", "tooling", "--title",
                               title, "--body-file", "-"], input=body, capture_output=True, text=True,
                              timeout=60)
        found = re.search(r"/issues/(\d+)", done.stdout)
        if done.returncode == 0 and found:
            review["ticket"] = int(found.group(1))
    if done.returncode != 0:
        return "The ticket handing standing findings to a reviewer could not be written: %s" % (
            done.stderr.strip()[-200:] or "tickets exited %d" % done.returncode)
    review["asked"] += due
    print("device guard: asked a reviewer about %d standing finding(s) on ticket #%d" % (
        len(due), open_ticket or review["ticket"]))
    return None
