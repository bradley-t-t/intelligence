"""Reads back what a wrapped command printed, from the files its output went to and the routine's latest log."""
import os
import re
import stat

TAIL_BYTES = 64 * 1024
# How much of a log's end is kept before the run, to tell later that it was not rewritten.
MARK_BYTES = 256
# Same status line routine-deliver.py reads. The ledger records `decision` as attention; only
# routine-deliver.py treats it differently (no repair agent).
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


class Output:
    """Where one run's output goes, noted before the command starts and read back after it ends."""

    def __init__(self, latest):
        self.latest = latest
        # The command's output goes where cron sent it; when that is a file,
        # what it added there is read back afterwards instead of being piped.
        self.outputs = []
        for fd in (1, 2):
            path = path_of(fd)
            before = spot(path) if path else None
            if before and path not in [p for p, _ in self.outputs]:
                self.outputs.append((path, before))
        self.latest_before = self.latest_state()

    def latest_state(self):
        try:
            return os.path.realpath(self.latest), os.stat(self.latest).st_mtime
        except OSError:
            return None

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
