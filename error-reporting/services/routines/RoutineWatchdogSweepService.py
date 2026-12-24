"""Checks that the daily privacy sweep finished clean on each machine it covers."""
import json
import os
import re
import subprocess
import time

HOME = os.path.expanduser("~")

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


class PrivacySweep:
    def __init__(self, record, deliveries):
        self.now, self.state, self.held, self.rows = record.now, record.state, record.held, record.rows
        self.append, self.clean = record.append, deliveries.clean

    def sweep(self):
        """Once an hour: each machine the privacy sweep covers must have finished clean yesterday or
        today. Names the machine and the day only, never anything the sweep found or removed."""
        # By rule the sweep keeps no log, count, report or ledger row, so the hourly throttle lives in
        # this watchdog's own state file; the watchdog's only clean row is the one that ends a fail.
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
        # A `fail` row reaches the ledger every pass that finds the sweep behind, because the Failure Door
        # needs it to open a ticket; an `ok` row only on the first clean pass after one, so the ledger's
        # newest privacy-sweep row says it was put right without a row every quarter hour.
        if problems:
            self.append(SWEEP_ID, "fail", "the daily privacy sweep is behind: %s. Check only that the "
                        "machine answers ssh from the Pi and that machine-sweep.timer starts it; never open "
                        "~/privacy-sweep or record what it removes" % "; ".join(problems), deliver=True)
        elif asleep:
            # A held machine is neither clean nor behind, so no row is written and an open ticket
            # stays open until the machine wakes and sweeps.
            return
        else:
            why = "every machine finished a clean privacy sweep yesterday or today"
            mine = [row for row in self.rows if row["id"] == SWEEP_ID]
            if mine and max(mine, key=lambda row: row["start"])["outcome"] == "fail":
                self.append(SWEEP_ID, "ok", why)
            self.clean(SWEEP_ID, why)
