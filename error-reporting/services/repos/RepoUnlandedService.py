#!/usr/bin/env python3
"""Repo Upkeep's standing count, run every hour after snapshot.py check. Counts every branch
that holds commits main lacks with no open PR, on every run until it lands or goes: the turn raises
each one once, so this is what keeps it in front of Trenton. A branch reported-branches.md already
settles, and a red check reported-checks.md already put to him, are printed but left out of the
count and the attention line, because both files say a line in them is never raised again. Takes a
reported line out once its branch is gone or its check is green, and records it in settled.tsv.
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
DELETION = re.compile(r"head\s+[0-9a-f]+,\s+deleted\b")
DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
RUNS_READ = 5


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


def is_settled(repo, branch, sha, settled):
    return any(r == repo and b == branch and sha.startswith(head) for r, b, head in settled)


def job_state(repo, job, _runs={}):
    """The conclusion of the job on main's newest completed run that has it, or None."""
    if repo not in _runs:
        data = gh("api", "repos/%s/actions/runs?branch=main&status=completed&per_page=%d"
                  % (repo, RUNS_READ), parse=True)
        _runs[repo] = data.get("workflow_runs", [])
    for run in _runs[repo]:
        jobs = gh("api", "repos/%s/actions/runs/%s/jobs" % (repo, run["id"]), parse=True)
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


def settle_checks(settled):
    """Takes out a reported red check once main's newest run of the job is green. Returns the
    checks still red."""
    if not CHECKS.exists():
        return []
    kept, red, changed = [], [], False
    for block in _verify.blocks(CHECKS.read_text(errors="ignore")):
        m = CHECK_LINE.match(block[0])
        if not m:
            kept.append(block)
            continue
        repo, job = m.group(1), m.group(2)
        state = job_state(repo, job)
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
    held = [row for row in found if is_settled(row[0], row[1], row[2], held_lines)]
    branches = [row for row in found if row not in held]
    settled = []
    settle_branches(repos, settled)
    red = settle_checks(settled)
    record(settled)
    acted = sum(1 for row in settled if row[3].startswith("acted on"))
    print("unlanded: %d branches with commits main lacks and no PR, %d of them settled in "
          "reported-branches.md; %d reported red checks; settled this run: %d acted on, %d other"
          % (len(found), len(held), len(red), acted, len(settled) - acted))
    for repo, name, sha, when in branches:
        print("  - branch %s %s, head %s, last commit %s" % (repo, name, sha[:7], (when or "?")[:10]))
    for repo, name, sha, when in held:
        print("  - settled branch %s %s, head %s, last commit %s: reported-branches.md holds it, "
              "so it is not raised" % (repo, name, sha[:7], (when or "?")[:10]))
    for repo, job, state in red:
        print("  - check %s job %s: %s; reported-checks.md has it, so it is not raised" % (repo, job, state))
    for kind, repo, item, how in settled:
        print("  - settled %s %s %s: %s" % (kind, repo, item, how))
    why = []
    if branches:
        why.append("%d branches hold work that is on no pull request and not on main; "
                   "land, open a pull request for, or delete each one" % len(branches))
    # A red check reaches this list only out of reported-checks.md, which says a job in it is never
    # reported again, so it is printed above and never raised. A branch another system already
    # tickets is still counted: reported-branches.md is the only record of a branch being settled,
    # and dropping one on another routine's word would hide work nobody has taken.
    if why:
        print("ATTENTION: " + "; ".join(why))


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print("unlanded failed: %s" % err)
        sys.exit(1)
