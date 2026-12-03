#!/usr/bin/env python3
"""Re-runs a failed live-site check on main once; if it fails again, reverts that release by pull
request when it can, else files one `tooling` issue. Commits carry no AI attribution."""
import datetime
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.expanduser("~/bin"), os.path.join(BASE, os.pardir, "lib")]
import mtoa_config  # noqa: E402

SHIP = os.path.expanduser("~/ship")
STATE = os.path.join(SHIP, "watch-state.json")
LOG = os.path.join(SHIP, "watch.jsonl")
WINDOW = 2 * 3600
DRY = "--dry-run" in sys.argv

REPOS = """query($o: String!) { repositoryOwner(login: $o) { repositories(first: 100, isArchived: false,
  ownerAffiliations: OWNER) { nodes { nameWithOwner deployments { totalCount } } } } }"""


def run(*args, cwd=None, check=True):
    done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=300)
    if check and done.returncode:
        raise RuntimeError("%s: %s" % (" ".join(args[:3]), (done.stderr or done.stdout).strip()[-300:]))
    return done


def gh_json(*args):
    return json.loads(run("gh", *args).stdout or "null")


def stamp(iso):
    return datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()


def load_state():
    try:
        with open(STATE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save_state(state):
    cutoff = time.time() - 3 * 86400
    state = {k: v for k, v in state.items() if v.get("at", 0) > cutoff}
    tmp = STATE + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(state, handle, indent=1, sort_keys=True)
    os.replace(tmp, STATE)


def record(state, repo, r, kind, action, stage):
    line = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "repo": repo,
            "sha": r["headSha"], "run": r["databaseId"], "kind": kind, "action": action}
    print(("would " if DRY else "") + json.dumps(line))
    if DRY:
        return
    state[str(r["databaseId"])] = {"at": time.time(), "stage": stage, "repo": repo, "action": action}
    save_state(state)
    try:
        with open(LOG) as handle:
            lines = handle.readlines()[-499:]
    except OSError:
        lines = []
    with open(LOG + ".tmp", "w") as handle:
        handle.writelines(lines + [json.dumps(line) + "\n"])
    os.replace(LOG + ".tmp", LOG)


def annotation(repo, r):
    """The `ship:` annotation of the run's newest attempt: (kind, message)."""
    jobs = gh_json("api", "repos/%s/actions/runs/%s/attempts/%s/jobs" % (repo, r["databaseId"], r["attempt"]))
    for job in jobs.get("jobs", []):
        if job.get("conclusion") != "failure":
            continue
        for note in gh_json("api", "repos/%s/check-runs/%s/annotations" % (repo, job["id"])):
            if (note.get("title") or "").startswith("ship:"):
                return note["title"], note.get("message", "")
    return "unknown", "no ship: annotation on the failed job"


def ticket(repo, r, kind, why):
    tickets = mtoa_config.get("github.tickets")
    title = "ship: %s on %s at %s" % (kind, repo, r["headSha"][:7])
    body = ("The CI run on `main` of %s failed twice and was not reverted.\n\n- Commit: %s (%s)\n- Kind: `%s`\n"
            "- Run: %s\n- Why it was not reverted: %s\n" % (repo, r["headSha"], r["displayTitle"], kind, r["url"], why))
    if DRY:
        print("would open in %s: %s (%s)" % (tickets, title, why))
        return
    run("gh", "issue", "create", "--repo", tickets, "--label", "tooling", "--title", title, "--body", body)


def revert(repo, r, message):
    """Reverts the commit by pull request. Returns None when done, else why it could not."""
    short = r["headSha"][:7]
    branch = "revert-" + short
    if gh_json("pr", "list", "--repo", repo, "--head", branch, "--state", "all", "--json", "number"):
        return "exists"
    if DRY:
        print("would revert %s on %s by pull request from %s" % (short, repo, branch))
        return None
    # A branch with no pull request is a revert that was pushed and never opened.
    pushed = run("gh", "api", "repos/%s/branches/%s" % (repo, branch), check=False).returncode == 0
    return (open_revert if pushed else push_revert)(repo, r, message, branch)


def push_revert(repo, r, message, branch):
    work = os.path.join(SHIP, "work", repo.split("/")[1])
    if os.path.isdir(os.path.join(work, ".git")):
        run("git", "fetch", "--prune", "origin", cwd=work)
    else:
        os.makedirs(os.path.dirname(work), exist_ok=True)
        run("gh", "repo", "clone", repo, work)
    run("git", "checkout", "-q", "-B", branch, "origin/main", cwd=work)
    who = ["-c", "user.name=" + mtoa_config.get("user.git_name"), "-c", "user.email=" + mtoa_config.get("user.git_email")]
    if run("git", *who, "revert", "--no-edit", r["headSha"], cwd=work, check=False).returncode:
        run("git", "revert", "--abort", cwd=work, check=False)
        return "the revert conflicts"
    run("git", "push", "-u", "origin", branch, cwd=work)
    return open_revert(repo, r, message, branch)


def open_revert(repo, r, message, branch):
    body = ("The live site broke when %s (%s) went out, so this takes it back out.\n\n%s\n\nRun: %s\n"
            % (r["headSha"], r["displayTitle"], message, r["url"]))
    url = run("gh", "pr", "create", "--repo", repo, "--base", "main", "--head", branch,
              "--title", 'Revert "%s"' % r["displayTitle"], "--body", body).stdout.strip()
    merged = run("gh", "pr", "merge", "--auto", "--squash", url, check=False)
    if merged.returncode:
        return "the revert pull request %s is open but auto-merge was refused: %s" % (url, merged.stderr.strip()[-200:])
    return None


def second_failure(state, repo, r, runs):
    kind, message = annotation(repo, r)
    why = None
    if kind != "ship:smoke":
        why = "only ship:smoke is undone; %s is not" % kind
    else:
        older = [x for x in runs if stamp(x["createdAt"]) < stamp(r["createdAt"])]
        if not older or older[0]["conclusion"] != "success":
            why = "the push run before it was not green, so the break may be older"
        elif gh_json("api", "repos/%s/commits/main" % repo)["sha"] != r["headSha"]:
            why = "main has moved on since"
    if why is None:
        why = revert(repo, r, message)
        if why == "exists":
            return record(state, repo, r, kind, "skipped", "done")
        if why is None:
            return record(state, repo, r, kind, "reverted", "done")
    ticket(repo, r, kind, why)
    record(state, repo, r, kind, "ticket", "done")


def watch(state, repo):
    listed = run("gh", "run", "list", "-R", repo, "-w", "CI", "-b", "main", "-e", "push", "-L", "20", "--json",
                 "databaseId,conclusion,status,headSha,createdAt,attempt,url,displayTitle", check=False)
    if "could not find any workflows" in listed.stderr:
        return
    if listed.returncode:
        raise RuntimeError(listed.stderr.strip()[-300:])
    runs = json.loads(listed.stdout)
    runs.sort(key=lambda x: x["createdAt"], reverse=True)
    for r in runs:
        if time.time() - stamp(r["createdAt"]) > WINDOW or r["status"] != "completed":
            continue
        seen = state.get(str(r["databaseId"]), {})
        if not seen and r["conclusion"] == "failure":
            if not DRY:
                run("gh", "run", "rerun", str(r["databaseId"]), "--failed", "-R", repo)
            record(state, repo, r, "", "rerun", "rerun")
        elif seen.get("stage") == "rerun" and r["attempt"] > 1:
            if r["conclusion"] == "success":
                record(state, repo, r, "", "flake", "done")
            elif r["conclusion"] == "failure":
                second_failure(state, repo, r, runs)


def main():
    os.makedirs(SHIP, exist_ok=True)
    state = load_state()
    repos = []
    for owner in mtoa_config.get("github.owners") or []:
        found = gh_json("api", "graphql", "-f", "query=" + REPOS, "-f", "o=" + owner)
        repos += [n["nameWithOwner"] for n in found["data"]["repositoryOwner"]["repositories"]["nodes"]
                  if n["deployments"]["totalCount"]]
    failed = 0
    for repo in repos:
        try:
            watch(state, repo)
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            failed += 1
            print("%s: %s" % (repo, error), file=sys.stderr)
    print("watched %d repos%s" % (len(repos), ", %d could not be read" % failed if failed else ""))


if __name__ == "__main__":
    main()
