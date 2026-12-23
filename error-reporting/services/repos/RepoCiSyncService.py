#!/usr/bin/env python3
"""Puts each repo's .github/workflows/ci.yml back to TaylorURL/.github ship/caller.yml.

The copies are the one part of the release system a change to the caller does not reach on its
own: ship/ is used at @main, so its code arrives everywhere at once, but the caller file itself is
carried byte for byte in every repo, and nothing in a repo changes when the caller moves. So the
hourly change check sees no work, the copies sit on the old file, and the only sign is repo
upkeep's goal count falling. On 14 December TaylorURL/.github#29 added `statuses: read` and 36
copies went without it, which left the live check reading no commit status and calling an
unproved release done.

Matching the caller is a byte test, not a judgement, so this does it: one squash auto-merge pull
request per repo whose copy differs, and the repo's own `check` run on that pull request is what
proves the new file before it lands. A copy that is missing altogether, or a repo still carrying
an attribution.yml, is a question about whether the repo belongs under ship at all, so those are
left for a turn to answer.

Prints one line per repo it acted on, and nothing when every copy matches. Exits 1 if gh failed.
"""
import base64, json, os, subprocess, sys
from pathlib import Path

sys.path.insert(0, os.environ.get("REPO_UPKEEP_HOME", str(Path.home() / "repo-upkeep")))
from snapshot import NOT_HIS  # noqa: E402

OWNERS = ["bradley-t-t", "TaylorURL"]
BRANCH = "fix/ci-caller-sync"
CI_PATH = ".github/workflows/ci.yml"
CALLER = "TaylorURL/.github"
CALLER_PATH = "ship/caller.yml"
MESSAGE = "Match .github/workflows/ci.yml to the shared ship caller"
BODY = ("The shared caller at %s %s has moved and this repository still carries the file it\n"
        "replaced. This makes the copy byte-identical again, so the `check` the release runs on\n"
        "is the one every other repository runs.\n" % (CALLER, CALLER_PATH))

QUERY = """
query($login:String!, $cursor:String) {
  repositoryOwner(login:$login) {
    repositories(first:50, after:$cursor, ownerAffiliations:OWNER) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner isArchived
        defaultBranchRef { name target { oid } }
        ci: object(expression:"main:.github/workflows/ci.yml") { ... on Blob { oid } }
        wf: object(expression:"main:.github/workflows") { ... on Tree { entries { name } } }
        pullRequests(states:OPEN, first:50) { nodes { number headRefName } }
      }
    }
  }
}"""


def gh(*args, parse=False, check=True):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=180)
    if out.returncode != 0:
        if not check:
            return None
        raise RuntimeError("gh %s: %s" % (" ".join(args[:3]), out.stderr.strip()[:300]))
    return json.loads(out.stdout) if parse else out.stdout


def graphql(query, **variables):
    args = ["api", "graphql", "-f", "query=" + query]
    for key, value in variables.items():
        if value is not None:
            args += ["-F", "%s=%s" % (key, value)]
    data = gh(*args, parse=True)
    if data.get("errors"):
        raise RuntimeError("GitHub GraphQL errors: %s" % str(data["errors"])[:300])
    return data["data"]


def caller():
    """The canonical file, as its blob id and its bytes."""
    data = graphql("""{
  repository(owner:"%s", name:"%s") {
    object(expression:"main:%s") { ... on Blob { oid text } } }
}""" % tuple(CALLER.split("/") + [CALLER_PATH]))
    blob = data["repository"]["object"] or {}
    if not blob.get("oid") or blob.get("text") is None:
        raise RuntimeError("%s %s could not be read" % (CALLER, CALLER_PATH))
    return blob["oid"], blob["text"]


def repos():
    found = []
    for login in OWNERS:
        cursor = None
        while True:
            page = graphql(QUERY, login=login, cursor=cursor)["repositoryOwner"]["repositories"]
            found += [n for n in page["nodes"] if n["nameWithOwner"].lower() not in NOT_HIS]
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
    # A short read would make every repo look like it matches, so it is a failure, not a quiet hour.
    if len(found) < 10:
        raise RuntimeError("GitHub listed only %d repositories" % len(found))
    return found


STATE = """
query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      state mergeStateStatus
      autoMergeRequest { enabledAt }
      commits(last:1) { nodes { commit { statusCheckRollup { state } } } }
    }
  }
}"""


def land(name, number):
    """Takes a sync pull request the rest of the way, and says why when it cannot.

    GitHub refuses auto-merge on a pull request already clear to merge, which is what a check that
    has already gone green leaves - 11 of the 36 opened on 15 December came back that way. So a
    run that cannot set auto-merge merges the pull request itself once the check it carries has
    passed, and a run that finds one still open from an earlier hour does the same, rather than
    leaving a pull request nobody finishes and the goal count reading drift either way.
    """
    owner, repo = name.split("/")
    pr = graphql(STATE, owner=owner, repo=repo, number=number)["repository"]["pullRequest"]
    if pr["state"] != "OPEN":
        return "%s ci.yml sync #%d is %s" % (name, number, pr["state"].lower())
    if pr["autoMergeRequest"]:
        return "%s ci.yml sync #%d is on auto-merge" % (name, number)
    nodes = pr["commits"]["nodes"]
    rollup = ((nodes[0]["commit"]["statusCheckRollup"] or {}).get("state") if nodes else None)
    if rollup in ("FAILURE", "ERROR"):
        return "%s ci.yml sync #%d has a red check" % (name, number)
    if rollup != "SUCCESS" or pr["mergeStateStatus"] not in ("CLEAN", "UNSTABLE"):
        auto = gh("pr", "merge", "--repo", name, str(number), "--squash", "--auto", check=False)
        if auto is not None:
            return "%s ci.yml sync #%d set to auto-merge" % (name, number)
        return "%s ci.yml sync #%d is waiting on its check" % (name, number)
    merged = gh("pr", "merge", "--repo", name, str(number), "--squash", "--delete-branch",
                check=False)
    if merged is None:
        return "%s ci.yml sync #%d would not merge" % (name, number)
    return "%s ci.yml sync #%d landed" % (name, number)


def put(name, text, head_sha):
    """The caller's bytes on this repo's sync branch, and the pull request that lands them."""
    ref = gh("api", "repos/%s/git/refs/heads/%s" % (name, BRANCH), parse=True, check=False)
    if ref is not None:
        # A branch an earlier run left behind, with no pull request still open on it: it goes, so
        # this one starts from main and carries this one change and nothing else.
        gh("api", "--method", "DELETE", "repos/%s/git/refs/heads/%s" % (name, BRANCH))
    gh("api", "repos/%s/git/refs" % name, "-f", "ref=refs/heads/%s" % BRANCH,
       "-f", "sha=%s" % head_sha)
    current = gh("api", "repos/%s/contents/%s?ref=%s" % (name, CI_PATH, BRANCH),
                 parse=True, check=False)
    args = ["api", "--method", "PUT", "repos/%s/contents/%s" % (name, CI_PATH),
            "-f", "message=" + MESSAGE, "-f", "branch=" + BRANCH,
            "-f", "content=" + base64.b64encode(text.encode()).decode()]
    if current and current.get("sha"):
        args += ["-f", "sha=" + current["sha"]]
    gh(*args)
    # A pull request already open on this head makes create fail, and that is the state it was
    # asked for, so the listing below is what decides whether this worked.
    gh("pr", "create", "--repo", name, "--base", "main", "--head", BRANCH,
       "--title", MESSAGE, "--body", BODY, check=False)
    opened = gh("pr", "list", "--repo", name, "--head", BRANCH, "--state", "open",
                "--json", "number", parse=True)
    if not opened:
        raise RuntimeError("%s: the pull request for %s did not open" % (name, BRANCH))
    number = opened[0]["number"]
    auto = gh("pr", "merge", "--repo", name, str(number), "--squash", "--auto", check=False)
    if auto is not None:
        return "%s ci.yml drifted from the caller: #%d opened, on auto-merge" % (name, number)
    return "%s ci.yml drifted from the caller: #%d opened, %s" % (name, number,
                                                                 land(name, number).split(": ")[-1])


def main():
    oid, text = caller()
    lines = []
    for repo in repos():
        name = repo["nameWithOwner"]
        if repo["isArchived"] or (repo["defaultBranchRef"] or {}).get("name") != "main":
            continue
        workflows = {e["name"] for e in (repo["wf"] or {}).get("entries", [])}
        have = (repo["ci"] or {}).get("oid")
        if have == oid or "attribution.yml" in workflows:
            continue
        if not have:
            lines.append("%s carries no %s, which is a turn's to answer" % (name, CI_PATH))
            continue
        open_sync = [p["number"] for p in repo["pullRequests"]["nodes"]
                     if p["headRefName"] == BRANCH]
        if open_sync:
            lines.append(land(name, open_sync[0]))
            continue
        head = (repo["defaultBranchRef"] or {}).get("target", {}).get("oid")
        if not head:
            lines.append("%s has no main to branch from" % name)
            continue
        lines.append(put(name, text, head))
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:
        print("ci-sync: %s" % err, file=sys.stderr)
        sys.exit(1)
