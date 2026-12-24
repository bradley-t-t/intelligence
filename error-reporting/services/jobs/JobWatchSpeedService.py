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


# The car gateway's seconds from the end of an iPhone question to the first sound back (the first streamed
# piece, or the whole WAV of a plain /phone call).
PHONE_TIMED = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*  (?:stream first piece|phone .* -> \S+) in ([\d.]+)s$",
                         re.M)
PHONE_HOW = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\S*  (?:stream|phone) .* -> ([^\s:]+)\S* in [\d.]+s", re.M)


def phone_speed(conf, notes):
    """The median time from an iPhone question reaching the car gateway to the first sound the phone gets back,
    over `phone_window_hours`."""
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
    recent = lambda at: datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%S") >= cutoff   # noqa: E731
    times = [float(sec) for at, sec in PHONE_TIMED.findall(text) if recent(at)]
    hows = [how for at, how in PHONE_HOW.findall(text) if recent(at)]
    window, goal = conf["phone_window_hours"], conf["goal_seconds"]
    if len(times) < conf["phone_min_answers"]:
        notes.append("phone speed: %d timed answers in %d h, too few to judge" % (len(times), window))
        return []
    median = statistics.median(times)
    notes.append("phone speed: %d timed answers in %d h, median %.1f s" % (len(times), window, median))
    if median <= goal:
        return []
    over = sum(t > goal for t in times)
    truck = sum(h == "truck" for h in hows)
    facts = ["%d iPhone answers were timed in the last %d hours; the median took %.1f seconds to its first sound "
             "against a goal of %d." % (len(times), window, median, goal),
             "%d of %d took longer than %d seconds; the fastest took %.1f s and the slowest %.1f s."
             % (over, len(times), goal, min(times), max(times))]
    if truck:
        facts.append("%d of the %d were truck commands, which wait on the truck's own service before they answer."
                     % (truck, len(hows)))
    return [finding("sunday-phone-answer-speed",
                    "Sunday takes %.0f seconds to start answering on the iPhone, over the %d-second goal"
                    % (median, goal), "Sunday should start a spoken answer on the iPhone or in the truck within %d "
                    "seconds of the question reaching it" % goal, facts,
                    ["The timings: `log(\"stream first piece in ...\")` and `log(\"phone ... -> ... in ...\")` in "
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


def house_speed(conf, notes):
    path = os.path.expanduser(conf["log"])
    now = datetime.datetime.now()
    cutoff = now - datetime.timedelta(hours=conf["window_hours"])
    # A quiet day has too few answers for a median, so it is judged on the newest `min_answers` answers back to
    # `lookback_hours` instead; otherwise a slow answer on a quiet day is never judged at all.
    reach = now - datetime.timedelta(hours=max(conf["window_hours"], conf.get("lookback_hours", 0)))
    try:
        size = os.path.getsize(path)
        chunk = 4 << 20
        while True:
            with open(path, "rb") as handle:
                handle.seek(max(0, size - chunk))
                text = handle.read()
            first = re.search(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", text, re.M)
            if chunk >= size or (first and datetime.datetime.strptime(first.group(1).decode(), "%Y-%m-%d %H:%M:%S") < reach):
                break
            chunk *= 4
    except OSError as error:
        raise Unreadable("the voice server's log: %s" % error)
    timed = [(datetime.datetime.strptime(at.decode(), "%Y-%m-%d %H:%M:%S"), answer_seconds(first, answer, by, waited))
             for at, first, answer, by, waited in TIMED.findall(text)]
    timed = [(at, sec) for at, sec in timed if at >= reach]
    times = [sec for at, sec in timed if at >= cutoff]
    span = "the last %d hours" % conf["window_hours"]
    if len(times) < conf["min_answers"]:
        if len(timed) < conf["min_answers"]:
            notes.append("speed: %d timed answers in %d h and %d in %d h, too few to judge"
                         % (len(times), conf["window_hours"], len(timed), conf.get("lookback_hours", 0)))
            return []
        newest = timed[-conf["min_answers"]:]
        span = "the time back to %s, as the last %d hours held only %d" % (
            newest[0][0].strftime("%Y-%m-%d %H:%M"), conf["window_hours"], len(times))
        times = [sec for at, sec in newest]
    median, goal = statistics.median(times), conf["goal_seconds"]
    notes.append("speed: %d timed answers in %s, median %.1f s" % (len(times), span, median))
    if median <= goal:
        return []
    over = sum(t > goal for t in times)
    facts = ["%d answers were timed in %s; the median took %.1f seconds against a goal of %d."
             % (len(times), span, median, goal),
             "%d of %d took longer than %d seconds; the fastest took %.1f s and the slowest %.1f s."
             % (over, len(times), goal, min(times), max(times))]
    if len(times) >= 10:
        facts.append("Nine in ten took %.1f s or less." % statistics.quantiles(times, n=10)[-1])
    return [finding("sunday-answer-speed", "Sunday takes %.0f seconds to start answering, over the %d-second goal"
                    % (median, goal), "Sunday should start a spoken answer within %d seconds of the question ending"
                    % goal, facts,
                    ["The stopwatch: `stopwatch` in `server/services/outputs/CubeSpeakerService.py` of "
                     "bradley-t-t/sunday, logged as "
                     "`stopwatch <id>: ... first sound <n> ms, answer <n> ms`; a turn is timed to its answer, "
                     "not to a waiting line said before it",
                     "The log: `%s` on the Pi" % conf["log"]])]
