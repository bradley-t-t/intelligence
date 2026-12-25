"""Turns one device's reading into findings: each keyed so it keeps its key, less what a reviewed list passes."""

import getpass
import hashlib
import ipaddress
import re

# How a list is named in a finding.
LABELS = {
    "launch-jobs": "launch job", "login-items": "login item", "user-services": "background service",
    "users": "user account", "admins": "administrator", "authorized-keys": "SSH key",
    "sudoers.d": "sudo rule", "profiles": "configuration profile", "hosts": "hosts file entry",
    "apps": "app", "chrome-extensions": "Chrome extension", "hidden-executables": "hidden program",
    "cron": "scheduled job", "startup": "startup unit", "listening": "program open to the network",
    "ssh-logins": "SSH login source", "temp-executables": "program in a temp folder",
    "run-keys": "startup entry", "startup-folder": "Startup folder item", "scheduled-tasks": "scheduled task",
    "auto-services": "service", "defender-exclusions": "Defender exclusion", "threats": "Defender detection",
    "funnel": "Tailscale Funnel route",
}

# Lists where Windows names one entry with a fresh {GUID} each time it recreates it: the SoftLanding and
# ActionCenter tasks under a user's SID, and Edge's msedge_cleanup_{...} startup entry. The finding is
# keyed with the GUID left out, so the same entry under a new id keeps its key and its age, and is not
# raised as new every run; the item itself is still a finding until it is accepted or passed.
ROTATING_ID_LISTS = {"scheduled-tasks", "run-keys"}
ROTATING_ID = re.compile(r"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}")

# Lists the probe reads over a window, not as they stand: a login source quiet
# for the 7 days the probe looks back is not gone, so it never leaves the baseline.
WINDOWED = {"ssh-logins"}
# The probe and the reviewed copy each cut a crontab line at 160 characters before its spaces are folded,
# so a line spaced differently is cut at a different place: compare the folded lines short of that cut.
CRON_FOLDED_CHARS = 150


def cron_key(line):
    """A crontab line with its runs of spaces folded to one, so spacing alone never makes a line new."""
    return " ".join(line.split())[:CRON_FOLDED_CHARS]


def digest(text):
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def alert_key(text):
    """An alert's key ignores its numbers, so one that counts days is one finding, not one a day."""
    return "alert:%s" % digest(re.sub(r"\d+", "#", text))


def item_key(list_name, item):
    """A new item's key: its digest, with a rotating GUID left out where ROTATING_ID_LISTS names the list."""
    if list_name in ROTATING_ID_LISTS:
        item = ROTATING_ID.sub("{id}", item)
    return "new:%s:%s" % (list_name, digest(item))


def rekeyed(findings):
    """A device's open findings with alerts under alert_key and new items under item_key, which reads
    older keys the same way."""
    def key_of(k, v):
        if k.startswith("alert:"):
            return alert_key(v.get("text", ""))
        parts = k.split(":")
        if parts[0] == "new" and len(parts) >= 3 and parts[1] in ROTATING_ID_LISTS:
            return item_key(parts[1], v.get("text", "").partition(": ")[2])
        return k
    return {key_of(k, v): v for k, v in findings.items()}


def in_prefixes(network, prefixes):
    """True when a login source's network sits inside one of the prefixes config.json names as home.
    The prefix is read from the config and never hardcoded: the home IPv6 /64 rotates, so no fixed
    pattern can name it, and a prefix shorter than a /64 covers it as it moves."""
    try:
        source = ipaddress.ip_network(network, strict=False)
    except ValueError:
        return False
    for prefix in prefixes:
        try:
            home = ipaddress.ip_network(prefix, strict=False)
        except ValueError:
            continue
        if source.version == home.version and source.subnet_of(home):
            return True
    return False


def named_pass(list_name, item, patterns, home_prefixes):
    """The name of the rule that passes this item, or None when no rule does. Every pass is named, so
    the run prints and counts it: a finding that stopped being raised silently is a check nobody can
    see has gone, and a pass nobody can count is one nobody can tell has grown."""
    if any(pattern.fullmatch(item) for pattern in patterns):
        return "known-safe list"
    if list_name == "ssh-logins" and home_prefixes:
        _, found, source = item.partition(" from ")
        if found and in_prefixes(source, home_prefixes):
            return "home network prefix"
    return None


def assess(entry, lists, facts, alerts, reviewed=None, units=None, jobs=None, safe=None,
           home_prefixes=(), passed=None, sunday=None):
    """Every finding for one device this run, keyed so a finding keeps its key. `reviewed` and `units`
    are the reviewed crontab copy and startup units for this machine, None for every other device. `safe`
    is what reviewed_safe gives for this device: a new item a reviewer passed there is not a finding,
    `home_prefixes` is what config.json names as the owner's own networks, and every pass a rule
    makes is appended to `passed` by the name of the rule that made it. `sunday` is what the Sunday
    repository installs on this device, from sunday_installs, by list."""
    baseline = entry.get("baseline")
    if baseline is None:
        baseline = {"lists": {k: sorted(v) for k, v in lists.items()}, "facts": dict(facts)}
        entry["baseline"] = baseline

    findings = {}
    for list_name, items in lists.items():
        base = set(baseline["lists"].get(list_name, []))
        known = set(base)
        # A line in crontab.reviewed (installed from main) landed through a pull request, so it is not a
        # finding; a live line missing from it is one.
        if list_name == "cron" and reviewed is not None:
            folded = {cron_key(line) for line in reviewed}
            known |= {item for item in items if cron_key(item) in folded}
        # The same for a systemd service or timer enabled at boot that units.reviewed lists.
        if list_name == "startup" and units is not None:
            known |= units
        # And for a job one of the owner's own systems put on the device, on jobs.reviewed: `jobs` is
        # what that list holds for this device.
        if jobs:
            known |= jobs["lists"].get(list_name, set())
        patterns = (safe or ({}, []))[0].get(list_name, [])
        for item in sorted(items - known):
            # A reviewer outside the guard passed this item by a pull request, or a rule recognises
            # the owner's own network, so it does not stand among the findings and hide a real new
            # way in. Which rule passed it is recorded, so the run says so and counts it.
            rule = ("Sunday repository" if item in (sunday or {}).get(list_name, ())
                    else named_pass(list_name, item, patterns, home_prefixes))
            if rule:
                if passed is not None:
                    passed.append("%s passed this %s: %s" % (
                        rule, LABELS.get(list_name, list_name), item))
                continue
            key = item_key(list_name, item)
            # Two live entries differing only by GUID are both raised, never folded into one.
            if key in findings:
                key = "new:%s:%s" % (list_name, digest(item))
            findings[key] = "New %s: %s" % (LABELS.get(list_name, list_name), item)
        # A dropped item is news again when it returns. Only lists the probe returned, so a failed
        # read can't empty the baseline; reviewed copies never enter it.
        if items and base - items and list_name not in WINDOWED:
            baseline["lists"][list_name] = sorted(base & items)
    for fact_name, value in facts.items():
        was = baseline["facts"].get(fact_name)
        if was is None:
            baseline["facts"][fact_name] = value
        elif was != value:
            findings["fact:%s" % fact_name] = "%s changed from %s to %s" % (fact_name, was, value)
    # A copy line the crontab no longer has is a finding too, so the copy is kept to what really runs.
    if reviewed is not None and "cron" in lists:
        # Only this account's lines: the copy is its crontab, not root's or /etc/cron.d.
        own = {cron_key(item) for item in lists["cron"] if item.startswith(getpass.getuser() + ": ")}
        for item in sorted(line for line in reviewed if cron_key(line) not in own):
            findings["cron-gone:%s" % digest(item)] = (
                "The reviewed crontab copy lists a line the crontab no longer has: %s" % item)
    # So is a unit units.reviewed lists that is no longer enabled.
    if units is not None and lists.get("startup"):
        for unit in sorted(units - lists["startup"]):
            findings["unit-gone:%s" % digest(unit)] = (
                "The reviewed startup units list a unit that is no longer enabled: %s" % unit)
    # A job jobs.reviewed lists that the device no longer has, or an alert it lists that is no longer
    # raised, is a finding too, so the list is kept to what is really there.
    if jobs:
        for list_name, items in sorted(jobs["lists"].items()):
            if list_name in lists:
                for item in sorted(items - lists[list_name]):
                    findings["job-gone:%s" % digest(list_name + item)] = (
                        "The reviewed list of the owner's jobs names a %s this device no longer has: %s"
                        % (LABELS.get(list_name, list_name), item))
        for text in sorted(jobs["alerts"] - set(alerts)):
            findings["job-gone:%s" % digest("alert" + text)] = (
                "The reviewed list of the owner's jobs names an alert this device no longer raises: %s" % text)
    for text in (safe or ({}, []))[1]:
        findings["safe-list:%s" % digest(text)] = text
    accepted = entry.get("accepted_alerts", {})
    for text in alerts:
        if jobs and text in jobs["alerts"]:
            continue
        if alert_key(text) not in accepted:
            findings[alert_key(text)] = text
    # An accepted alert that stops being raised is forgotten, so its return is news again.
    entry["accepted_alerts"] = {k: v for k, v in accepted.items() if k in {alert_key(t) for t in alerts}}
    return findings
