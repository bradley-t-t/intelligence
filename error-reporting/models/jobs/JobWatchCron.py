"""A cron line, and the minutes it fires at."""
import datetime

from JobWatchConfig import UTC


class Cron:
    """A five-field cron line, read in UTC as GitHub, Vercel and pg_cron read theirs."""
    NAMES = {n: i for i, n in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
    NAMES.update({n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())})

    def __init__(self, text):
        parts = text.split()
        if len(parts) != 5:
            raise ValueError("not a five-field cron line: %r" % text)
        self.text = text
        self.minute, self.hour, self.dom, self.month, self.dow = (
            self.field(part, low, high) for part, (low, high) in
            zip(parts, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))))
        self.dow = {d % 7 for d in self.dow}
        self.dom_any, self.dow_any = parts[2] in ("*", "?"), parts[4] in ("*", "?")

    def field(self, text, low, high):
        values = set()
        for part in text.lower().split(","):
            step = 1
            if "/" in part:
                part, step = part.split("/")
                step = int(step)
            if part in ("*", "?"):
                first, last = low, high
            elif "-" in part:
                first, last = (int(self.NAMES.get(x, x)) for x in part.split("-"))
            else:
                first = int(self.NAMES.get(part, part))
                last = high if step > 1 else first
            values.update(range(first, last + 1, step))
        return values

    def matches(self, t):
        if t.minute not in self.minute or t.hour not in self.hour or t.month not in self.month:
            return False
        dom, dow = t.day in self.dom, (t.isoweekday() % 7) in self.dow
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any or self.dow_any:
            return dow if self.dom_any else dom
        return dom or dow

    def fires(self, start, end):
        """Every minute in (start, end] the line fires at."""
        t = start.astimezone(UTC).replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
        found = []
        while t <= end:
            if t.hour not in self.hour:
                t = t.replace(minute=0) + datetime.timedelta(hours=1)
                continue
            if self.matches(t):
                found.append(t)
            t += datetime.timedelta(minutes=1)
        return found
