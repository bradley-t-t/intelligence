"""Times, counts, addresses and error lines as Job Watch reads and words them."""
import datetime
import re
import urllib.parse

from JobWatchConfig import UTC


def when(text):
    """An ISO or Postgres timestamp as an aware UTC datetime."""
    text = text.strip().replace(" ", "T", 1).replace("Z", "+00:00")
    text = re.sub(r"([+-]\d\d)$", r"\1:00", text)
    text = re.sub(r"\.(\d{1,6})\d*", lambda m: "." + m.group(1).ljust(6, "0"), text)
    moment = datetime.datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def local(moment):
    return moment.astimezone().strftime("%-d %b %Y %-I:%M %p %Z")


def tally(number, one, many):
    """A count with the word that fits it: `1 run`, `11 runs`."""
    return "%d %s" % (number, one if number == 1 else many)


def span(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return "%d min" % max(1, seconds // 60)
    if seconds < 86400:
        return "%dh %dm" % (seconds // 3600, seconds % 3600 // 60)
    return "%dd %dh" % (seconds // 86400, seconds % 86400 // 3600)


def clean_error(text, limit=200):
    """The first line of an error, without page markup, a subject phrase, an address or a token, so a
    ticket never carries a secret, a lead's name or a message's contents."""
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    line = line.split("<", 1)[0].split("{", 1)[0].strip()
    head, sep, tail = line.partition(": ")
    if sep and " " in head and tail:
        line = tail  # "<what it was working on>: <what went wrong>" keeps only what went wrong
    line = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[address]", line)
    line = re.sub(r"\+?\d[\d ().-]{8,}\d", "[number]", line)
    line = re.sub(r"https?://\S+", lambda m: m.group(0).split("?", 1)[0], line)
    line = re.sub(r"\b[A-Za-z0-9_\-]{28,}\b", "[redacted]", line)
    return (line[:limit] + "...") if len(line) > limit else line


def dotenv_value(blob, key):
    """One value out of a stored .env, for a site whose secret the vault keeps only as the whole file."""
    for line in (blob or "").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() == key:
            return value.strip().strip("'\"")
    return None


def bare(url):
    host = urllib.parse.urlsplit(url if "//" in url else "https://" + url).hostname or ""
    return host.lower()[4:] if host.lower().startswith("www.") else host.lower()
