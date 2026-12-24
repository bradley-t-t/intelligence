"""Hands a finished run to routine-deliver.py: a failure the routine did not report, or a clean run
that ends an open ticket or a send hold."""
import json
import os
import re
import signal
import subprocess
import time

from RoutineRunOutputService import added, spot

# A deliver call that hangs must not keep the wrapper alive for ever.
HELPER_SECONDS = 600
KEEP_RUN_LOGS = 5
# Lines routine-deliver.py prints when it handled a run (sent, held, quiet, dispatched, filed).
# "not sent", gh errors and "no ticket filed" mean it did not.
HANDLED = re.compile(r"^(delivered |held: |quiet: |dispatched: |filed ticket #)")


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


class Report:
    """One run's report. Made before the command starts, so what deliver.log gains meanwhile can be told."""

    def __init__(self, routine, logs, home, start, output, forwarded):
        self.routine = routine
        self.logs = logs
        self.home = home
        self.start = start
        self.output = output
        # The stop signals the wrapper passes on, put back to their defaults in the detached process.
        self.forwarded = forwarded
        self.deliver_log = os.path.join(self.logs, "deliver.log")
        self.deliver_before = spot(self.deliver_log)

    def hand_off(self, outcome, code, tail, found_in):
        """Leave the deliver call to a detached process, so the wrapper exits with the job.
        Under systemd a oneshot unit stops leftovers on exit, so a timer job's report may be cut."""
        if outcome in ("fail", "attention") and not self.reported_itself():
            task = lambda: self.deliver(code, tail, found_in)
        elif outcome == "ok" and self.awaiting_clean_run():
            task = lambda: self.clean(tail)
        else:
            return
        first = os.fork()
        if first:
            os.waitpid(first, 0)
            return
        try:
            os.setsid()
            if os.fork():
                os._exit(0)
            for number in self.forwarded:
                signal.signal(number, signal.SIG_DFL)
            quiet = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(quiet, fd)
            try:
                task()
            except Exception as error:
                with open(self.deliver_log, "a") as handle:
                    handle.write("%s  %s  routine-run: report failed: %r\n"
                                 % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), self.routine, error))
        finally:
            os._exit(0)

    def reported_itself(self):
        """True when deliver.log gained a line during the run saying routine-deliver.py handled this routine."""
        # A trimmed deliver.log reads as nothing added: delivering twice is held as a repeat, missing one is not.
        lines = (added(self.deliver_log, self.deliver_before, 1 << 20) or b"").decode("utf-8", "replace")
        for row in lines.splitlines():
            parts = row.split("  ", 2)
            if len(parts) == 3 and parts[1] == self.routine and HANDLED.match(parts[2]):
                return True
        return False

    def awaiting_clean_run(self):
        """True when an ok run has something to end: an open ticket or a send hold."""
        if os.path.exists(os.path.join(self.logs, self.routine + ".deliver.json")):
            return True
        return bool(open_tickets(os.path.join(self.logs, self.routine + ".ticket.json")))

    def write_tail(self, tail):
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(self.start))
        path = os.path.join(self.logs, "%s-run-%s.log" % (self.routine, stamp))
        with open(path, "w") as handle:
            handle.write(tail if tail.strip() else
                         "routine-run: %s printed nothing the wrapper could read.\n" % self.routine)
        self.prune()
        return path

    def prune(self):
        """Keep only the newest KEEP_RUN_LOGS of this routine's -run- logs."""
        mine = re.compile(r"^%s-run-\d{8}T\d{6}Z\.log$" % re.escape(self.routine))
        logs = sorted(name for name in os.listdir(self.logs) if mine.match(name))
        for name in logs[:-KEEP_RUN_LOGS]:
            try:
                os.unlink(os.path.join(self.logs, name))
            except OSError:
                pass

    def helper(self, arguments):
        """Run a deliver call, its output stamped into deliver.log the way the repair sweep does."""
        done = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=HELPER_SECONDS)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        lines = done.stdout.decode("utf-8", "replace").splitlines()
        if lines:
            with open(self.deliver_log, "a") as handle:
                handle.writelines("%s  %s  %s\n" % (stamp, self.routine, row) for row in lines)
        return done.returncode

    def deliver(self, code, tail, found_in):
        """Report a failure the routine did not report itself."""
        log = found_in or self.write_tail(tail)
        bin_dir = os.path.join(self.home, "bin")
        credential = subprocess.run(
            ["python3", os.path.join(bin_dir, "owner_config.py"), "get", "notify.mail_credential",
             "resend-api-key"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=HELPER_SECONDS).stdout.strip() or "resend-api-key"
        self.helper([os.path.join(bin_dir, "with-credential.py"), credential + "=RESEND_API_KEY", "--",
                     "python3", os.path.join(bin_dir, "routine-deliver.py"), self.routine, str(code), log])

    def clean(self, tail):
        """Close the routine's ticket and end its send hold on a clean run. An older deliver refuses --clean; that is fine."""
        after = self.output.latest_state()
        log = after[0] if after and after != self.output.latest_before else self.write_tail(tail)
        try:
            self.helper(["python3", os.path.join(self.home, "bin", "routine-deliver.py"), "--clean",
                         self.routine, log])
        except Exception:
            pass
