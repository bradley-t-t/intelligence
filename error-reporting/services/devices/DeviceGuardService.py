#!/usr/bin/env python3
"""Checks every device for a new way in (launch jobs, boot units, accounts, keys) and its defenses.
A new or still-open finding ends the run with `attention`; `show` lists them, only the owner runs `accept`."""

import fcntl
import getpass
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
STATE_PATH = os.path.join(BASE, "state.json")
REVIEWED_CRON_PATH = os.path.join(BASE, "crontab.reviewed")
REVIEWED_UNITS_PATH = os.path.join(BASE, "units.reviewed")
REVIEWED_JOBS_PATH = os.path.join(BASE, "jobs.reviewed")
REVIEWED_SAFE_PATH = os.path.join(BASE, "safe.reviewed")
PROBES = {"mac": "probe_mac.sh", "linux": "probe_linux.sh", "windows": "probe_windows.ps1"}
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15"]
REMOTE_PS1 = "device-guard-probe.ps1"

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
}

# The facts the probes report. The status line names only these and the LABELS above,
# so a device's probe output can never put its own words, or an address, in the line.
FACTS = {"sip", "gatekeeper", "filevault", "firewall", "xprotect-updates", "security-updates",
         "remote-login", "defender", "realtime-protection", "tamper-protection", "firewall-domain",
         "firewall-private", "firewall-public", "uac", "bitlocker"}

# The routine ledger keeps 160 characters of a status line's reason.
STATUS_MAX = 160

# Entries Windows writes and removes by itself on every restart.
TRANSIENT_PREFIXES = {"run-keys": ("Application Restart #",)}

# Lists where Windows names one entry with a fresh {GUID} each time it recreates it: the SoftLanding and
# ActionCenter tasks under a user's SID, and Edge's msedge_cleanup_{...} startup entry. The finding is
# keyed with the GUID left out, so the same entry under a new id keeps its key and its age, and is not
# raised as new every run; the item itself is still a finding until it is accepted or passed.
ROTATING_ID_LISTS = {"scheduled-tasks", "run-keys"}
ROTATING_ID = re.compile(r"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}")

# Lists the probe reads over a window, not as they stand: a login source quiet
# for the 7 days the probe looks back is not gone, so it never leaves the baseline.
WINDOWED = {"ssh-logins"}

# How many windowed findings a device remembers having raised, newest kept.
SEEN_CAP = 200

# The probe keeps this many characters of a crontab line, after "<account>: ".
CRON_CHARS = 160

# A device that has not answered for this long is retired rather than kept as a finding nobody can
# retire: only the owner may run `accept`, so a server that is gone sat unread for 887 hours and
# counted as attention on every run. A retired device is still probed every run and its return is a
# finding of its own, so nothing is hidden by retiring one - what stops is a machine that no longer
# exists taking a line in a list the owner has to read.
RETIRE_AFTER_HOURS = 21 * 24

# How many patterns safe.reviewed may hold before the guard raises the list itself, so passing findings
# cannot grow into a second baseline nobody reads.
SAFE_CAP = 40

# A daily scan, not one every run.
PATCH_EVERY_SECONDS = 20 * 3600

# How many passes a device remembers, so a run can print and count every one of them.
PASSED_CAP = 100

# The Pi's checkout of the Sunday repository, which its voice autodeploy keeps on main. A unit file in
# its deploy/ folder and a scheduled task its code registers landed through that repository's pull
# requests, so they are the owner's own installs, read from main on every run rather than copied here
# by hand. config.json may name another path as "sunday_checkout".
SUNDAY_CHECKOUT = os.path.expanduser("~/voice-src/Sunday")

# A finding that has stood this long, and that safe.reviewed's rules let a reviewer pass, is handed to a
# reviewer outside the guard: one `tooling` ticket in the queue the Error Monitor works, which lands a
# known-safe line by pull request or says on the ticket why the finding is the owner's to judge. Only the
# owner's accept closed a finding before, so vendor tasks stood for months beside any real new way in.
REVIEW_AFTER_SECONDS = 7 * 24 * 3600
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


def load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
    os.replace(tmp_path, STATE_PATH)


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


def parse(output):
    """The probe's lines as lists, facts, infos and alerts."""
    lists, facts, infos, alerts = {}, {}, {}, []
    for raw in output.splitlines():
        line = raw.rstrip("\r")
        kind, _, rest = line.partition(" ")
        if kind == "@alert" and rest:
            alerts.append(rest)
            continue
        name, _, value = rest.partition(" ")
        if not name:
            continue
        if kind == "@list":
            if any(value.startswith(p) for p in TRANSIENT_PREFIXES.get(name, ())):
                continue
            lists.setdefault(name, set()).add(value)
        elif kind == "@fact":
            facts[name] = value
        elif kind == "@info":
            infos[name] = value
    return lists, facts, infos, alerts


def run_probe(device, patch):
    """Runs one device's probe and returns its output, or raises with the reason."""
    kind = device["kind"]
    script_path = os.path.join(BASE, PROBES[kind])
    timeout = device.get("timeout_seconds", 2400 if patch else 600)
    if kind == "windows":
        copy = subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                               script_path, "%s:%s" % (device["ssh"], REMOTE_PS1)],
                              capture_output=True, text=True, timeout=120)
        if copy.returncode != 0:
            raise RuntimeError((copy.stderr or "scp failed").strip()[-300:])
        command = "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File %s%s" % (
            REMOTE_PS1, " patch" if patch else "")
        result = subprocess.run(SSH + [device["ssh"], command], capture_output=True, text=True,
                                timeout=timeout)
    else:
        with open(script_path) as handle:
            script = handle.read()
        shell = "bash -s" if kind == "mac" else "sh -s"
        argv = shell.split() if device.get("local") else SSH + [device["ssh"], shell]
        result = subprocess.run(argv, input=script, capture_output=True, text=True, timeout=timeout)
    if "@" not in result.stdout:
        raise RuntimeError((result.stderr or "the probe printed nothing (exit %d)" % result.returncode).strip()[-300:])
    return result.stdout


def reviewed_cron():
    """The reviewed crontab copy as the probe writes its lines ("<account>: <line>"), or None when
    there is no copy. Comments, blank lines and VAR= lines are left out, as the probe leaves them."""
    try:
        with open(REVIEWED_CRON_PATH) as handle:
            raw = handle.read().splitlines()
    except OSError:
        return None
    account = getpass.getuser()
    lines = set()
    for line in raw:
        line = line.strip()
        if not line or line.startswith("#") or re.match(r"^[A-Z_]+=", line):
            continue
        lines.add("%s: %s" % (account, line[:CRON_CHARS]))
    return lines


def reviewed_units():
    """The reviewed startup units, one unit name a line, or None when there is no copy."""
    try:
        with open(REVIEWED_UNITS_PATH) as handle:
            raw = handle.read().splitlines()
    except OSError:
        return None
    return {line.strip() for line in raw if line.strip() and not line.strip().startswith("#")}


def reviewed_jobs(device):
    """The owner's own jobs on one device as {"lists": {list: items}, "alerts": texts}, read from the
    reviewed list, or None when there is no list."""
    try:
        with open(REVIEWED_JOBS_PATH) as handle:
            raw = handle.read().splitlines()
    except OSError:
        return None
    jobs = {"lists": {}, "alerts": set()}
    for line in raw:
        # "<device>\t<list or alert>\t<item as the probe prints it>"; items match whole, so a listed job
        # that starts running something else is news again.
        parts = line.split("\t")
        if len(parts) != 3 or line.startswith("#") or parts[0] != device:
            continue
        if parts[1] == "alert":
            jobs["alerts"].add(parts[2])
        else:
            jobs["lists"].setdefault(parts[1], set()).add(parts[2])
    return jobs


def reviewed_safe(device):
    """The known-safe patterns for one device as ({list: [compiled patterns]}, problems), read from the
    reviewed list a pull request lands, or ({}, []) when there is none. A line that does not compile, and a
    list past SAFE_CAP, are problems the run raises rather than skips."""
    try:
        with open(REVIEWED_SAFE_PATH) as handle:
            raw = handle.read().splitlines()
    except OSError:
        return {}, []
    patterns, problems, count = {}, [], 0
    for line in raw:
        # "<device>\t<list>\t<pattern>\t<why>"; the pattern must match the whole item.
        parts = line.split("\t")
        if line.startswith("#") or len(parts) != 4:
            continue
        count += 1
        if parts[0] != device or count > SAFE_CAP:
            continue
        try:
            patterns.setdefault(parts[1], []).append(re.compile(parts[2]))
        except re.error:
            problems.append("The reviewed list of known-safe findings has a pattern that does not compile: %s"
                            % parts[2][:80])
    if count > SAFE_CAP:
        problems.append("The reviewed list of known-safe findings holds %d patterns, over its cap of %d; "
                        "the ones past the cap are not used" % (count, SAFE_CAP))
    return patterns, problems


def sunday_installs(checkout=SUNDAY_CHECKOUT):
    """What the Sunday repository installs, read from the commit its checkout is on, as
    ({"startup": units on the Pi, "scheduled-tasks": tasks on a Windows PC}, problems). Only committed
    files are read, so nothing written into the checkout outside a pull request is passed. A checkout
    that cannot be read is a problem the run raises, so the pass cannot stop with nobody told."""
    def git(*args):
        return subprocess.run(["git", "-C", checkout] + list(args), capture_output=True, text=True,
                              timeout=60)
    installs = {"startup": set(), "scheduled-tasks": set()}
    units = git("ls-files", "--", "deploy/*.service", "deploy/*.timer")
    if units.returncode != 0:
        return installs, ["The Sunday repository's checkout on the Pi could not be read, so its own "
                          "installs are not told apart: %s" % (units.stderr.strip()[-200:] or checkout)]
    installs["startup"] = {os.path.basename(path) for path in units.stdout.split()}
    found = git("grep", "-l", "-e", "Register-ScheduledTask", "HEAD", "--")
    for ref in found.stdout.split():
        text = git("show", ref).stdout
        # A task is passed as the probe prints it, its root path, name and program, and only where the
        # file names one program, so a task whose program cannot be told stays a finding.
        programs = set(re.findall(r"New-ScheduledTaskAction\s+-Execute\s+['\"]([^'\"]+)['\"]", text))
        if len(programs) != 1:
            continue
        for line in text.splitlines():
            if "Register-ScheduledTask" in line and "-TaskPath" not in line:
                for name in re.findall(r"-TaskName\s+['\"]?([\w.-]+)", line):
                    installs["scheduled-tasks"].add("\\%s -> %s" % (name, next(iter(programs))))
    return installs, []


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
            known |= reviewed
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
        own = {item for item in lists["cron"] if item.startswith(getpass.getuser() + ": ")}
        for item in sorted(reviewed - own):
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


def check(device, entry, now, home_prefixes=(), sunday=None):
    """Reads one device, updates its entry, and returns nothing."""
    patch = device.get("patch") and device["kind"] == "windows" and \
        now - entry.get("last_patch", 0) >= PATCH_EVERY_SECONDS
    try:
        output = run_probe(device, patch)
    except Exception as error:
        entry["misses_since"] = entry.get("misses_since") or now
        entry["last_error"] = str(error)[-300:]
        offline_ok = device.get("offline_ok_hours", 24) * 3600
        if now - entry["misses_since"] >= offline_ok:
            hours = int((now - entry["misses_since"]) / 3600)
            entry.setdefault("findings", {})["unreachable"] = {
                "text": "Could not check it for %d hours: %s" % (hours, entry["last_error"]),
                "since": entry.get("findings", {}).get("unreachable", {}).get("since", now),
            }
            # Past the limit the device is retired: its findings go, because a machine nothing can
            # reach is not a way in, and it is the only finding class a run may close by itself.
            # It keeps being probed, and `check` below makes its return a finding.
            if now - entry["misses_since"] >= device.get("retire_after_hours", RETIRE_AFTER_HOURS) * 3600:
                entry.setdefault("retired", {"since": now, "hours": hours})
                entry["findings"] = {}
        return
    lists, facts, infos, alerts = parse(output)
    local = device.get("local")
    passed = []
    installs, problems = sunday or ({}, [])
    own = {"startup": installs.get("startup", set())} if local else \
        {"scheduled-tasks": installs.get("scheduled-tasks", set())} if device["kind"] == "windows" else {}
    current = assess(entry, lists, facts, alerts, reviewed_cron() if local else None,
                     reviewed_units() if local else None, reviewed_jobs(device["name"]),
                     reviewed_safe(device["name"]), home_prefixes, passed, own)
    if local:
        for text in problems:
            current["sunday-repo:%s" % digest(text)] = text
    entry["passed"] = sorted(passed)[:PASSED_CAP]
    previous = rekeyed(entry.get("findings", {}))
    entry["findings"] = {
        key: {"text": text, "since": previous.get(key, {}).get("since", now)}
        for key, text in current.items()
    }
    # A device retired as gone that answers again is news in itself, whatever it reports: its baseline
    # is kept, so anything added while it was away is a finding beside this one.
    came_back = entry.pop("retired", None)
    if came_back:
        entry["findings"]["back:retired"] = {
            "text": "A device retired after %d hours without an answer has answered again" % came_back["hours"],
            "since": now}
    # A windowed finding drops out when its source goes quiet and comes back when it
    # logs in again; remembering it keeps the return from reading as new.
    seen = [k for k in entry.get("seen", []) if k not in current]
    seen += sorted(k for k in current if k.split(":")[1:2] and k.split(":")[1] in WINDOWED
                   and k.startswith("new:"))
    entry["seen"] = seen[-SEEN_CAP:]
    entry["last"] = {"lists": {k: sorted(v) for k, v in lists.items()}, "facts": facts}
    entry["info"] = infos
    entry["last_ok"] = now
    entry.pop("misses_since", None)
    entry.pop("last_error", None)
    if patch:
        entry["last_patch"] = now


def run_all():
    config = load(CONFIG_PATH, None)
    if not config:
        print("device guard: no config.json beside the script", file=sys.stderr)
        return 1
    state = load(STATE_PATH, {})
    devices = state.setdefault("devices", {})
    now = time.time()
    before = {name: set(rekeyed(entry.get("findings", {}))) | set(entry.get("seen", []))
              for name, entry in devices.items()}
    with ThreadPoolExecutor(max_workers=len(config["devices"])) as pool:
        home_prefixes = config.get("home_prefixes", [])
        try:
            sunday = sunday_installs(os.path.expanduser(config.get("sunday_checkout", SUNDAY_CHECKOUT)))
        except (OSError, subprocess.SubprocessError) as error:
            sunday = ({}, ["The Sunday repository's checkout on the Pi could not be read, so its own "
                           "installs are not told apart: %s" % error])
        jobs = {device["name"]: pool.submit(check, device, devices.setdefault(device["name"], {}),
                                            now, home_prefixes, sunday)
                for device in config["devices"]}
    for name, job in jobs.items():
        try:
            job.result()
        except Exception as error:
            # A bug in the guard is not a clean device: it stays a finding.
            devices[name].setdefault("findings", {})["guard-error"] = {
                "text": "The device guard failed while reading it: %s" % error, "since": now}
    # A device taken out of the config stops being reported.
    for name in list(devices):
        if name not in {d["name"] for d in config["devices"]}:
            del devices[name]
    try:
        problem = ask_review(state, config, now)
    except (OSError, subprocess.SubprocessError) as error:
        problem = "The ticket handing standing findings to a reviewer could not be written: %s" % error
    local = next((d["name"] for d in config["devices"] if d.get("local")), None)
    if local in devices:
        # One key, so a failure that repeats is the same finding and not a new one each run.
        findings = devices[local].setdefault("findings", {})
        if problem:
            findings["review-ask"] = {"text": problem, "since": findings.get("review-ask", {}).get("since", now)}
        else:
            findings.pop("review-ask", None)
    state["checked_at"] = now
    save_state(state)
    # The removed sweep reads the state just saved, so it runs after the save; a failure is a finding.
    sweep_path = os.path.join(BASE, "removed_sweep.py")
    if local in devices and os.path.exists(sweep_path):
        findings = devices[local].setdefault("findings", {})
        try:
            done = subprocess.run([sys.executable, "-I", sweep_path, "hand-over"], capture_output=True,
                                  text=True, timeout=600)
            print(done.stdout.strip().splitlines()[0] if done.stdout.strip() else "removed sweep: no output")
            failed = done.returncode != 0 and (done.stderr.strip()[-200:] or "exited %d" % done.returncode)
        except (OSError, subprocess.SubprocessError) as error:
            failed = str(error)
        if failed:
            findings["removed-sweep"] = {"text": "The removed sweep failed: %s" % failed,
                                         "since": findings.get("removed-sweep", {}).get("since", now)}
        else:
            findings.pop("removed-sweep", None)
        save_state(state)
    total = sum(len(e.get("findings", {})) for e in devices.values())
    passes = sum(len(e.get("passed", [])) for e in devices.values())
    print("device guard: %d device(s), %d open finding(s), %d passed by rule" % (
        len(devices), total, passes))
    for name, entry in sorted(devices.items()):
        for finding in entry.get("findings", {}).values():
            print("  %s: %s" % (name, finding["text"]))
    # Printed beside the findings every run, so what a rule is passing is read as often as what it
    # raises and a list that has grown past what anyone meant to pass is visible.
    for name, entry in sorted(devices.items()):
        for line in entry.get("passed", []):
            print("  %s passed: %s" % (name, line))
    print(status_line(devices, before, now))
    return 0


def reviewable(device, key, finding, now):
    """True when a finding has stood REVIEW_AFTER_SECONDS and its item is of a kind REVIEWABLE names."""
    parts = key.split(":")
    if parts[0] != "new" or len(parts) < 3 or now - finding.get("since", now) < REVIEW_AFTER_SECONDS:
        return False
    pattern = REVIEWABLE.get(parts[1])
    item = finding.get("text", "").partition(": ")[2]
    return bool(pattern and pattern.fullmatch(item))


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
                 if reviewable(name, key, finding, now) and "%s|%s" % (name, key) not in review["asked"])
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
    body = ("These Device Guard findings have stood for over a week, and each is of a kind the known-safe "
            "list lets a reviewer pass:\n\n%s\n\nFor each, decide whether it is safe by the rules at the top "
            "of `error-reporting/constants/devices/safe.reviewed`: pass a publisher only by a path or a "
            "signature a stranger cannot take, let a version number vary, and keep the list under its cap, "
            "with a new line replacing the weakest. Land the lines for the safe ones in one pull request. "
            "For any that is not plainly safe, add no line and say on this ticket why it is left for the "
            "owner. The guard asks about each finding once; the next run after the pull request installs "
            "prints each one as passed by the known-safe list.\n" % "\n".join(lines))
    if open_ticket:
        done = subprocess.run(["tickets", "issue", "comment", str(open_ticket), "--repo", tickets,
                               "--body-file", "-"], input=body, capture_output=True, text=True, timeout=60)
    else:
        title = "Device Guard: %d finding(s) standing over a week need a reviewer" % len(due)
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


def accept(name=None):
    """Takes a device's last reading as its normal, alerts included: an accepted alert stays quiet
    while it is raised and is news again once it clears and comes back."""
    state = load(STATE_PATH, {})
    for device, entry in state.get("devices", {}).items():
        if name and device.lower() != name.lower():
            continue
        if "last" not in entry:
            print("%s: never read, nothing to accept" % device)
            continue
        entry["baseline"] = {"lists": entry["last"]["lists"], "facts": entry["last"]["facts"]}
        alerts = {k: v["text"] for k, v in rekeyed(entry.get("findings", {})).items() if k.startswith("alert:")}
        entry.setdefault("accepted_alerts", {}).update(alerts)
        # A reviewed crontab line, startup unit or job that is gone is fixed on main, never accepted here.
        entry["findings"] = {k: v for k, v in entry.get("findings", {}).items()
                             if k.startswith(("cron-gone:", "unit-gone:", "job-gone:"))}
        print("%s: accepted as it was read, with %d alert(s)" % (device, len(alerts)))
        for text in sorted(alerts.values()):
            print("  accepted alert: %s" % text)
    save_state(state)
    return 0


def show():
    state = load(STATE_PATH, {})
    for name, entry in sorted(state.get("devices", {}).items()):
        read = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["last_ok"])) if entry.get("last_ok") else "never"
        print("%s (last read %s)" % (name, read))
        for finding in entry.get("findings", {}).values():
            print("  - %s" % finding["text"])
    return 0


def main(argv):
    with open(os.path.join(BASE, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if argv[:1] == ["accept"]:
            return accept(argv[1] if len(argv) > 1 else None)
        if argv[:1] == ["show"]:
            return show()
        return run_all()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
