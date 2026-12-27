"""Which routines these machines really run, and which system's entry in the register owns each one."""
import datetime
import glob
import json
import os
import re
import subprocess
import sys

from UsageCountLedgerService import CLOUD, HOME, LEDGER

sys.path.insert(0, os.path.expanduser("~/lib"))
import owner_config  # noqa: E402  the owner's names and settings

# The register of systems, read fresh each run so a system added today owns its routines today. It is read
# from the checkout routine-install.sh keeps reset hard to origin/main as each routine starts, which is the
# same file on disk, no more than ROUTINE_INSTALL_FETCH_EVERY seconds old, and cannot disagree with the
# routine files this machine is running. GitHub is the fallback, for a machine with no checkout yet.
SYSTEMS_FILE = (os.environ.get("ROUTINE_INSTALL_BASE", HOME + "/routine-install")
                + "/intelligence/error-reporting/services/systems/systems.json")
REGISTER = "error-reporting/services/systems/systems.json"
# Systemizer runs that carry a name other than the default that starts them, each mapped to that default.
SYSTEMIZER_RUNS = {"second-reader": "chart-review", "result-reader": "result-check", "result-repairs": "result-check"}
SYSTEMS = ["gh", "api", "repos/bradley-t-t/intelligence/contents/error-reporting/services/systems/systems.json",
           "-H", "Accept: application/vnd.github.raw"]


def register_before(since):
    """The register as it stood at the epoch `since`, from GitHub, or [] when it cannot be read. A routine
    retired since then has lost its entry by the time its day is counted, yet it ran and spent under the
    system that owned it then, so the register of that time still names it. The install checkout
    is shallow and holds no history, so this is read from GitHub."""
    until = datetime.datetime.fromtimestamp(since, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        done = subprocess.run(["gh", "api", "repos/bradley-t-t/intelligence/commits?path=%s&until=%s&per_page=1"
                               % (REGISTER, until), "--jq", ".[0].sha"], capture_output=True, text=True, timeout=60)
        sha = done.stdout.strip()
        if done.returncode != 0 or not sha:
            return []
        done = subprocess.run(["gh", "api", "repos/bradley-t-t/intelligence/contents/%s?ref=%s" % (REGISTER, sha),
                               "-H", "Accept: application/vnd.github.raw"], capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            return []
        return json.loads(owner_config.overlay_text(done.stdout, REGISTER)).get("systems", [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def register():
    """Today's register, from the install checkout, or from GitHub only when that holds no systems."""
    try:
        with open(SYSTEMS_FILE) as handle:
            held = json.loads(owner_config.overlay_text(handle.read(), REGISTER))
        if held.get("systems"):
            return held
    except (OSError, ValueError):
        pass
    done = subprocess.run(SYSTEMS, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError("systems.json could not be read from %s or from GitHub: %s"
                           % (SYSTEMS_FILE, done.stderr.strip()[:150]))
    return json.loads(owner_config.overlay_text(done.stdout, REGISTER))


def owners(since=None):
    """Each routine or task id, mapped to the system whose entry names it: its crontab id, its timer, its
    scheduled task, its slug, or a crontab id it begins (a repair turn names `client-work`, the crontab
    `client-work-catchup`). Read from the install checkout, and from GitHub only when that holds no
    register, so a routine is never called unowned against a register older than the one on this disk.
    With `since`, the register as it stood then fills in what today's no longer names, so a routine retired
    since keeps the owner it ran under; today's entries win wherever both name one."""
    entries = register().get("systems", [])
    if since:
        entries = entries + register_before(since)
    named = {}
    for entry in entries:
        for item in entry.get("files", []):
            text = item if isinstance(item, str) else json.dumps(item)
            for job in (re.findall(r"pi:crontab ([\w-]+)", text) + re.findall(r"scheduled-tasks/([\w-]+)", text)
                        + re.findall(r"pi:/etc/systemd/system/([\w-]+)\.(?:timer|service)", text)):
                named.setdefault(job, entry["slug"])
    slugs = {entry["slug"] for entry in entries}
    # A task a system names in words, such as "the Mac's scheduled task Routine Watch".
    worded = [(re.sub(r"[^a-z0-9]+", "-", " ".join(f for f in entry.get("files", []) if isinstance(f, str)).lower()),
               entry["slug"]) for entry in entries]

    class Owner(dict):
        def get(self, routine, default=None):
            if not routine:
                return default
            if routine in named:
                return named[routine]
            if routine in SYSTEMIZER_RUNS:
                return self.get(SYSTEMIZER_RUNS[routine], default)
            if routine in slugs:
                return routine
            for job, slug in sorted(named.items()):
                if job.startswith(routine + "-"):
                    return slug
            for words, slug in worded:
                if re.search(r"(^|-)%s(-|$)" % re.escape(routine), words):
                    return slug
            # The watchdog's id for a Mac or PC agent puts the machine first (`mac-sunday-live` for
            # com.sunday.live), which no entry names; the rest of it names the agent, and counts only
            # when exactly one entry names it.
            bare = re.sub(r"^(mac|mini|pc)-", "", routine)
            if bare != routine:
                hits = {slug for words, slug in worded if re.search(r"(^|-)%s(-|$)" % re.escape(bare), words)}
                if len(hits) == 1:
                    return hits.pop()
            return default
    return Owner()


def jobs_here(since):
    """Every routine id these machines really run: the Pi's crontab jobs and the timers the owner installed,
    every id the run ledger holds a run for, which is how the Mac's and the PC's agents reach this machine,
    and every claude.ai task Routine Watch has filed. A `[SCHEDULED TASK <id>]` marker in a prompt is a claim
    and not proof, since a turn testing the routine plumbing by hand carries one too."""
    jobs = set()
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
        for line in done.stdout.splitlines():
            if not line.lstrip().startswith("#"):
                jobs.update(re.findall(r"routine-run\.py ([\w-]+)", line))
    except (OSError, subprocess.SubprocessError):
        pass
    jobs.update(os.path.basename(unit)[:-len(".timer")] for unit in glob.glob("/etc/systemd/system/*.timer"))
    try:
        for line in open(LEDGER, errors="replace"):
            fields = line.split("\t")
            if len(fields) >= 5:
                jobs.add(fields[1])
    except OSError:
        pass
    try:
        for raw in open(CLOUD):
            jobs.add(json.loads(raw).get("task") or "")
    except (OSError, ValueError):
        pass
    # Systemizer's upkeep timer starts one agent turn for each default the register switches on, marked with
    # that default's name (`chart-review`, `use-check`), and some under a run name of their own: a chart
    # review's recheck is `second-reader`. The ledger holds only the timer (`mac-systemizer-upkeep`), so
    # while it runs, each default it would start counts as scheduled, and one switched off does not.
    if any(job.endswith("systemizer-upkeep") for job in jobs):
        try:
            defaults = register().get("defaults", {})
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            defaults = {}
        on = {name for name, value in defaults.items() if value == "on"}
        jobs.update(on)
        jobs.update(run for run, parent in SYSTEMIZER_RUNS.items() if parent in on)
    # The watchdog's id for an off-box agent puts the machine first (`mac-routine-watch`), while the marker
    # its own prompt carries is the bare name.
    jobs.update(re.sub(r"^(mac|mini|pc)-", "", job) for job in list(jobs))
    return jobs - {""}


def runs_here(routine, jobs):
    """Whether a marker id names a routine these machines run. A job's id can be longer than the marker, as
    `pipeline` runs from the crontab line `pipeline-intake` and a `client-work` repair turn from
    `client-work-catchup`, or shorter, as the Mac's `srm-schedule-screenshots-saturday` is one day of
    `srm-schedule-screenshots`."""
    if not routine:
        return False
    if routine in jobs:
        return True
    return any(job.startswith(routine + "-") or routine.startswith(job + "-") for job in jobs)
