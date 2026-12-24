"""Calls the ticket queue through `tickets api`."""
import json
import re
import subprocess
import time

from RoutineDeliverConfig import TICKETS

# How long gh is given. Longer than a healthy call needs by an order of
# magnitude, short enough that a GitHub outage cannot hold the repair behind it.
QUEUE_TIMEOUT = 30

# A hosted queue can answer with a 502 or a 503 for a minute at a time. A read asks again rather than
# treating that minute as an answer; the pauses are short enough that no run is held behind an outage.
QUEUE_READ_TRIES = 3
QUEUE_READ_PAUSES = (2, 5)
# A 5xx, a refused connection or a timeout is the queue, not the request. A 4xx is the answer.
QUEUE_PASSING = re.compile(r"HTTP 5\d\d|timed out|timeout|connection reset|connection refused"
                        r"|temporary failure|EOF occurred|no such host|try again", re.I)


def ticket_read(*args):
    """Whether a `tickets api` call only reads, so asking again cannot file or change anything twice."""
    for flag, value in zip(args, args[1:]):
        if flag in ("--method", "-X") and value.upper() not in ("GET", "HEAD"):
            return False
    return True


def ticket_call(*args, payload=None):
    """One call to the ticket queue through `tickets`, or None if it failed. A failure is only
    printed: losing a ticket must never stop the repair. A read whose failure was the queue's own
    is asked again, because one bad minute upstream is not an answer."""
    command = ["tickets", "api", *args]
    if payload is not None:
        command += ["--input", "-"]
    tries = QUEUE_READ_TRIES if payload is None and ticket_read(*args) else 1
    for attempt in range(tries):
        passing = False
        try:
            done = subprocess.run(
                command, input=json.dumps(payload) if payload is not None else None,
                capture_output=True, text=True, timeout=QUEUE_TIMEOUT)
        except subprocess.TimeoutExpired as err:
            trouble, passing = str(err), True
        except (OSError, subprocess.SubprocessError) as err:
            trouble = str(err)
        else:
            if done.returncode == 0:
                try:
                    return json.loads(done.stdout or "null")
                except ValueError:
                    return None
            trouble = done.stderr.strip()[:300]
            passing = bool(QUEUE_PASSING.search(trouble))
        if not passing or attempt == tries - 1:
            print("tickets %s: %s" % (" ".join(args[:2]), trouble))
            return None
        print("tickets %s: %s - asking again" % (" ".join(args[:2]), trouble))
        time.sleep(QUEUE_READ_PAUSES[min(attempt, len(QUEUE_READ_PAUSES) - 1)])
    return None


def note_ticket(number, text):
    """Add what just happened to a ticket. Returns GitHub's answer, or None when nothing was
    posted."""
    if not TICKETS or not number:
        return None
    return ticket_call("--method", "POST", "/repos/%s/issues/%s/comments" % (TICKETS, number),
              payload={"body": text})
