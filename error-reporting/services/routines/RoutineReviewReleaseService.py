"""The release system's week, counted from GitHub and this Pi, and the ship issues it settles."""
import collections
import datetime
import json
import os
import re
import subprocess

import RoutineReviewStateService as review_state
from RoutineReviewStateService import HOME, UNREAD, jsonl, keep_nights, sh

SHIP = HOME + "/ship"
SHARED = "TaylorURL/.github"
# The review's prompt gives each open ship issue two nights; one older than this has been read by both.
SHIP_WAIT_HOURS = 48
# A ship issue carrying any of these is already in a queue, or held by the approval gate, so it is not raised.
SHIP_HELD = {"tooling", "in-progress", "unresolved", "needs-approval"}
# These are read for the recap. The two release scripts' caps are also held at the door, by the
# installer's manifest check, which fails a pull request that pushes either file past its cap, so the
# same two figures are written in both places and move together. Each is what that script is plus a
# little room; 250 was a figure neither had ever been under, and a cap nothing was ever held to
# counted for nothing.
CAPS = [("SHIP.md lines", SHIP + "/SHIP.md", 90), ("lessons.md lessons", SHIP + "/lessons.md", 20),
        ("ship-watch.py lines", HOME + "/bin/ship-watch.py", 470),
        ("ship-janitor.py lines", SHIP + "/ship-janitor.py", 540)]
# GitHub refuses these as one query ("Resource limits for this query exceeded" or a 502), every
# time; asked a page at a time they work, so they are paginated and each page retried.
REPOS_A_PAGE = 10
PULLS_A_PAGE = 25
PAGES = 60
GRAPHQL_TRIES = 3
INVENTORY = """query($o: String!, $since: GitTimestamp!, $after: String) { repositoryOwner(login: $o) {
  repositories(first: %d, after: $after, isArchived: false, ownerAffiliations: OWNER) {
  pageInfo { hasNextPage endCursor } nodes { nameWithOwner
  develop: ref(qualifiedName: "refs/heads/develop") { name }
  ci: object(expression: "main:.github/workflows/ci.yml") { oid }
  main: object(expression: "main") { ... on Commit { history(since: $since, first: 30) { nodes { oid
    checkSuites(first: 3) { nodes { workflowRun { event } checkRuns(first: 1, filterBy: {checkName: "check",
      conclusions: [FAILURE], checkType: LATEST}) { nodes { annotations(first: 3) { nodes { title } } } } } } } } } } } } } }""" % REPOS_A_PAGE
PULLS = """query($q: String!, $after: String) { search(query: $q, type: ISSUE, first: %d, after: $after) {
  pageInfo { hasNextPage endCursor } nodes { ... on PullRequest { repository { nameWithOwner } number title
  createdAt mergedAt commits(last: 20) { nodes { commit { checkSuites(first: 5) { nodes { workflowRun { event }
  checkRuns(filterBy: {checkName: "check", conclusions: [FAILURE], checkType: ALL}) { totalCount } } } } } } } } } }""" % PULLS_A_PAGE
SHARED_TREE = """{ repository(owner: "TaylorURL", name: ".github") { object(expression: "main:ship") {
  ... on Tree { entries { object { ... on Blob { text } } } } } } }"""


def gh_reason(stderr):
    """Why gh refused, in one readable line: its GraphQL error repeated once per failed node is collapsed, and
    a long reason is cut at its end on a space, never at its start (the status line would begin mid-word)."""
    seen, parts = set(), []
    # gh puts its own name once in front of the whole message, so it is taken off before the repeats are
    # counted; the caller already says which reading failed.
    for part in re.split(r"(?<=\.)\s+", " ".join((stderr or "").split()).removeprefix("gh: ")):
        if part and part.lower() not in seen:
            seen.add(part.lower())
            parts.append(part)
    reason = " ".join(parts) or "gh gave no reason"
    if len(reason) <= 200:
        return reason
    head = reason[:197]
    return (head.rsplit(" ", 1)[0] if " " in head else head).rstrip(" ,.;:") + "..."


def gh_graphql(query, **values):
    """One query, asked up to GRAPHQL_TRIES times. GitHub's 502 for a costly page is usually not repeated,
    and every reading here only reads, so asking again cannot double anything."""
    args = ["gh", "api", "graphql", "-f", "query=" + query]
    for key, value in values.items():
        args += ["-f", "%s=%s" % (key, value)]
    reason = "gh was never run"
    for _ in range(GRAPHQL_TRIES):
        done = subprocess.run(args, capture_output=True, text=True, timeout=180)
        if not done.returncode:
            return json.loads(done.stdout)["data"]
        reason = gh_reason(done.stderr)
    raise RuntimeError("%s (asked %d times)" % (reason, GRAPHQL_TRIES))


def gh_pages(query, path, **values):
    """Every node of a paginated query, following `path` to the connection. Running out of pages raises rather
    than returning part: a short count reads as a real fall in the week's figures, a raise as unknown in Unread."""
    found, after = [], None
    for _ in range(PAGES):
        page = gh_graphql(query, **dict(values, **({"after": after} if after else {})))
        for key in path:
            page = page[key]
        found += [n for n in page["nodes"] if n]
        if not page["pageInfo"]["hasNextPage"]:
            return found
        after = page["pageInfo"]["endCursor"]
    raise RuntimeError("%s runs past %d pages, so the count would be short" % (".".join(path), PAGES))


def search_pulls(query):
    return gh_pages(PULLS, ("search",), q=query)


def reading(facts, key, read):
    """One reading; a failure leaves it None, which prints as unknown."""
    try:
        facts[key] = read()
    except Exception as error:  # noqa: BLE001  any failure is the same "unknown"
        facts[key] = None
        facts.setdefault("_why", []).append("%s: %s" % (key, str(error)[:150]))
        UNREAD.append("%s: %s" % (key, str(error)[:150]))


def release_system(put):
    """Counted facts about shipping for the last 7 days, and the nights before for a trend."""
    owners = json.loads(sh("python3 %s/bin/owner_config.py get github.owners" % HOME) or "[]")
    tickets = sh("python3 %s/bin/owner_config.py get github.tickets" % HOME)
    now = datetime.datetime.now(datetime.timezone.utc)
    since = (now - datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    users = " ".join("user:" + o for o in owners)
    f, lists = {}, {}

    def inventory():
        caller = sh("gh api repos/%s/contents/ship/caller.yml --jq .sha" % SHARED)
        if not caller:
            raise RuntimeError("the caller file could not be read")
        repos = []
        for owner in owners:
            repos += gh_pages(INVENTORY, ("repositoryOwner", "repositories"), o=owner, since=since)
        kinds = collections.Counter()
        for repo in repos:
            for commit in ((repo.get("main") or {}).get("history") or {}).get("nodes", []):
                for suite in commit["checkSuites"]["nodes"]:
                    if (suite.get("workflowRun") or {}).get("event") != "push":
                        continue
                    for check in suite["checkRuns"]["nodes"]:
                        titles = [a["title"] for a in check["annotations"]["nodes"] if (a["title"] or "").startswith("ship:")]
                        kinds[titles[0] if titles else "no ship: annotation"] += 1
        lists["develop"] = [r["nameWithOwner"] for r in repos if r["develop"]]
        lists["drifted"] = [r["nameWithOwner"] for r in repos if (r["ci"] or {}).get("oid") != caller]
        lists["kinds"] = dict(kinds)
        return repos
    reading(f, "repos", inventory)
    if f["repos"] is not None:
        f["develop"], f["drifted"] = len(lists["develop"]), len(lists["drifted"])
        f["failed_push"] = sum(lists["kinds"].values())
        f["smoke"], f["deploy"] = lists["kinds"].get("ship:smoke", 0), lists["kinds"].get("ship:deploy", 0)

    def pulls():
        found = search_pulls("is:pr base:main updated:>=%s %s" % (since[:10], users))
        merged = [p for p in found if p["mergedAt"] and p["mergedAt"] >= since]
        waits = sorted((datetime.datetime.fromisoformat(p["mergedAt"][:-1]) -
                        datetime.datetime.fromisoformat(p["createdAt"][:-1])).total_seconds() / 60 for p in merged)
        f["merged"] = len(merged)
        f["median_min"] = round(waits[len(waits) // 2]) if waits else 0
        f["reverts"] = sum(1 for p in merged if p["title"].startswith('Revert "'))
        f["red_checks"] = sum(s["checkRuns"]["totalCount"] for p in found for c in p["commits"]["nodes"]
                              for s in c["commit"]["checkSuites"]["nodes"]
                              if (s.get("workflowRun") or {}).get("event") == "pull_request")
    reading(f, "pulls", pulls)

    def open_pulls():
        day_ago = (now - datetime.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lists["open_old"] = ["%s#%d %s (opened %s)" % (p["repository"]["nameWithOwner"], p["number"], p["title"],
                             p["createdAt"][:10]) for p in search_pulls("is:pr is:open base:main " + users)
                             if p["createdAt"] < day_ago]
        return len(lists["open_old"])
    reading(f, "open_old", open_pulls)

    def watch():
        # The watch writes its file at its first action, so no file yet is a week with none.
        path = SHIP + "/watch.jsonl"
        acts = collections.Counter(a["action"] for a in (jsonl(path) if os.path.exists(path) else [])
                                   if a["at"] >= since)
        f.update({"reruns": acts["rerun"], "flakes": acts["flake"], "watch_reverts": acts["reverted"],
                  "tickets": acts["ticket"]})
    reading(f, "watch", watch)

    def janitor():
        night = json.load(open(SHIP + "/janitor.json"))
        f.update({"pushed": len(night["pushed"]), "swept": len(night["swept"]), "left": len(night["left"])})
        lists["janitor"] = "run %s; unreachable: %s" % (night["at"], ", ".join(night["unreachable"]) or "none")
    reading(f, "janitor", janitor)

    def issues():
        found = json.loads(subprocess.run(["tickets", "issue", "list", "-R", tickets, "-l", "ship", "--state", "open",
                           "--json", "number,title,createdAt,labels"], capture_output=True, text=True, timeout=60,
                           check=True).stdout)
        lists["covered"], lists["raised"], still = [], [], []
        waited = (now - datetime.timedelta(hours=SHIP_WAIT_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for i in found:
            why = ship_issue_covered(tickets, i["number"])
            if why and close_covered(tickets, i["number"], why):
                lists["covered"].append("#%d %s: %s" % (i["number"], i["title"], why))
                continue
            still.append(i if not why else dict(i, title=i["title"] + " (covered, but the close failed)"))
            held = {label["name"] for label in i["labels"]} & SHIP_HELD
            if i["createdAt"] < waited and not held and raise_waiting(tickets, i["number"], i["createdAt"]):
                lists["raised"].append("#%d %s (opened %s)" % (i["number"], i["title"], i["createdAt"][:10]))
        f["ship_raised"] = len(lists["raised"])
        lists["issues"] = ["#%d %s" % (i["number"], i["title"]) for i in still]
        return len(still)
    reading(f, "ship_issues", issues)

    def sizes():
        out = []
        for label, path, cap in CAPS:
            lines = open(path).read().splitlines()
            out.append((label, sum(1 for l in lines if l.startswith("- ")) if "lessons" in label else len(lines), cap))
        tree = gh_graphql(SHARED_TREE)["repository"]["object"]["entries"]
        out.append(("%s ship/ lines" % SHARED, sum((e["object"] or {}).get("text", "").count("\n") for e in tree), 450))
        prompt = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "routine-review.prompt.md")).read()
        section = re.search(r"^## Release system\n(.*?)(?=^## |\Z)", prompt, re.M | re.S)
        out.append(("prompt's Release system lines", section.group(1).strip().count("\n") + 1, 40))
        return out
    reading(f, "sizes", sizes)

    keys = ["merged", "median_min", "red_checks", "failed_push", "smoke", "deploy", "reverts", "reruns", "flakes",
            "watch_reverts", "tickets", "open_old", "develop", "drifted", "pushed", "swept", "left", "ship_issues",
            "ship_raised"]
    today = dict({k: f.get(k) for k in keys}, night=datetime.date.today().isoformat())
    past = keep_nights(SHIP + "/history.jsonl", today)
    week = past[-7:][::-1]
    shown = lambda v: "unknown" if v is None else str(v)  # noqa: E731
    put("\n## Release system, last 7 days, counted from GitHub and this Pi\n")
    put("Each line: today, then the nights before, newest first (%s).\n" % (
        ", ".join(h["night"][5:] for h in week) or "no earlier nights yet"))
    for k in keys:
        put("- %s: **%s** | %s" % (k, shown(f.get(k)), ", ".join(shown(h.get(k)) for h in week) or "-"))
    put("\npushed_7d (rescued by the janitor, tonight and the 6 nights before): %s" % (
        "unknown" if f.get("pushed") is None else f["pushed"] + sum(h.get("pushed") or 0 for h in past[-6:])))
    put("\nFailed push runs on main by kind: %s" % (
        "unknown" if "kinds" not in lists else ", ".join("%s %d" % kv for kv in lists["kinds"].items()) or "none"))
    put("Janitor: %s" % lists.get("janitor", "unknown"))
    for title, key in (("Pull requests into main open over 24 hours", "open_old"), ("Repos with a develop branch",
                       "develop"), ("Repos whose ci.yml is not the caller file", "drifted"),
                       ("Open ship issues in " + tickets, "issues"),
                       ("Ship issues closed tonight because a landed change names them", "covered"),
                       ("Ship issues left open past their two nights, put in the Error Monitor's queue tonight",
                        "raised")):
        put("\n%s:\n%s" % (title, "\n".join("- " + x for x in lists[key]) or "- none" if key in lists else "- unknown"))
    put("\nSizes against caps:")
    for label, size, cap in f["sizes"] or []:
        put("- %s: %d of %d%s" % (label, size, cap, " (AT OR OVER CAP)" if size >= cap else ""))
    if f["sizes"] is None:
        put("- unknown")
    for why in f.get("_why", []):
        put("- could not read %s" % why)


def ship_issue_covered(tickets, number):
    """Why an open ship issue is already done, or None: the installed lessons.md names it, or a merged pull
    request that changed the release procedure names it. The review may not close tickets, so this does."""
    try:
        text = open(SHIP + "/lessons.md").read()
    except OSError:
        text = ""
    if any(int(n) == number and pre in ("", "ticket ", "intelligence#", tickets + "#", "#")
           for pre, n in re.findall(r"(ticket |[\w./-]*#)(\d+)", text)):
        return "a lesson in lessons.md names it"
    named = r"(?<!\w)(?:ticket |#)%d(?!\d)" % number
    for repo, root in ((tickets, "error-reporting/services/ship/"), (SHARED, "ship/")):
        found = json.loads(subprocess.run(["gh", "pr", "list", "-R", repo, "--state", "merged", "--limit", "20", "--search",
                                           '"ticket %d" in:body' % number, "--json", "url,body,files"],
                                          capture_output=True, text=True, timeout=60, check=True).stdout)
        for pr in found:
            if re.search(named, pr["body"]) and any(f["path"].startswith(root) for f in pr["files"]):
                return "%s changed the release procedure and names it" % pr["url"]
    return None


def raise_waiting(tickets, number, opened):
    """Labels a ship issue the review left open past its two nights `tooling`, so the Error Monitor works it.
    The label is what keeps it from being raised again; False leaves it for the next night to try."""
    if not review_state.WRITING:
        return False
    done = subprocess.run(["tickets", "issue", "edit", str(number), "-R", tickets, "--add-label", "tooling"],
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        return False
    subprocess.run(["tickets", "issue", "comment", str(number), "-R", tickets, "--body",
                    "Open since %s, past the two nights the nightly review has to turn a ship issue into a lesson, "
                    "a rule or a close, so the review's facts script put it in the Error Monitor's queue: fix what "
                    "it names where the problem gets in, or close it with the reason." % opened[:10]],
                   capture_output=True, text=True, timeout=60)
    return True


def close_covered(tickets, number, why):
    """Close a covered ship issue with the reason; False leaves it on the open list for the next night."""
    done = subprocess.run(["tickets", "issue", "close", str(number), "-R", tickets, "--comment",
                           "Closed by the nightly review's facts script: %s." % why],
                          capture_output=True, text=True, timeout=60)
    return done.returncode == 0
