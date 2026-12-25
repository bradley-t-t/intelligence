"""How a proposal writes money and dates, and how it refuses."""

import datetime
import html
import sys


def die(msg):
    sys.stderr.write(f"REFUSE: {msg}\n")
    raise SystemExit(1)


def money(n):
    if n is None:
        return "Quoted"
    if float(n).is_integer():
        return f"${int(n):,}"
    return f"${n:,.2f}"


def month_later(d):
    """The same day a month on, or the last day of that month when it is shorter."""
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    last = (datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)).day
    return datetime.date(y, m, min(d.day, last))


def long_date(d):
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def generated(spec):
    g = spec.get("generated")
    return datetime.date.fromisoformat(g) if g else datetime.date.today()


def esc(s):
    return html.escape(str(s or ""))
