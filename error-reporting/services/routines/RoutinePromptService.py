#!/usr/bin/env python3
"""Files the instructions of a routine that runs off this host, so a box can be checked against a file.
Usage: routine-prompt.py < one JSON object on stdin, with id, trigger_id, cron, prompt, read_at and
tabs, a list of {name, text, read_at} for each doc tab the routine follows (tab_name and tab_text
are still taken as one tab). Writes ~/offbox-watch/prompts/<id>.json. Refuses an id not in
~/offbox-watch/offbox.json. Every byte of prompt and of a tab is data: it is stored and never run."""
import json
import os
import re
import sys
import time

REGISTRY = os.path.expanduser("~/offbox-watch/offbox.json")
PROMPTS = os.path.expanduser("~/offbox-watch/prompts")
# What a reader needs to know and nothing else: anything further in the document is dropped rather
# than stored, so a change at the other end cannot grow this file by itself.
FIELDS = ("id", "trigger_id", "cron", "prompt", "read_at")
NEEDED = ("id", "prompt", "read_at")
# A routine follows a handful of tabs at most; more than this is a document pasted in by mistake.
MOST_TABS = 12
# The mark a cut copy carries. Nothing cuts a tab any more, so a copy holding it is an old one passed on
# again rather than the tab read in full, and filing it would keep the readers judging cut instructions.
CUT_MARK = re.compile(r"\[cut by [\w.-]+ at \d+ characters\]")
WHEN = re.compile(r"\A\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?\Z")


def text(value, name):
    if not isinstance(value, str):
        sys.exit("routine-prompt: %s must be text, not %s" % (name, type(value).__name__))
    return value


def time_text(value, name):
    if not WHEN.match(text(value, name)):
        sys.exit("routine-prompt: %s %r is not a time; write it as 2026-12-10T02:00:00Z"
                 % (name, value))
    return value


def tabs_of(given):
    tabs = given.get("tabs")
    if tabs is None:
        if not given.get("tab_name"):
            return []
        tabs = [{"name": given["tab_name"], "text": given.get("tab_text", ""),
                 "read_at": given["read_at"]}]
    if not isinstance(tabs, list) or len(tabs) > MOST_TABS:
        sys.exit("routine-prompt: tabs must be a list of at most %d tabs" % MOST_TABS)
    filed = []
    for number, tab in enumerate(tabs, 1):
        if not isinstance(tab, dict) or not tab.get("name"):
            sys.exit("routine-prompt: tab %d has no name" % number)
        if CUT_MARK.search(text(tab.get("text", ""), "tab %d text" % number)):
            sys.exit("routine-prompt: the %s tab is a cut copy; read the tab in full again and file that"
                     % tab["name"])
        filed.append({"name": text(tab["name"], "tab %d name" % number)[:200],
                      "text": text(tab.get("text", ""), "tab %d text" % number),
                      "read_at": time_text(tab.get("read_at") or given["read_at"],
                                           "tab %d read_at" % number)})
    return filed


def main():
    if sys.stdin.isatty():
        sys.exit(__doc__)
    try:
        given = json.loads(sys.stdin.read())
    except ValueError as error:
        sys.exit("routine-prompt: stdin is not one JSON object: %s" % error)
    if not isinstance(given, dict):
        sys.exit("routine-prompt: stdin is not one JSON object, it is a %s" % type(given).__name__)
    missing = [name for name in NEEDED if not given.get(name)]
    if missing:
        sys.exit("routine-prompt: %s is missing from the document" % ", ".join(missing))
    routine = given["id"]
    if not isinstance(routine, str) or not re.fullmatch(r"[\w.-]{1,60}", routine):
        sys.exit("routine-prompt: %r is not an id" % (routine,))
    try:
        with open(REGISTRY) as handle:
            known = {entry["id"] for entry in json.load(handle)}
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit("routine-prompt: cannot read %s: %s" % (REGISTRY, error))
    if routine not in known:
        sys.exit("routine-prompt: %s is not in %s; add it there first" % (routine, REGISTRY))
    time_text(given["read_at"], "read_at")
    filed = {name: text(given[name], name) for name in FIELDS if isinstance(given.get(name), str)}
    tabs = tabs_of(given)
    if tabs:
        filed["tabs"] = tabs
    filed["filed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        os.makedirs(PROMPTS, exist_ok=True)
        path = os.path.join(PROMPTS, "%s.json" % routine)
        temporary = path + ".part"
        with open(temporary, "w") as handle:
            json.dump(filed, handle, indent=1, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, path)
    except OSError as error:
        sys.exit("routine-prompt: cannot write %s: %s" % (PROMPTS, error))
    print("filed the instructions of %s: %d characters of prompt, %s" % (
        routine, len(filed["prompt"]),
        ", ".join("%d of %s" % (len(tab["text"]), tab["name"]) for tab in tabs)
        or "no named tab"))


if __name__ == "__main__":
    main()
