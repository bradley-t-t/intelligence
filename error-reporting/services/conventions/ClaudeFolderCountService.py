#!/usr/bin/env python3
"""Holds ~/.claude on the MacBook, the Mac mini, the Pi and the PC to the file conventions. Each hour, after the Claude sync,
it moves the hooks a rename left behind, counts every machine and keeps one `tooling` ticket while any has a break."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.expanduser("~/bin")]
import owner_config  # noqa: E402
from ClaudeProbeFolderService import stand_in, text_files  # noqa: E402
from ClaudeSyncRemoteService import Offline, remote  # noqa: E402
from ClaudeSyncStateService import config  # noqa: E402

RECORD = Path.home() / "routine-logs" / "claude-folder-conventions.json"
SYNC_LOCK = Path.home() / "routine-logs" / "claude-sync.lock"
CHECKOUTS = {"intelligence": Path.home() / "routine-install" / "intelligence", "sunday": Path.home() / "voice-src" / "Sunday"}
SOURCE = "mini"  # the sync copies its hooks and skills to the others, so a shared file is fixed there
LABEL, TAG = "tooling", "(conventions:claude-folder)"
UNSEEN_DAYS = 7  # a closed laptop is not a fault until it has gone uncounted this long
QUOTED = 80


def tickets(*args):
    done = subprocess.run(["tickets", "issue", *args, "-R", owner_config.get("github.tickets") or ""],
                          capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise RuntimeError("tickets %s: %s" % (args[0], (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout


def look(machine, dry):
    """One machine's hooks moved and its folder counted: (count or None, what was moved, what went wrong)."""
    try:
        done = {"moved": [], "ended": []} if dry else remote(machine["ssh"], "folder-follow")
        return remote(machine["ssh"], "folder-count"), done["moved"] + ["ended " + rel for rel in done["ended"]], None
    except Offline:
        return None, [], None
    except (RuntimeError, subprocess.SubprocessError, OSError, ValueError) as error:
        return None, [], str(error)


def merged(record, machines):
    """Every break as (path, rule, fix) -> the machines that hold it, from each machine's last count."""
    out = {}
    for side in machines:
        for found in record.get(side, {}).get("violations", []):
            out.setdefault((found["path"], found["rule"], found["fix"]), []).append(machines[side]["label"])
    return out


def old_names():
    """Each line of the code the Pi installs that still starts a renamed file by its old path, which fails on the day the
    stand-in there ends."""
    stands = {rel: found[1] for rel, found in ((rel, stand_in(path)) for rel, path in text_files()) if found}
    out = {}
    for repo, folder in CHECKOUTS.items() if stands else ():
        asked = [part for rel in stands for part in ("-e", ".claude/" + rel)]
        done = subprocess.run(["git", "-C", str(folder), "grep", "-nIF", *asked, "HEAD"], capture_output=True, text=True,
                              timeout=60)
        if done.returncode not in (0, 1):  # 1 is git's word for no match
            raise RuntimeError("%s could not be searched for old names: %s" % (repo, done.stderr.strip()[-200:]))
        for line in done.stdout.splitlines():
            _, path, number, text = line.split(":", 3)
            for rel in stands:
                if ".claude/" + rel in text:
                    out[("%s/%s:%s" % (repo, path, number), "old-name", "call it " + stands[rel])] = ["Pi"]
    return out


def body_for(breaks, machines):
    lines = ["%s: %s  ->  %s  [%s]" % (rule, path, fix, ", ".join(sorted(labels)))
             for (path, rule, fix), labels in sorted(breaks.items())]
    more = "\n... and %d more" % (len(lines) - QUOTED) if len(lines) > QUOTED else ""
    return ("The hourly count of `~/.claude` on all four computers found %d breaks of the file standard.\n\n"
            "Fix a file several computers hold on the %s only; the hourly Claude sync carries it to the rest. Fix a file one "
            "computer holds there. `/systems` and `/system` are fixed in Systemizer.\n\n"
            "Never rename a code file by hand: a session already open runs its hooks by the old path, and a hook whose file "
            "is gone refuses every call. On the Pi run `python3 ~/claude-sync/ClaudeFolderCountService.py rename "
            "<folder>/<old> <folder>/<New>`, which prints what would change, then again with `--apply`. It rewords what "
            "names the file in `~/.claude`, moves the hook and leaves a stand-in at the old path for 14 days. Read "
            "each line it prints as left. Change what a repository says by the old name only after the next sync has put the new file on every "
            "computer; each place is listed here as `old-name`. Renaming back undoes it.\n\n"
            "A file split for its length keeps its main file's name. Run each hook it touches with a real call on stdin "
            "before and after, and compare the exit code and output. A path that must stay goes in "
            "`~/.claude/skills/conventions/setup.json` under `keep`, with its proof under `keepWhy`, or in "
            "`~/.claude/config/conventions.json` when only one computer holds it.\n\n"
            "The next hourly count closes this once every computer is at 0.\n\n```\n%s%s\n```\n" % (
                len(breaks), machines[SOURCE]["label"], "\n".join(lines[:QUOTED]), more))


def settle_ticket(breaks, machines, mark, before):
    """Opens, updates or closes the one ticket. Says what it did."""
    listed = json.loads(tickets("list", "--state", "open", "--label", LABEL, "-L", "1000", "--json", "number,title"))
    standing = next((str(i["number"]) for i in listed if TAG in i["title"]), None)
    if breaks and not standing:
        return "filed " + tickets("create", "--label", LABEL, "--title",
                                  "The Claude folders break the file conventions " + TAG,
                                  "--body", body_for(breaks, machines)).strip()
    if breaks and mark != before:
        tickets("comment", standing, "--body", body_for(breaks, machines))
        return "updated #" + standing
    if not breaks and standing:
        tickets("close", standing, "--comment", "Every computer now counts 0 breaks in `~/.claude`, so this is closed.")
        return "closed #" + standing
    return "#%s is open and unchanged" % standing if standing else "none needed"


def count_all(dry):
    machines, now, trouble = config()["machines"], time.time(), []
    try:
        record = json.loads(RECORD.read_text())
    except (OSError, ValueError):
        record = {}
    with ThreadPoolExecutor(len(machines)) as pool:
        looks = {side: pool.submit(look, machine, dry) for side, machine in machines.items()}
        looks = {side: future.result() for side, future in looks.items()}
    for side, (counted, moved, wrong) in looks.items():
        label, held = machines[side]["label"], record.setdefault(side, {"first": now})
        if counted:
            held.update(at=now, files=counted["files"], violations=counted["violations"])
            print("%s: %d breaks in %d files" % (label, len(counted["violations"]), counted["files"]))
        elif not wrong:
            print("%s: off or asleep" % label)
        for line in moved:
            print("  moved %s" % line)
        if wrong:
            trouble.append("the %s could not be counted: %s" % (label, wrong))
        elif now - held.get("at", held.get("first", now)) > UNSEEN_DAYS * 86400:
            trouble.append("the %s has not been counted for %d days" % (label, UNSEEN_DAYS))
    breaks = merged(record, machines)
    try:
        breaks.update(old_names())
    except (RuntimeError, subprocess.SubprocessError, OSError) as error:
        trouble.append(str(error))
    # A machine never counted may hold a break nobody has seen, so nothing is closed on its account.
    seen = all("at" in record.get(side, {}) for side in machines)
    mark = hashlib.sha256(json.dumps(sorted([*key, *labels] for key, labels in breaks.items())).encode()).hexdigest()
    if not dry and (breaks or seen):
        try:
            print("ticket: %s" % settle_ticket(breaks, machines, mark, record.get("mark")))
            record["mark"] = mark
        except (RuntimeError, subprocess.SubprocessError, OSError, ValueError) as error:
            trouble.append("the ticket could not be written: %s" % error)
    if not dry:
        fresh = RECORD.with_name(RECORD.name + ".tmp")
        fresh.write_text(json.dumps(record, indent=1) + "\n")
        os.replace(fresh, RECORD)
    if trouble:
        print("ROUTINE-STATUS: attention %s" % "; ".join(trouble)[:800])
    else:
        print("ROUTINE-STATUS: ok %d breaks across the Claude folders%s" % (len(breaks), ", on one ticket" if breaks else ""))
    return 0


def rename(names, apply):
    """Renames on the Mac mini. The sync takes the files to the other machines, and the next count moves their hooks."""
    if len(names) < 2 or len(names) % 2 or not all(re.match(r"^[\w./-]+$", name) for name in names):
        print("give pairs of paths under ~/.claude, old then new")
        return 64
    pairs = [names[i:i + 2] for i in range(0, len(names), 2)]
    done = remote(config()["machines"][SOURCE]["ssh"], "folder-rename", payload={"pairs": pairs, "dry": not apply})
    for key in ("refused", "changed", "left"):
        for line in done[key]:
            print("%s: %s" % (key, line))
    print("nothing was renamed" if done["refused"] else "renamed" if apply else "a dry run; add --apply to rename")
    return 1 if done["refused"] else 0


def main(argv):
    if argv[:1] != ["rename"]:
        return count_all("--dry" in argv)
    if "--apply" not in argv:
        return rename(argv[1:], False)
    # The sync reads and writes the same files, so a rename waits for it and holds it off.
    import fcntl
    with open(SYNC_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return rename([a for a in argv[1:] if a != "--apply"], True)


# Usage: ClaudeFolderCountService.py [--dry] | rename <old> <new> [...] [--apply]
if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
