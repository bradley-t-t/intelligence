#!/usr/bin/env python3
"""Runs `routine-run.py <id> -- <command ...>` as is and adds a ledger line: ok, attention, fail
or skip. On a wrapper error the command runs bare, and routine-watchdog.py reports the gap."""
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time

SKIP_EXIT = 75
TAIL_BYTES = 64 * 1024
# How much of a log's end is kept before the run, to tell later that it was not rewritten.
MARK_BYTES = 256
# Added to the ledger reason when a trim during the run hid this run's status line.
LOST = "log trimmed during the run, status line unreadable"
# Said when nothing the run printed reached the wrapper: neither stdout nor stderr was a file it
# could read back, and the latest log was never written. Silence then says nothing about the run,
# so a status line the routine did print is unreadable and exit 0 is not evidence of a clean run.
UNREAD = "no output reached routine-run.py; read the routine's own log"
# Said on an ok run whose output the wrapper read and found no ROUTINE-STATUS line in. routine-deliver.py
# closes a ticket only on a log with an ok line, so such a routine's ticket can never close on its own;
# routine-watchdog.py reads this marker to list every routine whose clean runs all carry it.
NOSTATUS = "exit 0 with no ROUTINE-STATUS line"
# A deliver call that hangs must not keep the wrapper alive for ever.
HELPER_SECONDS = 600
# routine-install.sh is given this long to put the Pi's copy of the repository's files in
# step before the routine starts. A hang there must not hold the wrapper up for ever either.
INSTALL_SECONDS = 150
# The endings the routines' own files carry. A path on a routine's command line with one of these
# is a file the run reads or executes; the lock and log paths beside it are made by the run itself
# and are meant to be missing on a first run, so they are not on this list.
ROUTINE_FILE_ENDINGS = (".py", ".sh", ".md", ".json", ".tsv", ".prompt")
KEEP_RUN_LOGS = 5
FORWARDED = (signal.SIGTERM, signal.SIGINT)
# Lines routine-deliver.py prints when it handled a run (sent, held, quiet, dispatched, filed).
# "not sent", gh errors and "no ticket filed" mean it did not.
HANDLED = re.compile(r"^(delivered |held: |quiet: |dispatched: |filed ticket #)")
# The same status line routine-deliver.py reads, including its third verb, `decision`: a run whose
# own work is done and whose one remaining item is a person's to decide. The ledger calls it
# attention like any other run that needs somebody, so the watchdog and the review read it as they
# always have; what it changes is in routine-deliver.py, which sends no repair agent for one.
STATUS_LINE = re.compile(r"^ROUTINE-STATUS:\s*(ok|attention|decision)\b.*$", re.I | re.M)


def path_of(fd):
    """The file an inherited descriptor writes to, when it is a regular file."""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
    except OSError:
        return None
    if os.path.exists("/proc/self/fd/%d" % fd):
        return os.path.realpath("/proc/self/fd/%d" % fd)
    import fcntl
    if hasattr(fcntl, "F_GETPATH"):
        return fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024).rstrip(b"\0").decode()
    return None


def spot(path):
    """(file identity, size, the bytes just before the end) of path, or None when it can't be read."""
    try:
        with open(path, "rb") as handle:
            info = os.fstat(handle.fileno())
            handle.seek(max(0, info.st_size - MARK_BYTES))
            mark = handle.read(info.st_size - handle.tell())
            return (info.st_dev, info.st_ino), info.st_size, mark
    except OSError:
        return None


def added(path, before, limit=TAIL_BYTES):
    """What was added to path since spot() gave before, at most its last limit bytes.
    None when the file was replaced, cut or rewritten (a trim) in the meantime."""
    if before is None:
        return b""
    identity, offset, mark = before
    try:
        with open(path, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (info.st_dev, info.st_ino) != identity or info.st_size < offset:
                return None
            handle.seek(offset - len(mark))
            if handle.read(len(mark)) != mark:
                return None
            handle.seek(max(offset, info.st_size - limit))
            return handle.read()
    except OSError:
        return None


def read_all(path, limit=TAIL_BYTES):
    """The last limit bytes of path."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - limit))
            return handle.read()
    except OSError:
        return b""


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


def open_tickets(path):
    """The tickets a routine's `<routine>.ticket.json` holds. Since the record keeps one entry per
    standing problem (`{"problems": {<key>: {"ticket": N}}}`), reading a top-level `"ticket"` key
    found nothing and an ok run closed nothing; the older single-ticket shape is still read."""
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


class Run:
    def __init__(self, routine, command, ledger):
        self.routine = routine
        self.command = command
        self.ledger = ledger
        self.child = None
        self.pending = []

    def prepare(self):
        """Everything the wrapper notes before the command starts."""
        self.logs = os.path.dirname(self.ledger.LEDGER)
        self.home = os.path.dirname(self.logs)
        self.deliver_log = os.path.join(self.logs, "deliver.log")
        self.pid_file = os.path.join(self.ledger.RUN_DIR, self.routine + ".pid")
        self.latest = os.path.join(self.logs, self.routine + "-latest.log")
        self.start = time.time()
        self.clock = time.monotonic()
        # The command's output goes where cron sent it; when that is a file,
        # what it added there is read back afterwards instead of being piped.
        self.outputs = []
        for fd in (1, 2):
            path = path_of(fd)
            before = spot(path) if path else None
            if before and path not in [p for p, _ in self.outputs]:
                self.outputs.append((path, before))
        self.latest_before = self.latest_state()
        self.deliver_before = spot(self.deliver_log)
        # Before the pid file, so a stop that comes as soon as the run is visible is passed on.
        for number in FORWARDED:
            # A signal the caller set to be ignored stays ignored for the command.
            if signal.getsignal(number) is not signal.SIG_IGN:
                signal.signal(number, self.forward)
        self.write_pid()

    def latest_state(self):
        try:
            return os.path.realpath(self.latest), os.stat(self.latest).st_mtime
        except OSError:
            return None

    def forward(self, number, frame):
        if self.child is None:
            self.pending.append(number)
            return
        try:
            self.child.send_signal(number)
        except OSError:
            pass

    def go(self):
        try:
            self.child = subprocess.Popen(self.command, close_fds=False, env=start_environment())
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
            try:
                self.hand_off(*report)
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

    def captured(self):
        """(the last TAIL_BYTES the command printed into its output files, True when a file was trimmed meanwhile)."""
        parts = [added(path, before) for path, before in self.outputs]
        text = b"".join(part for part in parts if part)
        return text[-TAIL_BYTES:].decode("utf-8", "replace"), None in parts

    def status(self, tail):
        """(the last ROUTINE-STATUS line, the log it was found in) or ("", None)."""
        said = [m.group(0) for m in STATUS_LINE.finditer(tail)]
        if said:
            return said[-1].strip(), None
        after = self.latest_state()
        if after and after != self.latest_before:
            text = read_all(after[0]).decode("utf-8", "replace")
            said = [m.group(0) for m in STATUS_LINE.finditer(text)]
            if said:
                return said[-1].strip(), after[0]
        return "", None

    def finish(self, code):
        seconds = time.monotonic() - self.clock
        tail, trimmed = self.captured()
        line, found_in = self.status(tail)
        unread = not tail.strip() and not line and self.latest_state() == self.latest_before
        if code == SKIP_EXIT:
            outcome, reason = "skip", "busy"
        elif code != 0:
            last = [row for row in tail.splitlines() if row.strip()]
            outcome, reason = "fail", "exit %d%s" % (code, ": " + last[-1].strip() if last else "")
        elif re.match(r"^ROUTINE-STATUS:\s*(attention|decision)", line, re.I):
            outcome, reason = "attention", line
        else:
            # An ok the wrapper could not see is still an ok, because from here a quiet routine
            # and an unreadable one look the same. What it may not do is record it as a clean run
            # it read: the marker says the grade rests on the exit code alone, and
            # routine-watchdog.py reads it to find a routine that has never once been readable.
            outcome, reason = "ok", UNREAD if unread and not self.outputs else ""
            if not reason and not line and not trimmed:
                reason = NOSTATUS
        if unread and not self.outputs and outcome == "fail":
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
            for number in FORWARDED:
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
            ["python3", os.path.join(bin_dir, "mtoa_config.py"), "get", "notify.mail_credential",
             "resend-api-key"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=HELPER_SECONDS).stdout.strip() or "resend-api-key"
        self.helper([os.path.join(bin_dir, "with-credential.py"), credential + "=RESEND_API_KEY", "--",
                     "python3", os.path.join(bin_dir, "routine-deliver.py"), self.routine, str(code), log])

    def clean(self, tail):
        """Close the routine's ticket and end its send hold on a clean run. An older deliver refuses --clean; that is fine."""
        after = self.latest_state()
        log = after[0] if after and after != self.latest_before else self.write_tail(tail)
        try:
            self.helper(["python3", os.path.join(self.home, "bin", "routine-deliver.py"), "--clean",
                         self.routine, log])
        except Exception:
            pass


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
    """The files on this routine's command line that this machine does not have.

    routine-install.sh fetches main at most once every few minutes, so the checkout it copies from
    can be that far behind. For a file that merely differs that is the right trade: the run reads
    the older copy and the install log says the copy is old. For a file that is not here at all it
    is not a trade, it is the run dying on its first line with No such file or directory, a failure
    in the ledger, a ticket and a repair turn spent on a file that was minutes from arriving by
    itself. stalled-runs did exactly that on 4 December, 31 seconds after the pull request that
    added it merged: the last fetch was 2 minutes old, the wait is 5, and the checkout here had
    neither the new script nor the line on installed.tsv that installs it - both landed in the one
    commit, so nothing on this machine could know the file was owed. The command is the one place
    that knows, which is why the look happens here."""
    return [part for part in command
            if part.startswith("/") and part.endswith(ROUTINE_FILE_ENDINGS)
            and not os.path.exists(part)]


def install_from_main(command=()):
    """Puts the Pi's copy of every file this repository owns in step with main before the routine
    starts. Each routine reads its prompt and its scripts from a local directory rather than from a
    checkout, so without this a change landed on main reaches the running machine only when
    somebody copies it by hand, and nothing says when they do not.

    A file on the command line that is not here makes the fetch unconditional, because the run
    cannot start without it. That costs one fetch on the start of a routine that was going to fail
    anyway, and nothing at all on every other start.

    Guarded on every path. This is the wrapper's own housekeeping, and it must never be the reason
    a routine did not run: a missing script, a refused fetch or a hang leaves the routine starting
    on the copy already here, and routine-install.sh's log says the copy is old."""
    script = os.path.join(os.path.dirname(os.path.realpath(__file__)), "routine-install.sh")
    try:
        if not os.access(script, os.X_OK):
            return
        arguments = [script, "install"]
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
        run = Run(routine, command, routine_ledger)
        run.prepare()
    except Exception as error:
        return unwrapped(command, routine, error, locals().get("run"))
    return run.go()


if __name__ == "__main__":
    sys.exit(main())
