#!/usr/bin/env python3
"""Repo Upkeep's standing count, run every hour after snapshot.py check. Counts every branch
that holds commits main lacks with no open PR, on every run until it lands or goes: the turn raises
each one once, so this is what keeps it in front of Trenton. A branch reported-branches.md already
settles, and a red check reported-checks.md already put to him, are printed but left out of the
count and the attention line, because both files say a line in them is never raised again. Takes a
reported line out once its branch is gone or its check is green, and records it in settled.tsv.
A branch a run deleted that is back under the very head it was deleted at is not settled: its head
was already proved dead, so it is deleted again and recorded, and one that comes back again within
COME_BACK_DAYS is raised, because something still pushes it.
A reported check whose repo has been deleted is settled as well: there is no check left to be red.
Prints a summary, the waiting items, and `ATTENTION: <reason>` while anything waits. Exits 1 when
GitHub could not be read."""
import calendar, importlib.util, json, os, re, sys, time
from pathlib import Path

HOME = Path(os.environ.get("REPO_UPKEEP_HOME", "/home/sunday/repo-upkeep"))
sys.path.insert(0, str(HOME))
from snapshot import DEAD_AGE_HOURS, SETTLED_LINE, gh, compare  # noqa: E402

_spec = importlib.util.spec_from_file_location("verify_reported", HOME / "verify-reported.py")
_verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_verify)

STATE = HOME / "state.json"
CACHE = HOME / "unlanded-cache.json"
SETTLED = HOME / "settled.tsv"
BRANCHES = HOME / "reported-branches.md"
CHECKS = HOME / "reported-checks.md"
SETTLED_CAP = 500
CACHE_CAP = 2000
# A deletion record is kept this long after the branch is gone, so a branch pushed back from a working
# copy is still told apart from a new dead branch.
DELETED_KEEP_DAYS = 30
CHECK_LINE = re.compile(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+),\s+job\s+`([^`]+)`")
# Every reported check names its repo first, whether or not what is red is a named job.
CHECK_REPO = re.compile(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\b")
DELETION = re.compile(r"head\s+[0-9a-f]+,\s+deleted\b")
DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
RUNS_READ = 5
# job_state's answer for a repo GitHub no longer has.
GONE = object()
# A branch deleted again that is back again inside this many days is raised: the Ship Janitor no longer
# pushes such a branch back, so whatever does is a fault to find.
COME_BACK_DAYS = 7
CAME_BACK = "came back under its deleted head"


def age_hours(when):
    if not when:
        return 1e9
    return (time.time() - calendar.timegm(time.strptime(when[:19], "%Y-%m-%dT%H:%M:%S"))) / 3600


def unlanded(repos, cache):
    """Every branch a day old, not main, with no open PR, holding a commit main lacks."""
    out = []
    for r in sorted(repos.values(), key=lambda r: r["name"]):
        if r.get("archived") or not r.get("main"):
            continue
        for name, b in sorted(r["branches"].items()):
            if name in ("main", r.get("default")) or name in r.get("open_pr_heads", []):
                continue
            if age_hours(b.get("date")) < DEAD_AGE_HOURS:
                continue
            key = "%s|%s|%s" % (r["name"], b["sha"], r["main"])
            if key not in cache:
                c = compare(r["name"], r["main"], b["sha"])
                if c is None:
                    # No common history, or unreadable: main cannot be shown to have it.
                    out.append((r["name"], name, b["sha"], b.get("date")))
                    continue
                cache[key] = c.get("ahead_by", 1)
            if cache[key]:
                out.append((r["name"], name, b["sha"], b.get("date")))
    return out


def settled_branches():
    """Every branch reported-branches.md settles, as (repo, branch, head SHA as written). The file
    says a line in it is never raised again, and to match on the SHA as well as the name, so a
    branch rebuilt under the same name with a new head is new work and is raised."""
    if not BRANCHES.exists():
        return set()
    out = set()
    for block in _verify.blocks(BRANCHES.read_text(errors="ignore")):
        m = SETTLED_LINE.match(block[0])
        if m:
            out.add((m.group(1), block[0].split()[2].rstrip(","), m.group(2)))
    return out


def deleted_branches():
    """Every branch reported-branches.md records a run deleting, as (repo, branch, head SHA as written)."""
    if not BRANCHES.exists():
        return set()
    out = set()
    for block in _verify.blocks(BRANCHES.read_text(errors="ignore")):
        m = SETTLED_LINE.match(block[0])
        if m and DELETION.search(" ".join(block)):
            out.add((m.group(1), block[0].split()[2].rstrip(","), m.group(2)))
    return out


def came_back_lately(repo, branch):
    """Whether settled.tsv shows this branch deleted again after coming back within COME_BACK_DAYS."""
    if not SETTLED.exists():
        return False
    for row in SETTLED.read_text(errors="ignore").splitlines():
        cols = row.split("\t")
        if (len(cols) == 5 and cols[2] == repo and cols[3].split("@")[0] == branch
                and cols[4].startswith(CAME_BACK) and age_hours(cols[0]) < COME_BACK_DAYS * 24):
            return True
    return False


def delete_again(rows, settled):
    """Deletes each branch back under its deleted head. Returns (again, failed): the ones back a second time
    inside COME_BACK_DAYS, and the ones GitHub would not delete."""
    again, failed = [], []
    for repo, name, sha, _when in rows:
        # state.json can lag GitHub, so the branch is read live and left alone unless it still has that head.
        try:
            live = gh("api", "repos/%s/git/ref/heads/%s" % (repo, name), parse=True)
        except RuntimeError as err:
            if "404" in str(err) or "Not Found" in str(err):
                continue
            failed.append((repo, name, sha, str(err)[:200]))
            continue
        if not isinstance(live, dict) or live.get("object", {}).get("sha") != sha:
            continue
        if came_back_lately(repo, name):
            again.append((repo, name, sha))
        try:
            gh("api", "-X", "DELETE", "repos/%s/git/refs/heads/%s" % (repo, name))
        except RuntimeError as err:
            failed.append((repo, name, sha, str(err)[:200]))
            continue
        settled.append(("branch", repo, "%s@%s" % (name, sha[:7]),
                        "%s: deleted again, its commit is still in the checkout that pushed it" % CAME_BACK))
    return again, failed


def is_settled(repo, branch, sha, settled):
    return any(r == repo and b == branch and sha.startswith(head) for r, b, head in settled)


def gone(err):
    """Whether a gh error says the thing asked for is not there, rather than that GitHub is unwell."""
    return "404" in str(err) or "Not Found" in str(err)


def job_state(repo, job, _runs={}):
    """The conclusion of the job on main's newest completed run that has it, None when no run
    carries it, or GONE when the repo itself is not there any more. A repo that exists but has
    never run anything answers with an empty list, so a 404 here is the repo, not the job."""
    if repo not in _runs:
        try:
            data = gh("api", "repos/%s/actions/runs?branch=main&status=completed&per_page=%d"
                      % (repo, RUNS_READ), parse=True)
        except RuntimeError as err:
            if not gone(err):
                raise
            _runs[repo] = GONE
        else:
            _runs[repo] = data.get("workflow_runs", [])
    if _runs[repo] is GONE:
        return GONE
    for run in _runs[repo]:
        try:
            jobs = gh("api", "repos/%s/actions/runs/%s/jobs" % (repo, run["id"]), parse=True)
        except RuntimeError as err:
            # A run aged out of the log between the two reads: the next run can still carry the job.
            if not gone(err):
                raise
            continue
        for j in jobs.get("jobs", []):
            if j.get("name") == job:
                return j.get("conclusion")
    return None


def settle_branches(repos, settled):
    """Takes out a reported branch that is gone or rebuilt, and a deletion record past its keep."""
    if not BRANCHES.exists():
        return
    live = {r["name"]: r["branches"] for r in repos.values()}
    kept, changed = [], False
    for block in _verify.blocks(BRANCHES.read_text(errors="ignore")):
        m = SETTLED_LINE.match(block[0])
        if not m:
            kept.append(block)
            continue
        repo, sha = m.group(1), m.group(2)
        branch = block[0].split()[2].rstrip(",")
        now = (live.get(repo) or {}).get(branch)
        text = " ".join(block)
        if now and now["sha"].startswith(sha):
            kept.append(block)
            continue
        deletion = bool(DELETION.search(text))
        if deletion and not now:
            dates = DATE.findall(text)
            if dates and age_hours(max(dates) + "T00:00:00") < DELETED_KEEP_DAYS * 24:
                kept.append(block)
                continue
            how = "deletion record past %d days" % DELETED_KEEP_DAYS
        elif now:
            how = "rebuilt with a new head"
        else:
            how = "acted on: the branch is gone"
        settled.append(("branch", repo, "%s@%s" % (branch, sha), how))
        changed = True
    if changed:
        body = re.sub(r"\n{3,}", "\n\n", "\n".join("\n".join(b) for b in kept)).rstrip("\n")
        _verify.write_beside(str(BRANCHES), body + "\n")


def repo_gone(repo, _seen={}):
    """Whether GitHub no longer has the repo at all."""
    if repo not in _seen:
        try:
            gh("api", "repos/%s" % repo, parse=True)
            _seen[repo] = False
        except RuntimeError as err:
            if not gone(err):
                raise
            _seen[repo] = True
    return _seen[repo]


def settle_checks(settled):
    """Takes out a reported red check once main's newest run of the job is green, and any reported
    check whose repo has been deleted: there is nothing left to be red and nothing for him to
    decide. The repo is read first because a deleted one 404s on every job read under it, which is
    what held this whole helper for as long as such a line stayed in the file. Returns the checks
    still red."""
    if not CHECKS.exists():
        return []
    kept, red, changed = [], [], False
    for block in _verify.blocks(CHECKS.read_text(errors="ignore")):
        m = CHECK_LINE.match(block[0])
        named = CHECK_REPO.match(block[0])
        if named and repo_gone(named.group(1)):
            settled.append(("check", named.group(1), m.group(2) if m else "whole repo",
                            "acted on: the repo is gone"))
            changed = True
            continue
        if not m:
            kept.append(block)
            continue
        repo, job = m.group(1), m.group(2)
        state = job_state(repo, job)
        if state is GONE:
            settled.append(("check", repo, job, "acted on: the repo is gone"))
            changed = True
            continue
        if state == "success":
            settled.append(("check", repo, job, "acted on: green on main"))
            changed = True
            continue
        kept.append(block)
        red.append((repo, job, state or "not run on main lately"))
    if changed:
        body = re.sub(r"\n{3,}", "\n\n", "\n".join("\n".join(b) for b in kept)).rstrip("\n")
        _verify.write_beside(str(CHECKS), body + "\n")
    return red


def record(settled):
    if not settled:
        return
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    old = SETTLED.read_text().splitlines() if SETTLED.exists() else []
    rows = old + ["\t".join((stamp,) + row) for row in settled]
    _verify.write_beside(str(SETTLED), "\n".join(rows[-SETTLED_CAP:]) + "\n")


def main():
    repos = json.loads(STATE.read_text())["repos"]
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    found = unlanded(repos, cache)
    _verify.write_beside(str(CACHE), json.dumps(dict(list(cache.items())[-CACHE_CAP:])))
    # Read before settle_branches rewrites the file; the SHA match is what tells a settled branch
    # from one rebuilt under the same name.
    held_lines = settled_branches()
    deletions = deleted_branches()
    back = [row for row in found if is_settled(row[0], row[1], row[2], deletions)]
    held = [row for row in found if row not in back and is_settled(row[0], row[1], row[2], held_lines)]
    branches = [row for row in found if row not in held and row not in back]
    settled = []
    again, failed = delete_again(back, settled)
    settle_branches(repos, settled)
    # Whatever has already been deleted on GitHub or taken out of reported-branches.md is recorded
    # even when the checks read fails, so settled.tsv never trails the work the run really did.
    try:
        red = settle_checks(settled)
    finally:
        record(settled)
    acted = sum(1 for row in settled if row[3].startswith("acted on"))
    print("unlanded: %d branches with commits main lacks and no PR, %d of them settled in "
          "reported-branches.md, %d back under the head a run deleted; %d reported red checks; "
          "settled this run: %d acted on, %d other"
          % (len(found), len(held), len(back), len(red), acted, len(settled) - acted))
    for repo, name, sha, when in branches:
        print("  - branch %s %s, head %s, last commit %s" % (repo, name, sha[:7], (when or "?")[:10]))
    for repo, name, sha, when in held:
        print("  - settled branch %s %s, head %s, last commit %s: reported-branches.md holds it, "
              "so it is not raised" % (repo, name, sha[:7], (when or "?")[:10]))
    for repo, job, state in red:
        print("  - check %s job %s: %s; reported-checks.md has it, so it is not raised" % (repo, job, state))
    for kind, repo, item, how in settled:
        print("  - settled %s %s %s: %s" % (kind, repo, item, how))
    for repo, name, sha, err in failed:
        print("  - came back %s %s, head %s: not deleted again: %s" % (repo, name, sha[:7], err))
    for repo, name, sha in again:
        print("  - came back again %s %s, head %s: deleted again inside %d days of the last time"
              % (repo, name, sha[:7], COME_BACK_DAYS))
    why = []
    if failed:
        why.append("%d branches a run deleted came back under the same head and GitHub would not delete "
                   "them again" % len(failed))
    if again:
        why.append("%d deleted branches came back again within %d days (%s); find what still pushes them"
                   % (len(again), COME_BACK_DAYS, ", ".join("%s %s" % (r, n) for r, n, _ in again)))
    if branches:
        why.append("%d branches hold work that is on no pull request and not on main; "
                   "land, open a pull request for, or delete each one" % len(branches))
    # Red checks here come from reported-checks.md, so they're printed, never raised. A branch another
    # system tickets still counts: only reported-branches.md records one as settled.
    if why:
        print("ATTENTION: " + "; ".join(why))


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print("unlanded failed: %s" % err)
        sys.exit(1)
