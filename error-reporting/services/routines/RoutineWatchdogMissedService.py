"""Finds the runs that left no word: wrappers that died, fires that never started and timers gone quiet."""
import os
import re
import subprocess
import time

from RoutineWatchdogTimerService import timer_scope

# A wrapped timer with no run for this long has stopped, however short its
# period: one watchdog gap (15 minutes) plus 10 minutes' slack.
QUIET_FLOOR = 25 * 60


def boot_time():
    """When this machine last started; a fire before then never had a chance."""
    try:
        with open("/proc/stat") as handle:
            for line in handle:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except OSError:
        pass
    return 0.0


def clock_moved(fire):
    """True when the clock jumped for daylight saving within an hour of this fire."""
    return time.localtime(fire - 3600).tm_gmtoff != time.localtime(fire + 3600).tm_gmtoff


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def command_of(pid):
    """The process's command line; after a reboot the pid may belong to something else."""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as handle:
            return handle.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        pass
    try:
        return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def reported(ran, flagged):
    """True when a missing row came after the routine's newest run: this outage is already reported."""
    return flagged > ran


def how_long(seconds):
    minutes = max(1, round(seconds / 60))
    if minutes >= 120:
        return "%g hours" % round(minutes / 60.0, 1)
    return "minute" if minutes == 1 else "%d minutes" % minutes


def pid_ids(run_dir):
    try:
        return {name[:-4] for name in os.listdir(run_dir) if name.endswith(".pid")}
    except OSError:
        return set()


class MissedRuns:
    def __init__(self, record, timers, coverage):
        self.record = record
        self.ledger, self.id, self.dry = record.ledger, record.id, record.dry
        self.now, self.rows, self.state, self.ids = record.now, record.rows, record.state, record.ids
        self.append, self.has_row, self.last_rows = record.append, record.has_row, record.last_rows
        self.timers, self.coverage = timers, coverage

    def died(self):
        """A pid file whose wrapper is gone: killed mid-run, or the machine went down."""
        boot = boot_time()
        for id in sorted(pid_ids(self.ledger.RUN_DIR)):
            path = os.path.join(self.ledger.RUN_DIR, id + ".pid")
            try:
                started = os.stat(path).st_mtime
                if self.now - started < 60:
                    continue
                with open(path) as handle:
                    pid = int((handle.read().split() or ["0"])[0])
            except FileNotFoundError:
                # The run finished between the listing and this read.
                continue
            except (OSError, ValueError):
                started, pid = 0.0, 0
            # Alive only as this routine's own wrapper. The pid may now be any
            # process, another routine's wrapper included.
            if pid > 0 and alive(pid) and re.search(
                    r"routine-run\.py\s+%s\s" % re.escape(id), command_of(pid) + " "):
                continue
            # The pid file's mtime is the run's start; one older than this boot was cut off by the
            # restart. No semicolon: routine-deliver.py would split the reason into two failures.
            if 0 < started < boot:
                self.append(id, "died", "%s was cut off when the machine restarted at %s, and its "
                                        "run did not finish"
                            % (id, time.strftime("%-I:%M %p on %-d %B", time.localtime(boot))),
                            deliver=True)
            else:
                self.append(id, "died", "%s died mid-run (pid %d) without recording how it went"
                            % (id, pid), deliver=True)
            if not self.dry:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    def missing(self):
        """A scheduled fire that left no row, no live run and no earlier missing row."""
        seen = self.state.get("seen", {})
        keep = {}
        fires = []
        listed = self.ledger.cron_lines()
        lines = [(fields, command) for fields, command in listed
                 if self.ledger.wrapped(command)]
        # The timers are read before the checks below, not after: no_status() reports on
        # the routines a timer starts too, and timer_fires() is what names them.
        timer_rows = self.timers.timer_fires()
        if not lines and any(not key.startswith("timer:") for key in seen):
            # cron_lines() gives [] when `crontab -l` fails. Checking nothing is
            # not ok: say so, and keep what was seen for the next run.
            self.record.blind = True
            self.append(self.id, "fail", "crontab -l listed no wrapped routines; nothing was checked",
                        deliver=True)
            keep.update((key, at) for key, at in seen.items() if not key.startswith("timer:"))
            self.ids.update(self.state.get("last", {}))
        else:
            self.coverage.unwatched(listed, lines)
            self.coverage.unreadable(lines)
            self.coverage.no_status(lines, self.timers.timer_names())
        for fields, command in lines:
            id = self.ledger.name_of(command)
            self.ids.add(id)
            try:
                grace = max(600, 0.1 * self.ledger.period_seconds(fields))
                # The latest fire that is at least the grace old. Asking for the
                # latest fire of all would never flag a job that runs each minute.
                fires.append(("%s %s" % (id, fields), id,
                              self.ledger.last_fire(fields, self.now - grace)))
            except Exception:
                continue
        for key, id, fire in timer_rows:
            self.ids.add(id)
            fires.append((key, id, fire))
        self.coverage.tell_unwatched()
        boot = boot_time()
        running = pid_ids(self.ledger.RUN_DIR)
        last = self.last_rows()
        for key, id, fire in fires:
            # The first time this line was seen with this schedule. A fire from
            # before then belongs to a line that wasn't there yet.
            first = keep.setdefault(key, seen.get(key, self.now))
            if not fire or fire < first or fire < boot or clock_moved(fire):
                continue
            # The ledger keeps 8 days, so a monthly fire is judged from the
            # latest row remembered in the state file instead.
            if id in running or self.has_row(id, fire - 60) or last.get(id, 0) >= fire - 60:
                continue
            if key.startswith("timer:") and reported(*self.outage(key, id)):
                continue
            # start=fire, so this row is also what stops a second one for the same fire.
            self.append(id, "missing", "%s did not start: no run recorded for its %s fire"
                        % (id, time.strftime("%Y-%m-%d %H:%M", time.localtime(fire))),
                        start=fire, deliver=True)
        # A scope systemctl couldn't read keeps its timers' first sightings,
        # so a fire missed during the outage is judged when it answers again.
        down = self.state.get("down", {})
        keep.update((key, at) for key, at in seen.items()
                    if key.startswith("timer:") and timer_scope(key) in down and key not in keep)
        self.state["seen"] = keep
        self.quiet(boot, running)
        if not self.record.blind:
            self.coverage.removed(listed, running)

    def outage(self, key, id):
        """(start of the routine's newest run, start of its newest missing row). A run is any row
        but missing; the saved values cover what the 8-day ledger has dropped."""
        _, ran, flagged = self.state.get("watch", {}).get(key, [0.0, 0.0, 0.0])
        for row in self.rows:
            if row["id"] != id:
                continue
            if row["outcome"] == "missing":
                flagged = max(flagged, row["start"])
            else:
                ran = max(ran, row["start"])
        return ran, flagged

    def quiet(self, boot, running):
        """A wrapped timer with no run for twice its saved period (at least QUIET_FLOOR), which the
        due-time check misses for fast timers. One missing row per outage, until it runs again."""
        before = self.state.get("watch", {})
        down = self.state.get("down", {})
        watch = {}
        for key in sorted(set(before) | set(self.timers.found)):
            id = key.rsplit(" ", 1)[-1]
            period = before.get(key, [0.0])[0]
            trigger, upcoming = self.timers.found.get(key, (0.0, 0.0))
            if trigger and upcoming > trigger:
                period = upcoming - trigger
            ran, flagged = self.outage(key, id)
            if key not in before:
                ran = max(ran, self.now)
            # Never sooner than the timer's next fire: a timer listed with no
            # last trigger (after a reboot) has no period to go by.
            limit = max(2 * period, QUIET_FLOOR, upcoming - ran)
            if not reported(ran, flagged) and id not in running and self.now - max(ran, boot) > limit:
                since = time.strftime("%Y-%m-%d %H:%M", time.localtime(ran))
                self.append(id, "missing", "%s has not run since %s; its timer should start it every %s"
                            % (id, since, how_long(period)) if period else
                            "%s has not run since %s, and its timer has no next fire" % (id, since),
                            deliver=True)
                # Sent even when the timer is gone from the list: a deleted timer is a stop too.
                self.ids.add(id)
                flagged = self.now
            # Kept while listed, while its scope can't be read, or until it is reported.
            if key in self.timers.found or timer_scope(key) in down or not reported(ran, flagged):
                watch[key] = [period, ran, flagged]
        self.state["watch"] = watch
