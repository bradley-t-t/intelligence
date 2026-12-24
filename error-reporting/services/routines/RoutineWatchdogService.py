#!/usr/bin/env python3
"""Writes the ledger rows a run can't write itself (died, missing, unwatched) and sends each new
problem to routine-deliver.py. Cron runs it bare every 15 minutes; --dry-run writes nothing."""
import fcntl
import os
import sys

ID = "routine-watchdog"

# Run without routine-run.py on purpose; every other crontab line and owner timer service must use
# it. Matched by substring: a command containing an entry never counts as unwatched.
EXEMPT = ("privacy-sweep", "routine-watchdog.py")


def exempt(command):
    return any(name in command for name in EXEMPT)


def main():
    dry = "--dry-run" in sys.argv[1:]
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import routine_ledger
        # After the ledger, so a missing or broken part still leaves its fail row there.
        from RoutineWatchdogCoverageService import Coverage
        from RoutineWatchdogDeliverService import Deliveries
        from RoutineWatchdogGarminService import GarminWatch
        from RoutineWatchdogMacService import MacAgents
        from RoutineWatchdogMissedService import MissedRuns
        from RoutineWatchdogRecordService import Record
        from RoutineWatchdogSweepService import PrivacySweep
        from RoutineWatchdogTimerService import Timers
        if not dry:
            # Five slow sends can outlast the 15-minute gap. A second watchdog
            # would send the same items and overwrite the state, so it leaves.
            os.makedirs(routine_ledger.RUN_DIR, exist_ok=True)
            lock = open(os.path.join(routine_ledger.RUN_DIR, "watchdog.lock"), "a")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
        run = Record(dry, routine_ledger, ID)
        deliveries = Deliveries(run)
        timers = Timers(run, exempt)
        missed = MissedRuns(run, timers, Coverage(run, deliveries, timers, exempt))
        # Died first: it clears dead pid files, which the missing check reads as runs.
        missed.died()
        missed.missing()
        MacAgents(run, deliveries).mac()
        PrivacySweep(run, deliveries).sweep()
        GarminWatch(run, deliveries).garmin()
        deliveries.deliver()
        run.save()
        run.trim()
        reset = "; the state file had the wrong shape, so it started fresh" if run.reset else ""
        if not run.blind:
            held = "; held %s" % ", ".join(run.held) if run.held else ""
            run.append(ID, "ok", "%d new problems, %d delivered, %d waiting%s%s"
                       % (len(run.new), deliveries.delivered, len(run.state["pending"]), held, reset))
            # Its own trouble has cleared: nothing of its own new or waiting, no unwatched line and
            # no routine whose clean runs print no status line.
            if not run.state.get("lost") and not run.state.get("nostatus") and not any(
                    item["id"] == ID for item in run.new + run.state["pending"]):
                deliveries.clean(ID, "routine-watchdog checked every routine")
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
