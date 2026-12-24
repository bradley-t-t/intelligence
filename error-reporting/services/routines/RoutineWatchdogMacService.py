"""Checks the Mac's LaunchAgents over ssh, and the live picture one of them pushes."""
import os
import subprocess

from RoutineWatchdogLiveService import (HOME, LIVE_AGES, LIVE_FILE, LIVE_LATE, LIVE_LIMIT, LIVE_REACH,
                                        live_asleep, live_contents, live_late, live_off)

# The Mac LaunchAgents checked over ssh, and the ledger id for each.
MAC_AGENTS = {
    "com.sunday.live": "mac-sunday-live",
    "com.taylorurl.claude-bypass-guard": "mac-claude-bypass-guard",
}
# Seconds the age check may hold while the Mac looks freshly woken: one 15-minute watchdog gap
# plus slack. Still stale after the hold means the Mac is flapping, which is reported.
LIVE_WAKE_HOLD = 20 * 60
# Relative to the Mac's home directory, where the ssh command starts.
BYPASS_ERR = ".claude/state/bypass-guard.err"
# launchd's own stops (SIGTERM, SIGKILL) when it unloads or restarts a job. They
# aren't the job failing.
LAUNCHD_STOPS = ("-15", "-9")


class MacAgents:
    def __init__(self, record, deliveries):
        self.now, self.state, self.held = record.now, record.state, record.held
        self.append, self.has_row, self.clean = record.append, record.has_row, deliveries.clean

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
