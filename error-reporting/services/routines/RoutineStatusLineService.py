#!/usr/bin/env python3
"""Fail a pull request that leaves a scheduled routine unable to say what a clean run did.

routine-run.py grades an exit-0 run with no `ROUTINE-STATUS: ok <what it did>` line as ok but marks
it, routine-deliver.py refuses to close a ticket on a run that proved nothing, and the watchdog
reports the routine once its first clean run has gone by. So a routine that never prints the line
keeps every ticket it ever opens open for good, and the machine finds that out only after the
routine has shipped and run: three times now (#2370, #2466, #3392), each caught a day late and each
costing a ticket and a repair turn. This is the door the three went through.

For every routine the tracked crontab starts through routine-run.py it collects the tracked files
that run reaches - the paths on the cron line, the files installed under the routine's own folder,
and the tracked paths those name in turn - and asks whether any of them mentions ROUTINE-STATUS at
all. The word, not the whole line: UsageCountService.py builds "ok" into the line with a format
string, and a check that wanted the finished line would call that routine broken.

A routine none of whose files the manifest tracks is named as unseen and passes: its scripts are
installed from somewhere else, nothing here can read them, and the watchdog still catches those
after a run. Exits 0 when every tracked routine can report, 1 naming those that cannot, 2 when it
could not read the crontab or the manifest."""

import os
import re
import sys

MANIFEST = "error-reporting/constants/routines/installed.tsv"
CRONTAB = "error-reporting/constants/devices/crontab.pi"
# The wrapper is on every cron line and holds the word itself, so it would pass every routine.
WRAPPER = "/home/sunday/bin/routine-run.py"
HOME = "/home/sunday"
PATHS = re.compile(r"(?:/home/sunday|\$HOME|\$\{HOME\})(/[\w./-]+)")
STARTS = re.compile(r"routine-run\.py\s+([\w.-]+)\s+--")
SAYS = re.compile(r"ROUTINE-STATUS", re.I)
# A run script names a helper that names a prompt: three hops reach the prompt and stop.
HOPS = 3


def manifest(root):
    """Pi path -> repository path, for every pair routine-install.sh installs."""
    pairs = {}
    with open(os.path.join(root, MANIFEST), encoding="utf-8") as handle:
        for raw in handle:
            raw = raw.rstrip("\n")
            if not raw or raw.startswith("#") or "\t" not in raw:
                continue
            fields = raw.split("\t")
            if len(fields) >= 2 and fields[0] and fields[1]:
                pairs[fields[1]] = fields[0]
    return pairs


def scheduled(root):
    """(id, the crontab line) for every routine cron starts through routine-run.py, each id once."""
    rows, seen = [], set()
    with open(os.path.join(root, CRONTAB), encoding="utf-8") as handle:
        for raw in handle:
            raw = raw.strip()
            if not raw or raw.startswith("#"):
                continue
            found = STARTS.search(raw)
            if found and found.group(1) not in seen:
                seen.add(found.group(1))
                rows.append((found.group(1), raw))
    return rows


def named(text):
    """Every path on the Pi a piece of text names, written either way round."""
    return {HOME + found.group(1) for found in PATHS.finditer(text)}


def reached(root, pairs, id, line):
    """The tracked files a run of `id` reaches, walked out from its cron line and its own folder."""
    found, seen = {}, set()
    queue = named(line) | {target for target in pairs if target.startswith("%s/%s/" % (HOME, id))}
    for _ in range(HOPS):
        step, queue = queue - seen - {WRAPPER}, set()
        for target in sorted(step):
            seen.add(target)
            source = pairs.get(target)
            if not source:
                continue
            try:
                with open(os.path.join(root, source), encoding="utf-8", errors="ignore") as handle:
                    body = handle.read()
            except OSError:
                continue
            found[source] = body
            queue |= named(body)
        if not queue:
            break
    return found


def main(argv):
    root = argv[0] if argv else "."
    try:
        pairs = manifest(root)
        rows = scheduled(root)
    except OSError as err:
        sys.stderr.write("routine status line: %s\n" % err)
        return 2
    if not rows:
        sys.stderr.write("routine status line: no routine in %s runs through routine-run.py\n" % CRONTAB)
        return 2
    mute, unseen = [], []
    for id, line in rows:
        files = reached(root, pairs, id, line)
        if not files:
            unseen.append(id)
        elif not any(SAYS.search(body) for body in files.values()):
            mute.append((id, sorted(files)))
    for id in unseen:
        print("unseen    %s installs nothing this repository tracks, so the watchdog grades it alone" % id)
    for id, files in mute:
        print("no status %s prints no ROUTINE-STATUS line, so no clean run of it can close a ticket: %s"
              % (id, ", ".join(files)))
    print("%d routine(s) checked, %d unseen, %d without a status line" % (len(rows), len(unseen), len(mute)))
    if mute:
        print("Give each a `ROUTINE-STATUS: ok <what it did>` line on every path that exits 0.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
