#!/usr/bin/env python3
"""Writes the ledger rows a run can't write itself (died, missing, unwatched) and sends each new
problem to routine-deliver.py. Cron runs it bare every 15 minutes; --dry-run writes nothing."""
import fcntl
import json
import os
import re
import subprocess
import sys
import time

ID = "routine-watchdog"
HOME = os.path.expanduser("~")
LOGS = os.path.join(HOME, "routine-logs")
BIN = os.path.join(HOME, "bin")

# The Mac LaunchAgents checked over ssh, and the ledger id for each.
MAC_AGENTS = {
    "com.sunday.live": "mac-sunday-live",
    "com.taylorurl.claude-bypass-guard": "mac-claude-bypass-guard",
}
# The file com.sunday.live copies to the Pi every minute, and how old it may get.
LIVE_FILE = os.path.join(HOME, "voice-assistant", "data", "live-mac.json")
LIVE_LIMIT = 300
# Sunday's live picture (sunday: server/services/pictures/LivePictureService.py) writes the
# file's age here each minute.
LIVE_AGES = os.path.join(HOME, "voice-assistant", "data", "live-mac-ages.json")
# A pass over 75 s (a push each minute plus the run's own time) is late; over LIVE_LATE late passes
# in an hour (lapses back within LIVE_LIMIT*2, not sleep or an agent down; route up) is a problem.
LIVE_MINUTE, LIVE_LATE = 75, 10
# mac-live-pull.py (services/live/MacLivePullService.py) probes the Mac every minute and writes each
# minute it found it not answering; the last lets the hourly age check tell Mac sleep from breakage.
LIVE_REACH = os.path.join(HOME, "voice-assistant", "data", "live-mac-reach.json")
# Seconds the age check may hold while the Mac looks freshly woken: one 15-minute watchdog gap
# plus slack. Still stale after the hold means the Mac is flapping, which is reported.
LIVE_WAKE_HOLD = 20 * 60
# The live picture itself. Its watch section carries `read_at`, when Garmin last answered, which
# moves every ten minutes whether or not the owner wears the watch.
LIVE_PICTURE = os.path.join(HOME, "voice-assistant", "data", "live.json")
GARMIN_ID, GARMIN_LIMIT = "garmin-watch", 6 * 3600
# Relative to the Mac's home directory, where the ssh command starts.
BYPASS_ERR = ".claude/state/bypass-guard.err"
# launchd's own stops (SIGTERM, SIGKILL) when it unloads or restarts a job. They
# aren't the job failing.
LAUNCHD_STOPS = ("-15", "-9")

# The privacy sweep keeps no log: its state holds each machine's last clean day, and no clean day
# yesterday or today is a fail. Only fails are written: the system may keep no record of itself.
SWEEP = os.path.join(HOME, "privacy-sweep")
SWEEP_ID = "privacy-sweep"
# A machine that doesn't answer ssh is asleep, not behind, and the sweep's own timer catches it up on
# the hour once it wakes. So is one someone is using: the sweep cleans a browser only once the machine
# has sat idle, so a Mac in steady use waits for its owner to step away. This is how long a machine
# may stay away or in use before it's reported anyway, so one that is genuinely gone or stuck is never
# held quietly: a laptop shut for a weekend says nothing, one shut since Thursday says so.
SWEEP_AWAY_DAYS = 3
# Idle under this, the machine is in use and the sweep is still waiting on it, not behind. The sweep
# closes browsers after half an hour idle by day, so idle longer than that and still behind is a fault.
SWEEP_IDLE_SECONDS = 30 * 60

# Run without routine-run.py on purpose; every other crontab line and owner timer service must use
# it. Matched by substring: a command containing an entry never counts as unwatched.
EXEMPT = ("privacy-sweep", "routine-watchdog.py")
# A service that does nothing itself, such as one that only pulls others in on one clock.
IDLE = ("/bin/true", "/usr/bin/true")

# The marker routine-run.py puts on a run whose output it could read nowhere. A routine every
# one of whose runs carries it has never once been able to report.
UNREAD = "no output reached routine-run.py"
# routine-run.py's marker for an ok run with no ROUTINE-STATUS line. routine-deliver.py closes a
# ticket only on an ok line, so a routine whose ok runs all carry it never closes its ticket.
NOSTATUS = "exit 0 with no ROUTINE-STATUS line"
# When routine-run.py began writing that marker on the Pi (2026-12-04 18:18 UTC). An ok row from
# before it has no marker either way, so it says nothing about a status line and is not read.
NOSTATUS_SINCE = 1796408306

MAX_DELIVERIES = 5
# A wrapped timer with no run for this long has stopped, however short its
# period: one watchdog gap (15 minutes) plus 10 minutes' slack.
QUIET_FLOOR = 25 * 60
KEEP_LOGS = 5
# Days an id must be off every list, with no ledger row, before its ticket is closed as removed.
GONE_DAYS = 8
HELPER_SECONDS = 300

routine_ledger = None
# Lines seen and deliveries still waiting, kept between runs. Set once the
# ledger module (and so RUN_DIR) is loaded.
STATE = None


def live_contents(path):
    """What the Mac's last push lacks: a calendar or mail section that is missing, malformed or
    reported as a failed read. Names only, so the reason stays the same from one run to the next."""
    try:
        with open(path) as handle:
            push = json.load(handle)
    except (OSError, ValueError):
        return ["%s can't be read as JSON" % path.replace(HOME, "~")]
    if not isinstance(push, dict):
        return ["%s holds no push" % path.replace(HOME, "~")]
    problems = []
    failed = push.get("errors") if isinstance(push.get("errors"), dict) else {}
    shapes = {"calendar": ("events", list), "mail": ("unread", int)}
    for name, (field, kind) in shapes.items():
        sec = push.get(name)
        if name in failed:
            problems.append("the Mac's push says its %s read failed" % name)
        elif not isinstance(sec, dict):
            problems.append("the Mac's push has no %s" % name)
        elif not isinstance(sec.get(field), kind) or not isinstance(sec.get("at"), (int, float)):
            problems.append("the Mac's push has a malformed %s" % name)
    return problems


def live_asleep(path, now):
    """Seconds since the Mac was last found unreachable from Sunday, or None when nothing says it ever
    was; None, also for a missing or malformed file, leaves the age check as loud as without this."""
    try:
        with open(path) as handle:
            at = json.load(handle).get("unreachable_at")
    except (OSError, ValueError, AttributeError):
        return None
    return now - at if isinstance(at, (int, float)) else None


def sweep_ready(ssh):
    """Whether the sweep could have run on the machine: it answers ssh from the Pi and nobody is using
    it. A machine with no ssh name is the Pi itself, which is always here. A machine that doesn't
    answer is asleep, and one whose keyboard and mouse were touched in the last half hour is in use:
    either way the sweep catches it up on the hour once it's free. Only a Mac reports its idle time
    (ioreg); anywhere the probe can't read it, the machine is judged ready, as strictly as before."""
    if not ssh:
        return True
    try:
        done = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", ssh,
                               "ioreg -c IOHIDSystem -d 4"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    # 255 is ssh's own failure; anything else means the machine answered and only the probe failed.
    if done.returncode == 255:
        return False
    idle = re.search(r'"HIDIdleTime" = (\d+)', done.stdout or "")
    return not idle or int(idle.group(1)) // 1000000000 >= SWEEP_IDLE_SECONDS


def live_off(path, now):
    """(the minutes in the last hour mac-live-pull.py found the Mac not answering at all, the minute
    it began keeping them), so the late count doesn't read a route that was down as a late push."""
    try:
        with open(path) as handle:
            held = json.load(handle)
        held = held if isinstance(held, dict) else {}
    except (OSError, ValueError):
        # A missing or malformed file gives (no minutes, now), which judges no lapse until the puller
        # marks the file again, which it does on its next run.
        held = {}
    # The late count needs the second value to know it has evidence either way: before it, nothing
    # was recorded, so nothing can be read from nothing being there.
    since = held.get("watching_since")
    minutes = held.get("minutes") if isinstance(held.get("minutes"), list) else []
    # Evidence about the route rather than a guess from how long the push has been missing.
    return ([t for t in minutes if isinstance(t, (int, float)) and 0 <= now - t <= 3600],
            since if isinstance(since, (int, float)) else now)


def live_late(path, now, off, since):
    """(late passes in the last hour, None) from the age samples, or (None, why) when nothing is
    counting them. A lapse the Mac answered through is counted in full."""
    try:
        with open(path) as handle:
            samples = json.load(handle).get("samples") or []
    except (OSError, ValueError, AttributeError):
        return None, "%s is missing, so nothing counts how often the push is over a minute old" % (
            path.replace(HOME, "~"))
    recent = [(t, age) for t, age in samples if isinstance(t, (int, float)) and now - t <= 3600]
    if not recent or now - recent[-1][0] > 600:
        return None, "%s has no sample in ten minutes, so Sunday's live picture has stopped counting" % (
            path.replace(HOME, "~"))
    # `since` is the minute the puller started recording: a lapse begun before it has no record
    # either way, so it cannot be read as one the route was up for, and is left out.
    late, run, skip, began = 0, 0, False, None
    # A lapse past LIVE_LIMIT*2, with no file, or with the Mac found off the network during it is
    # left out: nothing can push over a route that is down.
    for at, age in recent:
        if 0 <= age <= LIVE_MINUTE:
            late += 0 if skip else run
            run, skip, began = 0, False, None
        else:
            run += 1
            began = at if began is None else began
            # Only a minute inside this lapse excuses it: one from the lapse before it has already
            # been spent, and cannot be spent again on the next.
            skip = (skip or age < 0 or age > LIVE_LIMIT * 2 or began < since
                    or any(began <= t <= at for t in off))
    return late + (0 if skip else run), None


class Run:
    def __init__(self, dry):
        self.dry = dry
        self.now = time.time()
        # Eight days covers a weekly routine's last fire; trim keeps no more anyway.
        self.rows = routine_ledger.read(self.now - 8 * 86400)
        self.new = []
        self.lost, self.bare_timers = None, {}
        self.ids = set()
        self.delivered = 0
        # Mac agents held this pass; the watchdog's ok row is the only trace a hold leaves.
        self.held = []
        self.blind = False
        # Wrapped timer key -> (last trigger, next fire), as systemctl listed it this run.
        self.found = {}
        # A state file of the wrong shape starts fresh, like a first install, so nothing old is
        # judged; save() writes it back in the right shape.
        self.state, self.reset = load_state()

    def append(self, id, outcome, reason, start=None, deliver=False):
        start = self.now if start is None else start
        code = 0 if outcome == "ok" else 1
        self.rows.append({"start": start, "id": id, "outcome": outcome, "exit": code,
                          "seconds": 0.0, "reason": reason})
        if deliver:
            self.new.append({"id": id, "outcome": outcome, "reason": reason})
        if self.dry:
            print("append %s %s %s: %s" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(start)),
                                           id, outcome, reason))
            return
        routine_ledger.append(id, outcome, code, 0.0, reason, start=start)

    def has_row(self, id, since):
        return any(row["id"] == id and row["start"] >= since for row in self.rows)

    def died(self):
        """A pid file whose wrapper is gone: killed mid-run, or the machine went down."""
        boot = boot_time()
        for id in sorted(pid_ids()):
            path = os.path.join(routine_ledger.RUN_DIR, id + ".pid")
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
        listed = routine_ledger.cron_lines()
        lines = [(fields, command) for fields, command in listed
                 if routine_ledger.wrapped(command)]
        # The timers are read before the checks below, not after: no_status() reports on
        # the routines a timer starts too, and timer_fires() is what names them.
        timer_rows = self.timer_fires()
        if not lines and any(not key.startswith("timer:") for key in seen):
            # cron_lines() gives [] when `crontab -l` fails. Checking nothing is
            # not ok: say so, and keep what was seen for the next run.
            self.blind = True
            self.append(ID, "fail", "crontab -l listed no wrapped routines; nothing was checked",
                        deliver=True)
            keep.update((key, at) for key, at in seen.items() if not key.startswith("timer:"))
            self.ids.update(self.state.get("last", {}))
        else:
            self.unwatched(listed, lines)
            self.unreadable(lines)
            self.no_status(lines, self.timer_names())
        for fields, command in lines:
            id = routine_ledger.name_of(command)
            self.ids.add(id)
            try:
                grace = max(600, 0.1 * routine_ledger.period_seconds(fields))
                # The latest fire that is at least the grace old. Asking for the
                # latest fire of all would never flag a job that runs each minute.
                fires.append(("%s %s" % (id, fields), id,
                              routine_ledger.last_fire(fields, self.now - grace)))
            except Exception:
                continue
        for key, id, fire in timer_rows:
            self.ids.add(id)
            fires.append((key, id, fire))
        self.tell_unwatched()
        boot = boot_time()
        running = pid_ids()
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
        if not self.blind:
            self.removed(listed, running)

    def removed(self, listed, running):
        """Close the tickets of ids no crontab line, timer or Mac agent names for GONE_DAYS with no
        ledger row, since no run is left to close them. state["absent"] holds when each left."""
        keep = {routine_ledger.name_of(command) for fields, command in listed}
        keep |= {key.rsplit(" ", 1)[-1] for key in set(self.found) | set(self.state.get("watch", {}))}
        keep |= set(MAC_AGENTS.values()) | {ID, SWEEP_ID, GARMIN_ID} | running
        # An empty crontab or a systemctl scope that didn't answer proves nothing is gone.
        if not listed or self.state.get("down"):
            return
        try:
            names = os.listdir(LOGS)
        except OSError:
            return
        before = self.state.get("absent", {})
        absent = {}
        last = self.last_rows()
        for name in sorted(names):
            id = name[:-len(".ticket.json")]
            if not name.endswith(".ticket.json") or id in keep:
                continue
            absent[id] = before.get(id, self.now)
            if min(self.now - absent[id], self.now - last.get(id, 0)) >= GONE_DAYS * 86400:
                self.clean(id, "%s no longer exists: no crontab line, timer or Mac agent has run it "
                           "for %d days" % (id, GONE_DAYS), gone=True)
        self.state["absent"] = absent

    def clean(self, id, why, gone=False):
        """Ask routine-deliver.py to close id's ticket, if it has one or a send hold. With `gone`,
        `why` is the closing comment, so a removed routine's ticket doesn't say it ran clean."""
        if not waiting_on_clean(id):
            return
        if self.dry:
            print("clean %s: %s" % (id, why))
            return
        try:
            clean(id, why, gone)
        except Exception:
            pass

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
        for key in sorted(set(before) | set(self.found)):
            id = key.rsplit(" ", 1)[-1]
            period = before.get(key, [0.0])[0]
            trigger, upcoming = self.found.get(key, (0.0, 0.0))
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
            if key in self.found or timer_scope(key) in down or not reported(ran, flagged):
                watch[key] = [period, ran, flagged]
        self.state["watch"] = watch

    def unwatched(self, listed, lines):
        """Crontab lines with a mistyped wrapper, or wrapped once and bare now: one `fail`, sent
        again only when that list changes. A routine whose line is gone is forgotten."""
        before = self.state.get("wrapped", {})
        # id -> the name of the command it wraps, which is what its line is
        # called once the wrapper is taken off.
        now = {routine_ledger.name_of(command):
               routine_ledger.name_of(re.split(r"routine-run\.py\s+[\w.-]+\s+--(?:\s|$)", command, maxsplit=1)[-1])
               for fields, command in lines}
        bare = [(fields, command) for fields, command in listed
                if not routine_ledger.wrapped(command) and not exempt(command)]
        lost = {}
        for fields, command in bare:
            if "routine-run.py" in command:
                lost["line %s %s" % (fields, command)] = "mistyped wrapper, runs nothing (%s %s)" % (
                    fields, command[:60])
        for id, inner in before.items():
            if id in now or exempt(id + " " + inner):
                continue
            for fields, command in bare:
                if re.search(r"routine-run\.py\s+%s\s" % re.escape(id), command + " "):
                    # Its mistyped line is reported above; just remember it.
                    now[id] = inner
                    break
                if routine_ledger.name_of(command) in (id, inner):
                    now[id] = inner
                    lost["id " + id] = "%s lost its wrapper (%s %s)" % (id, fields, command[:60])
                    break
        named = {routine_ledger.name_of(command) for key in lost if key.startswith("id ")
                 for _, command in bare if routine_ledger.name_of(command) in (key[3:], now.get(key[3:]))}
        for fields, command in bare:
            if "routine-run.py" not in command and routine_ledger.name_of(command) not in named:
                lost["line %s %s" % (fields, command)] = "%s runs without routine-run.py (%s %s)" % (
                    routine_ledger.name_of(command), fields, command[:60])
        self.state["wrapped"] = now
        self.lost = lost

    def tell_unwatched(self):
        """One `fail` for every crontab line and timer nothing watches, sent again only when that
        list changes. The watchdog's own ticket stays open while the list is not empty."""
        if self.lost is None:
            return
        lost = dict(self.lost, **self.bare_timers)
        if set(lost) - set(self.state.get("lost", {})):
            self.append(ID, "fail", "%d Pi job(s) not watched: %s"
                        % (len(lost), "; ".join(lost[key] for key in sorted(lost))), deliver=True)
        self.state["lost"] = lost

    def unreadable(self, lines):
        """A wrapped routine every one of whose runs says routine-run.py could read no output. One
        `fail`, sent again only when that list changes, the way unwatched() reports a line nothing watches."""
        # Its stdout goes nowhere the wrapper can read and it writes no latest log, so an attention
        # line it prints reaches nobody and its exit code is the only thing grading it.
        graded = ("ok", "fail", "attention")
        blind = {}
        for fields, command in lines:
            id = routine_ledger.name_of(command)
            mine = [row for row in self.rows if row["id"] == id and row["outcome"] in graded]
            if not mine or any(UNREAD not in row["reason"] for row in mine):
                continue
            blind[id] = "%s cannot report: %d run(s) and not one routine-run.py could read (%s)" % (
                id, len(mine), fields)
        if set(blind) - set(self.state.get("unreadable", {})):
            self.append(ID, "fail", "%d routine(s) whose output cannot reach routine-run.py: %s"
                        % (len(blind), "; ".join(blind[key] for key in sorted(blind))), deliver=True)
        self.state["unreadable"] = blind

    def timer_names(self):
        """id -> the timer that starts it, for every wrapped service timer_fires() listed. It fills
        the slot a crontab line fills with its cron fields, which a timer-started routine has none of."""
        names = {}
        for key in sorted(self.found):
            names.setdefault(key.rsplit(" ", 1)[-1], key[len("timer:"):].rsplit(" ", 1)[0])
        return names

    def no_status(self, lines, timers):
        """A wrapped routine whose every ok run printed no ROUTINE-STATUS line, so one failure leaves its
        ticket open for good. One `fail`, sent again only when that list grows, the way unreadable() reports."""
        quiet = {}
        # Both schedulers are walked, since a timer starts a routine as invisibly as cron: `lines`
        # names each routine by its cron fields, `timers` by the timer that starts it.
        scheduled = [(routine_ledger.name_of(command), fields) for fields, command in lines]
        # Cron first, so an id both schedulers start is named by its cron fields.
        named = {id for id, _ in scheduled}
        scheduled.extend((id, timer) for id, timer in sorted(timers.items()) if id not in named)
        for id, schedule in scheduled:
            oks = [row for row in self.rows if row["id"] == id and row["outcome"] == "ok"
                   and row["start"] >= NOSTATUS_SINCE]
            if not oks or any(NOSTATUS not in row["reason"] for row in oks):
                continue
            quiet[id] = "%s: %d clean run(s), none printed `ROUTINE-STATUS: ok` (%s)" % (
                id, len(oks), schedule)
        if set(quiet) - set(self.state.get("nostatus", {})):
            self.append(ID, "fail", "%d routine(s) whose tickets no clean run can close, because a clean "
                        "run prints no `ROUTINE-STATUS: ok <what it did>` line; make each print one: %s"
                        % (len(quiet), "; ".join(quiet[key] for key in sorted(quiet))), deliver=True)
        self.state["nostatus"] = quiet

    def timer_fires(self):
        """(key "timer:[user ]<timer> <id>", id, fire) per wrapped service a timer starts or Wants=.
        A missed due time means a stopped timer. A silent systemctl fails once per outage."""
        triggers_before = self.state.get("timers", {})
        due_before = self.state.get("due", {})
        down_before = self.state.get("down", {})
        known = set(triggers_before) | set(due_before) | set(self.state.get("watch", {}))
        triggers, due, down, found, bare = {}, {}, {}, {}, {}
        blind = []
        for scope in ([], ["--user"]):
            name = "user" if scope else "system"
            code, listed = systemctl(scope + ["list-units", "--type=timer", "--all",
                                              "--no-legend", "--plain"])
            if code != 0:
                down[name] = down_before.get(name, self.now)
                if not scope or any(timer_scope(key) == name for key in known):
                    error = (listed.strip().splitlines() or ["no output"])[-1]
                    blind.append((name, "systemctl%s (%s)" % (" --user" if scope else "", error[:80])))
                triggers.update((key, at) for key, at in triggers_before.items()
                                if timer_scope(key) == name)
                due.update((key, at) for key, at in due_before.items() if timer_scope(key) == name)
                # A scope that could not be read keeps the unwatched timers it had.
                bare.update((key, text) for key, text in self.state.get("lost", {}).items()
                            if key.startswith("timer %s" % ("user " if scope else "")) and
                            (scope or not key.startswith("timer user ")))
                continue
            names = [line.split()[0] for line in listed.splitlines()
                     if line.split() and line.split()[0].endswith(".timer")]
            timers = unit_show(scope, names, ["Id", "Unit", "LastTriggerUSec", "FragmentPath",
                                              "NextElapseUSecRealtime", "NextElapseUSecMonotonic"])
            units = {unit.get("Id"): unit for unit in unit_show(
                scope, sorted({timer["Unit"] for timer in timers if timer.get("Unit")}),
                ["Id", "ExecStart", "Wants"])}
            wanted = sorted({name for unit in units.values() for name in unit.get("Wants", "").split()
                             if name.endswith(".service") and name not in units})
            units.update((unit.get("Id"), unit) for unit in unit_show(scope, wanted, ["Id", "ExecStart"]))
            # A timer the owner installed, not one the distribution ships under /lib.
            mine = os.path.join(HOME, ".config", "systemd") if scope else "/etc/systemd/system"
            for timer in timers:
                started = timer.get("Unit", "")
                pulled = units.get(started, {}).get("Wants", "").split()
                for service in [started] + [name for name in pulled if name.endswith(".service")]:
                    command = units.get(service, {}).get("ExecStart", "")
                    if not routine_ledger.wrapped(command):
                        run = re.search(r"argv\[\]=(.*?) ;", command)
                        argv = run.group(1) if run else command
                        if timer.get("FragmentPath", "").startswith(mine + "/") and argv.strip() \
                                and argv.split()[0] not in IDLE and not exempt(argv + " " + service):
                            bare["timer %s%s %s" % ("user " if scope else "", timer.get("Id"), service)] = (
                                "%s runs without routine-run.py (%s %s)" % (
                                    service, timer.get("Id"), argv[:60]))
                        continue
                    key = "timer:%s%s %s" % ("user " if scope else "", timer.get("Id"),
                                             routine_ledger.name_of(command))
                    found[key] = (clock_time(timer.get("LastTriggerUSec", "")), next_elapse(timer))
        out = []
        for key in set(found) | set(due_before):
            if key in due and key not in found:
                continue
            id = key.rsplit(" ", 1)[-1]
            trigger, upcoming = found.get(key, (0.0, 0.0))
            fires = {trigger, triggers_before.get(key, 0)} if key in found else set()
            waiting = set(due_before.get(key, [])) | ({upcoming} if upcoming else set())
            for fire in sorted(waiting):
                if self.now - fire >= 600:
                    fires.add(fire)
                else:
                    due.setdefault(key, []).append(fire)
            if trigger:
                triggers[key] = trigger
            # Fire 0 judges nothing; it starts the key's "first seen" now, so a
            # timer is judged from its first listing, as a cron line is.
            out.extend([(key, id, 0.0)] + [(key, id, fire) for fire in fires
                                            if fire and self.now - fire >= 600])
        if blind:
            # Checking nothing is not ok: this fail is the run's own row.
            self.blind = True
            since = min(down[name] for name, _ in blind)
            self.append(ID, "fail", "%s did not answer%s; %s timers were not checked"
                        % (" and ".join(what for _, what in blind),
                           "" if since == self.now else " since %s" % time.strftime(
                               "%Y-%m-%d %H:%M", time.localtime(since)),
                           " and ".join(name for name, _ in blind)),
                        deliver=any(name not in down_before for name, _ in blind))
        self.found = found
        self.bare_timers = bare
        self.state["timers"] = triggers
        self.state["due"] = due
        self.state["down"] = down
        return out

    def mac(self):
        """The Mac's LaunchAgents, read over ssh once an hour. A Mac that doesn't answer is asleep, not broken."""
        due = [label for label, id in MAC_AGENTS.items() if not self.has_row(id, self.now - 3600)]
        if not due:
            return
        try:
            done = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "trenton-mac",
                 "launchctl list; echo ---; stat -f %z " + BYPASS_ERR + " 2>/dev/null || echo 0"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return
        if done.returncode != 0 or "\n---\n" not in done.stdout:
            return
        listing, err_size = done.stdout.split("\n---\n", 1)
        status = {}
        for line in listing.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                status[parts[2].strip()] = parts[1].strip()
        for label in due:
            problems, waking = [], False
            code = status.get(label)
            if code is None:
                problems.append("%s isn't loaded" % label)
            elif code not in ("0", "-") + LAUNCHD_STOPS:
                problems.append("%s last exited with %s" % (label, code))
            if label == "com.sunday.live":
                try:
                    age = self.now - os.stat(LIVE_FILE).st_mtime
                except OSError:
                    age = None
                stale = age is None or age > LIVE_LIMIT
                slept = live_asleep(LIVE_REACH, self.now)
                since = self.state.get("waking")
                since = since if isinstance(since, (int, float)) else None
                if stale and slept is not None and slept <= LIVE_LIMIT and (
                        since is None or self.now - since <= LIVE_WAKE_HOLD):
                    # Unreachable a moment ago, so the Mac is waking: judge nothing, write no row.
                    # Bounded by LIVE_WAKE_HOLD from the first held pass.
                    waking = True
                    self.state["waking"] = self.now if since is None else since
                    self.held.append("%s while the Mac wakes (unreachable %d seconds ago, the push "
                                     "%s old)" % (label, slept, "missing" if age is None
                                                  else "%d minutes" % (age // 60)))
                elif stale:
                    problems.append("the Mac answers but %s is %s" % (
                        LIVE_FILE.replace(HOME, "~"),
                        "missing" if age is None else "%d minutes old" % (age // 60)))
                else:
                    problems += live_contents(LIVE_FILE)
                if not waking:
                    # The stretch is over, one way or the other. The next one gets its own hold.
                    self.state.pop("waking", None)
                off, since = live_off(LIVE_REACH, self.now)
                late, why = live_late(LIVE_AGES, self.now, off, since)
                if why:
                    problems.append(why)
                elif late > LIVE_LATE:
                    # The limit, not the count, so the reason reads the same on the next run.
                    problems.append("the push was over a minute old in more than %d of the last hour's "
                                    "minutes while the Mac was awake" % LIVE_LATE)
            if label == "com.taylorurl.claude-bypass-guard" and err_size.strip() not in ("", "0"):
                problems.append("%s has %s bytes of errors" % (BYPASS_ERR, err_size.strip()))
            if problems:
                self.append(MAC_AGENTS[label], "fail", "; ".join(problems), deliver=True)
            elif waking:
                continue
            else:
                self.append(MAC_AGENTS[label], "ok", "%s ran clean" % label)
                self.clean(MAC_AGENTS[label], "%s ran clean" % label)

    def garmin(self):
        """Once an hour: Garmin must have answered Sunday's live picture within GARMIN_LIMIT. Says only
        how old the read is, never a figure from the watch."""
        if self.has_row(GARMIN_ID, self.now - 3600):
            return
        try:
            with open(LIVE_PICTURE) as handle:
                read_at = json.load(handle)["watch"]["read_at"]
            stale = self.now - read_at > GARMIN_LIMIT
        except (OSError, ValueError, KeyError, TypeError):
            stale = True
        if stale:
            self.append(GARMIN_ID, "fail", "Garmin has not answered Sunday's live picture in %d hours. On the "
                        "Pi, ~/voice-assistant/services/watches/GarminService.py now says why. A refused key "
                        "needs a new one from the owner, made in Garmin Connect and saved as "
                        "garmin-gcdc-api-key" % (GARMIN_LIMIT // 3600), deliver=True)
        else:
            self.append(GARMIN_ID, "ok", "Garmin answered Sunday's live picture")
            self.clean(GARMIN_ID, "Garmin answered Sunday's live picture")

    def sweep(self):
        """Once an hour: each machine the privacy sweep covers must have finished clean yesterday or
        today. Names the machine and the day only, never anything the sweep found or removed."""
        # A clean day writes nothing: by rule the sweep keeps no log, count, report or ledger row, so
        # the hourly throttle lives in this watchdog's own state file, not in an `ok` row.
        if self.now - self.state.get("swept", {}).get("checked", 0) < 3600:
            return
        self.state["swept"] = {"checked": self.now}
        try:
            with open(os.path.join(SWEEP, "config.json")) as handle:
                devices = [(dev["name"], dev.get("ssh")) for dev in json.load(handle)["devices"]]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            devices = None
        try:
            with open(os.path.join(SWEEP, "state.json")) as handle:
                days = json.load(handle)
            days = days if isinstance(days, dict) else {}
        except (OSError, ValueError):
            days = {}
        yesterday = time.strftime("%Y-%m-%d", time.localtime(self.now - 86400))
        away = time.strftime("%Y-%m-%d", time.localtime(self.now - SWEEP_AWAY_DAYS * 86400))
        problems, asleep = [], []
        if devices is None:
            problems = ["~/privacy-sweep/config.json can't be read, so no machine's sweep can be checked"]
        for name, ssh in devices or []:
            day = days.get(name)
            if isinstance(day, str) and day >= yesterday:
                continue
            if not isinstance(day, str):
                # No day is no measure of how long it has been away, so there is nothing to hold it
                # against: a machine that has never swept is reported whether it answers or not.
                problems.append("%s has never finished a clean sweep" % name)
            elif day < away or sweep_ready(ssh):
                # Past the bound, or here, idle and still behind. Either way it is the machine's own
                # fault and the owner hears about it.
                problems.append("%s has not finished a clean sweep since %s" % (name, day))
            else:
                # Asleep or in use, not behind. Judge nothing: the sweep's timer catches it up on the
                # hour once it's free, and the bound above reports it if it never is.
                asleep.append(name)
                self.held.append("%s's privacy sweep while it's asleep or in use (last clean day %s)"
                                 % (name, day))
        # Only the `fail` row reaches the ledger, because the Failure Door needs it to open a ticket.
        if problems:
            self.append(SWEEP_ID, "fail", "the daily privacy sweep is behind: %s. Check only that the "
                        "machine answers ssh from the Pi and that machine-sweep.timer starts it; never open "
                        "~/privacy-sweep or record what it removes" % "; ".join(problems), deliver=True)
        elif asleep:
            # A held machine is neither clean nor behind, so no row is written and an open ticket
            # stays open until the machine wakes and sweeps.
            return
        else:
            self.clean(SWEEP_ID, "every machine finished a clean privacy sweep yesterday or today")

    def deliver(self):
        """Send this run's problems and any left over from earlier runs, at most MAX_DELIVERIES."""
        # A repeat keeps its place in line and ids sent last run go to the back, so when more than
        # MAX_DELIVERIES stay broken, each is sent in turn.
        before = self.state.get("sent", [])
        rank = lambda item: before.index(item["id"]) + 1 if item["id"] in before else 0
        queue = {}
        for item in self.state.get("pending", []) + sorted(self.new, key=rank):
            queue[item["id"]] = item
        # A routine taken out of the crontab since it went missing has nothing left to report.
        waiting = [item for item in queue.values()
                   if item["outcome"] != "missing" or item["id"] in self.ids]
        left = waiting[MAX_DELIVERIES:]
        sent_now = []
        for item in waiting[:MAX_DELIVERIES]:
            if self.dry:
                print("deliver %s %s: %s" % (item["id"], item["outcome"], item["reason"]))
                self.delivered += 1
                continue
            try:
                sent = send(item) == 0
            except Exception:
                sent = False
            if sent:
                self.delivered += 1
                sent_now.append(item["id"])
            else:
                # Tried again next run; one entry per id keeps the queue small.
                left.append(item)
        self.state["pending"] = left
        self.state["sent"] = sent_now

    def trim(self):
        """Keep the ledger to 8 days, on the first run after 03:00 each day."""
        local = time.localtime(self.now)
        if local.tm_hour < 3:
            return
        today = time.strftime("%Y-%m-%d", local)
        stamp = os.path.join(routine_ledger.RUN_DIR, "watchdog-trim.stamp")
        try:
            with open(stamp) as handle:
                if handle.read().strip() == today:
                    return
        except OSError:
            pass
        if self.dry:
            print("trim the ledger to 8 days")
            return
        routine_ledger.trim(8)
        os.makedirs(routine_ledger.RUN_DIR, exist_ok=True)
        with open(stamp, "w") as handle:
            handle.write(today + "\n")

    def last_rows(self):
        """id -> start of its newest row, the ledger's and the saved ones."""
        last = dict(self.state.get("last", {}))
        for row in self.rows:
            if row["start"] > last.get(row["id"], 0):
                last[row["id"]] = row["start"]
        return last

    def save(self):
        # Kept for the routines in the crontab now; a missing row counts, so a
        # fire older than the ledger is still reported only once.
        last = self.last_rows()
        self.state["last"] = {id: last[id] for id in self.ids if id in last}
        if self.dry:
            return
        os.makedirs(routine_ledger.RUN_DIR, exist_ok=True)
        temp = STATE + ".tmp"
        with open(temp, "w") as handle:
            json.dump(self.state, handle)
        os.replace(temp, STATE)


def send(item):
    """Hand one problem to routine-deliver.py with exit 0 and a ROUTINE-STATUS line, so the reason
    becomes the ticket's subject; exit 1 would read as a crash."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    log = os.path.join(LOGS, "%s-watchdog-%s.log" % (item["id"], stamp))
    with open(log, "w") as handle:
        handle.write("routine-watchdog found %s %s.\n\nROUTINE-STATUS: attention %s\n"
                     % (item["id"], item["outcome"], item["reason"]))
    prune_logs(item["id"])
    credential = subprocess.run(
        ["python3", os.path.join(BIN, "owner_config.py"), "get", "notify.mail_credential",
         "resend-api-key"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=HELPER_SECONDS).stdout.strip() or "resend-api-key"
    done = subprocess.run(
        [os.path.join(BIN, "with-credential.py"), credential + "=RESEND_API_KEY", "--",
         "python3", os.path.join(BIN, "routine-deliver.py"), item["id"], "0", log],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=HELPER_SECONDS)
    return logged(item["id"], done)


def open_tickets(path):
    """The tickets a routine's `<routine>.ticket.json` holds: one entry per standing problem
    (`{"problems": {<key>: {"ticket": N}}}`), and the older single `"ticket"` shape is still read."""
    try:
        with open(path) as handle:
            found = json.load(handle)
    except (OSError, ValueError):
        return []
    if not isinstance(found, dict):
        return []
    held = found.get("problems")
    if isinstance(held, dict):
        return [kept["ticket"] for kept in held.values()
                if isinstance(kept, dict) and kept.get("ticket")]
    return [found["ticket"]] if found.get("ticket") else []


def waiting_on_clean(id):
    """True when id has an open ticket or a send hold, as routine-run.py's awaiting_clean_run reads it."""
    if os.path.exists(os.path.join(LOGS, id + ".deliver.json")):
        return True
    return bool(open_tickets(os.path.join(LOGS, id + ".ticket.json")))


def clean(id, why, gone=False):
    """Hand a clean result to `routine-deliver.py --clean`, as routine-run.py does after an ok run.
    For a removed routine, `why` is the closing comment."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    log = os.path.join(LOGS, "%s-watchdog-%s.log" % (id, stamp))
    with open(log, "w") as handle:
        handle.write("routine-watchdog: %s.\n\nROUTINE-STATUS: ok %s\n" % (why, why))
    prune_logs(id)
    done = subprocess.run(
        ["python3", os.path.join(BIN, "routine-deliver.py"), "--clean", id, log] + ([why] if gone else []),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=HELPER_SECONDS)
    return logged(id, done)


def logged(id, done):
    """Copy a deliver call's output into deliver.log, stamped, and return its exit code."""
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    if lines:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(os.path.join(LOGS, "deliver.log"), "a") as handle:
            handle.writelines("%s  %s  %s\n" % (now, id, line) for line in lines)
    return done.returncode


def prune_logs(id):
    """Keep the newest KEEP_LOGS watchdog logs for this id; the stamp in the name sorts by time."""
    prefix = "%s-watchdog-" % id
    try:
        names = sorted(name for name in os.listdir(LOGS)
                       if name.startswith(prefix) and name.endswith(".log"))
    except OSError:
        return
    for name in names[:-KEEP_LOGS]:
        try:
            os.unlink(os.path.join(LOGS, name))
        except OSError:
            pass


def exempt(command):
    return any(name in command for name in EXEMPT)


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def text(value):
    return isinstance(value, str)


# Each state key maps name -> value: "due" holds fire times still to judge, "watch" holds
# [period, newest run, newest missing row].
STATE_MAPS = {"seen": number, "last": number, "timers": number, "wrapped": text, "lost": text,
              "down": number, "absent": number, "unreadable": text, "nostatus": text,
              "swept": number,
              "due": lambda value: isinstance(value, list) and all(number(at) for at in value),
              "watch": lambda value: isinstance(value, list) and len(value) == 3 and all(number(at) for at in value)}


def load_state():
    """(state, True when the file was there but had the wrong shape)."""
    try:
        with open(STATE) as handle:
            state = json.load(handle)
    except FileNotFoundError:
        return {}, False
    except (OSError, ValueError):
        return {}, True
    if not isinstance(state, dict):
        return {}, True
    for key, check in STATE_MAPS.items():
        value = state.get(key, {})
        if not isinstance(value, dict) or not all(
                text(name) and check(at) for name, at in value.items()):
            return {}, True
    sent = state.get("sent", [])
    if not isinstance(sent, list) or not all(text(id) for id in sent):
        return {}, True
    pending = state.get("pending", [])
    if not isinstance(pending, list) or not all(
            isinstance(item, dict) and all(text(item.get(name)) for name in ("id", "outcome", "reason"))
            for item in pending):
        return {}, True
    return state, False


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


def systemctl(arguments):
    """(exit code, output) of a read-only systemctl call; stderr is kept for the reason it failed."""
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        done = subprocess.run(["systemctl"] + arguments, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    return done.returncode, done.stdout if done.returncode == 0 else done.stdout + done.stderr


def unit_show(scope, units, properties):
    """`systemctl show` for several units: one dict per unit."""
    if not units:
        return []
    arguments = scope + ["show"]
    for name in properties:
        arguments += ["-p", name]
    out = []
    code, listed = systemctl(arguments + units)
    for block in (listed if code == 0 else "").split("\n\n"):
        unit = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if unit:
            out.append(unit)
    return out


def clock_time(text):
    """Epoch of systemd's "Wed 2026-12-02 20:56:32 CST" (local time); 0 for n/a or empty."""
    parts = text.split()
    for at, part in enumerate(parts[:-1]):
        if re.match(r"\d{4}-\d\d-\d\d$", part):
            try:
                return time.mktime(time.strptime(part + " " + parts[at + 1], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                return 0.0
    return 0.0


# systemd's own time span units, as `systemctl show` prints them ("12h 10min 30.01s").
SPAN = {"y": 31557600, "month": 2629800, "w": 604800, "d": 86400, "h": 3600, "min": 60,
        "s": 1, "ms": 0.001, "us": 0.000001}


def next_elapse(timer):
    """Epoch of the timer's next fire, or 0 when stopped. Calendar timers give local time; boot
    or OnUnitActiveSec= timers give the monotonic clock that time.monotonic() reads."""
    out = [clock_time(timer.get("NextElapseUSecRealtime", ""))]
    span = timer.get("NextElapseUSecMonotonic", "")
    parts = re.findall(r"([\d.]+)(month|min|ms|us|[ywdhs])", span)
    if parts and "".join(number + unit for number, unit in parts) == span.replace(" ", ""):
        seconds = sum(float(number) * SPAN[unit] for number, unit in parts)
        if seconds > 0:
            out.append(time.time() + seconds - time.monotonic())
    return min((at for at in out if at), default=0.0)


def reported(ran, flagged):
    """True when a missing row came after the routine's newest run: this outage is already reported."""
    return flagged > ran


def how_long(seconds):
    minutes = max(1, round(seconds / 60))
    if minutes >= 120:
        return "%g hours" % round(minutes / 60.0, 1)
    return "minute" if minutes == 1 else "%d minutes" % minutes


def timer_scope(key):
    return "user" if key.startswith("timer:user ") else "system"


def pid_ids():
    try:
        return {name[:-4] for name in os.listdir(routine_ledger.RUN_DIR) if name.endswith(".pid")}
    except OSError:
        return set()


def main():
    global routine_ledger, STATE
    dry = "--dry-run" in sys.argv[1:]
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import routine_ledger
        STATE = os.path.join(routine_ledger.RUN_DIR, "watchdog-state.json")
        if not dry:
            # Five slow sends can outlast the 15-minute gap. A second watchdog
            # would send the same items and overwrite the state, so it leaves.
            os.makedirs(routine_ledger.RUN_DIR, exist_ok=True)
            lock = open(os.path.join(routine_ledger.RUN_DIR, "watchdog.lock"), "a")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
        run = Run(dry)
        # Died first: it clears dead pid files, which the missing check reads as runs.
        run.died()
        run.missing()
        run.mac()
        run.sweep()
        run.garmin()
        run.deliver()
        run.save()
        run.trim()
        reset = "; the state file had the wrong shape, so it started fresh" if run.reset else ""
        if not run.blind:
            held = "; held %s" % ", ".join(run.held) if run.held else ""
            run.append(ID, "ok", "%d new problems, %d delivered, %d waiting%s%s"
                       % (len(run.new), run.delivered, len(run.state["pending"]), held, reset))
            # Its own trouble has cleared: nothing of its own new or waiting, no unwatched line and
            # no routine whose clean runs print no status line.
            if not run.state.get("lost") and not run.state.get("nostatus") and not any(
                    item["id"] == ID for item in run.new + run.state["pending"]):
                run.clean(ID, "routine-watchdog checked every routine")
    except Exception as error:
        # Never raise to cron. The failure goes in the ledger, where the
        # nightly review reads it.
        reason = "%s: %s" % (type(error).__name__, error)
        try:
            if dry:
                print("append %s fail: %s" % (ID, reason))
            else:
                routine_ledger.append(ID, "fail", 1, 0.0, reason)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
