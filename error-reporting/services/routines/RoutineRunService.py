#!/usr/bin/env python3
"""Runs `routine-run.py <id> -- <command ...>` as is and adds a ledger line: ok, attention, fail
or skip. On a wrapper error the command runs bare, and routine-watchdog.py reports the gap."""
import os
import re
import signal
import subprocess
import sys
import time

SKIP_EXIT = 75
# Added to the ledger reason when a trim during the run hid this run's status line.
LOST = "log trimmed during the run, status line unreadable"
# Nothing the run printed could be read back, so exit 0 is not evidence of a clean run.
UNREAD = "no output reached routine-run.py; read the routine's own log"
# An ok run with no ROUTINE-STATUS line; its ticket can never close (routine-deliver.py needs an
# ok line). routine-watchdog.py reads this marker.
NOSTATUS = "exit 0 with no ROUTINE-STATUS line"
# routine-install.sh is given this long to put the Pi's copy of the repository's files in
# step before the routine starts. A hang there must not hold the wrapper up for ever either.
INSTALL_SECONDS = 150
# Endings of files a run reads or executes. Lock and log paths are left off: a first run makes
# them.
ROUTINE_FILE_ENDINGS = (".py", ".sh", ".md", ".json", ".tsv", ".prompt")
# Put first on every job's PATH: the `claude` there runs each turn on the PC's local model first and
# on Claude only when that try needs help (RoutineLocalFirstService.py).
LOCAL_FIRST = os.path.expanduser("~/bin/local-first")
# How long that local try may take, and the room a run script adds to its own limit for it: up to an hour in line
# behind another run's try, five minutes for the model to load, and the try itself.
LOCAL_FIRST_SECONDS, LOCAL_FIRST_ROOM = "3600", "7500"
FORWARDED = (signal.SIGTERM, signal.SIGINT)


def start_environment():
    """The environment cron or systemd gave, from /proc, before Python added LC_CTYPE (PEP 538).
    None where /proc is missing: the job then inherits os.environ."""
    try:
        with open("/proc/self/environ", "rb") as handle:
            block = handle.read()
    except OSError:
        return None
    env = {}
    for item in block.split(b"\0"):
        if b"=" in item:
            key, value = item.split(b"=", 1)
            env[os.fsdecode(key)] = os.fsdecode(value)
    return env


def job_environment(routine):
    """The environment cron gave, with the local-first `claude` ahead of the real one and the routine named."""
    env = start_environment()
    if env is None:
        env = dict(os.environ)
    if os.path.isdir(LOCAL_FIRST):
        env["PATH"] = LOCAL_FIRST + os.pathsep + env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
        env.setdefault("LOCAL_FIRST_SECONDS", LOCAL_FIRST_SECONDS)
        env.setdefault("LOCAL_FIRST_ROOM", LOCAL_FIRST_ROOM)
    env["ROUTINE_ID"] = routine
    return env


def read_pid(path):
    try:
        with open(path) as handle:
            return int(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 0


def alive(pid):
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Run:
    def __init__(self, routine, command, ledger):
        self.routine = routine
        self.command = command
        self.ledger = ledger
        self.child = None
        self.pending = []

    def prepare(self, output, report):
        """Everything the wrapper notes before the command starts. output and report are the Output and
        Report classes, passed in because main imports them where a failure costs only the ledger line."""
        self.logs = os.path.dirname(self.ledger.LEDGER)
        self.home = os.path.dirname(self.logs)
        self.pid_file = os.path.join(self.ledger.RUN_DIR, self.routine + ".pid")
        self.start = time.time()
        self.clock = time.monotonic()
        self.output = output(os.path.join(self.logs, self.routine + "-latest.log"))
        self.report = report(self.routine, self.logs, self.home, self.start, self.output, FORWARDED)
        # Before the pid file, so a stop that comes as soon as the run is visible is passed on.
        for number in FORWARDED:
            # A signal the caller set to be ignored stays ignored for the command.
            if signal.getsignal(number) is not signal.SIG_IGN:
                signal.signal(number, self.forward)
        self.write_pid()

    def forward(self, number, frame):
        if self.child is None:
            self.pending.append(number)
            return
        try:
            self.child.send_signal(number)
        except OSError:
            pass

    def held(self):
        """The ledger line for a run a shared cause is holding, or None to run it.

        The brake sits here, in front of the command, because that is where the cost is: a run that
        never starts spends nothing. Reading it is guarded like every other helper here, since a
        broken hold must never be why a routine did not run."""
        try:
            sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
            import routine_shared_hold
            return routine_shared_hold.check(self.routine, self.start, self.command)
        except Exception:
            return None

    def released(self):
        """After a run that worked, drop the shared hold and start, once, the slots it skipped for
        routines whose next tick is hours away. Each is started the way cron started it, detached,
        so this wrapper does not wait on work that is not its own."""
        try:
            sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
            import routine_shared_hold
            for name, command in routine_shared_hold.clear(self.routine):
                subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                sys.stderr.write("routine-run: released the %s slot the hold skipped\n" % name)
        except Exception:
            pass

    def go(self):
        line = self.held()
        if line:
            try:
                self.ledger.append(self.routine, "skip", SKIP_EXIT, 0.0, line, self.start)
            finally:
                self.remove_pid()
            return SKIP_EXIT
        try:
            self.child = subprocess.Popen(self.command, close_fds=False, env=job_environment(self.routine))
        except Exception as error:
            return unwrapped(self.command, self.routine, error, self)
        for number in self.pending:
            self.forward(number, None)
        returned = self.child.wait()
        code = 128 - returned if returned < 0 else returned
        # The job is over: from here a stop ends the wrapper at once, with the job's code.
        for number in FORWARDED:
            if signal.getsignal(number) == self.forward:
                signal.signal(number, lambda *_: sys.exit(code))
        report = None
        try:
            report = self.finish(code)
        except Exception as error:
            try:
                sys.stderr.write("routine-run: %s ended with %d but was not recorded: %r\n"
                                 % (self.routine, code, error))
            except Exception:
                pass
        if report:
            if report[0] == "ok":
                # A run that worked is the proof the shared cause has gone, and the only proof
                # there is: nothing else watches the account's limit from here.
                self.released()
            try:
                self.report.hand_off(*report)
            except Exception:
                pass
        if returned < 0:
            # Killed by a signal: end the same way, so the caller sees what it would have.
            try:
                if -returned != signal.SIGKILL:
                    signal.signal(-returned, signal.SIG_DFL)
                os.kill(os.getpid(), -returned)
            except Exception:
                pass
        return code

    def restore_signals(self):
        """Put the stop signals back before the command runs bare."""
        for number in FORWARDED:
            if signal.getsignal(number) == self.forward:
                signal.signal(number, signal.SIG_DFL)

    def write_pid(self):
        """Note this run in RUN_DIR, unless a live run of the same routine already has, so a
        second run that finds the lock busy can't hide the long run from the watchdog."""
        self.wrote_pid = False
        os.makedirs(self.ledger.RUN_DIR, exist_ok=True)
        if alive(read_pid(self.pid_file)):
            return
        with open(self.pid_file, "w") as handle:
            handle.write("%d\n" % os.getpid())
        self.wrote_pid = True

    def remove_pid(self):
        if getattr(self, "wrote_pid", False) and read_pid(self.pid_file) == os.getpid():
            try:
                os.unlink(self.pid_file)
            except OSError:
                pass

    def finish(self, code):
        seconds = time.monotonic() - self.clock
        tail, trimmed = self.output.captured()
        line, found_in = self.output.status(tail)
        unread = not tail.strip() and not line and self.output.latest_state() == self.output.latest_before
        if code == SKIP_EXIT:
            outcome, reason = "skip", "busy"
        elif code != 0:
            last = [row for row in tail.splitlines() if row.strip()]
            outcome, reason = "fail", "exit %d%s" % (code, ": " + last[-1].strip() if last else "")
        elif re.match(r"^ROUTINE-STATUS:\s*(attention|decision)", line, re.I):
            outcome, reason = "attention", line
        else:
            # A quiet routine and an unreadable one look the same here, so it stays ok but carries
            # the marker that the grade rests on the exit code alone.
            outcome, reason = "ok", UNREAD if unread and not self.output.outputs else ""
            if not reason and not line and not trimmed:
                reason = NOSTATUS
        if unread and not self.output.outputs and outcome == "fail":
            # Why "exit 1" arrived with no reason on it, so the next reader looks in the right place.
            reason = reason + "; " + UNREAD
        if trimmed and not line and code != SKIP_EXIT:
            reason = reason + "; " + LOST if reason else LOST
        try:
            self.ledger.append(self.routine, outcome, code, seconds, reason, self.start)
        finally:
            # A failed ledger write must not leave a pid file that would read as "died".
            self.remove_pid()
        return outcome, code, tail, found_in


def usage():
    sys.stderr.write("usage: routine-run.py <id> -- <command ...>\n")
    return 2


def split(argv):
    """(id, command) for the form `<id> -- <command ...>`, else (None, the command to run bare).
    A mistyped line never guesses an id: it runs what it was given, less a leading "--"."""
    cut = argv.index("--") if "--" in argv else -1
    if cut == 1 and re.match(r"^[\w.-]+$", argv[0]) and argv[2:]:
        return argv[0], argv[2:]
    if cut == 0 and argv[1:]:
        return None, argv[1:]
    return None, argv


def bare(command):
    """Replace this process with the command, or give the code a shell would when it can't start."""
    try:
        os.execvp(command[0], command)
    except OSError as failed:
        sys.stderr.write("routine-run: %s: %s\n" % (command[0], failed.strerror))
        return 127 if isinstance(failed, FileNotFoundError) else 126


def unwrapped(command, routine, error, run=None):
    """Replace this process with the bare command: a wrapper bug must never stop a routine."""
    try:
        sys.stderr.write("routine-run: running %s unwrapped: %r\n" % (routine, error))
        sys.stderr.flush()
        if run is not None:
            run.remove_pid()
            run.restore_signals()
    except Exception:
        pass
    return bare(command)


def files_not_here(command):
    """The files on this routine's command line that this machine does not have. Only the command knows
    a file is owed: a new script and the installed.tsv line installing it can land in one commit."""
    # routine-install.sh fetches main at most every 5 minutes, so a file that differs runs as the
    # older copy, but a missing one would fail the run on its first line.
    return [part for part in command
            if part.startswith("/") and part.endswith(ROUTINE_FILE_ENDINGS)
            and not os.path.exists(part)]


def install_from_main(command=()):
    """Puts the Pi's copy of every file this repository owns in step with main before the routine
    starts, since each routine reads its prompt and scripts from a local directory, not a checkout."""
    script = os.path.join(os.path.dirname(os.path.realpath(__file__)), "routine-install.sh")
    # Guarded on every path, since this must never be why a routine did not run: a missing script, a
    # refused fetch or a hang starts it on the copy already here, and routine-install.sh's log says the copy is old.
    try:
        if not os.access(script, os.X_OK):
            return
        arguments = [script, "install"]
        # A command-line file missing here makes the fetch unconditional, since the run cannot start
        # without it; that costs nothing on every other start.
        if files_not_here(command):
            arguments.append("--now")
        subprocess.run(arguments, timeout=INSTALL_SECONDS,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def main():
    if not sys.argv[1:]:
        return usage()
    routine, command = split(sys.argv[1:])
    if routine is None:
        sys.stderr.write("routine-run: no `<id> --` in front, running it bare: %s\n" % " ".join(command))
        return bare(command)
    if os.geteuid() == 0:
        # Root never runs the wrapper's code: it lives in a folder the service
        # account can write. Root's jobs stay on the exempt list; this is the net.
        return bare(command)
    install_from_main(command)
    try:
        # Imported here so a broken or missing module only costs the ledger line.
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import routine_ledger
        from RoutineRunOutputService import Output
        from RoutineRunReportService import Report
        run = Run(routine, command, routine_ledger)
        run.prepare(Output, Report)
    except Exception as error:
        return unwrapped(command, routine, error, locals().get("run"))
    return run.go()


if __name__ == "__main__":
    sys.exit(main())
