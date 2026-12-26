"""Checks the quotes in a worker's notes against the text they came from."""

import difflib
import os
import re
from pathlib import Path

from LocustRunService import die

ASK_TRIES, QUOTES_MAX, QUOTE_CHARS, NOTHING = 2, 6, 400, "NOTHING HERE"


def plain(text):            # bold marks and backticks are how a ticket is set, not what it says
    return " ".join(re.sub(r"[*`]", "", text).split())


def quoted(notes, texts):
    """The different quotes in some notes, and those of them that are in none of the texts."""
    quotes = {plain(q[2:]) for q in notes.splitlines() if q.startswith("> ") and q[2:].strip()}
    return quotes, sorted(q for q in quotes if not any(q in text for text in texts))


def cmd_quotes(path, least):
    """Passes when the file has enough quotes and the worker's commands really printed each one."""
    folder = os.environ.get("LOCUST_OUTPUT") or die("quotes runs as a task's check")
    notes = Path(path)
    quotes, missing = quoted(notes.read_text(encoding="utf-8") if notes.exists() else "",
                             [plain(p.read_text(encoding="utf-8")) for p in sorted(Path(folder).glob("*.txt"))])
    if len(quotes) < int(least):
        die("%s has %d different quotes and needs %s. A quote is a line starting with \"> \"." % (path, len(quotes), least))
    if missing:
        die("no command printed these, so copy the exact text instead:\n" + "\n".join("> " + q for q in missing[:10]))
    print("%d quotes, all of them printed by a command" % len(quotes))


QUOTE_LINE = re.compile(r"\s*(?:[-*+]\s+|\d+[.)]\s+)?>\s?")


def nearest(quote, lines):
    """The stretch of the text a near-miss quote was copied from, from the start of a line or the middle of one."""
    best, score = None, 0.8
    for line in lines:
        m = difflib.SequenceMatcher(None, line, quote, autojunk=False).find_longest_match(0, len(line), 0, len(quote))
        if m.size < min(12, len(quote) // 2):
            continue
        start = max(0, m.a - m.b)
        piece = line[start:start + len(quote)]
        ratio = difflib.SequenceMatcher(None, piece, quote, autojunk=False).ratio()
        if ratio >= score:
            best, score = piece, ratio
    return best


def settled(notes, text):
    """The notes with only real quotes: a near miss becomes the line it was copied from, anything else is taken out.
    What the model thought aloud is dropped. Returns (notes, how many quotes are left)."""
    notes = re.sub(r"<(think|thinking|analysis)>.*?</\1>", "", notes.rpartition("</think>")[2], flags=re.S).strip()
    whole, lines = plain(text), [plain(x) for x in text.splitlines() if x.strip()]
    out, real, gone = [], set(), 0
    for line in notes.splitlines():
        mark = QUOTE_LINE.match(line)       # indented, bulleted or numbered quotes count too (2026-12-26, ticket 10205)
        if not mark:
            out.append(line)
            continue
        quote = plain(line[mark.end():])
        if len(quote) > 2 and quote[0] in "\"“'" and quote[-1] in "\"”'" and quote not in whole:
            quote = quote[1:-1].strip()     # the quote wrapped in quotation marks of its own
        if quote and quote not in whole:
            near = nearest(quote, lines)
            quote = near or ""
            gone += not near
        if quote and quote not in real and len(real) < QUOTES_MAX:
            real.add(quote)
            out.append("> " + quote[:QUOTE_CHARS])
    if gone:
        out.append("(%d quotes were not in the text and were taken out, so trust this less.)" % gone)
    return "\n".join(out).strip(), len(real)


TERM = r"""(?:the\s+(?:word|term|string|text|name)\s+)?(?P<t>“[^”]{2,60}”|"[^"]{2,60}"|'[^']{2,60}'|`[^`]{2,60}`|[\w./:-]{3,60})"""
QTERM = r"""(?P<t>“[^”]{2,60}”|"[^"]{2,60}"|'[^']{2,60}'|`[^`]{2,60}`)"""
DENIALS = [re.compile(p, re.I) for p in (       # a note saying a term is not in the text (2026-12-24, ticket 10112)
    r"\bno\s+(?:matches|match|results?|hits?|mentions?|occurrences?|lines?|entries|instances?)\s+"
    r"(?:for|of|containing|mentioning|matching|with|about|named)\s+" + TERM,
    r"\b(?:does|did|do)\s+not\s+(?:contain|mention|include|show|list)\s+(?:any\s+)?" + TERM,
    r"\b(?:never|nowhere)\s+(?:mentions?|contains?)\s+" + TERM,
    QTERM + r"\s+(?:is|was|were|are)\s+(?:not\s+(?:found|present|there|mentioned|listed)|absent|missing|nowhere)",
    QTERM + r"\s+(?:does|did)\s+not\s+(?:appear|occur|show\s+up)")]


def denied(notes, text):
    """Terms the notes say are not in the text that are in it: [(term, [(line number, line), ...])].
    The quotes are checked against the text; this checks the other half, a claim that something is not there."""
    lines, found = text.splitlines(), []
    for line in notes.splitlines():
        if line.startswith(">"):
            continue
        for pattern in DENIALS:
            for m in pattern.finditer(plain(line)):
                term = m.group("t").strip("“”\"'`").strip().rstrip(".,:;")
                if len(term) < 3 or term.lower() in {"any", "the", "that", "this", "such", "other", "them"} \
                        or term in (t for t, _ in found):
                    continue
                held = [(n, x.strip()) for n, x in enumerate(lines, 1) if term.lower() in x.lower()]
                if held:
                    found.append((term, held))
    return found


def denial_why(found):
    return "Your notes say these are not in the text, but they are:\n" + "\n".join(
        '- "%s" is on %d line%s (%s), for example: %s' % (t, len(h), "" if len(h) == 1 else "s",
                                                         ", ".join(str(n) for n, _ in h[:12]), h[-1][1][:200])
        for t, h in found)
