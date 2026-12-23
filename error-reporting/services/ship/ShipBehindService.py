#!/usr/bin/env python3
"""Ship Watch's check on a repo built and served from another repository (`github.elsewhere` in the profile):
main must reach that build repository, or a merge never reaches visitors while its site still answers. A pair
that lacks main an hour after the merge gets one `tooling` issue, closed by the tick that finds it in step."""
import datetime
import json
import sys
import time

import owner_config

# Step 9 of SHIP.md pushes main across minutes after the merge, so an hour without it means it never happened.
GRACE = 3600
TITLE = "ship: build repository %s lacks main of %s, so merged work is not live"


def compare(run, repo, base, head):
    """GitHub's compare of two commits inside one repo, or None when that repo does not hold `base`."""
    done = run("gh", "api", "repos/%s/compare/%s...%s" % (repo, base, head), check=False, tries=3)
    if done.returncode:
        if any(mark in done.stderr for mark in ("Not Found", "HTTP 404", "HTTP 422")):
            return None
        raise RuntimeError("compare in %s: %s" % (repo, done.stderr.strip()[-200:]))
    return json.loads(done.stdout)


def age(commit):
    when = datetime.datetime.strptime(commit["commit"]["committer"]["date"], "%Y-%m-%dT%H:%M:%SZ")
    return time.time() - when.replace(tzinfo=datetime.timezone.utc).timestamp()


def ticket(run, gh_json, dry, source, build, src, lacking, extra):
    """Opens one issue a pair while the build lacks main, and closes its own once the build holds main again."""
    tickets = owner_config.get("github.tickets")
    title = TITLE % (build, source)
    found = gh_json("issue", "list", "--repo", tickets, "--state", "open", "-L", "50", "--search",
                    '"build repository" "%s" in:title' % source.split("/")[1], "--json", "number,title") or []
    if lacking is None:
        for issue in found:
            if issue["title"] == title and not dry:
                run("tickets", "issue", "close", str(issue["number"]), "--repo", tickets, "--comment",
                    "%s now holds main of %s (%s), so the merge is live." % (build, source, src["sha"][:7]))
        return
    if found:
        return
    body = ("%s is built and served from %s, so a merge reaches visitors only once main is pushed across "
            "(step 9 of SHIP.md). Main has not reached the build an hour after its newest merge.\n\n"
            "- Main of %s: %s (%s)\n- Commits on main the build lacks: %s\n- Commits the build holds that main "
            "lacks: %s\n\nCollect the build repository's own commits onto main first when it holds any, then push "
            "main across as a fast-forward: `git push upstream origin/main:main`. Never force it.\n"
            % (source, build, source, src["sha"], src["commit"]["message"].splitlines()[0], lacking, extra))
    if dry:
        print("would open in %s: %s" % (tickets, title))
        return
    run("tickets", "issue", "create", "--repo", tickets, "--label", "tooling", "--title", title, "--body", body)


def pair(run, gh_json, dry, source, build):
    """Compares one pair and keeps its issue in step. Returns True when the build lacks main past the grace."""
    src = gh_json("api", "repos/%s/commits/main" % source)
    built = gh_json("api", "repos/%s/commits/main" % build)
    lacking = extra = None
    if src["sha"] != built["sha"]:
        held = compare(run, build, src["sha"], built["sha"])
        if held is None or held["status"] not in ("identical", "ahead"):
            lacking = held["behind_by"] if held else "main's newest commit is not in it at all"
            back = compare(run, source, built["sha"], src["sha"])
            extra = back["behind_by"] if back else "at least its newest commit"
    if lacking is not None and age(src) < GRACE:
        lacking = None
    ticket(run, gh_json, dry, source, build, src, lacking, extra)
    if lacking is not None:
        print("%s lacks main of %s (%s); commits on main it lacks: %s; its own commits main lacks: %s"
              % (build, source, src["sha"][:7], lacking, extra), file=sys.stderr)
    return lacking is not None


def behind_builds(run, gh_json, dry):
    """Every pair the profile names, compared. Returns (the build repositories lacking main, why a pair could
    not be compared or ""), so a failed compare reaches the run's status line rather than ending the run."""
    behind, why = [], ""
    for source, build in sorted((owner_config.get("github.elsewhere") or {}).items()):
        try:
            if pair(run, gh_json, dry, source, build):
                behind.append(build)
        except Exception as error:  # noqa: BLE001 - any failure is reported, never allowed to end the watch
            why = "%s: %s" % (build, " ".join(str(error).split())[:200])
            print("build repository %s" % why, file=sys.stderr)
    return behind, why


def summary(behind, why):
    """The words the run's status line adds about build repositories."""
    words = "; %s lacks main, ticketed" % ", ".join(behind) if behind else ""
    return words + ("; build repository not compared, %s" % why if why else "")
