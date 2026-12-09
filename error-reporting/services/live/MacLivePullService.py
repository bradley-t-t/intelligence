#!/usr/bin/env python3
"""Pulls the Mac's share of Sunday's live picture over the route to the Mac when the Mac's own push
has gone stale. Cron runs it plain; --force pulls whatever the picture's age."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

HOME = os.path.expanduser("~")
DATA = os.path.join(HOME, "voice-assistant", "data")
LIVE = os.path.join(DATA, "live-mac.json")
# The minute each pull was made, so a push that is down for an hour can be told from a push that
# dropped one connection. Trimmed to the window it is read over.
PULLS = os.path.join(DATA, "live-mac-pulls.json")
WINDOW = 3600
# The minutes the Mac didn't answer. routine-watchdog.py reads the last one so a picture gone stale
# while the Mac slept isn't reported as a fault the minute it wakes.
REACH = os.path.join(DATA, "live-mac-reach.json")

DESK = os.environ.get("SUNDAY_LIVE_DESK") or "trenton-mac"
# The copy ops/voice-autodeploy.sh installs from main; the checkout is the fallback on a Mac it
# hasn't reached. sunday's device check keeps it on main; without it the fallback runs old code.
REMOTE = os.environ.get("SUNDAY_LIVE_MACLIVE") or ".sunday/live/clients/MacLive.py"
FALLBACK = "Development/GitHub/AI/sunday/clients/MacLive.py"
# ssh bounds the reach at ConnectTimeout and the session at ServerAliveInterval, not the key
# exchange and login between them, so coming up over a lossy route can take most of a minute even
# though the Mac is awake and answers. Timing that against the collect blamed the Mac for the route.
SSH_OPTS = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o",
            "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
# One connection does both the reach question and the collect: ssh holds the first open on this
# socket and the collect rides it, so the route is paid for before the collect's clock starts.
# Named for this run's pid, so a run that is killed leaves no socket for the next one to trip on.
MUX = os.path.join(tempfile.gettempdir(), "sunday-maclive-%d" % os.getpid())
SSH = SSH_OPTS + ["-o", "ControlMaster=auto", "-o", "ControlPath=" + MUX,
                  "-o", "ControlPersist=120", DESK]
# Reading the two stores on the Mac is the slow part, and it is slower when the Mac is busy. This
# is the collect's own clock and holds no part of the route: the held connection paid that already.
PULL_TIMEOUT = 60
# The reach question, asked first. Short, because a Mac that is awake answers a bare ssh in about a
# second; a Mac that needs longer than this is one the route cannot carry a pull over either way.
PROBE_TIMEOUT = 25
# What a route that will not carry sounds like, as against a Mac that turns the Pi away, which is a
# fault of this path and stays loud. A Mac that cannot be reached is asleep, and sleep pushes
# nothing by design, so saying so every minute of a night would bury the faults that are real.
GONE = ("Connection", "Host", "timed out", "not responding", "Network is unreachable",
        "No route to host", "Broken pipe")

# Seconds. Pushes are often two minutes late; routine-watchdog.py calls the picture stale at five,
# so pulling at three finishes before it reports.
STALE = 180
# Pulls in the last hour that mean the Mac's own push is down rather than merely lossy.
LOUD = 20


def age(path, now):
    """Seconds since the file was written, or None when there is no file."""
    try:
        return now - os.stat(path).st_mtime
    except OSError:
        return None


def said_at(path):
    """The "at" the file on disk carries, or None. A push that landed while this run was collecting
    is newer than what this run holds, and must not be written over."""
    try:
        with open(path) as handle:
            at = json.load(handle).get("at")
    except (OSError, ValueError, AttributeError):
        return None
    return at if isinstance(at, (int, float)) else None


def said(done, fallback):
    """The last line ssh or the Mac put on stderr, which names the reason better than a code does."""
    return (done.stderr.strip().splitlines() or [fallback])[-1][:200]


def reaching():
    """(whether the Mac answers a bare ssh, whether the connection is being held for the collect,
    why not, which side was at fault). Asked before the collect, not after it: it is the same
    question a timed-out pull used to ask too late, and asking it first both answers it while it is
    still true and leaves the route open, so the collect is timed on its own work.

    Which side is decided here, where ssh's own words are in hand, and never from the sentences
    this file writes: a message built locally carries nothing to match on, and reading one as
    though it did is what made a Mac that left the network look like a broken pull."""
    try:
        done = subprocess.run(SSH + ["true"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, False, "the Mac did not answer within %d seconds" % PROBE_TIMEOUT, "route"
    except OSError as e:
        return False, False, "the pull could not start: %s" % e, "fault"
    # Anything other than a clean exit counts as not answering: the question is reachability, and a
    # Mac that cannot run `true` cannot have been running MacLive.py either. 255 is ssh's own code,
    # so a route that will not come up says so here, while a Mac that turns the Pi away stays loud.
    if done.returncode != 0:
        why = said(done, "ssh exited %d" % done.returncode)
        route = done.returncode == 255 and any(word in why for word in GONE)
        return False, False, why, "route" if route else "fault"
    # Whether the first connection is actually being held. It normally is; when ssh declines to
    # multiplex, the collect has to come up on its own again and is given the room to.
    try:
        held = subprocess.run(SSH_OPTS + ["-o", "ControlPath=" + MUX, "-O", "check", DESK],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        return True, held.returncode == 0, None, None
    except (subprocess.TimeoutExpired, OSError):
        return True, False, None, None


def hang_up():
    """Closes the held connection. ControlPersist drops it on its own, but not for two minutes, and
    a socket per minute of cron is a thing that grows."""
    try:
        subprocess.run(SSH_OPTS + ["-o", "ControlPath=" + MUX, "-O", "exit", DESK],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        pass


def pull(held):
    """(the Mac's document, None, None) or (None, why, which side was at fault). MacLive.py reads
    the calendar and mail on the Mac itself, so this needs nothing of the leg that is down."""
    far = 'f=%s; [ -f "$f" ] || f=%s; /usr/bin/python3 "$f" print' % (REMOTE, FALLBACK)
    # On the held connection the clock is the collect's alone. Without one the route has to come up
    # again, so it gets the reach question's allowance back and a run-out is charged to the route.
    wall = PULL_TIMEOUT if held else PULL_TIMEOUT + PROBE_TIMEOUT
    try:
        done = subprocess.run(SSH + [far], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=wall)
    except subprocess.TimeoutExpired:
        if not held:
            return None, "the route to the Mac did not carry a pull within %d seconds" % wall, \
                "route"
        return None, "the Mac took longer than %d seconds to collect its picture" % wall, "collect"
    except OSError as e:
        return None, "the pull could not start: %s" % e, "collect"
    if done.returncode != 0:
        why = said(done, "ssh exited %d" % done.returncode)
        # 255 is ssh's own code, so a session that died under the collect says so here rather than
        # being read as the Mac answering badly. The Mac's own exit codes come through as faults.
        if done.returncode == 255 and any(word in why for word in GONE):
            return None, why, "route"
        return None, why, "collect"
    try:
        doc = json.loads(done.stdout)
    except ValueError:
        return None, "the Mac answered with something that is not a picture", "collect"
    if not isinstance(doc, dict) or not isinstance(doc.get("at"), (int, float)):
        return None, "the Mac's picture has no time on it", "collect"
    if not isinstance(doc.get("presence"), dict):
        return None, "the Mac's picture has no presence in it", "collect"
    return doc, None, None


def watching(now):
    """Marks the minute this file started keeping reachability, so routine-watchdog.py judges no
    lapse it has no record either way about."""
    try:
        with open(REACH) as handle:
            had = json.load(handle)
        had = had if isinstance(had, dict) else {}
    except (OSError, ValueError):
        had = {}
    # Written once, and again within a minute of the file being lost, so the stretch nothing is known
    # about is never longer than one pass.
    if isinstance(had.get("watching_since"), (int, float)):
        return
    had["watching_since"] = now
    try:
        with open(REACH + ".tmp", "w") as handle:
            json.dump(had, handle)
        os.replace(REACH + ".tmp", REACH)
    except OSError:
        pass


def unreachable(now):
    """Records the Mac unreachable at now, so the watchdog can allow for sleep, and keeps the minute
    in a windowed list so the watchdog can tell the hour's late minutes the push had no route for."""
    try:
        with open(REACH) as handle:
            held = json.load(handle)
        held = held if isinstance(held, dict) else {}
    except (OSError, ValueError):
        held = {}
    had = held.get("minutes") if isinstance(held.get("minutes"), list) else []
    # Trimmed to the window it is read over; minutes a push had no route are not counted against it.
    keep = [t for t in had if isinstance(t, (int, float)) and 0 <= now - t <= WINDOW]
    keep.append(now)
    held.update({"unreachable_at": now, "minutes": keep})
    held.setdefault("watching_since", now)
    try:
        with open(REACH + ".tmp", "w") as handle:
            json.dump(held, handle)
        os.replace(REACH + ".tmp", REACH)
    # A failed write is left alone: the watchdog then judges age alone, louder, and a real fault stays
    # reportable.
    except OSError:
        pass


def thin(doc):
    """What the pulled picture lacks, named as routine-watchdog.py names it. A section that failed
    on the Mac is still written, since the presence is fresh either way, but is not a clean pull."""
    short = []
    failed = doc.get("errors") if isinstance(doc.get("errors"), dict) else {}
    for name, (field, kind) in {"calendar": ("events", list), "mail": ("unread", int)}.items():
        sec = doc.get(name)
        if name in failed:
            short.append("the Mac's %s read failed" % name)
        elif not isinstance(sec, dict) or not isinstance(sec.get(field), kind):
            short.append("the Mac's picture has no %s" % name)
    return short


def write(doc, now):
    """Beside the file, then moved over it. Skipped when a push landed while this was collecting."""
    there = said_at(LIVE)
    if there is not None and there >= doc["at"]:
        return False
    doc["via"] = "pull"
    doc["pulled_at"] = now
    tmp = LIVE + ".pull.tmp"
    with open(tmp, "w") as handle:
        json.dump(doc, handle, separators=(",", ":"))
    # Written beside the file, then moved over it, so the picture is never read half written.
    os.replace(tmp, LIVE)
    return True


def counted(now, add):
    """Pulls inside the window, this one included when add. Kept in the file so a run can see what
    the runs before it had to do."""
    try:
        with open(PULLS) as handle:
            had = json.load(handle).get("pulls") or []
    except (OSError, ValueError, AttributeError):
        had = []
    keep = [t for t in had if isinstance(t, (int, float)) and now - t <= WINDOW]
    if add:
        keep.append(now)
        try:
            with open(PULLS + ".tmp", "w") as handle:
                json.dump({"pulls": keep}, handle)
            os.replace(PULLS + ".tmp", PULLS)
        except OSError:
            pass
    return len(keep)


def main(argv):
    ap = argparse.ArgumentParser(description="Pull the Mac's live picture when it stops arriving.")
    ap.add_argument("--force", action="store_true", help="pull whatever the picture's age")
    ap.add_argument("--dry-run", action="store_true", help="say what it would do; write nothing")
    args = ap.parse_args(argv)

    now = time.time()
    if not args.dry_run:
        watching(now)
    old = age(LIVE, now)
    # Every run ends in a ROUTINE-STATUS line: routine-deliver.py closes this routine's ticket only
    # on a run that says it went well.
    if not args.force and old is not None and old < STALE:
        print("ROUTINE-STATUS: ok the Mac's live picture is %d seconds old, so there was nothing "
              "to pull" % old)
        return 0

    there, held, why, side = reaching()
    if not there:
        # Asked even here: a reach that was killed on its way up can still have left a master.
        hang_up()
        # A Mac that turns the Pi away, or a Pi that cannot run ssh at all, is a fault of this path
        # and stays loud; only a route that will not come up is the quiet one.
        if side == "route":
            if not args.dry_run:
                # routine-watchdog.py looks once an hour and would read hours of sleep as breakage.
                unreachable(now)
            print("ROUTINE-STATUS: ok the Mac is not answering, so there is nothing to pull: %s"
                  % why)
            return 0
        print("ROUTINE-STATUS: attention the Mac answers but its live picture cannot be pulled: %s"
              % why)
        return 0

    doc, why, side = pull(held)
    hang_up()
    if doc is None:
        if side == "route":
            if not args.dry_run:
                unreachable(now)
            print("ROUTINE-STATUS: ok the Mac answered and then the route went, so there is "
                  "nothing to pull: %s" % why)
            return 0
        # The Mac answered a moment ago over this same connection, so a collect that fails or runs
        # out of time on it is this path's own fault and is worth waking somebody for.
        print("ROUTINE-STATUS: attention the Mac answers but its live picture cannot be pulled: %s"
              % why)
        return 0

    if args.dry_run:
        print("would write a picture %.0f seconds newer than the one here"
              % (doc["at"] - (said_at(LIVE) or doc["at"])))
        return 0

    wrote = write(doc, now)
    pulls = counted(now, wrote)
    short = thin(doc)
    was = "missing" if old is None else "%d seconds old" % old
    if not wrote:
        print("ROUTINE-STATUS: ok the Mac pushed while this was collecting, so nothing was "
              "written")
        return 0
    if short:
        print("ROUTINE-STATUS: attention the Mac's live picture had to be pulled (it was %s) and "
              "came back short: %s" % (was, "; ".join(short)))
        return 0
    # A pull is never hidden: a push down for most of an hour is worth a ticket even while the
    # picture stays fresh.
    if pulls > LOUD:
        print("ROUTINE-STATUS: attention the Mac's own push to the Pi has been down for %d of the "
              "last hour's minutes, so Sunday's live picture is being pulled instead" % pulls)
        return 0
    print("ROUTINE-STATUS: ok pulled the Mac's live picture, which was %s (%d %s this hour)"
          % (was, pulls, "pull" if pulls == 1 else "pulls"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
