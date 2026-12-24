"""Reads the systemd timers that start routines: when each fired, when it fires next and which run unwatched."""
import os
import re
import subprocess
import time

HOME = os.path.expanduser("~")
# A service that does nothing itself, such as one that only pulls others in on one clock.
IDLE = ("/bin/true", "/usr/bin/true")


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


def timer_scope(key):
    return "user" if key.startswith("timer:user ") else "system"


class Timers:
    def __init__(self, record, exempt):
        self.record = record
        self.ledger, self.id = record.ledger, record.id
        self.now, self.state, self.append = record.now, record.state, record.append
        self.exempt = exempt
        # Timers the owner installed whose service runs without the wrapper: key -> what to say.
        self.bare_timers = {}
        # Wrapped timer key -> (last trigger, next fire), as systemctl listed it this run.
        self.found = {}

    def timer_names(self):
        """id -> the timer that starts it, for every wrapped service timer_fires() listed. It fills
        the slot a crontab line fills with its cron fields, which a timer-started routine has none of."""
        names = {}
        for key in sorted(self.found):
            names.setdefault(key.rsplit(" ", 1)[-1], key[len("timer:"):].rsplit(" ", 1)[0])
        return names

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
                    if not self.ledger.wrapped(command):
                        run = re.search(r"argv\[\]=(.*?) ;", command)
                        argv = run.group(1) if run else command
                        if timer.get("FragmentPath", "").startswith(mine + "/") and argv.strip() \
                                and argv.split()[0] not in IDLE and not self.exempt(argv + " " + service):
                            bare["timer %s%s %s" % ("user " if scope else "", timer.get("Id"), service)] = (
                                "%s runs without routine-run.py (%s %s)" % (
                                    service, timer.get("Id"), argv[:60]))
                        continue
                    key = "timer:%s%s %s" % ("user " if scope else "", timer.get("Id"),
                                             self.ledger.name_of(command))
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
            self.record.blind = True
            since = min(down[name] for name, _ in blind)
            self.append(self.id, "fail", "%s did not answer%s; %s timers were not checked"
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
