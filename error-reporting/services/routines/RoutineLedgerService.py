"""The run ledger: one tab-separated line per run (start UTC, id, outcome, exit, seconds, reason),
written in one append under 4 KB so runs never mix. Standard library only; import runs nothing."""
from __future__ import annotations

import datetime
import fcntl
import os
import re
import subprocess
import time

LEDGER = os.path.expanduser("~/routine-logs/run-ledger.tsv")
RUN_DIR = os.path.expanduser("~/routine-logs/run")
BAD = {"fail", "attention", "missing", "died"}
# A run that finished and left the owner a question is kept as `attention` with its own status line as the reason.
OWNER_ASKED = re.compile(r"ROUTINE-STATUS:\s*decision\b", re.I)
REASON_MAX = 160
LINE_MAX = 4000
# A run that says its main call was blocked or refused, or that it did nothing, did not succeed, whatever it exited.
DID_NOTHING = re.compile(r"\b(blocked|refused)\b|\b(synced|sent|made|wrote|did) nothing\b", re.I)
WRAPPED = re.compile(r"routine-run\.py\s+([\w.-]+)\s+--(?:\s|$)")
NICKNAMES = {"@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *",
             "@weekly": "0 0 * * 0", "@daily": "0 0 * * *", "@midnight": "0 0 * * *",
             "@hourly": "0 * * * *"}
NAMES = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
         "sep": 9, "oct": 10, "nov": 11, "dec": 12,
         "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
# A ~/bin script whose routine id isn't its own name: the id it delivers under.
SCRIPT_IDS = {"routine-repair-sweep": "repair-sweep"}
# An append waits at most this long for a trim to finish, then writes anyway.
LOCK_WAIT = 0.5
# How far back last_fire looks before giving up on a schedule that never fires.
LOOKBACK_DAYS = 400


def cron_lines() -> list[tuple[str, str]]:
    """(five schedule fields, command) for every active crontab line."""
    try:
        listed = subprocess.run("crontab -l", shell=True, capture_output=True, text=True,
                                timeout=60).stdout
    except subprocess.TimeoutExpired:
        listed = ""
    out = []
    for line in listed.strip().splitlines():
        if not line.strip() or line.lstrip().startswith("#") or re.match(r"^\w+=", line):
            continue
        parts = line.split()
        if parts[0].startswith("@"):
            out.append((parts[0], " ".join(parts[1:])))
        else:
            out.append((" ".join(parts[:5]), " ".join(parts[5:])))
    return out


def name_of(command: str) -> str:
    """The routine a cron command is: its routine-run id, its lock's name, or its script's.
    It never has whitespace, so it can follow routine-run.py as one argument."""
    run = WRAPPED.search(command)
    if run:
        return run.group(1)
    lock = re.search(r"routine-logs/([\w-]+)\.lock", command)
    for folder, script in re.findall(r"([\w.-]+)/([\w.-]+)\.(?:sh|py)\b", command):
        if script == "with-credential":
            continue
        name = re.sub(r"-(run|tick)$", "", script)
        if folder == "bin":
            return SCRIPT_IDS.get(name, name)
        # A script named for its folder is the folder's routine (client-monitor/client_monitor.py);
        # any other script there adds its name (pipeline/intake.py is pipeline-intake).
        return folder if name.replace("_", "-") == folder else folder + "-" + name
    return re.sub(r"\s+", "-", (lock.group(1) if lock else command[:40]).strip())


def wrapped(command: str) -> bool:
    """True when the command runs through routine-run.py."""
    return bool(WRAPPED.search(command))


def _iso(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(iso: str) -> float:
    return datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc).timestamp()


def append(id: str, outcome: str, exit_code: int, seconds: float, reason: str = "",
           start: float | None = None) -> None:
    """Add one run to the ledger in a single append."""
    if start is None:
        start = time.time() - seconds
    reason = re.sub(r"[\t\r\n]+", " ", reason or "").strip()[:REASON_MAX]
    if outcome == "ok" and DID_NOTHING.search(reason):
        outcome = "attention"
    line = "%s\t%s\t%s\t%d\t%.1f\t%s\n" % (_iso(start), id, outcome, exit_code, seconds, reason)
    data = line.encode("utf-8", "replace")[:LINE_MAX]
    if not data.endswith(b"\n"):
        data = data[:-1] + b"\n"
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    lock = _shared_lock()
    try:
        fd = os.open(LEDGER, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    finally:
        if lock is not None:
            os.close(lock)


def _shared_lock():
    """A shared hold on the ledger's lock, so trim can't swap the file mid-append. None after
    LOCK_WAIT or on an error, and the append goes ahead unlocked: the ledger never stalls a job."""
    try:
        lock = os.open(LEDGER + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return None
    give_up = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return lock
        except BlockingIOError:
            if time.monotonic() >= give_up:
                os.close(lock)
                return None
            time.sleep(0.005)
        except OSError:
            os.close(lock)
            return None


# A renamed routine keeps its old ledger rows: they read as the new id.
RENAMED = {"daily-maintenance": "portfolio-speed-scores", "mac-supabase-cli-agent": "mac-cli-runner",
           "browser-blocks": "nightly-routine-review"}


def _parse(line: str) -> dict | None:
    parts = line.rstrip("\n").split("\t")
    if len(parts) < 5:
        return None
    try:
        return {"start": _epoch(parts[0]), "id": RENAMED.get(parts[1], parts[1]), "outcome": parts[2],
                "exit": int(parts[3]), "seconds": float(parts[4]),
                "reason": parts[5] if len(parts) > 5 else ""}
    except ValueError:
        return None


def read(since: float = 0.0) -> list[dict]:
    """Every parsable row that started at or after since, in file order."""
    try:
        with open(LEDGER, encoding="utf-8", errors="replace") as handle:
            rows = [_parse(line) for line in handle]
    except FileNotFoundError:
        return []
    return [row for row in rows if row and row["start"] >= since]


def _values(field: str, low: int, high: int) -> set[int]:
    """The numbers one cron field allows."""
    out = set()
    for part in field.lower().split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = int(step_text)
        if part == "*":
            first, last = low, high
        elif "-" in part:
            a, b = part.split("-", 1)
            first, last = NAMES.get(a) if a in NAMES else int(a), NAMES.get(b) if b in NAMES else int(b)
        else:
            first = NAMES[part] if part in NAMES else int(part)
            last = high if step > 1 else first
        out.update(range(first, last + 1, step))
    return out


def _schedule(fields: str):
    fields = NICKNAMES.get(fields.strip(), fields)
    minute, hour, dom, month, dow = fields.split()
    days = _values(dow, 0, 7)
    if 7 in days:
        days.add(0)
    # Cron's rule: when neither day field starts with "*", either one matching is enough.
    either = not dom.startswith("*") and not dow.startswith("*")
    return _values(minute, 0, 59), _values(hour, 0, 23), _values(dom, 1, 31), _values(month, 1, 12), days, either


def last_fire(fields: str, now: float | None = None) -> float:
    """Epoch of the latest local-time fire at or before now, or 0.0 for none (@reboot). It walks
    back over UTC minutes, so clock changes can't fool it, and skips days that can't match."""
    if fields.strip() == "@reboot":
        return 0.0
    minutes, hours, doms, months, dows, either = _schedule(fields)
    now = time.time() if now is None else now
    at = int(now // 60) * 60
    stop = at - LOOKBACK_DAYS * 86400
    while at >= stop:
        clock = time.localtime(at)
        weekday = (clock.tm_wday + 1) % 7
        if either:
            day_ok = clock.tm_mday in doms or weekday in dows
        else:
            day_ok = clock.tm_mday in doms and weekday in dows
        if clock.tm_mon not in months or not day_ok:
            # Back to about an hour after this day's midnight, then minute by minute,
            # so a day an hour short or long is never jumped over.
            at -= 60 * max(1, clock.tm_hour * 60 + clock.tm_min - 59)
        elif clock.tm_hour not in hours:
            at -= 60 * (clock.tm_min + 1)
        elif clock.tm_min not in minutes:
            earlier = [m for m in minutes if m < clock.tm_min]
            at -= 60 * (clock.tm_min - max(earlier) if earlier else clock.tm_min + 1)
        else:
            return float(at)
    return 0.0


def period_seconds(fields: str) -> int:
    """Seconds between the two most recent scheduled fires."""
    latest = last_fire(fields)
    if not latest:
        return 0
    before = last_fire(fields, latest - 60)
    return int(latest - before) if before else 0


def episodes(rows: list[dict], id: str) -> int:
    """Failure episodes for id: a bad row after an ok row, or one that starts the window. A run that finished
    and asked the owner something did not fail, so it neither starts an episode nor ends one."""
    count, clean = 0, True
    for row in rows:
        if row["id"] != id or row["outcome"] == "skip" or OWNER_ASKED.match(row["reason"] or ""):
            continue
        if row["outcome"] == "ok":
            clean = True
        elif row["outcome"] in BAD:
            if clean:
                count += 1
            clean = False
    return count


def trim(days: int = 8) -> int:
    """Rewrite the ledger by rename, keeping rows newer than days; returns rows dropped. Filtering
    runs while appends go on; a brief exclusive lock copies late rows over before the rename."""
    cutoff = time.time() - days * 86400
    one_trim = os.open(LEDGER + ".trimming", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(one_trim, fcntl.LOCK_EX)
        try:
            handle = open(LEDGER, "rb")
        except FileNotFoundError:
            return 0
        with handle:
            data = handle.read()
            # Only whole rows now; a row still being written is copied under the lock.
            done = data.rfind(b"\n") + 1
            handle.seek(done)
            lines = data[:done].splitlines(keepends=True)
            kept = [line for line in lines
                    if (_parse(line.decode("utf-8", "replace")) or {}).get("start", 0) >= cutoff]
            temp = "%s.trim.%d" % (LEDGER, os.getpid())
            with open(temp, "wb") as out:
                out.writelines(kept)
                lock = os.open(LEDGER + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    out.write(handle.read())
                    out.flush()
                    os.chmod(temp, os.fstat(handle.fileno()).st_mode & 0o777)
                    os.replace(temp, LEDGER)
                finally:
                    os.close(lock)
        return len(lines) - len(kept)
    finally:
        os.close(one_trim)
