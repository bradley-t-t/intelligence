"""Job Watch's source for how long Sunday takes to start an answer, in the house and on the iPhone."""
import datetime
import os
import re
import statistics

from JobWatchReadService import Unreadable
from JobWatchTicketService import finding

# One line per spoken turn, from its stopwatch. A turn's first sound can be a waiting line ("Looking that up."),
# so a slow answer would pass as fast; the answer field is when the answer itself was ready to be said.
TIMED = re.compile(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ INFO stopwatch \S+: text \S+ ms, first sound (\d+) ms"
                   rb"(?:, answer (\d+) ms \((\w+)\)(, said first: )?)?", re.M)


def answer_seconds(first, answer, by, waited):
    """When the answer itself began: its first sound, or, when a waiting line may have been that sound, no
    sooner than the answer was ready."""
    first = int(first)
    # A split or quick answer is said in parts as they come, so its first sound is already the answer
    # unless a waiting line went first.
    if answer and (waited or by not in (b"split", b"quick")):
        return max(first, int(answer)) / 1000
    return first / 1000


# The car gateway's line for each iPhone question it answered: how it was answered and the seconds from the end
# of the question to the answer, and for a streamed answer the seconds to its first sound (a waiting line or the
# answer's first piece) after it.
# A local probe is the gateway testing itself, not a question, so its "(local probe)" keeps it out.
PHONE_TIMED = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*  (?:stream|phone) (.*) -> (\w+)\S* in ([\d.]+)s"
                         r"(?:,(?: \d+ piece\(s\), first sound in ([\d.]+)s)?|$)",
                         re.M)
# An answer not in after some seconds is given to the phone as a line saying it will follow, and the gateway's clock
# stops there. The voice server logs that line and, later, the answer itself, so the two give its real time.
PHONE_LATE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d+) INFO phone: (.*?)"
                        r"(?: still being answered after (\d+) s: said late | -> )", re.M)
LATE_LINE_S = 30        # the gateway logs such a turn this soon after the line, once it is voiced
# The gateway answers through the agent (claude) or a truck command; both are lookups and commands.
PHONE_LOOKUPS = ("claude", "agent", "truck", "code")


def late_answers(path, since):
    """The iPhone questions answered after a line saying the answer would follow: (question, when that line was
    given, seconds from the question to the answer itself)."""
    lines = []
    for at, ms, heard, after in PHONE_LATE.findall(log_since(path, since).decode("utf-8", "replace")):
        when = datetime.datetime.strptime(at, "%Y-%m-%d %H:%M:%S") + datetime.timedelta(milliseconds=int(ms))
        lines.append((when, heard, int(after or 0)))
    late = []
    for i, (when, heard, after) in enumerate(lines):
        landed = next((w for w, h, a in lines[i + 1:] if h == heard and not a), None) if after else None
        if landed:
            late.append((heard, when, after + (landed - when).total_seconds()))
    return late


def phone_speed(conf, notes):
    """The median time from an iPhone question reaching the car gateway to the first sound the phone gets back,
    over `phone_window_hours`, held to the same limits as the house: `goal_seconds` for an answer known at once,
    and for a lookup or command `lookup_goal_seconds` to the answer itself, sent late or not, and `waiting_goal_seconds` to its first sound."""
    # The voice server's stopwatch times only the house speakers and the Mac, so without this a phone or
    # truck answer can take many times the goal with no ticket.
    path = os.path.expanduser(conf["phone_log"])
    cutoff = datetime.datetime.now() - datetime.timedelta(hours=conf["phone_window_hours"])
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, os.path.getsize(path) - (8 << 20)))
            text = handle.read().decode("utf-8", "replace")
    except OSError as error:
        raise Unreadable("the car gateway's log: %s" % error)
    late, followed, timed = late_answers(os.path.expanduser(conf["log"]), cutoff), 0, []
    for at, heard, how, sec, first in PHONE_TIMED.findall(text):
        at = datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%S")
        if at < cutoff or how == "overheard":
            continue
        real = next((s for h, when, s in late if h == heard and -1 <= (at - when).total_seconds() <= LATE_LINE_S), None)
        followed += real is not None
        timed.append((how, max(float(sec), real or 0), float(first or sec)))
    if followed:
        notes.append("phone speed: %d answers came after a line saying they would follow" % followed)
    rows = [(how, sec) for how, sec, _ in timed]
    window, goal = conf["phone_window_hours"], conf["goal_seconds"]
    lookup_goal = conf.get("lookup_goal_seconds", goal)
    waiting_goal = conf.get("waiting_goal_seconds", goal)
    # A line without its first sound (a plain /phone call, or one logged before it was recorded) had nothing said
    # ahead of the answer, so its answer time is its first sound too.
    checks = [("answers known at once", [s for h, s in rows if h not in PHONE_LOOKUPS], goal, "to the answer"),
              ("lookups and commands", [s for h, s in rows if h in PHONE_LOOKUPS], lookup_goal, "to the answer"),
              ("lookups and commands", [f for h, _, f in timed if h in PHONE_LOOKUPS], waiting_goal,
               "to their first sound, a waiting line or the answer")]
    facts, missed = [], []
    for name, times, limit, what in checks:
        if len(times) < conf["phone_min_answers"]:
            notes.append("phone speed: %d %s in %d h, too few to judge %s" % (len(times), name, window, what))
            continue
        median = statistics.median(times)
        notes.append("phone speed: %d %s in %d h, median %.1f s %s" % (len(times), name, window, median, what))
        if median <= limit:
            continue
        missed.append((name, median, limit, what))
        facts.append("%d iPhone %s were timed in the last %d hours; the median took %.1f seconds %s against a goal "
                     "of %d. %d took longer than %d seconds; the fastest took %.1f s and the slowest %.1f s."
                     % (len(times), name, window, median, what, limit, sum(t > limit for t in times), limit,
                        min(times), max(times)))
    if not missed:
        return []
    if followed:
        facts.append("%d of the %d answers came after a line saying they would follow, and are timed to the answer itself."
                     % (followed, len(rows)))
    truck = sum(h == "truck" for h, _ in rows)
    if truck:
        facts.append("%d of the %d were truck commands, which wait on the truck's own service before they answer."
                     % (truck, len(rows)))
    name, median, limit, what = missed[0]
    return [finding("sunday-phone-answer-speed",
                    "Sunday takes %.0f seconds on iPhone %s %s, over the %d-second goal" % (median, name, what, limit),
                    "Sunday should start a spoken answer it knows on the iPhone or in the truck within %d seconds of "
                    "the question reaching it, and a lookup or command within %d seconds, with a waiting line within %d"
                    % (goal, lookup_goal, waiting_goal), facts,
                    ["The timings: `log(\"stream ... -> ... in ...\")` and `log(\"phone ... -> ... in ...\")` in "
                     "`phone/CarGateway.py` of bradley-t-t/sunday, which answers through `phone_answer` in "
                     "`server/services/phones/PhoneAnswerService.py`",
                     "The log: `%s` on the Pi" % conf["phone_log"]])]


def speed(conf, notes):
    """The median time from the end of a question to the start of Sunday's answer, over the last day, on the
    house speakers and the Mac (the voice server's log) and then on the iPhone (phone_speed)."""
    # A waiting line said first is not the answer, so it does not stop the clock.
    house = house_speed(conf, notes)
    try:
        return house + phone_speed(conf, notes)
    except Unreadable as error:
        raise Unreadable(error.args[0], house)


# Turns whose answer needs a lookup or a command (the agent, or code such as a truck start) are held to
# `lookup_goal_seconds` for the answer and `waiting_goal_seconds` for their first sound, a waiting line or the
# answer; every other turn is an answer known at once and is held to `goal_seconds`.
LOOKUPS = (b"agent", b"code")


def judge(rows, now, conf):
    """The rows to judge, newest last, and the span they cover: the last `window_hours`, or on a quiet day the
    newest `min_answers` back to `lookback_hours`; None when there are too few."""
    cutoff = now - datetime.timedelta(hours=conf["window_hours"])
    recent = [row for row in rows if row[0] >= cutoff]
    if len(recent) >= conf["min_answers"]:
        return recent, "the last %d hours" % conf["window_hours"]
    if len(rows) < conf["min_answers"]:
        return None, None
    newest = rows[-conf["min_answers"]:]
    return newest, "the time back to %s, as the last %d hours held only %d" % (
        newest[0][0].strftime("%Y-%m-%d %H:%M"), conf["window_hours"], len(recent))


def log_since(path, since):
    """The end of the voice server's log, back to `since` or its start."""
    try:
        size = os.path.getsize(path)
        chunk = 4 << 20
        while True:
            with open(path, "rb") as handle:
                handle.seek(max(0, size - chunk))
                text = handle.read()
            first = re.search(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", text, re.M)
            if chunk >= size or (first and datetime.datetime.strptime(first.group(1).decode(), "%Y-%m-%d %H:%M:%S") < since):
                return text
            chunk *= 4
    except OSError as error:
        raise Unreadable("the voice server's log: %s" % error)


def house_speed(conf, notes):
    path = os.path.expanduser(conf["log"])
    now = datetime.datetime.now()
    # A quiet day has too few answers for a median, so it is judged on the newest `min_answers` answers back to
    # `lookback_hours` instead; otherwise a slow answer on a quiet day is never judged at all.
    reach = now - datetime.timedelta(hours=max(conf["window_hours"], conf.get("lookback_hours", 0)))
    text = log_since(path, reach)
    timed = [(datetime.datetime.strptime(at.decode(), "%Y-%m-%d %H:%M:%S"), answer_seconds(first, answer, by, waited),
              int(first) / 1000, by in LOOKUPS) for at, first, answer, by, waited in TIMED.findall(text)]
    timed = [row for row in timed if row[0] >= reach]
    lookup_goal = conf.get("lookup_goal_seconds", conf["goal_seconds"])
    waiting_goal = conf.get("waiting_goal_seconds", conf["goal_seconds"])
    checks = [("answers known at once", [r for r in timed if not r[3]], 1, conf["goal_seconds"], "to the answer"),
              ("lookups and commands", [r for r in timed if r[3]], 1, lookup_goal, "to the answer"),
              ("lookups and commands", [r for r in timed if r[3]], 2, waiting_goal,
               "to their first sound, a waiting line or the answer")]
    facts, missed = [], []
    for name, rows, field, goal, what in checks:
        rows, span = judge(rows, now, conf)
        if rows is None:
            notes.append("speed: too few %s to judge %s" % (name, what))
            continue
        times = [row[field] for row in rows]
        median = statistics.median(times)
        notes.append("speed: %d %s in %s, median %.1f s %s" % (len(times), name, span, median, what))
        if median <= goal:
            continue
        missed.append((name, median, goal, what))
        facts.append("%d %s were timed in %s; the median took %.1f seconds %s against a goal of %d. %d took longer "
                     "than %d seconds; the fastest took %.1f s and the slowest %.1f s."
                     % (len(times), name, span, median, what, goal, sum(t > goal for t in times), goal,
                        min(times), max(times)))
    if not missed:
        return []
    name, median, goal, what = missed[0]
    return [finding("sunday-answer-speed", "Sunday takes %.0f seconds on %s %s, over the %d-second goal"
                    % (median, name, what, goal), "Sunday should start an answer it knows within %d seconds of the "
                    "question ending, and a lookup or command within %d seconds, with a waiting line within %d"
                    % (conf["goal_seconds"], lookup_goal, waiting_goal), facts,
                    ["The stopwatch: `stopwatch` in `server/services/outputs/CubeSpeakerService.py` of "
                     "bradley-t-t/sunday, logged as "
                     "`stopwatch <id>: ... first sound <n> ms, answer <n> ms (<by>)`; `agent` and `code` turns are "
                     "lookups and commands",
                     "The log: `%s` on the Pi" % conf["log"]])]
