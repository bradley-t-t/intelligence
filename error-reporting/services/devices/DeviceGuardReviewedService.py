"""What pull requests have already passed on each device: the reviewed lists and the Sunday repository's installs."""

import getpass
import os
import re
import subprocess

BASE = os.path.dirname(os.path.abspath(__file__))

REVIEWED_CRON_PATH = os.path.join(BASE, "crontab.reviewed")
REVIEWED_UNITS_PATH = os.path.join(BASE, "units.reviewed")
REVIEWED_JOBS_PATH = os.path.join(BASE, "jobs.reviewed")
REVIEWED_SAFE_PATH = os.path.join(BASE, "safe.reviewed")

# The probe keeps this many characters of a crontab line, after "<account>: ".
CRON_CHARS = 160

# How many patterns safe.reviewed may hold before the guard raises the list itself, so passing findings
# cannot grow into a second baseline nobody reads.
SAFE_CAP = 40

# The Pi's checkout of the Sunday repository, which its voice autodeploy keeps on main. A unit file in
# its deploy/ folder and a scheduled task its code registers landed through that repository's pull
# requests, so they are the owner's own installs, read from main on every run rather than copied here
# by hand. config.json may name another path as "sunday_checkout".
SUNDAY_CHECKOUT = os.path.expanduser("~/voice-src/Sunday")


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
