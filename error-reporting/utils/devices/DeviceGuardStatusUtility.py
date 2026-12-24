"""The guard's one status line, built from kinds of finding and never from what a device printed."""

from DeviceGuardFindingUtility import LABELS

# The facts the probes report. The status line names only these and the LABELS above,
# so a device's probe output can never put its own words, or an address, in the line.
FACTS = {"sip", "gatekeeper", "filevault", "firewall", "xprotect-updates", "security-updates",
         "remote-login", "defender", "realtime-protection", "tamper-protection", "firewall-domain",
         "firewall-private", "firewall-public", "uac", "bitlocker"}

# The routine ledger keeps 160 characters of a status line's reason.
STATUS_MAX = 160


def kind_of(key):
    """A finding's kind for the status line: never its text, which can hold an address or a name."""
    if key.startswith("new:"):
        return LABELS.get(key.split(":")[1], "other")
    if key.startswith("fact:"):
        return "%s changed" % key[5:] if key[5:] in FACTS else "other"
    return {"alert": "alert", "unreachable": "unreachable", "guard-error": "guard error",
            "back": "retired device answering again",
            "cron-gone": "reviewed crontab line gone", "unit-gone": "reviewed startup unit gone",
            "job-gone": "reviewed job gone", "safe-list": "known-safe list fault",
            "sunday-repo": "Sunday repository unread", "review-ask": "reviewer ticket failed",
            "removed-sweep": "removed sweep failed"}.get(
        key.split(":")[0], "other")


def status_line(devices, before, now):
    """The run's one ROUTINE-STATUS line, findings this run opened first. With none new, a finding still
    open from an earlier run keeps it at attention, so its ticket stays open until accepted or cleared."""
    reached = sum(1 for e in devices.values() if e.get("last_ok") == now)
    counts, standing = {}, {}
    for name, entry in sorted(devices.items()):
        for key in entry.get("findings", {}):
            label = "%s %s" % (name, kind_of(key))
            standing[label] = standing.get(label, 0) + 1
            if key not in before.get(name, set()):
                counts[label] = counts.get(label, 0) + 1
    if counts:
        head = "ROUTINE-STATUS: attention %d new: " % sum(counts.values())
    elif standing:
        # routine-deliver.py reads this line as the same complaint and holds its repeat emails.
        counts = standing
        head = "ROUTINE-STATUS: attention %d still open, none new, until accepted or cleared: " % sum(
            counts.values())
    else:
        return "ROUTINE-STATUS: ok checked %d of %d devices, 0 open" % (reached, len(devices))
    parts = ["%s %d" % pair for pair in sorted(counts.items())]
    body = ", ".join(parts)
    while len(head + body) > STATUS_MAX and len(parts) > 1:
        parts.pop()
        body = ", ".join(parts) + ", more in show"
    return (head + body)[:STATUS_MAX]
