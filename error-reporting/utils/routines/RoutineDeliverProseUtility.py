"""Turns routine ids, reasons and an agent's sections into sentences, paragraphs and list items."""
import re
import textwrap

# The width the plain-text copy is wrapped to. Narrow enough that a phone and a
# terminal both hold a line without breaking it a second time.
WIDTH = 78

NUMBERS = ("zero one two three four five six seven eight nine ten eleven "
           "twelve").split()
BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
# A first word that is a name rather than a word: a domain, a path, a quoted
# command. Those keep the case they were written in.
IDENTIFIER = re.compile(r"^[`'\"]|^\S*[./_@]|^[A-Z]")
FENCE = re.compile(r"^\s*```")


def spelled(count):
    """Small numbers the way a person writes them inside a sentence."""
    return NUMBERS[count] if 0 <= count < len(NUMBERS) else str(count)


def sentence(text):
    """A quoted fragment as its own sentence: a capital and a full stop, since reasons are written
    as lowercase clauses."""
    text = " ".join(text.split())
    if not text:
        return ""
    if not IDENTIFIER.match(text):
        text = text[0].upper() + text[1:]
    return text if text[-1] in ".?!" else text + "."


def shorten(text, limit):
    """The front of a sentence, cut on a word rather than through one."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit - 3].rsplit(" ", 1)[0].rstrip(",;:.") + "..."


def paragraphs(body):
    """A block as paragraphs: hard wraps come out so a phone can wrap the text itself, blank lines
    stay, and a bulleted line keeps its break."""
    out = []
    for chunk in re.split(r"\n\s*\n", body.strip()):
        lines, current = [], []
        for line in chunk.splitlines():
            line = line.strip()
            if not line or FENCE.match(line):
                continue
            if current and BULLET.match(line):
                lines.append(" ".join(current))
                current = [line]
            else:
                current.append(line)
        if current:
            lines.append(" ".join(current))
        if lines:
            out.append(lines)
    return out


def wrap(text):
    """One paragraph at the plain-text width, never splitting a hyphenated or long word such as a
    filename."""
    return textwrap.fill(text, WIDTH, break_long_words=False,
                         break_on_hyphens=False)


def named(routine):
    """A routine's id as it reads inside a sentence: "the error monitor"."""
    words = " ".join(routine.replace("-", " ").replace("_", " ").split())
    return "the %s" % words.lower() if words else "a routine"


def title(routine):
    """A routine's id as a label: "Error monitor"."""
    words = named(routine)[4:] if named(routine).startswith("the ") else routine
    return words[:1].upper() + words[1:]


# A bracketed IP address after the thing it names. The dashboard already knows it, so on a
# phone it is noise and comes out.
BRACKETED_ADDRESS = re.compile(r"\s*\(\s*\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\s*\)")


def plain(text):
    """Prose with its code marks and bracketed addresses taken out."""
    return BRACKETED_ADDRESS.sub("", text.replace("`", ""))


def prose(body):
    """An agent's section as paragraphs, its hard wraps taken out."""
    return [" ".join(lines) for lines in paragraphs(body)]


def items(body):
    """An agent's list section as its items, numbers and bullets taken off, since the email adds
    its own."""
    return [BULLET.sub("", line) for lines in paragraphs(body) for line in lines]
