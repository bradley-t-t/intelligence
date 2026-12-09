#!/usr/bin/env python3
"""Pulls the Mac's share of Sunday's live picture when the Mac has stopped pushing it.

The Mac pushes ~/voice-assistant/data/live-mac.json every minute, from the LaunchAgent
com.sunday.live (clients/MacLive.py in bradley-t-t/sunday), and Sunday's live picture
(server/services/pictures/LivePictureService.py) stops trusting a push that gets old. The Mac can
only reach the Pi through the SOCKS proxy its userspace Tailscale serves, and that proxy drops
connections for minutes at a time, so the push goes quiet while the Mac is awake and answering
every other thing asked of it. That is the shape routine-watchdog.py reports as mac-sunday-live.

The Pi's route to the Mac is a real one and does not drop. So when the picture has gone stale this
collects the same document the other way, over the leg that works, and writes it the same way the
push does: beside the file, then moved over it, so the picture is never read half written.

Every run is one of four things, and every one of them ends in a ROUTINE-STATUS line, since
routine-deliver.py closes this routine's ticket only on a run that says it went well. A picture
younger than STALE needs nothing and costs one stat. A Mac that does not answer is asleep, not
broken, and is an ok too. A pull that comes back whole is written and counted. A Mac that answers
while the pull comes back empty or malformed is a fault of this path itself, and says attention.

A Mac that does not answer has its minute written down, because the staleness that builds while it
sleeps is not a fault and routine-watchdog.py cannot see that for itself: it looks once an hour, and
on the pass that catches the Mac waking it would read hours of sleep as hours of breakage.

The pull it had to make is never hidden. The document it writes says it came by pull, every pull
goes in the count, and more than LOUD of the last hour's minutes needing one puts the Mac's own
push on the status line: a push that is down for most of an hour is worth a ticket even while the
picture stays fresh, and without that line covering the gap would quietly become the arrangement.

    mac-live-pull.py             pull if the picture is stale (what cron runs)
    mac-live-pull.py --force     pull whatever the picture's age
    mac-live-pull.py --dry-run   say what it would do; write nothing
"""
import argparse
import json
import os
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
DATA = os.path.join(HOME, "voice-assistant", "data")
LIVE = os.path.join(DATA, "live-mac.json")
# The minute each pull was made, so a push that is down for an hour can be told from a push that
# dropped one connection. Trimmed to the window it is read over.
PULLS = os.path.join(DATA, "live-mac-pulls.json")
WINDOW = 3600
# The time of the last probe that found the Mac not answering. This runs every minute and is the
# only thing that knows how long the Mac has been reachable; routine-watchdog.py's own probe runs
# once an hour and sees a single moment, so without this it cannot tell a picture that went stale
# while the Mac slept from one that went stale while the Mac was up, and reports the first as a
# fault on the minute the Mac wakes.
REACH = os.path.join(DATA, "live-mac-reach.json")

DESK = os.environ.get("SUNDAY_LIVE_DESK") or "trenton-mac"
# Sunday's autodeploy (ops/voice-autodeploy.sh) copies main's push code to ~/.sunday/live on the Mac and
# points the LaunchAgent at it, so the pull runs that same copy. The Mac's own checkout is only the
# fallback for a Mac the autodeploy has not reached yet: nothing keeps that checkout on main.
REMOTE = os.environ.get("SUNDAY_LIVE_MACLIVE") or ".sunday/live/clients/MacLive.py"
FALLBACK = "Development/GitHub/AI/sunday/clients/MacLive.py"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10",
       "-o", "ServerAliveCountMax=3", DESK]
# Reading the two stores on the Mac is the slow part, and it is slower when the Mac is busy.
PULL_TIMEOUT = 60

# A push is due every minute and arrives late often enough that twice that is still healthy;
# routine-watchdog.py calls the picture stale at five minutes. Pulling at three leaves the pull
# time to finish before the watchdog would report, and never second-guesses an ordinary late push.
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


def pull():
    """(the Mac's document, None) or (None, why). Run over ssh, MacLive.py reads the calendar and
    the mail on the Mac itself rather than through the Pi, so this needs nothing of the leg that
    is down."""
    far = 'f=%s; [ -f "$f" ] || f=%s; /usr/bin/python3 "$f" print' % (REMOTE, FALLBACK)
    try:
        done = subprocess.run(SSH + [far], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=PULL_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "the Mac took longer than %d seconds to collect its picture" % PULL_TIMEOUT
    except OSError as e:
        return None, "the pull could not start: %s" % e
    if done.returncode != 0:
        why = (done.stderr.strip().splitlines() or ["ssh exited %d" % done.returncode])[-1]
        return None, why[:200]
    try:
        doc = json.loads(done.stdout)
    except ValueError:
        return None, "the Mac answered with something that is not a picture"
    if not isinstance(doc, dict) or not isinstance(doc.get("at"), (int, float)):
        return None, "the Mac's picture has no time on it"
    if not isinstance(doc.get("presence"), dict):
        return None, "the Mac's picture has no presence in it"
    return doc, None


def unreachable(now):
    """Write that the Mac was not answering at now, so the watchdog can account for the sleep. A
    write that fails is left alone: the watchdog then judges the picture's age on its own, which is
    the louder way to be wrong and the one that keeps a real fault reportable."""
    try:
        with open(REACH + ".tmp", "w") as handle:
            json.dump({"unreachable_at": now}, handle)
        os.replace(REACH + ".tmp", REACH)
    except OSError:
        pass


def thin(doc):
    """What the pulled picture lacks, named the way routine-watchdog.py names it, so the two read
    alike. A section that failed on the Mac is worth writing anyway - the presence is fresh either
    way - but it is not worth calling a clean pull."""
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
    old = age(LIVE, now)
    if not args.force and old is not None and old < STALE:
        print("ROUTINE-STATUS: ok the Mac's live picture is %d seconds old, so there was nothing "
              "to pull" % old)
        return 0

    doc, why = pull()
    if doc is None:
        # A Mac that cannot be reached at all is asleep, and an asleep Mac pushes nothing by
        # design. Saying so every minute of a night would bury the faults that are real.
        asleep = "Connection" in (why or "") or "Host" in (why or "") or "timed out" in (why or "")
        if asleep:
            if not args.dry_run:
                unreachable(now)
            print("ROUTINE-STATUS: ok the Mac is not answering, so there is nothing to pull: %s"
                  % why)
            return 0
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
    if pulls > LOUD:
        print("ROUTINE-STATUS: attention the Mac's own push to the Pi has been down for %d of the "
              "last hour's minutes, so Sunday's live picture is being pulled instead" % pulls)
        return 0
    print("ROUTINE-STATUS: ok pulled the Mac's live picture, which was %s (%d %s this hour)"
          % (was, pulls, "pull" if pulls == 1 else "pulls"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
