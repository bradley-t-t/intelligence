"""Compares the systems in systems.json with what the Pi really runs and holds: its schedule, its timers and its folders."""
import json
import os
import pathlib
import re
import subprocess

import SystemRegistryService as register

JOB = "pi:crontab "
# The Pi, for a check run from another computer.
PI = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "sunday")
# Where a systemd unit the owner installed is kept. The distribution's own units are not under this.
OWN_UNITS = "/etc/systemd/system/"
# The folders in a home that the operating system makes, which belong to no system.
SYSTEM_FOLDERS = {"Desktop", "Documents", "Downloads", "Music", "Pictures", "Public", "Templates", "Videos"}
CAPS = "error-reporting/constants/disks/caps.json"
INSTALLED = "error-reporting/constants/routines/installed.tsv"


def installed():
    """repository path -> where the installer puts it on the Pi."""
    lines = register.read(INSTALLED).splitlines()
    return dict(line.split("\t")[:2] for line in lines if line.strip() and not line.startswith("#"))


def _ran(command, machine):
    """What the command printed on the machine, or None when it could not be run from here.
    machine is () for this computer, or the ssh words that reach the Pi."""
    if os.environ.get("CI"):
        return None
    words = list(machine) + [" ".join(command)] if machine else command
    try:
        return subprocess.run(words, capture_output=True, text=True, errors="replace", timeout=40).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None


def schedule():
    """Sunday's schedule as (cron jobs by name, own systemd timers by unit name); a timer job runs as a
    crontab line does. A half is None when unreadable here: an unread half must never count as nothing."""
    for machine in ((), PI):
        text = _ran(["crontab", "-l"], machine)
        # The crontab that names the wrapper is the Pi's, so another computer's own cron is not read as it.
        if text and "routine-run.py" in text:
            return cron_jobs(text), timer_units(machine)
    return None, None


def cron_jobs(text):
    """Every job on a crontab by name: the id after routine-run.py, or the script where the line skips it."""
    jobs = set()
    for line in text.splitlines():
        if line and line[0] in "0123456789*@":
            job = re.search(r"routine-run\.py (\S+)", line) or re.search(r"/([\w-]+\.(?:py|sh))\b", line)
            jobs.add(job.group(1) if job else line)
    return jobs


def timer_units(machine):
    """Every systemd timer on the machine's schedule that the owner installed, by unit name, or None when the
    timers cannot be read from there."""
    listed = _ran(["systemctl", "list-timers", "--all", "--no-legend"], machine)
    if listed is None:
        return None
    units = sorted({word for line in listed.splitlines() for word in line.split() if word.endswith(".timer")})
    if not units:
        return set()
    shown = _ran(["systemctl", "show", "--no-pager", "-p", "Id", "-p", "FragmentPath"] + units, machine)
    if shown is None:
        return None
    own = set()
    for block in shown.split("\n\n"):
        said = dict(line.partition("=")[::2] for line in block.splitlines() if "=" in line)
        # Owner units live in /etc/systemd/system and the distribution's under /lib, so the unit file's place
        # tells them apart, not a list of names that would have to be kept up to date.
        if "Id" in said and said.get("FragmentPath", "").startswith(OWN_UNITS):
            own.add(said["Id"])
    return own


def pi_machine():
    """How the Pi is reached from here: () on the Pi itself, its ssh words elsewhere, None when it does not answer."""
    for machine in ((), PI):
        text = _ran(["crontab", "-l"], machine)
        if text and "routine-run.py" in text:
            return machine
    return None


def unclaimed(systems):
    """(folders no system holds, whether the Pi could be asked). A folder belongs to a system when an entry's
    `files` names it or something in it, or an installed file lands there. Read are the folders in ~/.claude that
    caps.json calls ours, where Disk Upkeep raises any other name on every machine, and the Pi's home folders."""
    held = {f.removeprefix("pi:") for s in systems for f in s["files"]}
    held |= {target.replace("/home/sunday/", "~/", 1) for target in installed().values()}
    folders = [f'{row["path"]}/{name}' for row in json.loads((register.REPO / CAPS).read_text())["caps"] for name in row.get("ours", [])]
    machine = pi_machine()
    listed = None if machine is None else _ran(["ls", "-p", "--"] + ["~" if machine else str(pathlib.Path.home())], machine)
    folders += [f"~/{name[:-1]}" for name in (listed or "").splitlines()
                if name.endswith("/") and name[:-1] not in SYSTEM_FOLDERS]
    return sorted({f for f in folders if not any(re.match(re.escape(f) + r"(?![\w.-])", h) for h in held)}), bool(listed)


def pi_missing(paths):
    """(gone, unread): of the paths an entry names on the Pi, the ones that are not there and the ones the Pi
    could not be asked about. The Pi answers for its own files, so a path named as the Pi's while it is kept on
    another computer reads as gone here rather than passing as something nothing could look up."""
    paths = list(dict.fromkeys(paths))
    if not paths:
        return [], []
    machine = pi_machine()
    if machine is None:
        return [], paths
    # The home directory rides along as the first operand: a reply that lists nothing at all is a door that shut
    # between the two commands, not a machine whose every file has gone.
    home = "~" if machine else str(pathlib.Path.home())
    asked = [home] + [p if machine else str(pathlib.Path(p).expanduser()) for p in paths]
    said = _ran(["ls", "-d", "--"] + [p.rstrip("/") for p in asked], machine)
    there = [line.rstrip("/") for line in (said or "").splitlines() if line.strip()]
    if not there:
        return [], paths
    return [p for p in paths if not any(line.endswith(p.rstrip("/").lstrip("~")) for line in there)], []


def unowned(systems, jobs):
    """(cron jobs on the Pi's schedule that no entry names, named jobs that are not on it)."""
    named = {f[len(JOB):]: s["slug"] for s in systems for f in s["files"] if f.startswith(JOB)}
    return sorted(jobs - set(named)), sorted(f"{named[job]} {JOB}{job}" for job in set(named) - jobs)


def unowned_timers(systems, timers):
    """The timers on the Pi's schedule that no entry names. An entry names one by holding its unit file, the
    service that unit starts, or a drop-in folder for that service, wherever in the repos the file is kept."""
    held = {part for s in systems for f in s["files"] for part in f.partition(":")[2].split("/")}
    return sorted(unit for unit in timers if not held & {unit, unit.removesuffix(".timer") + ".service",
                                                         unit.removesuffix(".timer") + ".service.d"})
