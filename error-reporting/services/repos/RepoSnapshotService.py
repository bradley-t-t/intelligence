#!/usr/bin/env python3
"""Repo upkeep's cheap half: snapshots every repo's state and lists what needs a model turn.
Usage: snapshot.py check (exit 0 work, 3 none) | seed | commit REPO..."""
import calendar, json, os, re, subprocess, sys, time
from pathlib import Path

HOME = Path(os.environ.get("REPO_UPKEEP_HOME", Path.home() / "repo-upkeep"))
STATE = HOME / "state.json"
CHANGES = HOME / "changes.json"
OWNERS = [("user", "bradley-t-t"), ("organization", "TaylorURL")]
# Repositories under those owners that belong to someone else are left out of every list, sweep,
# count and change this routine makes, by the one personal repos list in the conventions skill.
sys.path.insert(0, str(Path.home() / ".claude" / "skills" / "conventions"))
# This file arrives within a minute of a merge; the skill folder comes by the hourly Claude sync,
# which holds a file for ten minutes after the Mac mini changes it. So the old name is still read
# when the new one has not reached this machine yet.
try:
    from PersonalReposService import NOT_HIS, not_his  # noqa: E402,F401
except ModuleNotFoundError:
    from personal_repos import NOT_HIS, not_his  # noqa: E402,F401
PROFILES = ["TaylorURL/.github"]
DRIFT_HOURS = 6
DEAD_AGE_HOURS = 24
# A PR must be open this long to wake a turn: the Pi's own pipelines open and merge theirs
# within minutes.
PR_AGE_HOURS = 24
# A wrong About box a turn left behind is raised again after this long, not every hour.
ABOUT_HOURS = 24

# Dependabot replaces a PR with a new number and branch hash whenever a member moves, so a
# dependabot branch is also keyed by its family: the branch with its version or hash cut off.
DEPENDABOT_TAIL = re.compile(
    r"-(?:v?\d[\w.+]*(?:-[0-9A-Za-z.+]+)*|(?=[\da-f]*\d)[\da-f]{8,})\Z")

BOT = re.compile(r"\[bot\]$|^dependabot|^github-actions|^renovate", re.I)
# The Pi's routines commit under the owner's name, so routine churn is told apart by the
# subject lines they write, not by the author.
BOT_MSG = re.compile(
    r"\A(?:Add \d+ companies and refresh the record|"
    r"Re-measure every portfolio site|Bump \S+ from |chore\(deps)|"
    r"portfolio[- ]?captures?|pagespeed|re-?measure|dependabot", re.I)
MANIFEST = re.compile(
    r"(^|/)(package\.json|pyproject\.toml|setup\.cfg|cargo\.toml|"
    r"go\.mod|plugin\.json|manifest\.json|[^/]*\.plugin\.json|descriptor\.mod|"
    r"requirements[^/]*\.txt|dockerfile|vercel\.json|license[^/]*)$", re.I)
NOISE_FILE = re.compile(r"\.(png|jpe?g|webp|gif|avif|svg|ico|mp4|webm)$|"
                        r"(^|/)changelog[^/]*$|(^|/)(?!license)[^/]*\.(md|markdown)$", re.I)

QUERY = """
query($login:String!, $cursor:String) {
  %s(login:$login) {
    repositories(first:50, after:$cursor%s) {
      pageInfo { hasNextPage endCursor }
      nodes {
        databaseId nameWithOwner isArchived visibility description homepageUrl
        pushedAt
        defaultBranchRef { name }
        repositoryTopics(first:20) { nodes { topic { name } } }
        pullRequests(states:OPEN, first:100) { nodes { number headRefName createdAt } }
        refs(refPrefix:"refs/heads/", first:100) {
          nodes { name target { oid ... on Commit { committedDate } } }
        }
      }
    }
  }
}"""


# GitHub sometimes answers the heavy reads below with a 5xx that clears in minutes, so
# transient answers are retried. A failure on the last attempt still raises.
GH_TRIES = 4
GH_WAIT = 5            # seconds before the second attempt, doubled after that
GH_RETRY_BUDGET = 180  # seconds for all retries together, so an outage can't hold the hourly lock
# gh's words for an answer GitHub cut off partway, the same blip as a 502. \bEOF\b covers
# the bare and "unexpected" EOF forms.
TRANSIENT = re.compile(
    r"HTTP 5\d\d|bad gateway|gateway time|service unavailable|server error|"
    r"something went wrong while executing your query|submitted too quickly|"
    r"timed out|timeout|\bEOF\b|unexpected end of JSON input|"
    r"connection reset|connection refused|connection closed|broken pipe|"
    r"temporary failure in name resolution|no such host|i/o timeout", re.I)
# gh's words for a deleted repo or a number nothing answers to: REST 404, and the pull request commands
# (GraphQL) "could not resolve to a". Unlike TRANSIENT, retrying never helps: a caller settles its line.
MISSING = re.compile(r"HTTP 404|not found|could not resolve to a", re.I)
_spent = [0.0]


def missing(err):
    """Whether a gh failure says the thing asked for is not there, rather than that GitHub is unwell."""
    return bool(MISSING.search(str(err)))


def gh(*args, input=None, parse=False):
    """Runs gh, retrying a transient answer. parse=True decodes JSON inside the retry, since a
    cut-off body can exit 0. The last failure raises RuntimeError."""
    attempt = 0
    while True:
        attempt += 1
        began = time.time()
        try:
            out = subprocess.run(["gh", *args], capture_output=True, text=True,
                                 input=input, timeout=120)
        except subprocess.TimeoutExpired:
            err, transient = "gh took longer than 120s", True
        else:
            if out.returncode == 0 and not parse:
                return out.stdout
            if out.returncode == 0:
                try:
                    return json.loads(out.stdout)
                except ValueError:
                    err = ("gh exited 0 with %d bytes that are not JSON"
                           % len(out.stdout))
                    transient = True
            else:
                err = out.stderr.strip()[:400] or "gh exited %d" % out.returncode
                transient = bool(TRANSIENT.search(err))
        _spent[0] += time.time() - began
        wait = GH_WAIT * 2 ** (attempt - 1)
        if not transient or attempt >= GH_TRIES or _spent[0] + wait > GH_RETRY_BUDGET:
            raise RuntimeError("gh %s: %s%s"
                               % (" ".join(args[:3]), err,
                                  "" if attempt == 1 else " (%d attempts)" % attempt))
        # Goes to stderr, so the run script can put a recovered blip in the
        # check log and a day of them stays visible instead of invisible.
        print("retry: gh %s: %s; again in %ds" % (" ".join(args[:3]), err, wait),
              file=sys.stderr)
        time.sleep(wait)
        _spent[0] += wait


def live():
    repos = {}
    for kind, login in OWNERS:
        cursor = None
        while True:
            q = QUERY % (kind, ", ownerAffiliations:OWNER" if kind == "user" else "")
            args = ["api", "graphql", "-f", "query=" + q, "-F", "login=" + login]
            if cursor:
                args += ["-F", "cursor=" + cursor]
            data = gh(*args, parse=True)["data"][kind]["repositories"]
            for n in data["nodes"]:
                if not_his(n["nameWithOwner"]):
                    continue
                branches = {r["name"]: {"sha": r["target"]["oid"],
                                        "date": r["target"].get("committedDate")}
                            for r in n["refs"]["nodes"]}
                repos[str(n["databaseId"])] = {
                    "name": n["nameWithOwner"],
                    "archived": n["isArchived"],
                    "visibility": n["visibility"],
                    "description": n["description"] or "",
                    "homepage": n["homepageUrl"] or "",
                    "topics": sorted(t["topic"]["name"] for t in n["repositoryTopics"]["nodes"]),
                    "pushed_at": n["pushedAt"],
                    "default": (n["defaultBranchRef"] or {}).get("name"),
                    "main": branches.get("main", {}).get("sha"),
                    "branches": branches,
                    "open_pr_heads": sorted({p["headRefName"] for p in n["pullRequests"]["nodes"]}),
                    "open_prs": [{"n": p["number"], "head": p["headRefName"],
                                  "at": p["createdAt"]}
                                 for p in n["pullRequests"]["nodes"]],
                }
            if not data["pageInfo"]["hasNextPage"]:
                break
            cursor = data["pageInfo"]["endCursor"]
    return repos


def compare(repo, base, head):
    try:
        return gh("api", "repos/%s/compare/%s...%s" % (repo, base, head),
                  parse=True)
    except RuntimeError:
        return None


def code_moved(repo, old, new):
    """Whether a head move from a person could make the About box or manifests wrong."""
    c = compare(repo, old, new)
    if c is None:
        return True, "history rewritten or unreadable"
    people = [x for x in c.get("commits", [])
              if not BOT.search(((x.get("author") or {}).get("login") or "")
                                + "|" + x["commit"]["author"]["name"])
              and not BOT_MSG.search(x["commit"]["message"])]
    if not people:
        return False, "bot commits only"
    for f in c.get("files", []):
        if NOISE_FILE.search(f["filename"]):
            continue
        if f["status"] in ("added", "removed", "renamed") or MANIFEST.search(f["filename"]):
            return True, "%s %s" % (f["status"], f["filename"])
    return False, "edits inside existing files only"


# A line in reported-branches.md: "- owner/repo branch, head <sha>".
SETTLED_LINE = re.compile(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s+\S+,\s+head\s+([0-9a-f]{7,40})\b", re.M)


def settled_heads():
    """Every repo@sha a line in reported-branches.md names: settled, so never raised again."""
    out = set()
    try:
        text = (HOME / "reported-branches.md").read_text(errors="ignore")
    except OSError:
        return out
    for m in SETTLED_LINE.finditer(text):
        out.add("%s@%s" % (m.group(1), m.group(2)[:7]))
    return out


def idle_branches(cur, cache, reported, settled=frozenset()):
    """(dead, unlanded): branches a day old with no open PR that no turn has been given, split
    by whether main has every commit. An unlanded one starts a turn even in a quiet repo."""
    dead, unlanded = [], []
    now = time.time()
    for name, b in cur["branches"].items():
        if name in ("main", "develop", cur["default"]) or name in cur["open_pr_heads"]:
            continue
        key = "%s@%s" % (name, b["sha"])
        if key in reported or "%s@%s" % (cur["name"], b["sha"][:7]) in settled:
            continue
        if b.get("date"):
            age = now - calendar.timegm(time.strptime(b["date"][:19], "%Y-%m-%dT%H:%M:%S"))
            if age < DEAD_AGE_HOURS * 3600:
                continue
        ck = "%s|%s|%s" % (cur["name"], b["sha"], cur["main"])
        if ck not in cache:
            c = compare(cur["name"], cur["main"], b["sha"]) if cur["main"] else None
            if c is None:
                # Unreadable is not proof either way: asked again next hour, not cached.
                unlanded.append(name)
                continue
            cache[ck] = c.get("ahead_by", 1) == 0
        (dead if cache[ck] else unlanded).append(name)
    return dead, unlanded


def about_faults(cur):
    """What is wrong with the About box by the counts in standard.md, or "". Read off GitHub, because a turn
    can call an empty one correct and its word would otherwise become the baseline."""
    faults = []
    text = cur["description"]
    if not text.strip() or "\n" in text or text.rstrip().endswith("."):
        faults.append("the description must be one line with no period at the end")
    if not 3 <= len(cur["topics"]) <= 6:
        faults.append("%d topics, and it needs 3 to 6" % len(cur["topics"]))
    return "; ".join(faults)


def dependabot_family(head):
    """The part of a dependabot branch that outlives a replacement, or ""."""
    if not head.startswith("dependabot/"):
        return ""
    return DEPENDABOT_TAIL.sub("", head)


def pr_keys(name, pr):
    """Every seen_prs key this PR answers to: repo#number, plus repo:family for dependabot
    so a replacement is the same ask."""
    keys = ["%s#%s" % (name, pr["n"])]
    fam = dependabot_family(pr.get("head") or "")
    if fam:
        keys.append("%s:%s" % (name, fam))
    return keys


def heal_seen(seen, repos):
    """Adds every pr_keys name for a PR already seen, so older entries keyed by number alone
    still match a dependabot replacement."""
    out = set(seen)
    for r in repos.values():
        for pr in r.get("open_prs", []):
            keys = pr_keys(r["name"], pr)
            if out.intersection(keys):
                out.update(keys)
    return out


def waiting_prs(cur, seen):
    """Open PRs that no turn has been given yet, keyed by pr_keys so a dependabot replacement
    is raised once. PRs younger than PR_AGE_HOURS are skipped."""
    out, now = [], time.time()
    for pr in cur.get("open_prs", []):
        if seen.intersection(pr_keys(cur["name"], pr)):
            continue
        at = pr.get("at")
        if at:
            age = now - calendar.timegm(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))
            if age < PR_AGE_HOURS * 3600:
                continue
        out.append(pr["n"])
    return sorted(out)


def load():
    if STATE.exists():
        state = json.loads(STATE.read_text())
        state["repos"] = {rid: r for rid, r in state.get("repos", {}).items()
                          if not not_his(r["name"])}
        return state
    return None


def save(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(STATE)


def check():
    prev = load()
    if prev is None:
        print("no baseline at %s; run `snapshot.py seed` first" % STATE)
        return 2
    # A failed turn leaves its repos unbaselined so they come back, but not hourly: each retry
    # costs an hour of model use on the same wall.
    if prev.get("backoff_until", 0) > time.time():
        return 3
    carried = json.loads(CHANGES.read_text()).get("profile_events", []) if CHANGES.exists() else []
    now_repos = live()
    old = prev["repos"]
    cache = prev.get("merged_cache", {})
    reported = set(prev.get("reported_dead", []))
    settled = settled_heads()
    seen_prs = heal_seen(prev.get("seen_prs", []), now_repos)
    drift = prev.get("drift", {})          # repo id -> {"since": t, "why": str}
    last_review = prev.get("last_review", {})
    about = prev.get("about_raised", {})    # repo id -> when a turn last left its About box wrong
    work = {}                              # repo name -> {"scope": full|branches, "why": [...]}
    profile = []
    open_now = {}                          # repo name -> the raised PRs' keys

    def add(name, scope, why):
        w = work.setdefault(name, {"scope": "branches", "why": []})
        if scope == "full":
            w["scope"] = "full"
        w["why"].append(why)

    for rid in old.keys() - now_repos.keys():
        profile.append("%s was deleted" % old[rid]["name"])
    for rid, cur in now_repos.items():
        was = old.get(rid)
        name = cur["name"]
        if was is None:
            add(name, "full", "new repo")
            profile.append("%s was added" % name)
            continue
        for field in ("name", "archived", "visibility", "description", "topics", "homepage"):
            if was[field] != cur[field]:
                add(name, "full", "%s changed: %r -> %r" % (field, was[field], cur[field]))
                if field in ("name", "archived", "visibility", "description"):
                    profile.append("%s %s changed" % (name, field))
        if cur["archived"]:
            continue
        wrong = about_faults(cur)
        if not wrong:
            about.pop(rid, None)
        elif time.time() - about.get(rid, 0) >= ABOUT_HOURS * 3600:
            add(name, "full", "About box is wrong: %s" % wrong)
        waiting = waiting_prs(cur, seen_prs)
        if waiting:
            add(name, "branches", "open PRs waiting: " +
                ", ".join("#%d" % n for n in waiting))
            raised = set(waiting)
            open_now[name] = sorted({k for p in cur.get("open_prs", [])
                                     if p["n"] in raised
                                     for k in pr_keys(name, p)})
        if not cur["main"]:
            add(name, "branches", "main branch missing")
        elif was.get("main") and was["main"] != cur["main"] and rid not in drift:
            moved, why = code_moved(name, was["main"], cur["main"])
            if moved:
                drift[rid] = {"since": time.time(), "why": "main moved: %s" % why}
        # A leftover develop branch is work: deleted when main has all of it, else reported once
        # per head.
        dev = cur["branches"].get("develop")
        if dev and "develop@%s" % dev["sha"] not in reported:
            add(name, "branches", "develop branch still there")
            work[name].setdefault("dead", []).append("develop@%s" % dev["sha"])
        if rid in drift and time.time() - last_review.get(rid, 0) >= DRIFT_HOURS * 3600:
            add(name, "full", drift[rid]["why"])
        dead, unlanded = idle_branches(cur, cache, reported, settled)
        if dead:
            add(name, "branches", "dead branches: " + ", ".join(dead))
        if unlanded:
            add(name, "branches", "branches with commits main lacks and no PR: " + ", ".join(unlanded))
        if dead or unlanded:
            work[name].setdefault("dead", []).extend(
                "%s@%s" % (d, cur["branches"][d]["sha"]) for d in dead + unlanded)

    profile = sorted(set(profile + carried))
    if profile:
        for p in PROFILES:
            add(p, "full", "profile recheck: " + "; ".join(profile))

    # Everything not handed to a turn becomes the new baseline now; repos in
    # `work` keep their old entry until the turn is done and `commit` runs.
    names = set(work)
    merged = {rid: (old[rid] if cur["name"] in names and rid in old else cur)
              for rid, cur in now_repos.items()}
    # A deleted repo leaves the baseline here. Only the PRs this check raised are listed, so
    # commit() never marks one it held back for being under PR_AGE_HOURS.
    state = dict(prev, repos=merged, merged_cache=dict(list(cache.items())[-2000:]),
                 drift=drift, about_raised=about, pending_prs=open_now, seen_prs=sorted(seen_prs),
                 at=time.time())
    save(state)
    if not work:
        return 3
    CHANGES.write_text(json.dumps({"at": time.time(), "repos": work,
                                   "profile_events": profile}, indent=1))
    print(json.dumps(work, indent=1))
    return 0


def failed(hours):
    """After a turn that failed: keep its repos pending, but wait before retrying."""
    prev = load()
    prev["backoff_until"] = time.time() + float(hours) * 3600
    save(prev)
    return 0


def commit(names):
    """After a turn: take the live state for the repos it was given."""
    prev = load() or {"repos": {}}
    now_repos = live()
    names = set(names)
    change = json.loads(CHANGES.read_text()) if CHANGES.exists() else {"repos": {}}
    for w in change["repos"].values():
        prev.setdefault("reported_dead", []).extend(w.get("dead", []))
    # The PRs this turn was given count as answered: mark them so they never wake another turn,
    # and drop any no longer open. A PR held back as too new stays waiting.
    pending = prev.pop("pending_prs", {})
    for name in names:
        prev.setdefault("seen_prs", []).extend(pending.get(name, []))
    still_open = {k for r in now_repos.values() for p in r.get("open_prs", [])
                  for k in pr_keys(r["name"], p)}
    seen = heal_seen(prev.get("seen_prs", []), now_repos)
    prev["seen_prs"] = sorted(seen & still_open)
    repos = prev["repos"]
    for rid, cur in now_repos.items():
        was = repos.get(rid)
        if cur["name"] in names or (was and was["name"] in names) or rid not in repos:
            repos[rid] = cur
            prev.setdefault("last_review", {})[rid] = time.time()
            prev.setdefault("drift", {}).pop(rid, None)
            if about_faults(cur):
                prev.setdefault("about_raised", {})[rid] = time.time()
    for rid in list(repos):
        if rid not in now_repos:
            del repos[rid]
    prev["reported_dead"] = sorted(set(prev.get("reported_dead", [])))[-5000:]
    prev.pop("backoff_until", None)
    save(prev)
    CHANGES.unlink(missing_ok=True)
    return 0


def seed():
    repos = live()
    save({"repos": repos, "merged_cache": {}, "reported_dead": [], "drift": {},
          "last_review": {}, "at": time.time(),
          "seen_prs": sorted({k for r in repos.values()
                              for p in r.get("open_prs", [])
                              for k in pr_keys(r["name"], p)})})
    CHANGES.unlink(missing_ok=True)
    print("seeded %s with %d repos and %d open PRs"
          % (STATE, len(load()["repos"]), len(load()["seen_prs"])))
    return 0


if __name__ == "__main__":
    HOME.mkdir(parents=True, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    try:
        sys.exit({"check": lambda: check(), "seed": seed,
                  "commit": lambda: commit(sys.argv[2:]),
                  "failed": lambda: failed(sys.argv[2] if len(sys.argv) > 2 else 6)}[cmd]())
    except RuntimeError as e:
        print("ROUTINE-STATUS: attention the GitHub read failed: %s" % e)
        sys.exit(1)
