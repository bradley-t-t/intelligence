"""Finds the routines nothing can watch: no wrapper, no readable output, no status line, or no longer scheduled."""
import os
import re

from RoutineWatchdogGarminService import GARMIN_ID
from RoutineWatchdogMacService import MAC_AGENTS
from RoutineWatchdogSweepService import SWEEP_ID

LOGS = os.path.join(os.path.expanduser("~"), "routine-logs")

# The marker routine-run.py puts on a run whose output it could read nowhere. A routine every
# one of whose runs carries it has never once been able to report.
UNREAD = "no output reached routine-run.py"
# routine-run.py's marker for an ok run with no ROUTINE-STATUS line. routine-deliver.py closes a
# ticket only on an ok line, so a routine whose ok runs all carry it never closes its ticket.
NOSTATUS = "exit 0 with no ROUTINE-STATUS line"
# When routine-run.py began writing that marker on the Pi (2026-12-04 18:18 UTC). An ok row from
# before it has no marker either way, so it says nothing about a status line and is not read.
NOSTATUS_SINCE = 1796408306
# Days an id must be off every list, with no ledger row, before its ticket is closed as removed.
GONE_DAYS = 8


class Coverage:
    def __init__(self, record, deliveries, timers, exempt):
        self.ledger, self.id = record.ledger, record.id
        self.now, self.rows, self.state = record.now, record.rows, record.state
        self.append, self.last_rows, self.clean = record.append, record.last_rows, deliveries.clean
        self.timers = timers
        self.exempt = exempt
        self.lost = None

    def removed(self, listed, running):
        """Close the tickets of ids no crontab line, timer or Mac agent names for GONE_DAYS with no
        ledger row, since no run is left to close them. state["absent"] holds when each left."""
        keep = {self.ledger.name_of(command) for fields, command in listed}
        keep |= {key.rsplit(" ", 1)[-1] for key in set(self.timers.found) | set(self.state.get("watch", {}))}
        keep |= set(MAC_AGENTS.values()) | {self.id, SWEEP_ID, GARMIN_ID} | running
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

    def unwatched(self, listed, lines):
        """Crontab lines with a mistyped wrapper, or wrapped once and bare now: one `fail`, sent
        again only when that list changes. A routine whose line is gone is forgotten."""
        before = self.state.get("wrapped", {})
        # id -> the name of the command it wraps, which is what its line is
        # called once the wrapper is taken off.
        now = {self.ledger.name_of(command):
               self.ledger.name_of(re.split(r"routine-run\.py\s+[\w.-]+\s+--(?:\s|$)", command, maxsplit=1)[-1])
               for fields, command in lines}
        bare = [(fields, command) for fields, command in listed
                if not self.ledger.wrapped(command) and not self.exempt(command)]
        lost = {}
        for fields, command in bare:
            if "routine-run.py" in command:
                lost["line %s %s" % (fields, command)] = "mistyped wrapper, runs nothing (%s %s)" % (
                    fields, command[:60])
        for id, inner in before.items():
            if id in now or self.exempt(id + " " + inner):
                continue
            for fields, command in bare:
                if re.search(r"routine-run\.py\s+%s\s" % re.escape(id), command + " "):
                    # Its mistyped line is reported above; just remember it.
                    now[id] = inner
                    break
                if self.ledger.name_of(command) in (id, inner):
                    now[id] = inner
                    lost["id " + id] = "%s lost its wrapper (%s %s)" % (id, fields, command[:60])
                    break
        named = {self.ledger.name_of(command) for key in lost if key.startswith("id ")
                 for _, command in bare if self.ledger.name_of(command) in (key[3:], now.get(key[3:]))}
        for fields, command in bare:
            if "routine-run.py" not in command and self.ledger.name_of(command) not in named:
                lost["line %s %s" % (fields, command)] = "%s runs without routine-run.py (%s %s)" % (
                    self.ledger.name_of(command), fields, command[:60])
        self.state["wrapped"] = now
        self.lost = lost

    def tell_unwatched(self):
        """One `fail` for every crontab line and timer nothing watches, sent again only when that
        list changes. The watchdog's own ticket stays open while the list is not empty."""
        if self.lost is None:
            return
        lost = dict(self.lost, **self.timers.bare_timers)
        if set(lost) - set(self.state.get("lost", {})):
            self.append(self.id, "fail", "%d Pi job(s) not watched: %s"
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
            id = self.ledger.name_of(command)
            mine = [row for row in self.rows if row["id"] == id and row["outcome"] in graded]
            if not mine or any(UNREAD not in row["reason"] for row in mine):
                continue
            blind[id] = "%s cannot report: %d run(s) and not one routine-run.py could read (%s)" % (
                id, len(mine), fields)
        if set(blind) - set(self.state.get("unreadable", {})):
            self.append(self.id, "fail", "%d routine(s) whose output cannot reach routine-run.py: %s"
                        % (len(blind), "; ".join(blind[key] for key in sorted(blind))), deliver=True)
        self.state["unreadable"] = blind

    def no_status(self, lines, timers):
        """A wrapped routine whose every ok run printed no ROUTINE-STATUS line, so one failure leaves its
        ticket open for good. One `fail`, sent again only when that list grows, the way unreadable() reports."""
        quiet = {}
        # Both schedulers are walked, since a timer starts a routine as invisibly as cron: `lines`
        # names each routine by its cron fields, `timers` by the timer that starts it.
        scheduled = [(self.ledger.name_of(command), fields) for fields, command in lines]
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
            self.append(self.id, "fail", "%d routine(s) whose tickets no clean run can close, because a clean "
                        "run prints no `ROUTINE-STATUS: ok <what it did>` line; make each print one: %s"
                        % (len(quiet), "; ".join(quiet[key] for key in sorted(quiet))), deliver=True)
        self.state["nostatus"] = quiet
