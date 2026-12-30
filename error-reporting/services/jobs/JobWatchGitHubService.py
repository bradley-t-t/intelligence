"""Job Watch's source for scheduled GitHub Actions workflows."""
import datetime
import re

import owner_config
from JobWatchConfig import NOW
from JobWatchCron import Cron
from JobWatchReadService import gh
from JobWatchTextUtility import local, when
from JobWatchTicketService import finding, judged_from

WORKFLOWS = """query($o: String!, $after: String) { repositoryOwner(login: $o) { repositories(first: 50, after: $after,
  isArchived: false, ownerAffiliations: OWNER) { pageInfo { hasNextPage endCursor } nodes { nameWithOwner
  object(expression: "HEAD:.github/workflows") { ... on Tree { entries { name object { ... on Blob { text } } } } } } } } }"""

# A fix for a failed scheduled run is proved by a run started by hand (`workflow_dispatch`), and `github`
# reads scheduled runs alone: on a daily cron the failed one stays newest most of a day after the repair.
PROOF_EVENTS = ("workflow_dispatch", "schedule")


def scheduled_runs(repo, file):
    """This workflow's scheduled runs, newest first, from two lists joined. GitHub's list filtered by event
    can come back months out of date, which reads as a schedule that stopped or a failure nobody repaired,
    so the unfiltered list, which still holds the newest runs, is read beside it."""
    path = "repos/%s/actions/workflows/%s/runs?" % (repo, file)
    listed = gh("api", path + "event=schedule&per_page=50")["workflow_runs"]
    newest = gh("api", path + "per_page=100")["workflow_runs"]
    runs = {r["id"]: r for r in listed + [r for r in newest if r["event"] == "schedule"]}
    return sorted(runs.values(), key=lambda r: when(r["created_at"]), reverse=True)


def clean_since(repo, file, failed, name, notes):
    """Whether this workflow has run clean since `failed`, and the run that says so: a later clean run is
    the job running clean, which is the whole of what the ticket asks for."""
    runs = gh("api", "repos/%s/actions/workflows/%s/runs?per_page=50" % (repo, file))["workflow_runs"]
    # Judging the job by the failed run again asks for work already done that cannot be redone until the
    # schedule next comes round.
    since = when(failed["created_at"])
    # Only a deliberate run counts: a `push` run is incidental, and one in a repository pushed to daily
    # would cover up for good a failure the schedule alone meets.
    clean = next((r for r in runs if r["conclusion"] == "success" and r["event"] in PROOF_EVENTS
                  and when(r["created_at"]) > since), None)
    if clean:
        notes.append("github: %s failed its latest scheduled run but has run clean since (%s), not judged"
                     % (name, clean["html_url"]))
    return clean


def red_on_main(repo, file, text, key, name, notes):
    """A scheduled workflow that also runs on each push: what its newest finished run on main says, when
    that run failed. A red scan on a pull request that merges anyway turns red again on main, so this is
    where a red run is told days before the schedule comes round. None when main is clean."""
    if not re.search(r"^\s*push:", text, re.M):
        return None
    runs = gh("api", "repos/%s/actions/workflows/%s/runs?branch=main&per_page=20" % (repo, file))["workflow_runs"]
    done = [r for r in runs if r["status"] == "completed" and r["conclusion"] not in ("cancelled", "skipped")]
    if not done or done[0]["conclusion"] != "failure" or done[0]["event"] == "schedule":
        # A failed scheduled run is judged above, with its own proof rule.
        return None
    fixed, ticket = judged_from(key + "-main")
    if fixed and when(done[0]["created_at"]) <= fixed:
        notes.append("github: %s failed on main before ticket #%d closed, not judged again" % (name, ticket))
        return None
    jobs = gh("api", "repos/%s/actions/runs/%s/jobs" % (repo, done[0]["id"])).get("jobs") or []
    red = [j["name"] for j in jobs if j.get("conclusion") == "failure"]
    return ["The newest finished run on main, started %s by a %s, failed: %s"
            % (local(when(done[0]["created_at"])), done[0]["event"], done[0]["html_url"]),
            "Failed job%s: %s." % ("" if len(red) == 1 else "s", ", ".join("`%s`" % j for j in red) or "none named"),
            "A merge waits only on the shared `check`, so this run did not hold anything back; until main runs "
            "clean, what it found is live."]


def github(conf, notes):
    """A scheduled workflow whose latest scheduled run failed and that has not run clean since, whose newest
    run on main failed, that GitHub switched off, or whose schedule keeps not starting."""
    scheduled = []
    for owner in owner_config.get("github.owners") or []:
        after = None
        while True:
            args = ["api", "graphql", "-f", "query=" + WORKFLOWS, "-f", "o=" + owner]
            if after:
                args += ["-f", "after=" + after]
            page = gh(*args)["data"]["repositoryOwner"]["repositories"]
            for repo in page["nodes"]:
                for entry in ((repo.get("object") or {}).get("entries") or []):
                    text = (entry.get("object") or {}).get("text") or ""
                    if entry["name"].endswith((".yml", ".yaml")) and re.search(r"^\s*schedule:", text, re.M):
                        lines = re.findall(r"""^\s*-?\s*cron:\s*["']?([^"'#\n]+?)["']?\s*(?:#.*)?$""", text, re.M)
                        if lines:
                            scheduled.append((repo["nameWithOwner"], entry["name"], lines, text))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    results = []
    slack = datetime.timedelta(minutes=conf["slack_minutes"])
    for repo, file, lines, text in scheduled:
        workflow = gh("api", "repos/%s/actions/workflows/%s" % (repo, file))
        runs = scheduled_runs(repo, file)
        crons = [Cron(line) for line in lines]
        top = re.findall(r"^#\s?(.*)$", text.split("\non:", 1)[0], re.M)
        purpose = " ".join(t.strip() for t in top if t.strip()) or "the scheduled workflow `%s`" % workflow["name"]
        key = "gha-%s-%s" % (repo.split("/")[1].lower(), file.rsplit(".", 1)[0].lower())
        name = "`%s` in %s" % (file, repo)
        links = ["Workflow: %s" % workflow["html_url"],
                 "Scheduled runs: https://github.com/%s/actions/workflows/%s?query=event%%3Aschedule" % (repo, file)]
        schedule = "Schedule (UTC): %s." % ", ".join("`%s`" % c.text for c in crons)
        if workflow["state"] == "disabled_manually":
            notes.append("github: %s is switched off by hand, not judged" % name)
            continue
        if workflow["state"] == "disabled_inactivity":
            results.append(finding(key, "GitHub switched off the schedule of %s for inactivity" % name, purpose,
                                   [schedule, "GitHub disables a schedule after 60 days with no repository activity; "
                                    "nothing runs until it is enabled again."], links))
            continue
        done = [r for r in runs if r["status"] == "completed" and r["conclusion"] not in ("cancelled", "skipped")]
        if done and done[0]["conclusion"] == "failure" and not clean_since(repo, file, done[0], name, notes):
            results.append(finding(key, "Scheduled workflow %s failed its latest scheduled run" % name, purpose,
                                   [schedule, "The latest scheduled run, started %s, failed: %s"
                                    % (local(when(done[0]["created_at"])), done[0]["html_url"])], links))
            continue
        main_red = red_on_main(repo, file, text, key, name, notes)
        if main_red:
            results.append(finding(key + "-main", "Workflow %s failed its latest run on main" % name, purpose,
                                   main_red, links + ["Runs on main: https://github.com/%s/actions/workflows/%s"
                                                      "?query=branch%%3Amain" % (repo, file)]))
        created = when(workflow["created_at"])
        start = max(created, NOW - datetime.timedelta(hours=conf["window_hours"]))
        expected = sorted({t for c in crons for t in c.fires(start, NOW - slack)})
        started = [r for r in runs if when(r["created_at"]) > start]
        last = when(runs[0]["created_at"]) if runs else None
        missed = sorted({t for c in crons for t in c.fires(last or max(created, NOW - datetime.timedelta(days=30)),
                                                           NOW - slack)})
        if len(expected) >= conf["min_expected"] and len(started) * 2 < len(expected):
            facts = [schedule, "Since %s it should have started %d times and started %d."
                     % (local(start), len(expected), len(started))]
        elif len(missed) >= conf["missed_starts"]:
            facts = [schedule, "It last started on its schedule %s; %d scheduled starts have been missed since."
                     % (local(last), len(missed)) if last else
                     "It has never started on its schedule; %d scheduled starts have passed." % len(missed)]
        else:
            continue
        facts.append("GitHub can start a scheduled run up to about an hour late; starts in the last %d minutes "
                     "are not counted." % conf["slack_minutes"])
        results.append(finding(key, "Scheduled workflow %s is not starting on its schedule" % name, purpose,
                               facts, links))
    notes.append("github: %d scheduled workflows read" % len(scheduled))
    return results
