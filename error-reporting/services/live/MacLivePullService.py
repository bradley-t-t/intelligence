#!/usr/bin/env python3
"""Pulls the calendar and mail for Sunday's live picture from the Mac mini when the MacBook's push,
which carries them with the owner's presence, has gone stale. Cron runs it plain; --force pulls
whatever the picture's age."""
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
# The minutes the MacBook didn't answer. routine-watchdog.py reads the last one so a picture gone stale
# while the Mac slept isn't reported as a fault the minute it wakes.
REACH = os.path.join(DATA, "live-mac-reach.json")

# The MacBook pushes and sleeps. The Mac mini holds the same calendar and mail and is always on, so
# they are pulled from it.
PUSHER = "trenton-mac"
SOURCE = os.environ.get("SUNDAY_LIVE_SOURCE") or "trenton-mini"
# The copy ops/voice-autodeploy.sh installs from main.
REMOTE = os.environ.get("SUNDAY_LIVE_MACLIVE") or ".sunday/live/clients/MacLive.py"
# ssh bounds the reach at ConnectTimeout and the session at ServerAliveInterval, not the key
# exchange and login between, which over a lossy route can take most of a minute with the Mac awake.
SSH_OPTS = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o",
            "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3"]
# Named for this run's pid, so a run that is killed leaves no socket for the next one to trip on.
MUX = os.path.join(tempfile.gettempdir(), "sunday-maclive-%d" % os.getpid())
# One connection does both the reach question and the collect, so the route is paid for before the
# collect's clock starts: timing the route against the collect blamed the Mac for the route.
SSH = SSH_OPTS + ["-o", "ControlMaster=auto", "-o", "ControlPath=" + MUX,
                  "-o", "ControlPersist=120", SOURCE]
# Reading the two stores on the Mac is the slow part, and it is slower when the Mac is busy. This
# is the collect's own clock and holds no part of the route: the held connection paid that already.
PULL_TIMEOUT = 60
# The reach question, asked first. Short, because a Mac that is awake answers a bare ssh in about a
# second; a Mac that needs longer than this is one the route cannot carry a pull over either way.
PROBE_TIMEOUT = 25
# A push lands every minute, so a picture older than this has missed one.
MISSED = 75
# What a route that will not carry sounds like, as against a Mac that turns Sunday away, which is a
# fault of this path and stays loud.
GONE = ("Connection", "Host", "timed out", "not responding", "Network is unreachable",
        "No route to host", "Broken pipe")

# Seconds. Pushes are often two minutes late; routine-watchdog.py calls the picture stale at five,
# so pulling at three finishes before it reports.
STALE = 180
# Pulls in the last hour that mean the Mac's own push is down rather than merely lossy.
LOUD = 20
# The Pi's own tailscaled, which already knows whether the MacBook's node is on the tailnet and
# answers in milliseconds without a packet to it. A push cannot land from a node that is off.
TAILSCALE = "/usr/bin/tailscale"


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
    """(whether the Mac answers a bare ssh, whether the connection is held for the collect, why not,
    which side was at fault). Asked before the collect, so the collect is timed on its own work."""
    # A timed-out pull used to ask this too late; asked first, it is answered while it is still true
    # and leaves the route open.
    try:
        done = subprocess.run(SSH + ["true"], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, False, "the Mac did not answer within %d seconds" % PROBE_TIMEOUT, "route"
    except OSError as e:
        return False, False, "the pull could not start: %s" % e, "fault"
    # Anything other than a clean exit counts as not answering: the question is reachability, and a
    # Mac that cannot run `true` cannot have been running MacLive.py either.
    if done.returncode != 0:
        why = said(done, "ssh exited %d" % done.returncode)
        # 255 is ssh's own code, so a route that will not come up says so here, while a Mac that
        # turns Sunday away stays loud.
        route = done.returncode == 255 and any(word in why for word in GONE)
        # Which side is decided from ssh's own words, never a sentence this file writes: a local one
        # carries nothing to match; reading it so made a Mac off the network look like a broken pull.
        return False, False, why, "route" if route else "fault"
    # Whether the first connection is actually being held. It normally is; when ssh declines to
    # multiplex, the collect has to come up on its own again and is given the room to.
    try:
        held = subprocess.run(SSH_OPTS + ["-o", "ControlPath=" + MUX, "-O", "check", SOURCE],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        return True, held.returncode == 0, None, None
    except (subprocess.TimeoutExpired, OSError):
        return True, False, None, None


def hang_up():
    """Closes the held connection. ControlPersist drops it on its own, but not for two minutes, and
    a socket per minute of cron is a thing that grows."""
    try:
        subprocess.run(SSH_OPTS + ["-o", "ControlPath=" + MUX, "-O", "exit", SOURCE],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    except (subprocess.TimeoutExpired, OSError):
        pass


def pull(held):
    """(the calendar and mail, None, None) or (None, why, which side was at fault)."""
    far = "/usr/bin/python3 %s read" % REMOTE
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
    if not isinstance(doc, dict):
        return None, "the Mac answered with something that is not a picture", "collect"
    return doc, None, None


def off_tailnet():
    """Whether the Pi's tailscaled says the Mac's node is off the tailnet. False for an answer it
    cannot read, so a tailscale that is missing or broken leaves this file exactly as it was: the
    question is only ever asked to excuse a minute, never to blame one."""
    try:
        done = subprocess.run([TAILSCALE, "status", "--json"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=10)
        peers = json.loads(done.stdout).get("Peer") if done.returncode == 0 else None
        peers = peers.values() if isinstance(peers, dict) else []
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return False
    want = PUSHER.split(".")[0]
    for peer in peers:
        if not isinstance(peer, dict):
            continue
        names = {peer.get("HostName") or "", (peer.get("DNSName") or "").split(".")[0]}
        # Only a node the tailnet says is off counts. A node it calls on whose packets never arrive
        # is left to be counted late, because this cannot tell that from a push that is broken.
        if want in names:
            return peer.get("Online") is False
    return False


def asleep(old):
    """Whether the MacBook cannot push: off the tailnet, or a push missed and no answer to ssh. A
    MacBook that turns Sunday away has answered, so its missed pushes still count against it."""
    if off_tailnet():
        return True
    if old is not None and old <= MISSED:
        return False
    try:
        done = subprocess.run(SSH_OPTS + [PUSHER, "true"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=PROBE_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return done.returncode == 255 and any(word in said(done, "") for word in GONE)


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
    """Records the MacBook unreachable at now, so the watchdog can allow for sleep, and keeps the minute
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
    """What the pulled picture lacks, named as routine-watchdog.py names it. The section that was read
    is still written when the other failed, but that is not a clean pull."""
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
    # Only the MacBook knows whether the owner is at it. Its last word keeps its own time, and
    # LivePictureService.py stops using it after five minutes.
    try:
        with open(LIVE) as handle:
            presence = json.load(handle).get("presence")
    except (OSError, ValueError, AttributeError):
        presence = None
    if isinstance(presence, dict):
        doc["presence"] = presence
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
    # Asked every minute rather than only when a pull is due. routine-watchdog.py's late count
    # excuses a lapse only for a minute this file recorded as having no route, and a MacBook that
    # dozes for a minute or three is back before anything is stale enough to pull.
    away = asleep(old)
    if away and not args.dry_run:
        unreachable(now)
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
            # offbox-watch reports a Mac mini that stays silent, so a lost minute is not said here.
            print("ROUTINE-STATUS: ok the Mac mini is not answering, so there is nothing to pull: %s"
                  % why)
            return 0
        print("ROUTINE-STATUS: attention the Mac mini answers but its calendar and mail cannot be pulled: %s"
              % why)
        return 0

    doc, why, side = pull(held)
    hang_up()
    if doc is None:
        if side == "route":
            print("ROUTINE-STATUS: ok the Mac mini answered and then the route went, so there is "
                  "nothing to pull: %s" % why)
            return 0
        # The Mac answered a moment ago over this same connection, so a collect that fails or runs
        # out of time on it is this path's own fault and is worth waking somebody for.
        print("ROUTINE-STATUS: attention the Mac mini answers but its calendar and mail cannot be pulled: %s"
              % why)
        return 0

    doc["at"], doc["machine"] = now, "mini"
    if args.dry_run:
        print("would write a picture %.0f seconds newer than the one here"
              % (doc["at"] - (said_at(LIVE) or doc["at"])))
        return 0

    wrote = write(doc, now)
    # A MacBook that is asleep is not a push that is down.
    pulls = counted(now, wrote and not away)
    short = thin(doc)
    was = "missing" if old is None else "%d seconds old" % old
    if not wrote:
        print("ROUTINE-STATUS: ok the MacBook pushed while this was collecting, so nothing was "
              "written")
        return 0
    if short:
        print("ROUTINE-STATUS: attention the Mac's live picture had to be pulled (it was %s) and "
              "came back short: %s" % (was, "; ".join(short)))
        return 0
    # A pull is never hidden: a push down for most of an hour is worth a ticket even while the
    # picture stays fresh.
    if pulls > LOUD and not away:
        print("ROUTINE-STATUS: attention the MacBook's own push to the Pi has been down for %d of the "
              "last hour's minutes, so Sunday's live picture is being pulled instead" % pulls)
        return 0
    print("ROUTINE-STATUS: ok pulled the calendar and mail from the Mac mini, since the picture was %s "
          "and the MacBook %s" % (was, "is asleep" if away else "had not pushed"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
