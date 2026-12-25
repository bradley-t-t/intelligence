"""Turns routine ids, reasons and an agent's sections into sentences."""
import re

NUMBERS = ("zero one two three four five six seven eight nine ten eleven "
           "twelve").split()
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


def named(routine):
    """A routine's id as it reads inside a sentence: "the error monitor"."""
    words = " ".join(routine.replace("-", " ").replace("_", " ").split())
    return "the %s" % words.lower() if words else "a routine"


# A bracketed IP address after the thing it names. The dashboard already knows it, so on a
# phone it is noise and comes out.
BRACKETED_ADDRESS = re.compile(r"\s*\(\s*\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\s*\)")


def plain(text):
    """Prose with its code marks and bracketed addresses taken out."""
    return BRACKETED_ADDRESS.sub("", text.replace("`", ""))
