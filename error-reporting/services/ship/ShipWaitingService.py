#!/usr/bin/env python3
"""Ship Watch's check on open pull requests: one a person opened that is still open a day later is finished
work nobody landed, often gone stale against main. Each gets one `tooling` issue, so the error monitor lands it
or closes it as superseded before Job Watch's three-day look would raise it; the issue closes itself once the pull
request is no longer open."""
import datetime
import os
import subprocess
import sys
import time

import owner_config

# Repositories under the owner's organisations that belong to someone else, by the one personal repos list in the
# conventions skill, which Repo Upkeep reads too. The old name is read where the hourly sync has not brought the new one.
sys.path.insert(0, os.path.join(os.path.expanduser("~"), ".claude", "skills", "conventions"))
try:
    from PersonalReposService import not_his  # noqa: E402
except ModuleNotFoundError:
    from personal_repos import not_his  # noqa: E402

# Job Watch's `ship` look raises a pull request open three days, and the error monitor works these once a night. A day
# leaves it one night to land the work and a second one when the first was full.
DAYS = 1
EVERY = 3600
KEY = "waiting-pull-requests"
PREFIX = "ship: pull request "
TITLE = PREFIX + "%s has waited unlanded since %s"


def age(iso):
    when = datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    return time.time() - when.timestamp()


def open_prs(gh_json):
    words = [w for owner in owner_config.get("github.owners") or [] for w in ("--owner", owner)]
    found = gh_json("search", "prs", "--state", "open", "--limit", "100",
                    "--json", "repository,number,createdAt,author,title,url", *words) or []
    return [p for p in found if "[bot]" not in p["author"]["login"] and age(p["createdAt"]) > DAYS * 86400
            and not not_his(p["repository"]["nameWithOwner"])]


def waiting_prs(run, gh_json, dry, state):
    """Keeps one issue per waiting pull request. Returns the waiting ones, or None on a tick it skipped."""
    if state.get(KEY, {}).get("at", 0) > time.time() - EVERY:
        return None
    tickets = owner_config.get("github.tickets")
    waiting = open_prs(gh_json)
    titles = {TITLE % ("%s#%d" % (p["repository"]["nameWithOwner"], p["number"]), p["createdAt"][:10]): p
              for p in waiting}
    held = gh_json("issue", "list", "--repo", tickets, "--state", "open", "-L", "100", "--search",
                   '"ship: pull request" in:title', "--json", "number,title") or []
    held = [i for i in held if i["title"].startswith(PREFIX)]
    for issue in held:
        if issue["title"] not in titles and not dry:
            run("tickets", "issue", "close", str(issue["number"]), "--repo", tickets, "--comment",
                "The pull request is no longer open, so nothing waits on it.")
    have = {i["title"] for i in held}
    for title, p in titles.items():
        if title in have:
            continue
        body = ("%s, \"%s\", was opened on %s and is still open more than %d day later: finished work that has not "
                "reached main.\n\n- Pull request: %s\n\nRead why it stalled (a conflict with main, a red check). Bring it "
                "up to date with main and land it through SHIP.md, or close it with the reason when main already holds "
                "its work or has replaced it. When the check refuses its own commits, put the same work on a new branch as one "
                "clean commit and close this one. Never force it and never merge past a check.\n"
                % (title[len(PREFIX):].split(" ")[0], p["title"], p["createdAt"][:10], DAYS, p["url"]))
        if dry:
            print("would open in %s: %s" % (tickets, title))
            continue
        run("tickets", "issue", "create", "--repo", tickets, "--label", "tooling", "--title", title, "--body", body)
    if not dry:
        state[KEY] = {"at": time.time()}
    return waiting


def summary(waiting):
    if waiting is None:
        return ""
    return ", %d pull request%s waiting over %d day" % (len(waiting), "" if len(waiting) == 1 else "s", DAYS)


def tick(run, gh_json, dry, state, save_state, spent, did, failed):
    """Ship Watch's one call: adds this check to the tick's words and failures. Skipped when the rate limit is spent."""
    try:
        waiting = None if spent else waiting_prs(run, gh_json, dry, state)
    except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print("waiting pull requests: %s" % error, file=sys.stderr)
        return did, failed + 1
    if waiting is not None and not dry:
        save_state(state)
    return did + summary(waiting), failed
