#!/usr/bin/env python3
"""Approves GitHub's parked CI runs on PRs with auto-merge on, brings the machine's own up to date with main, and sets auto-merge on dependabot
Actions bumps and small (patch or minor) dependency bumps the required check proved, testing every open
dependabot PR each hour against the four small-bump conditions in constants/repos/standard.txt.
Prints one line per action; exits 1 if gh failed. --dry-run reads everything and changes nothing."""
import base64, json, os, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, os.environ.get("REPO_UPKEEP_HOME", str(Path.home() / "repo-upkeep")))
from snapshot import NOT_HIS as NOT_HIS_NAMES  # noqa: E402

# The same two owners snapshot.py walks, less the repositories someone else owns.
SCOPE = "is:pr is:open org:TaylorURL user:bradley-t-t" + "".join(
    " -repo:%s/%s" % (o, r) for o in ("TaylorURL", "bradley-t-t") for r in sorted(NOT_HIS_NAMES))
QUERY = """
query($q:String!) {
  search(query:$q, type:ISSUE, first:50) {
    nodes {
      ... on PullRequest {
        number isDraft mergeStateStatus title body
        headRefName headRefOid baseRefName baseRefOid
        author { login }
        repository { nameWithOwner }
        autoMergeRequest { mergeMethod }
        files(first:50) { nodes { path } }
        commits(last:1) { nodes { commit {
          checkSuites(first:30) { nodes {
            status conclusion workflowRun { databaseId event }
          } }
        } } }
      }
    }
  }
}"""
METHOD = {"SQUASH": "--squash", "MERGE": "--merge", "REBASE": "--rebase"}

# GraphQL calls the bot `dependabot` and `gh pr view` calls it `app/dependabot`, so accept both.
DEPENDABOT = {"dependabot", "dependabot[bot]", "app/dependabot"}
ACTIONS_BRANCH = "dependabot/github_actions/"
# A workflow, or a composite action's own definition. Nothing else may be in a
# pull request this pass will land.
WORKFLOW_PATH = re.compile(r"^\.github/(workflows/[^/]+\.ya?ml|actions/.+/action\.ya?ml)$")
# The manifests and lockfiles a small bump may touch, and nothing else.
BUMP_FILES = {"package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "pyproject.toml", "uv.lock",
              "Cargo.toml", "Cargo.lock"}
REQUIREMENTS = re.compile(r"^requirements[^/]*\.txt$")
LOCKFILES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock", "Cargo.lock"}
FROM_TO = re.compile(r"from `?v?([0-9][^\s`]*)`? to `?v?([0-9][^\s`]*?)`?(?:[\s.,]|$)", re.M)
VERSION = re.compile(r"\d+(\.\d+)+")
# The line the git hook ends a scheduled run's commit with, carried into its pull request.
MACHINE_LINE = re.compile(r"^Automated by Systemizer\s*$", re.M)
DRY = "--dry-run" in sys.argv
USES_LINE = re.compile(r"^[+-]\s*(- )?uses:\s*\S+\s*$")
STEP = re.compile(r"^(\s*)-\s+(\S.*)$")
KEY = re.compile(r"^(\s*)([A-Za-z_][\w-]*)\s*:\s*(.*)$")


def gh(*args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError("gh %s: %s" % (" ".join(args[:3]), out.stderr.strip()[:300]))
    return out.stdout


def parked(pr):
    """The pull_request runs GitHub holds at action_required on this head. A deployment held
    for review is a person's decision and is left alone."""
    nodes = pr["commits"]["nodes"]
    if not nodes:
        return []
    ids = []
    for suite in nodes[0]["commit"]["checkSuites"]["nodes"]:
        run = suite.get("workflowRun") or {}
        if run.get("event") != "pull_request":
            continue
        if "ACTION_REQUIRED" in (suite.get("status"), suite.get("conclusion")):
            ids.append(run["databaseId"])
    return ids


def steps(text):
    """Every step in a workflow file, in order, as {name, uses, ...}. A small reader (the Pi has no
    PyYAML): only keys at the item's own indent count, and a step it cannot follow is left out."""
    out, cur, indent = [], None, None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = STEP.match(line)
        if m:
            if cur is not None:
                out.append(cur)
            indent, cur = len(m.group(1)), {}
            k = KEY.match(m.group(2))
            if k:
                cur[k.group(2)] = k.group(3).strip()
            continue
        if cur is None:
            continue
        k = KEY.match(line)
        if not k:
            continue
        if len(k.group(1)) <= indent:
            out.append(cur)
            cur, indent = None, None
            continue
        if len(k.group(1)) == indent + 2:
            cur.setdefault(k.group(2), k.group(3).strip())
    if cur is not None:
        out.append(cur)
    return [s for s in out if "uses" in s or "run" in s]


def contents(repo, path, ref):
    """A file at a ref, or None when it isn't there."""
    try:
        blob = json.loads(gh("api", "repos/%s/contents/%s?ref=%s" % (repo, path, ref)))
    except RuntimeError:
        return None
    if blob.get("encoding") != "base64":
        return None
    return base64.b64decode(blob["content"]).decode("utf-8", "replace")


def moved_steps(repo, pr):
    """Display names of the steps whose `uses:` this PR moves, or None when the PR cannot be
    read this way. The caller leaves both alone; the printed line says which."""
    names = []
    for node in pr["files"]["nodes"]:
        path = node["path"]
        head = contents(repo, path, pr["headRefOid"])
        base = contents(repo, path, pr["baseRefOid"])
        if head is None or base is None:
            return None
        a, b = steps(base), steps(head)
        if not b or len(a) != len(b):
            return None
        for before, after in zip(a, b):
            if before.get("uses") == after.get("uses"):
                # Nothing else in the step may move either.
                if before != after:
                    return None
                continue
            if not before.get("uses") or not after.get("uses"):
                return None
            if before.get("name") != after.get("name"):
                return None
            names.append(after.get("name") or "Run " + after["uses"])
    return names


def only_uses_changed(repo, num):
    """True when every added or removed line is a `uses:`. This line-level check decides, since
    the step reader cannot see changes inside a `with:` block."""
    for node in json.loads(gh("api", "repos/%s/pulls/%s/files?per_page=100" % (repo, num))):
        patch = node.get("patch")
        if patch is None:
            return False
        for line in patch.splitlines():
            if line.startswith("@@") or line[:1] not in "+-":
                continue
            if not USES_LINE.match(line):
                return False
    return True


def proved_steps(repo, sha):
    """Step names that came back success in a successful pull_request run."""
    runs = json.loads(gh("api", "repos/%s/actions/runs?head_sha=%s&event=pull_request"
                         "&status=success&per_page=20" % (repo, sha)))
    good = set()
    for run in runs.get("workflow_runs", []):
        jobs = json.loads(gh("api", "repos/%s/actions/runs/%s/jobs?per_page=100"
                             % (repo, run["id"])))
        for job in jobs.get("jobs", []):
            if job.get("conclusion") != "success":
                continue
            for step in job.get("steps") or []:
                if step.get("conclusion") == "success":
                    good.add(step["name"])
    return good


def land_actions_bump(pr):
    """Sets auto-merge on a dependabot actions bump the gate has proved. Returns the line to print,
    or None. Never raises: a PR it cannot read is left where it was."""
    repo, num = pr["repository"]["nameWithOwner"], pr["number"]
    if (pr.get("author") or {}).get("login") not in DEPENDABOT:
        return None
    if not pr["headRefName"].startswith(ACTIONS_BRANCH):
        return None
    paths = [n["path"] for n in pr["files"]["nodes"]]
    if not paths or not all(WORKFLOW_PATH.match(p) for p in paths):
        return None
    if pr["mergeStateStatus"] != "CLEAN":
        return "%s #%s: actions bump not landed, gate is %s" % (
            repo, num, pr["mergeStateStatus"].lower())
    try:
        if not only_uses_changed(repo, num):
            return "%s #%s: actions bump not landed, it changes more than a uses line" % (
                repo, num)
        names = moved_steps(repo, pr)
    except RuntimeError as err:
        return "%s #%s: actions bump not landed, could not read it (%s)" % (repo, num, err)
    if not names:
        return "%s #%s: actions bump not landed, %s" % (
            repo, num, "nothing it moves is a step this can read" if names is None
            else "it moves no step's uses")
    good = proved_steps(repo, pr["headRefOid"])
    missing = [n for n in names if n not in good]
    if missing:
        return "%s #%s: actions bump not landed, the gate never passed %s" % (
            repo, num, "; ".join(missing))
    if DRY:
        return "%s #%s: would set auto-merge, the gate proved %s" % (repo, num, "; ".join(names))
    gh("pr", "merge", str(num), "--repo", repo, "--auto", "--squash")
    return "%s #%s: auto-merge set, the gate proved %s" % (repo, num, "; ".join(names))


def major(version):
    return version.lstrip("v^~=").split(".")[0]


def bump_files_ok(paths):
    return bool(paths) and all(p.rsplit("/", 1)[-1] in BUMP_FILES or REQUIREMENTS.match(p.rsplit("/", 1)[-1])
                               for p in paths)


def manifest_lines_ok(diff):
    """Every line a manifest (not a lockfile) gains or loses carries a version, so nothing beside one moved."""
    name = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            name = line.rsplit("/", 1)[-1]
        elif name and name not in LOCKFILES and line[:1] in "+-" and not line.startswith(("+++", "---")):
            if line[1:].strip() and not VERSION.search(line):
                return False
    return True


def check_passed(repo, sha):
    runs = json.loads(gh("api", "repos/%s/commits/%s/check-runs?check_name=check&per_page=20" % (repo, sha)))
    return any(r.get("conclusion") == "success" for r in runs.get("check_runs", []))


def land_small_bump(pr):
    """Sets auto-merge on a dependabot dependency bump that passes the four small-bump conditions read on its
    own head. Returns the line to print, or None for a pull request that is not a dependency bump."""
    repo, num = pr["repository"]["nameWithOwner"], pr["number"]
    if (pr.get("author") or {}).get("login") not in DEPENDABOT or pr["headRefName"].startswith(ACTIONS_BRANCH):
        return None
    if not pr["headRefName"].startswith("dependabot/"):
        return None
    paths = [n["path"] for n in pr["files"]["nodes"]]
    if not bump_files_ok(paths):
        return "%s #%s: bump not landed, it touches more than manifests and lockfiles" % (repo, num)
    moves = FROM_TO.findall(pr.get("title", "") + "\n" + pr.get("body", ""))
    if not moves:
        return "%s #%s: bump not landed, no version it moves could be read" % (repo, num)
    big = sorted({"%s -> %s" % m for m in moves if major(m[0]) != major(m[1])})
    if big:
        return "%s #%s: bump not landed, a major: %s" % (repo, num, ", ".join(big))
    if pr["mergeStateStatus"] != "CLEAN":
        return "%s #%s: bump not landed, gate is %s" % (repo, num, pr["mergeStateStatus"].lower())
    if not manifest_lines_ok(gh("pr", "diff", str(num), "--repo", repo)):
        return "%s #%s: bump not landed, a manifest line beside a version moved" % (repo, num)
    if not check_passed(repo, pr["headRefOid"]):
        return "%s #%s: bump not landed, the required check has not passed on its head" % (repo, num)
    if DRY:
        return "%s #%s: would set auto-merge, a small bump the gate proved" % (repo, num)
    gh("pr", "merge", str(num), "--repo", repo, "--auto", "--squash")
    return "%s #%s: auto-merge set, a small bump the gate proved" % (repo, num)


def update_behind(pr):
    """Updates a machine pull request that passed its check and then fell behind main, where a strict branch
    rule holds its auto-merge for good. Returns the line to print, or None when it is not one of those."""
    repo, num, sha = pr["repository"]["nameWithOwner"], pr["number"], pr["headRefOid"]
    if pr["mergeStateStatus"] != "BEHIND" or not MACHINE_LINE.search(pr.get("body") or ""):
        return None
    if not check_passed(repo, sha):
        return None
    if not DRY:
        gh("api", "-X", "PUT", "repos/%s/pulls/%s/update-branch" % (repo, num), "-f", "expected_head_sha=" + sha)
    return "%s #%s: %s with main, its check passed and it fell behind" % (
        repo, num, "would update" if DRY else "updated")


def main():
    data = json.loads(gh("api", "graphql", "-f", "query=" + QUERY, "-F", "q=" + SCOPE))
    prs = [pr for pr in data["data"]["search"]["nodes"] if pr]
    did = []
    for pr in prs:
        if pr.get("isDraft") or not pr.get("autoMergeRequest"):
            continue
        repo, num = pr["repository"]["nameWithOwner"], pr["number"]
        held = parked(pr)
        for run in held:
            if not DRY:
                gh("api", "-X", "POST", "repos/%s/actions/runs/%s/approve" % (repo, run))
            did.append("%s #%s: %s parked run %s" % (repo, num, "would approve" if DRY else "approved", run))
        # Nothing parked and nothing else in the way, so the merge GitHub was
        # asked for is simply not happening. Asking again does it now.
        if not held and pr["mergeStateStatus"] == "CLEAN":
            flag = METHOD.get(pr["autoMergeRequest"]["mergeMethod"], "--squash")
            if not DRY:
                gh("pr", "merge", str(num), "--repo", repo, "--auto", flag)
            did.append("%s #%s: %s auto-merge" % (repo, num, "would re-assert" if DRY else "re-asserted"))
        try:
            line = None if held else update_behind(pr)
        except Exception as err:
            line = "%s #%s: not updated with main, %s" % (repo, num, err)
        if line:
            did.append(line)
    # The actions bumps, after the pass above, and never at its expense: one
    # that throws is one pull request left alone, not a failed hour.
    for pr in prs:
        if pr.get("isDraft") or pr.get("autoMergeRequest"):
            continue
        for land, what in ((land_actions_bump, "actions bump"), (land_small_bump, "bump")):
            try:
                line = land(pr)
            except Exception as err:
                line = "%s #%s: %s not landed, %s" % (
                    pr["repository"]["nameWithOwner"], pr["number"], what, err)
            if line:
                did.append(line)
    if did:
        print("; ".join(did))


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print("automerge-unblock failed: %s" % err)
        sys.exit(1)
