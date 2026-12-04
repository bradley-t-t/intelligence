#!/usr/bin/env python3
"""Recounts every repo under the file conventions each week, whole, not only what a landing adds.
Keeps one `tooling` ticket per repo with breaks and closes it once the repo counts 0 again.
Usage: conventions-recount.py [--dry]. Prints one ROUTINE-STATUS line; exits 0."""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.expanduser("~/bin")]
import mtoa_config  # noqa: E402

HOME = Path(os.environ.get("CONVENTIONS_RECOUNT_HOME", Path.home() / "conventions-recount"))
CLONES = HOME / "repos"
RECORD = Path.home() / "routine-logs" / "conventions-recount.json"
CHECKER = Path.home() / ".claude" / "skills" / "conventions" / "check.mjs"
OWNERS = ["bradley-t-t", "TaylorURL"]
LABEL = "tooling"
TAG = "(conventions:%s)"
# Lines of the checker's output quoted on a ticket; the rest is one command away.
QUOTED = 40
DRY = "--dry" in sys.argv[1:]


class Unreadable(Exception):
    pass


def run(cmd, cwd=None, timeout=600, env=None):
    done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    if done.returncode:
        raise Unreadable("%s: %s" % (" ".join(cmd[:3]), (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout


def repos():
    found = []
    for owner in OWNERS:
        listed = json.loads(run(["gh", "repo", "list", owner, "--limit", "500", "--no-archived",
                                 "--json", "nameWithOwner,isFork"]))
        found += [r["nameWithOwner"] for r in listed if not r["isFork"]]
    return sorted(found)


def under_standard(repo):
    """A repo is under the standard once a conventions run has written its .conventions.json."""
    done = subprocess.run(["gh", "api", "repos/%s/contents/.conventions.json" % repo, "--jq", ".size"],
                          capture_output=True, text=True, timeout=120)
    if done.returncode == 0:
        return True
    if "Not Found" in done.stderr or "404" in done.stderr:
        return False
    raise Unreadable("gh api %s: %s" % (repo, done.stderr.strip()[-200:]))


def fetch(repo):
    """A shallow copy of the repo's default branch at its newest commit. LFS files stay pointers:
    the checker reads names and text, and a smudge over quota fails the whole checkout."""
    where = CLONES / repo.replace("/", "__")
    env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    if not (where / ".git").is_dir():
        shutil.rmtree(where, ignore_errors=True)
        where.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", "-q", "--depth", "1", "https://github.com/%s" % repo, str(where)], env=env, timeout=1800)
        return where
    run(["git", "fetch", "-q", "--depth", "1", "origin", "HEAD"], cwd=where, env=env, timeout=1800)
    run(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=where, env=env)
    run(["git", "clean", "-qfdx"], cwd=where, env=env)
    return where


def kept_paths(where):
    """Each path the repo lets stay must carry its proof under keepWhy. Whether the proof still
    holds is a reader's call. A kept path missing from the copy is not a break: build outputs such
    as a compiled helper are kept by name and exist only where they are built."""
    config = json.loads((where / ".conventions.json").read_text())
    trim = lambda p: p.strip().removeprefix("./").rstrip("/")
    proofs = {trim(k): str(v).strip() for k, v in (config.get("keepWhy") or {}).items()}
    return ["kept path %s  ->  has no proof under keepWhy; write it or move the path" % path
            for path in map(trim, config.get("keep") or []) if not proofs.get(path)]


def count(where):
    done = subprocess.run(["node", str(CHECKER), str(where)], capture_output=True, text=True, timeout=1800)
    if done.returncode not in (0, 1, 2):
        raise Unreadable("checker crashed: %s" % (done.stderr or done.stdout).strip()[-300:])
    out = done.stdout.replace(str(where) + "/", "")
    lines = [l.strip() for l in out.splitlines() if "  ->  " in l]
    if done.returncode == 2:
        lines.append("no source folder was checked; list every folder of product code under src in .conventions.json")
    return lines + kept_paths(where), out


def open_tickets(tickets):
    listed = json.loads(run(["gh", "issue", "list", "-R", tickets, "--state", "open", "--label", LABEL,
                             "-L", "1000", "--json", "number,title,body"]))
    tagged = (re.search(r"\(conventions:([^)]+)\)", i["title"]) for i in listed)
    return {m.group(1): i for m, i in zip(tagged, listed) if m}


def body_for(repo, lines, out):
    quoted = "\n".join(out.strip().splitlines()[-QUOTED:])
    return ("The weekly conventions recount on the Pi counted %d breaks of the file standard in `%s`, "
            "counted over the whole repo on its default branch, not only what one landing added.\n\n"
            "Bring it back to 0 with a conventions run on that repo (`/conventions %s`), or fix the few "
            "lines below by hand on a branch landed with `/ship`. The recount reads it again next week "
            "and closes this ticket once it counts 0.\n\n"
            "Recount it now with `node ~/.claude/skills/conventions/check.mjs <checkout>`.\n\n"
            "```\n%s\n```\n" % (len(lines), repo, repo.split("/")[-1], quoted or "\n".join(lines[:QUOTED])))


def main():
    today = datetime.date.today().isoformat()
    unread, record, filed, closed, held = [], {}, [], [], []
    if not CHECKER.is_file():
        print("conventions recount: the checker %s is missing on this machine" % CHECKER)
        print("ROUTINE-STATUS: attention the conventions checker is missing, so no repo was counted")
        return 0
    try:
        tickets = mtoa_config.get("github.tickets")
        if not tickets:
            raise Unreadable("github.tickets is not set in the profile")
        names = repos()
        standing = open_tickets(tickets)
    except (Unreadable, subprocess.TimeoutExpired, ValueError) as error:
        print("conventions recount: %s" % error)
        print("ROUTINE-STATUS: attention the conventions recount could not list the repos or tickets: %s" % error)
        return 0
    outside = []
    for repo in names:
        try:
            if not under_standard(repo):
                outside.append(repo)
                continue
            lines, out = count(fetch(repo))
        except (Unreadable, subprocess.TimeoutExpired, OSError, ValueError) as error:
            unread.append("%s: %s" % (repo, error))
            continue
        record[repo] = len(lines)
        ticket = standing.get(repo)
        print("%s: %d" % (repo, len(lines)))
        if lines and not ticket:
            title = "%s breaks the file conventions %s" % (repo, TAG % repo)
            if DRY:
                print("  would file: %s" % title)
                continue
            try:
                filed.append(run(["gh", "issue", "create", "-R", tickets, "--label", LABEL, "--title", title,
                                  "--body", body_for(repo, lines, out)]).strip())
            except (Unreadable, subprocess.TimeoutExpired) as error:
                unread.append("ticket for %s: %s" % (repo, error))
        elif lines and ticket:
            held.append("#%d" % ticket["number"])
            if not DRY:
                subprocess.run(["gh", "issue", "comment", str(ticket["number"]), "-R", tickets, "--body",
                                "The recount on %s still counts %d breaks in `%s`." % (today, len(lines), repo)],
                               capture_output=True, text=True, timeout=120)
        elif ticket and not DRY:
            try:
                run(["gh", "issue", "close", str(ticket["number"]), "-R", tickets, "--comment",
                     "The recount on %s counts 0 breaks in `%s`, so this is closed." % (today, repo)])
                closed.append("#%d" % ticket["number"])
            except (Unreadable, subprocess.TimeoutExpired) as error:
                unread.append("closing #%d: %s" % (ticket["number"], error))
    # A copy of a repo that is gone or left the standard is space nothing reads.
    keepers = {r.replace("/", "__") for r in record} | {u.split(":")[0].replace("/", "__") for u in unread}
    for stale in CLONES.glob("*") if CLONES.is_dir() else []:
        if stale.name not in keepers:
            shutil.rmtree(stale, ignore_errors=True)
            print("removed the copy of %s" % stale.name)
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps({"date": today, "counts": record, "outside": outside,
                                  "unread": unread}, indent=1) + "\n")
    breaking = sorted(r for r, n in record.items() if n)
    print("conventions recount: %d repos counted, %d with breaks, %d outside the standard (%s)" % (
        len(record), len(breaking), len(outside), ", ".join(outside) or "none"))
    print("  tickets filed: %s; still open: %s; closed: %s" % (
        ", ".join(filed) or "none", ", ".join(held) or "none", ", ".join(closed) or "none"))
    if unread:
        for line in unread:
            print("  unread: %s" % line)
        print("ROUTINE-STATUS: attention the conventions recount could not count or file for %d repos: %s" % (
            len(unread), "; ".join(unread)[:600]))
    else:
        print("ROUTINE-STATUS: ok %d repos counted, %d with breaks, each on its own ticket" % (
            len(record), len(breaking)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
