"""Hands the watchdog's problems and clean results to routine-deliver.py."""
import json
import os
import subprocess
import time

HOME = os.path.expanduser("~")
LOGS = os.path.join(HOME, "routine-logs")
BIN = os.path.join(HOME, "bin")
MAX_DELIVERIES = 5
KEEP_LOGS = 5
HELPER_SECONDS = 300


def send(item):
    """Hand one problem to routine-deliver.py with exit 0 and a ROUTINE-STATUS line, so the reason
    becomes the ticket's subject; exit 1 would read as a crash."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    log = os.path.join(LOGS, "%s-watchdog-%s.log" % (item["id"], stamp))
    with open(log, "w") as handle:
        handle.write("routine-watchdog found %s %s.\n\nROUTINE-STATUS: attention %s\n"
                     % (item["id"], item["outcome"], item["reason"]))
    prune_logs(item["id"])
    credential = subprocess.run(
        ["python3", os.path.join(BIN, "owner_config.py"), "get", "notify.mail_credential",
         "resend-api-key"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=HELPER_SECONDS).stdout.strip() or "resend-api-key"
    done = subprocess.run(
        [os.path.join(BIN, "with-credential.py"), credential + "=RESEND_API_KEY", "--",
         "python3", os.path.join(BIN, "routine-deliver.py"), item["id"], "0", log],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=HELPER_SECONDS)
    return logged(item["id"], done)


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


def waiting_on_clean(id):
    """True when id has an open ticket or a send hold, as routine-run.py's awaiting_clean_run reads it."""
    if os.path.exists(os.path.join(LOGS, id + ".deliver.json")):
        return True
    return bool(open_tickets(os.path.join(LOGS, id + ".ticket.json")))


def clean(id, why, gone=False):
    """Hand a clean result to `routine-deliver.py --clean`, as routine-run.py does after an ok run.
    For a removed routine, `why` is the closing comment."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    log = os.path.join(LOGS, "%s-watchdog-%s.log" % (id, stamp))
    with open(log, "w") as handle:
        handle.write("routine-watchdog: %s.\n\nROUTINE-STATUS: ok %s\n" % (why, why))
    prune_logs(id)
    done = subprocess.run(
        ["python3", os.path.join(BIN, "routine-deliver.py"), "--clean", id, log] + ([why] if gone else []),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=HELPER_SECONDS)
    return logged(id, done)


def logged(id, done):
    """Copy a deliver call's output into deliver.log, stamped, and return its exit code."""
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    if lines:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(os.path.join(LOGS, "deliver.log"), "a") as handle:
            handle.writelines("%s  %s  %s\n" % (now, id, line) for line in lines)
    return done.returncode


def prune_logs(id):
    """Keep the newest KEEP_LOGS watchdog logs for this id; the stamp in the name sorts by time."""
    prefix = "%s-watchdog-" % id
    try:
        names = sorted(name for name in os.listdir(LOGS)
                       if name.startswith(prefix) and name.endswith(".log"))
    except OSError:
        return
    for name in names[:-KEEP_LOGS]:
        try:
            os.unlink(os.path.join(LOGS, name))
        except OSError:
            pass


class Deliveries:
    """What one pass sends: each new problem, and each clean result that has a ticket to close."""

    def __init__(self, record):
        self.dry, self.state = record.dry, record.state
        self.new, self.ids = record.new, record.ids
        self.delivered = 0

    def deliver(self):
        """Send this run's problems and any left over from earlier runs, at most MAX_DELIVERIES."""
        # A repeat keeps its place in line and ids sent last run go to the back, so when more than
        # MAX_DELIVERIES stay broken, each is sent in turn.
        before = self.state.get("sent", [])
        rank = lambda item: before.index(item["id"]) + 1 if item["id"] in before else 0
        queue = {}
        for item in self.state.get("pending", []) + sorted(self.new, key=rank):
            queue[item["id"]] = item
        # A routine taken out of the crontab since it went missing has nothing left to report.
        waiting = [item for item in queue.values()
                   if item["outcome"] != "missing" or item["id"] in self.ids]
        left = waiting[MAX_DELIVERIES:]
        sent_now = []
        for item in waiting[:MAX_DELIVERIES]:
            if self.dry:
                print("deliver %s %s: %s" % (item["id"], item["outcome"], item["reason"]))
                self.delivered += 1
                continue
            try:
                sent = send(item) == 0
            except Exception:
                sent = False
            if sent:
                self.delivered += 1
                sent_now.append(item["id"])
            else:
                # Tried again next run; one entry per id keeps the queue small.
                left.append(item)
        self.state["pending"] = left
        self.state["sent"] = sent_now

    def clean(self, id, why, gone=False):
        """Ask routine-deliver.py to close id's ticket, if it has one or a send hold. With `gone`,
        `why` is the closing comment, so a removed routine's ticket doesn't say it ran clean."""
        if not waiting_on_clean(id):
            return
        if self.dry:
            print("clean %s: %s" % (id, why))
            return
        try:
            clean(id, why, gone)
        except Exception:
            pass
