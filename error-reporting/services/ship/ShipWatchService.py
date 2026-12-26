#!/usr/bin/env python3
"""Re-runs a failed live-site check on main once; if it fails again, reverts that release by pull
request when it can, else files one `tooling` issue. Commits carry no AI attribution."""
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.expanduser("~/bin"), os.path.join(BASE, os.pardir, "lib")]
import owner_config  # noqa: E402
ship_behind = __import__("ShipBehindService" if os.path.exists(os.path.join(BASE, "ShipBehindService.py")) else "ship_behind")
ship_waiting = __import__("ShipWaitingService" if os.path.exists(os.path.join(BASE, "ShipWaitingService.py")) else "ship_waiting")

SHIP = os.path.expanduser("~/ship")
STATE = os.path.join(SHIP, "watch-state.json")
LOG = os.path.join(SHIP, "watch.jsonl")
WINDOW = 2 * 3600
LOAD_TRIES = 3
LOAD_GAP = 15
LOAD_TIMEOUT = 20
# A home connection loses its route for seconds at a time, so a read that never reached GitHub is
# retried; READ_GAP is seconds, and all tries fit inside one five-minute tick.
READ_TRIES = 3
READ_GAP = 8
# Seconds GitHub may stay unreachable before attention is raised; keep it well under WINDOW so a
# release that broke meanwhile is still read on the next reachable tick.
UNREACHABLE_GRACE = 1800
UNREACHABLE_KEY = "github-unreachable"
UNREADABLE_KEY = "github-unreadable"
DRY = "--dry-run" in sys.argv

# Failures before the request reached GitHub (DNS, route, handshake): safe to retry on any call,
# writes included, since nothing arrived.
TRANSIENT = re.compile(
    r"error connecting to|could not resolve host|temporary failure in name resolution|"
    r"name or service not known|network is unreachable|connection refused|connection reset|"
    r"no route to host|handshake failure|tls handshake timeout|operation timed out",
    re.I)
# GitHub's own faults may follow work GitHub did, so these retry only reads (calls passing `tries`). Never add a 4xx: it
# would hide a real break. A spent rate limit is a 403 that means "not now", so the read waits out the grace unretried.
SERVER_FAULT = re.compile(
    r"http 5\d\d\b|returned error: 5\d\d\b|bad gateway|service unavailable|"
    r"gateway time-?out|internal server error|unexpected eof|i/o timeout",
    re.I)
# gh's rate-limit reply runs past 300 characters with its cause at the front, so all of it is judged.
RATE_LIMITED = re.compile(r"api rate limit exceeded|secondary rate limit|http 429\b", re.I)


class Unreachable(RuntimeError):
    """GitHub could not be read, as against GitHub answering something unwelcome."""


def unreadable(why, read=False):
    """Whether this failure means GitHub could not be read, not an unwelcome answer. A request that never
    got out always counts; a GitHub 5xx counts only on a read, where asking again cannot repeat work."""
    if TRANSIENT.search(why):
        return True
    return bool(read and (SERVER_FAULT.search(why) or RATE_LIMITED.search(why)))


REPOS = """query($o: String!) { repositoryOwner(login: $o) { repositories(first: 100, isArchived: false,
  ownerAffiliations: OWNER) { nodes { nameWithOwner homepageUrl pushedAt deployments { totalCount } } } } }"""


def run(*args, cwd=None, check=True, tries=1):
    """Runs the command. `tries` above one retries a failure before GitHub and on the last raises Unreachable,
    not RuntimeError, so a missing route reads apart from an unwelcome answer. Pass `tries` only for reads."""
    tries = max(1, tries)
    for attempt in range(1, tries + 1):
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=300)
        if not done.returncode:
            return done
        full = (done.stderr or done.stdout).strip()
        why, named = full[:300] if RATE_LIMITED.search(full) else full[-300:], " ".join(args[:3])
        gone = unreadable(full, read=tries > 1)
        if gone and attempt < tries and not RATE_LIMITED.search(full):
            print("%s did not get through (%s); trying again in %gs, %d of %d"
                  % (named, " ".join(why.split()), READ_GAP, attempt + 1, tries), file=sys.stderr)
            time.sleep(READ_GAP)
            continue
        if not check:
            return done
        raise (Unreachable if gone else RuntimeError)("%s: %s" % (named, why))


def gh_json(*args, tries=READ_TRIES):
    """GitHub, except that an `issue` call goes to the ticket queue."""
    return json.loads(run("tickets" if args[0] == "issue" else "gh", *args, tries=tries).stdout or "null")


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
    tickets = owner_config.get("github.tickets")
    title = "ship: %s on %s at %s" % (kind, repo, r["headSha"][:7])
    body = ("The CI run on `main` of %s failed twice and was not reverted.\n\n- Commit: %s (%s)\n- Kind: `%s`\n"
            "- Run: %s\n- Why it was not reverted: %s\n" % (repo, r["headSha"], r["displayTitle"], kind, r["url"], why))
    if DRY:
        print("would open in %s: %s (%s)" % (tickets, title, why))
        return
    run("tickets", "issue", "create", "--repo", tickets, "--label", "tooling", "--title", title, "--body", body)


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
    pushed = run("gh", "api", "repos/%s/branches/%s" % (repo, branch), check=False,
                 tries=READ_TRIES).returncode == 0
    return (open_revert if pushed else push_revert)(repo, r, message, branch)


def push_revert(repo, r, message, branch):
    work = os.path.join(SHIP, "work", repo.split("/")[1])
    if os.path.isdir(os.path.join(work, ".git")):
        run("git", "fetch", "--prune", "origin", cwd=work, tries=READ_TRIES)
    else:
        os.makedirs(os.path.dirname(work), exist_ok=True)
        run("gh", "repo", "clone", repo, work, tries=READ_TRIES)
    run("git", "checkout", "-q", "-B", branch, "origin/main", cwd=work)
    who = ["-c", "user.name=" + owner_config.get("user.git_name"), "-c", "user.email=" + owner_config.get("user.git_email")]
    if run("git", *who, "revert", "--no-edit", r["headSha"], cwd=work, check=False).returncode:
        run("git", "revert", "--abort", cwd=work, check=False)
        return "the revert conflicts"
    run("git", "push", "-u", "origin", branch, cwd=work)
    return open_revert(repo, r, message, branch)


def open_revert(repo, r, message, branch):
    line = run("sh", os.path.expanduser("~/.claude/hooks/git-commit-guard.sh"), "system-line", check=False).stdout
    body = ("Why: The live site broke when this change went out, so it is taken back out.\n\nIt undoes %s (%s).\n\n%s\n\n"
            "Run: %s\n\n%s" % (r["headSha"], r["displayTitle"], message, r["url"], line))
    url = run("gh", "pr", "create", "--repo", repo, "--base", "main", "--head", branch,
              "--title", 'Revert "%s"' % r["displayTitle"], "--body", body).stdout.strip()
    merged = run("gh", "pr", "merge", "--auto", "--squash", url, check=False)
    if merged.returncode:
        return "the revert pull request %s is open but auto-merge was refused: %s" % (url, merged.stderr.strip()[-200:])
    return None


def site_host(url):
    """The bare host of a repo's website field, or "" when it has none."""
    return (urllib.parse.urlsplit(url if "//" in url else "https://" + url).hostname or "").lower() if url else ""


def not_ours():
    """The hosts `sites.ignore_hosts` in jobs.json says are not the owner's to serve, such as a Steam or npm
    page a website field points at. Job Watch's list is read, so it is written down only once."""
    for path in (os.path.join(BASE, os.pardir, os.pardir, "constants", "jobs", "jobs.json"),
                 os.path.expanduser("~/job-watch/jobs.json")):
        try:
            with open(path) as handle:
                return set(json.load(handle)["sites"]["ignore_hosts"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return set()


def ours(host, ignored, served):
    """Whether this repo's host is one to load after its own release. Disqualified: no website field, a host
    `jobs.json` says is not ours, or one another repo records deployments for (that release puts it out)."""
    if not host:
        return False
    bare = host[4:] if host.startswith("www.") else host
    if any(bare == i or bare.endswith("." + i) for i in ignored):
        return False
    # TaylorURL/.github naming www.taylorurl.com is a shared workflow repo rather than the site.
    return bare not in served


def load(host):
    """Loads the address a visitor uses, a few times over. Returns None when it answered, else why not."""
    why = "it was never tried"
    for attempt in range(LOAD_TRIES):
        if attempt:
            time.sleep(LOAD_GAP)
        request = urllib.request.Request("https://%s/" % host, headers={
            "User-Agent": "ship-watch/1.0", "Accept": "text/html,*/*", "Cache-Control": "no-cache"})
        try:
            with urllib.request.urlopen(request, timeout=LOAD_TIMEOUT) as answer:
                body = answer.read(4096)
            if answer.status != 200:
                why = "it answered %d" % answer.status
            elif not body.strip():
                why = "it answered 200 with an empty body"
            else:
                return None
        except urllib.error.HTTPError as error:
            why = "it answered %d" % error.code
        except (urllib.error.URLError, OSError, ValueError) as error:
            why = "it could not be reached: %s" % error
    return "over %d tries %s" % (LOAD_TRIES, why)


def unloaded_ticket(repo, r, host, why):
    """One open issue a repo: a host that stays down would otherwise file one on every release."""
    tickets = owner_config.get("github.tickets")
    title = "ship: live load of %s failed after a release of %s" % (host, repo)
    body = ("%s records no deployment on GitHub, so the live check in its own run passes at once without "
            "loading anything and Ship Watch loads the site directly instead. It did not answer.\n\n"
            "- Site: https://%s/\n- Commit: %s (%s)\n- Run: %s\n- What happened: %s\n\n"
            "Either the release is broken and belongs reverted, or the host's GitHub integration should be "
            "connected so the repo's own run waits on a real deployment.\n"
            % (repo, host, r["headSha"], r["displayTitle"], r["url"], why))
    if DRY:
        print("would open in %s: %s (%s)" % (tickets, title, why))
        return
    open_already = gh_json("issue", "list", "--repo", tickets, "--state", "open", "--label", "tooling",
                           "-L", "50", "--search", '"live load of %s" in:title' % host, "--json", "number")
    if open_already:
        print("%s already has an open issue, not opening another" % host)
        return
    run("tickets", "issue", "create", "--repo", tickets, "--label", "tooling", "--title", title, "--body", body)


def unrecorded_release(state, repo, r, host):
    """A green run on main for a repo with no deployment record: load the site the run did not load."""
    # The load is a plain GET, so a dry run makes it too and reports what it got; only filing is held back.
    why = load(host)
    if DRY:
        print("loaded https://%s/ after %s on %s: %s" % (host, r["headSha"][:7], repo, why or "it answered"))
    if why is None:
        return record(state, repo, r, "ship:unrecorded", "live", "done")
    unloaded_ticket(repo, r, host, why)
    record(state, repo, r, "ship:unrecorded", "unloaded", "done")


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


def watch(state, repo, host=""):
    listed = run("gh", "run", "list", "-R", repo, "-w", "CI", "-b", "main", "-e", "push", "-L", "20", "--json",
                 "databaseId,conclusion,status,headSha,createdAt,attempt,url,displayTitle", check=False,
                 tries=READ_TRIES)
    if "could not find any workflows" in listed.stderr:
        return
    if listed.returncode:
        why = listed.stderr.strip()
        raise (Unreachable if unreadable(why, read=True) else RuntimeError)(why[:300] if RATE_LIMITED.search(why) else why[-300:])
    runs = json.loads(listed.stdout)
    runs.sort(key=lambda x: x["createdAt"], reverse=True)
    for r in runs:
        if time.time() - stamp(r["createdAt"]) > WINDOW or r["status"] != "completed":
            continue
        seen = state.get(str(r["databaseId"]), {})
        if host and not seen and r["conclusion"] == "success":
            unrecorded_release(state, repo, r, host)
        elif not seen and r["conclusion"] == "failure":
            if not DRY:
                run("gh", "run", "rerun", str(r["databaseId"]), "--failed", "-R", repo)
            record(state, repo, r, "", "rerun", "rerun")
        elif seen.get("stage") == "rerun" and r["attempt"] > 1:
            if r["conclusion"] == "success":
                record(state, repo, r, "", "flake", "done")
            elif r["conclusion"] == "failure":
                second_failure(state, repo, r, runs)


def mark_unreachable(state):
    """Notes that this tick could not read GitHub, and returns how long the outage has run."""
    was = state.get(UNREACHABLE_KEY) or {}
    since = was.get("since") or time.time()
    if not DRY:
        state[UNREACHABLE_KEY] = {"at": time.time(), "since": since}
        save_state(state)
    return time.time() - since


def track_unreadable(state, unreadable_now):
    """Keeps, per repo, how long its runs have gone unread, and returns the ones past the grace. A 5xx, or
    one repo unreachable while others read fine, is that repo's trouble, so each carries its own clock."""
    now = time.time()
    # Only a tick that read something winds the clock, so a route outage leaves no repo holding the blame.
    was = (state.get(UNREADABLE_KEY) or {}).get("repos") or {}
    repos = {repo: was.get(repo) or now for repo in unreadable_now}
    if not DRY:
        if repos:
            state[UNREADABLE_KEY] = {"at": now, "repos": repos}
            save_state(state)
        elif state.pop(UNREADABLE_KEY, None) is not None:
            save_state(state)
    # A blip is named and left ok; unread past the grace, its releases went unwatched long enough to raise.
    return sorted(((repo, now - since) for repo, since in repos.items()
                   if now - since > UNREACHABLE_GRACE), key=lambda pair: -pair[1])


def mark_reachable(state):
    """Clears the mark after a tick that did read GitHub, so the grace starts from the next outage."""
    if state.pop(UNREACHABLE_KEY, None) is not None and not DRY:
        save_state(state)


def plain_wait(seconds):
    """A wait in whole minutes, for a line a person reads."""
    minutes = int(seconds // 60)
    return "under a minute" if minutes < 1 else "%d minute%s" % (minutes, "" if minutes == 1 else "s")


def unreachable_status(state, did, why):
    """The status line for a tick that could not read GitHub: inside the grace named and left ok (a short
    loss of route is normal, the next tick five minutes away); past it, releases went unwatched: attention."""
    waited = mark_unreachable(state)
    # gh's connection error is two lines, and routine-deliver.py reads the lines after a status
    # line as the rest of its sentence, so the reason is squashed onto one.
    why = " ".join(str(why).split())[:200]
    if waited > UNREACHABLE_GRACE:
        print("ROUTINE-STATUS: attention GitHub has not been reachable for %s, so no release has been "
              "watched in that time: %s" % (plain_wait(waited), why))
    else:
        print("ROUTINE-STATUS: ok %s - GitHub was not reachable this run: %s" % (did, why))


def main():
    os.makedirs(SHIP, exist_ok=True)
    state = load_state()
    nodes = []
    for owner in owner_config.get("github.owners") or []:
        try:
            found = gh_json("api", "graphql", "-f", "query=" + REPOS, "-f", "o=" + owner)
        except Unreachable as error:
            # Every other read needs the repo list; without this, a brief lost route ends the run
            # with no status line, which the runner reads as a crash.
            return unreachable_status(state, "nothing was watched", error)
        nodes += found["data"]["repositoryOwner"]["repositories"]["nodes"]
    ignored = not_ours()
    served = {site_host(n["homepageUrl"]) for n in nodes if n["deployments"]["totalCount"]}
    served = {h[4:] if h.startswith("www.") else h for h in served if h}
    # A repo built and served from another repository is put out by that repository's deploy, so loading its
    # website field answers off the last build pushed across: the pair ShipBehindService reads is the proof.
    built_away = set(owner_config.get("github.elsewhere") or {})
    repos = []
    # A repo with no deployment and no site to load still releases on main (intelligence's merges install
    # routine files on Sunday), so one pushed inside the window is watched for a red run too.
    recent = time.time() - WINDOW - 600
    pushed = {n["nameWithOwner"] for n in nodes if n.get("pushedAt") and stamp(n["pushedAt"]) > recent}
    by_push = 0
    for n in nodes:
        # A repo with no deployment record is watched too, and its site is loaded here by hand:
        # the live check in its own run waits for a deployment that never arrives and passes at once.
        host = "" if n["deployments"]["totalCount"] or n["nameWithOwner"] in built_away else site_host(n["homepageUrl"])
        host = host if ours(host, ignored, served) else ""
        if n["deployments"]["totalCount"] or host:
            repos.append((n["nameWithOwner"], host))
        elif n["nameWithOwner"] in pushed:
            repos.append((n["nameWithOwner"], ""))
            by_push += 1
    failed = read = 0
    unreadable_now = {}
    for repo, host in repos:
        try:
            watch(state, repo, host)
            read += 1
        except Unreachable as error:
            unreadable_now[repo] = str(error)
            print("%s: %s" % (repo, error), file=sys.stderr)
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            failed += 1
            print("%s: %s" % (repo, error), file=sys.stderr)
    gone = len(unreadable_now)
    # routine-deliver.py closes this routine's ticket only on a run whose log it reads as ok, and
    # that takes a status line; a repo whose runs could not be read is the one thing worth raising.
    did = "watched %d repos, %d of them loaded directly and %d only because they were pushed lately" % (
        len(repos), sum(1 for _, h in repos if h), by_push)
    # Every repo gone at once means the route is down or the rate limit spent, so it takes the same grace.
    # Distinct names: one repo under two owners in the settings is one read.
    if repos and gone == len({repo for repo, _ in repos}):
        return unreachable_status(state, did, "none of the %d repos could be read: %s" % (gone, min(unreadable_now.values())))
    # A rate limit spent mid-tick fails every compare as well; the build pairs are compared next tick.
    spent = any(RATE_LIMITED.search(why) for why in unreadable_now.values())
    behind, uncompared = ([], "") if spent else ship_behind.behind_builds(run, gh_json, DRY)
    did, failed = did + ship_behind.summary(behind, uncompared), failed + bool(uncompared)
    try:
        waiting = None if spent else ship_waiting.waiting_prs(run, gh_json, DRY, state)
    except (Unreachable, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        waiting, failed = None, failed + 1
        print("waiting pull requests: %s" % error, file=sys.stderr)
    did += ship_waiting.summary(waiting)
    if waiting is not None and not DRY:
        save_state(state)
    mark_reachable(state)
    # Only a tick that read a repo can say the ones it could not read are the repos' own doing.
    stuck = track_unreadable(state, unreadable_now) if read else []
    if failed:
        print("ROUTINE-STATUS: attention %s, and %d could not be read" % (did, failed))
    elif stuck:
        print("ROUTINE-STATUS: attention %s, and GitHub has not answered about %s, so no release of "
              "%s has been watched in that time"
              % (did, ", ".join("%s for %s" % (repo, plain_wait(waited)) for repo, waited in stuck),
                 "them" if len(stuck) > 1 else "it"))
    elif gone:
        print("ROUTINE-STATUS: ok %s, and %d could not be reached this run" % (did, gone))
    else:
        print("ROUTINE-STATUS: ok " + did)


if __name__ == "__main__":
    main()
