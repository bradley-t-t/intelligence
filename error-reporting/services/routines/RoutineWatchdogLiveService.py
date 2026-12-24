"""Judges the picture the Mac pushes to the Pi each minute: its age, what it holds and how often it was late."""
import json
import os

HOME = os.path.expanduser("~")
# The file com.sunday.live copies to the Pi every minute, and how old it may get.
LIVE_FILE = os.path.join(HOME, "voice-assistant", "data", "live-mac.json")
LIVE_LIMIT = 300
# Sunday's live picture (sunday: server/services/pictures/LivePictureService.py) writes the
# file's age here each minute.
LIVE_AGES = os.path.join(HOME, "voice-assistant", "data", "live-mac-ages.json")
# A pass over 75 s (a push each minute plus the run's own time) is late; over LIVE_LATE late passes
# in an hour (lapses back within LIVE_LIMIT*2, not sleep or an agent down; route up) is a problem.
LIVE_MINUTE, LIVE_LATE = 75, 10
# mac-live-pull.py (services/live/MacLivePullService.py) probes the Mac every minute and writes each
# minute it found it not answering; the last lets the hourly age check tell Mac sleep from breakage.
LIVE_REACH = os.path.join(HOME, "voice-assistant", "data", "live-mac-reach.json")


def live_contents(path):
    """What the Mac's last push lacks: a calendar or mail section that is missing, malformed or
    reported as a failed read. Names only, so the reason stays the same from one run to the next."""
    try:
        with open(path) as handle:
            push = json.load(handle)
    except (OSError, ValueError):
        return ["%s can't be read as JSON" % path.replace(HOME, "~")]
    if not isinstance(push, dict):
        return ["%s holds no push" % path.replace(HOME, "~")]
    problems = []
    failed = push.get("errors") if isinstance(push.get("errors"), dict) else {}
    shapes = {"calendar": ("events", list), "mail": ("unread", int)}
    for name, (field, kind) in shapes.items():
        sec = push.get(name)
        if name in failed:
            problems.append("the Mac's push says its %s read failed" % name)
        elif not isinstance(sec, dict):
            problems.append("the Mac's push has no %s" % name)
        elif not isinstance(sec.get(field), kind) or not isinstance(sec.get("at"), (int, float)):
            problems.append("the Mac's push has a malformed %s" % name)
    return problems


def live_asleep(path, now):
    """Seconds since the Mac was last found unreachable from Sunday, or None when nothing says it ever
    was; None, also for a missing or malformed file, leaves the age check as loud as without this."""
    try:
        with open(path) as handle:
            at = json.load(handle).get("unreachable_at")
    except (OSError, ValueError, AttributeError):
        return None
    return now - at if isinstance(at, (int, float)) else None


def live_off(path, now):
    """(the minutes in the last hour mac-live-pull.py found the Mac not answering at all, the minute
    it began keeping them), so the late count doesn't read a route that was down as a late push."""
    try:
        with open(path) as handle:
            held = json.load(handle)
        held = held if isinstance(held, dict) else {}
    except (OSError, ValueError):
        # A missing or malformed file gives (no minutes, now), which judges no lapse until the puller
        # marks the file again, which it does on its next run.
        held = {}
    # The late count needs the second value to know it has evidence either way: before it, nothing
    # was recorded, so nothing can be read from nothing being there.
    since = held.get("watching_since")
    minutes = held.get("minutes") if isinstance(held.get("minutes"), list) else []
    # Evidence about the route rather than a guess from how long the push has been missing.
    return ([t for t in minutes if isinstance(t, (int, float)) and 0 <= now - t <= 3600],
            since if isinstance(since, (int, float)) else now)


def live_late(path, now, off, since):
    """(late passes in the last hour, None) from the age samples, or (None, why) when nothing is
    counting them. A lapse the Mac answered through is counted in full."""
    try:
        with open(path) as handle:
            samples = json.load(handle).get("samples") or []
    except (OSError, ValueError, AttributeError):
        return None, "%s is missing, so nothing counts how often the push is over a minute old" % (
            path.replace(HOME, "~"))
    recent = [(t, age) for t, age in samples if isinstance(t, (int, float)) and now - t <= 3600]
    if not recent or now - recent[-1][0] > 600:
        return None, "%s has no sample in ten minutes, so Sunday's live picture has stopped counting" % (
            path.replace(HOME, "~"))
    # `since` is the minute the puller started recording: a lapse begun before it has no record
    # either way, so it cannot be read as one the route was up for, and is left out.
    late, run, skip, began = 0, 0, False, None
    # A lapse past LIVE_LIMIT*2, with no file, or with the Mac found off the network during it is
    # left out: nothing can push over a route that is down.
    for at, age in recent:
        if 0 <= age <= LIVE_MINUTE:
            late += 0 if skip else run
            run, skip, began = 0, False, None
        else:
            run += 1
            began = at if began is None else began
            # Only a minute inside this lapse excuses it: one from the lapse before it has already
            # been spent, and cannot be spent again on the next.
            skip = (skip or age < 0 or age > LIVE_LIMIT * 2 or began < since
                    or any(began <= t <= at for t in off))
    return late + (0 if skip else run), None
