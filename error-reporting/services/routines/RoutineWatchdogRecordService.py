"""What one watchdog pass knows and writes: the run ledger's rows, the state kept between passes and
the problems it found."""
import json
import os
import time


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def text(value):
    return isinstance(value, str)


# Each state key maps name -> value: "due" holds fire times still to judge, "watch" holds
# [period, newest run, newest missing row].
STATE_MAPS = {"seen": number, "last": number, "timers": number, "wrapped": text, "lost": text,
              "down": number, "absent": number, "unreadable": text, "nostatus": text,
              "swept": number,
              "due": lambda value: isinstance(value, list) and all(number(at) for at in value),
              "watch": lambda value: isinstance(value, list) and len(value) == 3 and all(number(at) for at in value)}


def load_state(path):
    """(state, True when the file was there but had the wrong shape)."""
    try:
        with open(path) as handle:
            state = json.load(handle)
    except FileNotFoundError:
        return {}, False
    except (OSError, ValueError):
        return {}, True
    if not isinstance(state, dict):
        return {}, True
    for key, check in STATE_MAPS.items():
        value = state.get(key, {})
        if not isinstance(value, dict) or not all(
                text(name) and check(at) for name, at in value.items()):
            return {}, True
    sent = state.get("sent", [])
    if not isinstance(sent, list) or not all(text(id) for id in sent):
        return {}, True
    pending = state.get("pending", [])
    if not isinstance(pending, list) or not all(
            isinstance(item, dict) and all(text(item.get(name)) for name in ("id", "outcome", "reason"))
            for item in pending):
        return {}, True
    return state, False


class Record:
    """One pass's ledger rows, state and findings. The checks share these objects, so nothing here but
    `blind` is ever reassigned."""

    def __init__(self, dry, ledger, id):
        self.dry = dry
        self.ledger = ledger
        # The watchdog's own ledger id.
        self.id = id
        # Lines seen and deliveries still waiting, kept between runs.
        self.state_path = os.path.join(ledger.RUN_DIR, "watchdog-state.json")
        self.now = time.time()
        # Eight days covers a weekly routine's last fire; trim keeps no more anyway.
        self.rows = self.ledger.read(self.now - 8 * 86400)
        self.new = []
        self.ids = set()
        # Mac agents held this pass; the watchdog's ok row is the only trace a hold leaves.
        self.held = []
        self.blind = False
        # A state file of the wrong shape starts fresh, like a first install, so nothing old is
        # judged; save() writes it back in the right shape.
        self.state, self.reset = load_state(self.state_path)

    def append(self, id, outcome, reason, start=None, deliver=False):
        start = self.now if start is None else start
        code = 0 if outcome == "ok" else 1
        self.rows.append({"start": start, "id": id, "outcome": outcome, "exit": code,
                          "seconds": 0.0, "reason": reason})
        if deliver:
            self.new.append({"id": id, "outcome": outcome, "reason": reason})
        if self.dry:
            print("append %s %s %s: %s" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(start)),
                                           id, outcome, reason))
            return
        self.ledger.append(id, outcome, code, 0.0, reason, start=start)

    def has_row(self, id, since):
        return any(row["id"] == id and row["start"] >= since for row in self.rows)

    def trim(self):
        """Keep the ledger to 8 days, on the first run after 03:00 each day."""
        local = time.localtime(self.now)
        if local.tm_hour < 3:
            return
        today = time.strftime("%Y-%m-%d", local)
        stamp = os.path.join(self.ledger.RUN_DIR, "watchdog-trim.stamp")
        try:
            with open(stamp) as handle:
                if handle.read().strip() == today:
                    return
        except OSError:
            pass
        if self.dry:
            print("trim the ledger to 8 days")
            return
        self.ledger.trim(8)
        os.makedirs(self.ledger.RUN_DIR, exist_ok=True)
        with open(stamp, "w") as handle:
            handle.write(today + "\n")

    def last_rows(self):
        """id -> start of its newest row, the ledger's and the saved ones."""
        last = dict(self.state.get("last", {}))
        for row in self.rows:
            if row["start"] > last.get(row["id"], 0):
                last[row["id"]] = row["start"]
        return last

    def save(self):
        # Kept for the routines in the crontab now; a missing row counts, so a
        # fire older than the ledger is still reported only once.
        last = self.last_rows()
        self.state["last"] = {id: last[id] for id in self.ids if id in last}
        if self.dry:
            return
        os.makedirs(self.ledger.RUN_DIR, exist_ok=True)
        temp = self.state_path + ".tmp"
        with open(temp, "w") as handle:
            json.dump(self.state, handle)
        os.replace(temp, self.state_path)
