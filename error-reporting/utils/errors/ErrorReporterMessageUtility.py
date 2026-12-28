"""An error message made stable for its fingerprint, and readable for its ticket's title."""

import re

REWRITES = [
    ("Failed to load img:", "Image failed to load:"),
    ("Failed to load link:", "Linked file failed to load:"),
    ("Failed to load source:", "Media file failed to load:"),
    ("Failed to load script:", "Script failed to load:"),
    ("TypeError: Failed to fetch fetching", "Request failed to reach"),
    ("Failed to fetch fetching", "Request failed to reach"),
    ("Fetch is aborted fetching", "Request aborted while reaching"),
    ("Load failed fetching", "Request failed to reach"),
]


# Strips the per-build hash from asset names, so a fault keeps one fingerprint across deploys.
# A hash is Vite's 8-10 mixed-case token; the lookahead skips HASH, so stable() is idempotent.
HASHED_ASSET = re.compile(
    r"-(?![A-Za-z0-9_-]*HASH\.)"
    r"(?=[A-Za-z0-9_-]{8,10}\.)(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])"
    r"[A-Za-z0-9_-]+(\.(?:m?js|css|woff2?|mp4|webm|webp|avif|png|jpe?g|gif|svg|map))"
)

# Query strings fork a fault the same way (the chunk retry adds ?retry=2), so they go too.
QUERY_STRING = re.compile(r"\?[^\s\"')\]]*")

# A build id or a cache key, which moves for the same reason and looks like
# nothing else in a message.
LONG_HEX = re.compile(r"\b[0-9a-f]{16,}\b")


def stable(message):
    """The message with everything a rebuild changes taken out.
    Host, path, error class and site stay: they are what tell two faults apart."""
    text = QUERY_STRING.sub("", message)
    text = HASHED_ASSET.sub(r"-HASH\1", text)
    return LONG_HEX.sub("HEX", text)


# An image or a file that did not arrive. One visitor's dropped connection reads exactly like a missing file.
LOST_FILE = re.compile(r"\b(?:Image|Linked file|Media file|Script) failed to load\b"
                       r"|Importing a module script failed|dynamically imported module", re.I)


def lost_file(message):
    """Whether this error is only that a file did not reach the browser."""
    return bool(LOST_FILE.search(readable(message)))


def short_url(url):
    """The most readable piece of a URL: the file name when the path ends in one, the host otherwise."""
    parts = re.match(r"https?://([^/\s]+)(/\S*)?", url)
    host = parts.group(1)
    segment = (parts.group(2) or "").rstrip("/").rsplit("/", 1)[-1]
    return segment if segment and "." in segment and len(segment) <= 45 else host


def readable(message):
    """Turns a raw error message into a sentence a person can scan: short URLs, plain phrasing."""
    text = re.sub(r"https?://\S+", lambda m: short_url(m.group(0)), message).strip()
    for raw, plain in REWRITES:
        text = text.replace(raw, plain)
    return text


def cut_words(text, limit):
    """Shortens to `limit` with an ellipsis, at the last word boundary unless that falls in the
    first half (one long token would otherwise lose most of the text)."""
    if len(text) <= limit:
        return text
    head = text[:limit].rsplit(" ", 1)[0]
    return (head if len(head) > limit // 2 else text[:limit]) + "..."


def clip(value, limit):
    return str(value)[:limit] if value else ""
