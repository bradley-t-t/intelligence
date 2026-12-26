#!/usr/bin/env python3
"""Recounts every repo under the file conventions each week, whole, not only what a landing adds. Keeps
one `tooling` ticket per repo with breaks and closes it once the repo counts 0 again."""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.expanduser("~/bin"),
                os.path.expanduser("~/.claude/skills/conventions")]
import owner_config  # noqa: E402
from PersonalReposService import not_his  # noqa: E402

HOME = Path(os.environ.get("CONVENTIONS_RECOUNT_HOME", Path.home() / "file-conventions"))
CLONES = HOME / "repos"
# Repos with no copy on GitHub live here as <name>.git and are named under the first owner.
BARE = Path.home() / "repos"
RECORD = Path.home() / "routine-logs" / "conventions-recount.json"
# Local Repositories names each retired repository here, one per line.
GONE = BARE / "gone.txt"
CHECKER = Path.home() / ".claude" / "skills" / "conventions" / "CheckerRunService.mjs"
OWNERS = ["bradley-t-t", "TaylorURL"]
SETTINGS = ".conventions/conventions.json"  # where a repo keeps its settings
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
        found += [r["nameWithOwner"] for r in listed if not r["isFork"] and not not_his(r["nameWithOwner"])]
    return sorted(found)


def bare_path(repo):
    return BARE / (repo.split("/")[-1] + ".git")


def bare_repos(listed):
    """The repos in BARE that GitHub does not list, with every one the last run knew, so a repo that
    goes missing is still tried and comes back unread. Taking its name out of `bare` in RECORD retires it."""
    try:
        known = list(json.loads(RECORD.read_text()).get("bare", []))
    except FileNotFoundError:
        known = []
    except (OSError, ValueError, TypeError, AttributeError):
        os.replace(RECORD, RECORD.with_name("%s.unreadable-%s" % (RECORD.name, datetime.date.today())))
        known = []
    found = {"%s/%s" % (OWNERS[0], p.name.removesuffix(".git")) for p in BARE.glob("*.git") if p.is_dir()}
    if not found and not known:
        raise Unreadable("no bare repo was found in %s" % BARE)
    return sorted(repo for repo in (found | set(known)) - set(listed) if not retired(repo))


def retired(repo):
    """A repo Local Repositories retired is named in GONE, as owner/name or as its folder name, and is deleted on purpose."""
    try:
        text = GONE.read_text()
    except FileNotFoundError:
        return False
    gone = {line.split("#")[0].strip().lower() for line in text.splitlines()} - {""}
    return repo.lower() in gone or repo.split("/")[-1].lower() in gone


def set_aside():
    """Records no run could read. Each may name a bare repo that is missing, so it is raised until it is gone."""
    return sorted(RECORD.parent.glob(RECORD.name + ".unreadable-*"))


def under_standard(repo, bare):
    """A repo is under the standard once a conventions run has written its settings."""
    if bare:
        if not bare_path(repo).is_dir():
            raise Unreadable("%s is missing; if the owner had it deleted, take it out of bare in %s" % (bare_path(repo), RECORD))
        return bool(run(["git", "--git-dir", str(bare_path(repo)), "ls-tree", "--name-only", "HEAD", SETTINGS]).strip())
    done = subprocess.run(["gh", "api", "repos/%s/contents/%s" % (repo, SETTINGS), "--jq", ".size"],
                          capture_output=True, text=True, timeout=120)
    if done.returncode == 0:
        return True
    if "Not Found" not in done.stderr and "404" not in done.stderr:
        raise Unreadable("gh api %s: %s" % (repo, done.stderr.strip()[-200:]))
    return False


def fetch(repo, bare):
    """A shallow copy of the repo's default branch at its newest commit. LFS files stay pointers:
    the checker reads names and text, and a smudge over quota fails the whole checkout."""
    where = CLONES / repo.replace("/", "__")
    source = "file://%s" % bare_path(repo) if bare else "https://github.com/%s" % repo
    env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    if not (where / ".git").is_dir():
        shutil.rmtree(where, ignore_errors=True)
        where.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", "-q", "--depth", "1", source, str(where)], env=env, timeout=1800)
        return where
    if bare:  # the copy may date from when the repo was on GitHub
        run(["git", "remote", "set-url", "origin", source], cwd=where)
    run(["git", "fetch", "-q", "--depth", "1", "origin", "HEAD"], cwd=where, env=env, timeout=1800)
    run(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=where, env=env)
    run(["git", "clean", "-qfdx"], cwd=where, env=env)
    return where


def kept_paths(where):
    """Each kept path must carry its proof under keepWhy; whether it holds is a reader's call. A kept
    path missing from the copy is not a break: build outputs are kept by name, made only where built."""
    config = json.loads((where / SETTINGS).read_text())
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
        lines.append("no source folder was checked; list every folder of product code under src in %s" % SETTINGS)
    return lines + kept_paths(where), out


def open_tickets(tickets):
    listed = json.loads(run(["tickets", "issue", "list", "-R", tickets, "--state", "open", "--label", LABEL,
                             "-L", "1000", "--json", "number,title,body"]))
    tagged = (re.search(r"\(conventions:([^)]+)\)", i["title"]) for i in listed)
    return {m.group(1): i for m, i in zip(tagged, listed) if m}


def landing_for(repo, bare):
    if not bare:
        return ("Bring it back to 0 with a conventions run on that repo (`/conventions %s`), or fix the few "
                "lines below by hand on a branch landed with `/ship`." % repo.split("/")[-1])
    return ("This repo is not on GitHub: its origin is `%s` on the Pi. There is no pull request, `check` or "
            "`push` run to wait for, so SHIP.md does not apply. Run `git clone %s` into a folder of your own, "
            "fix the lines below there, commit on `main`, and once the recount command below prints "
            "`violations: 0` run `git push origin HEAD:main`, never forced. If the push is refused, rebase on "
            "`origin/main` and recount first. Run no git command that writes inside the bare repo itself. The "
            "proof is that count on a fresh clone; put the commit's id where a pull request link would go."
            % (bare_path(repo), bare_path(repo)))


def body_for(repo, lines, out, bare):
    quoted = "\n".join(out.strip().splitlines()[-QUOTED:])
    return ("The weekly conventions recount on the Pi counted %d breaks of the file standard in `%s`, "
            "counted over the whole repo on its default branch, not only what one landing added.\n\n"
            "%s The recount reads it again next week "
            "and closes this ticket once it counts 0.\n\n"
            "Recount it now with `node ~/.claude/skills/conventions/CheckerRunService.mjs <checkout>`.\n\n"
            "```\n%s\n```\n" % (len(lines), repo, landing_for(repo, bare), quoted or "\n".join(lines[:QUOTED])))


def main():
    today = datetime.date.today().isoformat()
    unread, record, filed, closed, held = [], {}, [], [], []
    if not CHECKER.is_file():
        print("conventions recount: the checker %s is missing on this machine" % CHECKER)
        print("ROUTINE-STATUS: attention the conventions checker is missing, so no repo was counted")
        return 0
    try:
        tickets = owner_config.get("github.tickets")
        if not tickets:
            raise Unreadable("github.tickets is not set in the profile")
        listed = repos()
        standing = open_tickets(tickets)
    except (Unreadable, subprocess.TimeoutExpired, ValueError) as error:
        print("conventions recount: %s" % error)
        print("ROUTINE-STATUS: attention the conventions recount could not list the repos or tickets: %s" % error)
        return 0
    try:
        bare = bare_repos(listed)
    except (Unreadable, OSError, ValueError) as error:
        bare = []
        unread.append("bare repos: %s" % error)
    aside = set_aside()
    unread += ["bare repos: the last list could not be read and is kept at %s; add each repo it names that has "
               "no folder in %s to bare in %s, then delete it" % (path, BARE, RECORD) for path in aside]
    outside = []
    for repo in sorted(listed + bare):
        try:
            if not under_standard(repo, repo in bare):
                outside.append(repo)
                continue
            lines, out = count(fetch(repo, repo in bare))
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
                filed.append(run(["tickets", "issue", "create", "-R", tickets, "--label", LABEL, "--title", title,
                                  "--body", body_for(repo, lines, out, repo in bare)]).strip())
            except (Unreadable, subprocess.TimeoutExpired) as error:
                unread.append("ticket for %s: %s" % (repo, error))
        elif lines and ticket:
            held.append("#%d" % ticket["number"])
            if not DRY:
                subprocess.run(["tickets", "issue", "comment", str(ticket["number"]), "-R", tickets, "--body",
                                "The recount on %s still counts %d breaks in `%s`." % (today, len(lines), repo)],
                               capture_output=True, text=True, timeout=120)
        elif ticket and not DRY:
            try:
                run(["tickets", "issue", "close", str(ticket["number"]), "-R", tickets, "--comment",
                     "The recount on %s counts 0 breaks in `%s`, so this is closed." % (today, repo)])
                closed.append("#%d" % ticket["number"])
            except (Unreadable, subprocess.TimeoutExpired) as error:
                unread.append("closing #%d: %s" % (ticket["number"], error))
    # A copy of a repo that is gone or left the standard is space nothing reads. While a list is set aside,
    # a copy may be all that is left of a missing bare repo, so none is removed.
    keepers = {r.replace("/", "__") for r in record} | {u.split(":")[0].replace("/", "__") for u in unread}
    for stale in CLONES.glob("*") if CLONES.is_dir() and not aside else []:
        if stale.name not in keepers:
            shutil.rmtree(stale, ignore_errors=True)
            print("removed the copy of %s" % stale.name)
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    fresh = RECORD.with_name(RECORD.name + ".tmp")
    fresh.write_text(json.dumps({"date": today, "counts": record, "bare": bare, "outside": outside,
                                 "unread": unread}, indent=1) + "\n")
    os.replace(fresh, RECORD)
    breaking = sorted(r for r, n in record.items() if n)
    private = sum(repo in bare for repo in record)
    print("conventions recount: %d repos counted (%d on GitHub, %d bare), %d with breaks, %d outside the standard (%s)" % (
        len(record), len(record) - private, private, len(breaking), len(outside), ", ".join(outside) or "none"))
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


# Usage: conventions-recount.py [--dry]. Prints one ROUTINE-STATUS line; exits 0.
if __name__ == "__main__":
    sys.exit(main())
