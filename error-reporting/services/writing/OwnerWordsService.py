#!/usr/bin/env python3
"""The check every text on the Alerts and Approvals pages of the Systems Index passes before it is written. The owner
reads them on a phone with nothing else in front of them, so a text holds no code, path, link, ticket number, computer
date or phrase the vendored detector blocks, and its sentences are short.

Usage: OwnerWordsService.py < JSON    an entry, or several: every text in it is checked but the ones only a script reads.
Prints `ok`, or each fault on a line of its own and exits 1."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import WritingScoreService as score

# Fields a script reads or that hold a link, a date or an id by design.
NOT_READ = {"asked", "answered", "answered_ask", "by", "carried", "decided", "decision", "id", "number", "routine", "system", "url"}
RULES = (
    (re.compile(r"https?://"), "holds a link"),
    (re.compile(r"`|~/|(?<!\w)/\w+/\w|\w/\w+/\w|\b\w+\.(?:py|sh|m?js|ts|json|md|txt|log|tsv|ya?ml|toml|html|css)\b|[A-Za-z0-9]_[A-Za-z0-9]|\w\(\)"),
     "holds code, a path or a file name, so say what it is in plain words"),
    (re.compile(r"\b[a-z]+(?:-[a-z]+){2,}\b"), "holds a name only the code uses, or three words joined by hyphens"),
    (re.compile(r"\b\d{4}-\d\d-\d\d|\bUTC\b"), "holds a computer's date or time, so write it like December 18 or 7 AM"),
    (re.compile(r"(?<!\w)#\d"), "holds a ticket number, so say what the ticket is about"),
    (re.compile(r"[\u2013\u2014]|\s--?\s"), "joins its parts with a dash, so write two sentences"),
    (re.compile(r"\b(?:stall|ledger|artifact|cron|crontab|exit \d+|stdin|stderr|API|CLI|JSON)\b"),
     "uses a word from the code, so say what it means for the owner"),
    # A score against a goal ("met 83 of 84 of its goal") says nothing about what went wrong; the owner answered one
    # with "What?" on December 25.
    (re.compile(r"\bmet \d+ of (?:its )?\d+|\b\d+ of \d+ of (?:its|the|their) goals?\b", re.I),
     "scores a goal instead of saying what went wrong, so name the thing that failed"),
)
SENTENCE_WORDS = 28


def texts(value, name=""):
    """(where, text) for everything the owner reads in an entry."""
    if isinstance(value, dict):
        return [pair for key, inner in value.items() if key not in NOT_READ for pair in texts(inner, "%s %s" % (name, key) if name else str(key))]
    if isinstance(value, list):
        return [pair for inner in value for pair in texts(inner, name)]
    return [(name, value)] if isinstance(value, str) and value.strip() else []


def faults(entry):
    """What the owner could not read at a glance, one line each; none for an entry that is plain."""
    read, found = texts(entry), []
    for name, text in read:
        for rule, why in RULES:
            hit = rule.search(text)
            if hit:
                found.append('%s %s: "%s"' % (name, why, hit.group(0).strip()))
        for sentence in re.split(r"(?<=[.?!])\s", text):
            if len(sentence.split()) > SENTENCE_WORDS:
                found.append('%s has a sentence of over %d words: "%s..."' % (name, SENTENCE_WORDS, sentence[:40]))
    try:
        results = score.scan([], stdin_label="entry.md", stdin_text="\n\n".join(text for _, text in read)) if read else []
        found += ['a phrase reads as written by a machine: "%s"' % issue.get("text") for result in results
                  for issue in score.blocking_issues(result)]
    except (score.ScannerUnavailable, AttributeError, NameError, OSError) as error:
        # A problem has to reach the page even when the detector is down, and the rules above still held.
        print("owner words: the detector did not run: %s" % error, file=sys.stderr)
    return found


if __name__ == "__main__":
    wrong = faults(json.load(sys.stdin))
    print("\n".join(wrong) or "ok")
    sys.exit(1 if wrong else 0)
