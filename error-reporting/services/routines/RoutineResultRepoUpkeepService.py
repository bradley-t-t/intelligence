"""How much of Repo Upkeep's goal was due and met: the standard items on every repo."""


def repo_upkeep(now):
    """Due is five standard items for every repo on bradley-t-t and in the TaylorURL org that is not
    archived (GitHub makes an archived repo read-only, so the routine cannot change it), under 26 hours old (the same
    allowance its branches get, so a repo made that day is no shortfall) or left out by NOT_HIS, plus the TaylorURL
    profile README. Per repo: (1) branches - no branch other than main that is a day old (26 hours,
    allowing for the hourly run) with no open PR and every commit already in main, and none holding
    commits main lacks unless reported-branches.md settles it by name and head SHA, and main is the
    default; (2) pull requests - every PR open over 26 hours is on auto-merge (under 48 hours old) or
    has its line in reported-prs.md by number or dependabot family, and no dependabot bump that is
    CLEAN, green, inside its major and touching only manifests or workflows sits without auto-merge;
    (3) check file - main's .github/workflows/ci.yml is byte-identical to TaylorURL/.github's
    ship/caller.yml and there is no attribution.yml; (4) delete-branch-on-merge is on; (5) About box -
    a one-line description with no trailing period, 3-6 topics, a top-level package.json or
    pyproject.toml description equal to it, and a gaming repo kept private. The profile: it links every
    public non-archived repo of its owner, every link names a live non-archived repo by its current
    name, it links no gaming repo, has at least two spoilers, and has no em dash or centering. Met is the units in order when counted, read live
    from GitHub; an unreadable answer raises."""
    import json, re, subprocess, sys, time
    from datetime import datetime, timezone

    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    t_now = now.timestamp()
    if abs(time.time() - t_now) > 3600:
        raise RuntimeError("live GitHub state cannot be read as of %s" % now.isoformat())

    GRACE_H = 26           # snapshot.py holds branches and PRs back 24 hours, the run is hourly
    AUTOMERGE_STUCK_H = 48
    OWNERS = ["bradley-t-t", "TaylorURL"]
    PROFILE_REPOS = {"TaylorURL": "TaylorURL/.github"}
    GAMING = {"game-mod", "prison-architect-mod", "stellaris-mod", "steam-workshop",
              "kerbal-space-program", "kos", "oldschool-runescape", "osrs", "runelite"}
    HOME = "/home/sunday/repo-upkeep"
    TRANSIENT = re.compile(r"HTTP 5\d\d|bad gateway|timed out|timeout|\bEOF\b|connection reset|"
                           r"something went wrong|submitted too quickly|i/o timeout", re.I)
    DEPENDABOT_TAIL = re.compile(
        r"-(?:v?\d[\w.+]*(?:-[0-9A-Za-z.+]+)*|(?=[\da-f]*\d)[\da-f]{8,})\Z")
    MANIFEST = re.compile(r"(^|/)(package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|"
                          r"pyproject\.toml|uv\.lock|requirements[^/]*\.txt|Cargo\.toml|Cargo\.lock)$")
    ACTION_FILE = re.compile(r"^\.github/(workflows/[^/]+|actions/[^/]+/action\.ya?ml)$")
    BUMP = re.compile(r"(?:Bumps?|Updates?)\s+`?([^`\s]+)`?\s+from\s+v?([0-9][\w.+-]*)\s+to\s+"
                      r"v?([0-9][\w.+-]*)", re.I)

    def age_h(stamp):
        when = datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return (t_now - when.timestamp()) / 3600

    def gh_graphql(query, **vars_):
        args = ["gh", "api", "graphql", "-f", "query=" + query]
        for k, v in vars_.items():
            if v is not None:
                args += ["-F", "%s=%s" % (k, v)]
        for attempt in range(3):
            try:
                out = subprocess.run(args, capture_output=True, text=True, timeout=90)
            except subprocess.TimeoutExpired:
                err = "gh timed out"
            else:
                if out.returncode == 0:
                    data = json.loads(out.stdout)
                    if data.get("errors"):
                        raise RuntimeError("GitHub GraphQL errors: %s" % str(data["errors"])[:300])
                    return data["data"]
                err = out.stderr.strip()[:300]
                if not TRANSIENT.search(err):
                    raise RuntimeError("gh failed: %s" % err)
            time.sleep(5 * (attempt + 1))
        raise RuntimeError("gh failed after 3 tries: %s" % err)

    def read_home(name):
        with open("%s/%s" % (HOME, name), errors="ignore") as f:
            return f.read()

    REPOS_Q = """
query($login:String!, $cursor:String) {
  repositoryOwner(login:$login) {
    repositories(first:25, after:$cursor, ownerAffiliations:OWNER) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner createdAt isArchived isPrivate description deleteBranchOnMerge
        defaultBranchRef { name }
        repositoryTopics(first:30) { totalCount nodes { topic { name } } }
        ci: object(expression:"main:.github/workflows/ci.yml") { ... on Blob { oid } }
        wf: object(expression:"main:.github/workflows") { ... on Tree { entries { name } } }
        pkg: object(expression:"main:package.json") { ... on Blob { text } }
        py: object(expression:"main:pyproject.toml") { ... on Blob { text } }
        pullRequests(states:OPEN, first:50) {
          pageInfo { hasNextPage }
          nodes {
            number headRefName createdAt title body author { login }
            autoMergeRequest { enabledAt } mergeStateStatus
            statusCheckRollup { state }
            files(first:100) { pageInfo { hasNextPage } nodes { path } }
          }
        }
        refs(refPrefix:"refs/heads/", first:100) {
          pageInfo { hasNextPage }
          nodes { name target { oid ... on Commit { committedDate } }
                  compare(headRef:"main") { behindBy } }
        }
      }
    }
  }
}"""
    repos = []
    for login in OWNERS:
        cursor = None
        while True:
            page = gh_graphql(REPOS_Q, login=login, cursor=cursor)["repositoryOwner"]["repositories"]
            repos.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
    # A repo the standard leaves out (NOT_HIS in PersonalReposService.py, the conventions skill) is in no unit of this goal.
    sys.path.insert(0, HOME)
    from snapshot import not_his
    repos = [r for r in repos if not not_his(r["nameWithOwner"])]
    if len(repos) < 10:
        raise RuntimeError("GitHub listed only %d repos" % len(repos))
    for r in repos:
        if r["refs"]["pageInfo"]["hasNextPage"] or r["pullRequests"]["pageInfo"]["hasNextPage"]:
            raise RuntimeError("%s has more branches or PRs than one read covers" % r["nameWithOwner"])

    side = gh_graphql("""{
  caller: repository(owner:"TaylorURL", name:".github") {
    object(expression:"main:ship/caller.yml") { ... on Blob { oid } } }
  pt: repository(owner:"TaylorURL", name:".github") {
    object(expression:"HEAD:profile/README.md") { ... on Blob { text } } }
}""")
    caller_oid = (side["caller"]["object"] or {}).get("oid")
    if not caller_oid:
        raise RuntimeError("TaylorURL/.github ship/caller.yml could not be read")
    profiles = {"TaylorURL": (side["pt"]["object"] or {}).get("text")}

    # The routine's own settled records, on Sunday. Unreadable means unknown, never "nothing settled".
    branches_md = read_home("reported-branches.md")
    prs_md = read_home("reported-prs.md")
    settled_branches = set()
    for m in re.finditer(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s+(\S+),\s+head\s+([0-9a-f]{7,40})\b",
                         branches_md, re.M):
        settled_branches.add((m.group(1), m.group(2), m.group(3)))
    reported_prs, reported_families = set(), set()
    for line in prs_md.splitlines():
        m = re.match(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s+#(\d+)", line)
        if not m:
            continue
        reported_prs.add((m.group(1), int(m.group(2))))
        b = re.search(r"branch\s+(dependabot/\S+?)[,\s]", line + " ")
        if b:
            reported_families.add((m.group(1), DEPENDABOT_TAIL.sub("", b.group(1))))

    def family(head):
        return DEPENDABOT_TAIL.sub("", head) if head.startswith("dependabot/") else ""

    def major(v):
        m = re.match(r"\d+", v)
        return int(m.group()) if m else None

    def bump_is_machines(pr):
        """The small-bump and Action-bump rules in standard.md: provably the machine's to land."""
        if pr["mergeStateStatus"] != "CLEAN" or (pr["statusCheckRollup"] or {}).get("state") != "SUCCESS":
            return False
        if pr["files"]["pageInfo"]["hasNextPage"]:
            return False
        paths = [f["path"] for f in pr["files"]["nodes"]]
        if not paths:
            return False
        if all(ACTION_FILE.match(p) for p in paths):
            return True
        if not all(MANIFEST.search(p) for p in paths):
            return False
        moves = BUMP.findall((pr["title"] or "") + "\n" + (pr["body"] or ""))
        if not moves:
            return False
        for _name, a, b in moves:
            if major(a) is None or major(a) != major(b):
                return False
        return True

    due = met = 0
    misses = []

    def unit(ok, why):
        nonlocal due, met
        due += 1
        if ok:
            met += 1
        else:
            misses.append(why)

    live = [r for r in repos if not r["isArchived"] and age_h(r["createdAt"]) >= GRACE_H]
    by_name = {r["nameWithOwner"]: r for r in repos}

    for r in sorted(live, key=lambda r: r["nameWithOwner"]):
        name = r["nameWithOwner"]
        short = name.split("/", 1)[1]
        topics = {t["topic"]["name"] for t in r["repositoryTopics"]["nodes"]}
        gaming = bool(topics & GAMING)

        open_heads = {p["headRefName"] for p in r["pullRequests"]["nodes"]}
        bad = []
        if (r["defaultBranchRef"] or {}).get("name") != "main":
            bad.append("default is not main")
        for ref in r["refs"]["nodes"]:
            b = ref["name"]
            if b == "main" or b in open_heads:
                continue
            when = (ref["target"] or {}).get("committedDate")
            if when and age_h(when) < GRACE_H:
                continue
            sha = ref["target"]["oid"]
            behind = (ref["compare"] or {}).get("behindBy")
            if behind == 0:
                bad.append("dead %s" % b)
            elif not any(rr == name and bb == b and sha.startswith(h) for rr, bb, h in settled_branches):
                bad.append("unreported %s" % b)
        unit(not bad, "%s branches: %s" % (short, ", ".join(bad)[:80]))

        bad = []
        for pr in r["pullRequests"]["nodes"]:
            if age_h(pr["createdAt"]) < GRACE_H:
                continue
            n = pr["number"]
            fam = family(pr["headRefName"])
            reported = (name, n) in reported_prs or (fam and (name, fam) in reported_families)
            auto = pr["autoMergeRequest"] is not None
            dependabot = "dependabot" in ((pr["author"] or {}).get("login") or "")
            if dependabot and not auto and bump_is_machines(pr):
                bad.append("#%d bump left unlanded" % n)
            elif auto and age_h(pr["createdAt"]) < AUTOMERGE_STUCK_H:
                continue
            elif not reported:
                bad.append("#%d stranded" % n)
        unit(not bad, "%s PRs: %s" % (short, ", ".join(bad)[:80]))

        wf = {e["name"] for e in (r["wf"] or {}).get("entries", [])}
        ci_ok = (r["ci"] or {}).get("oid") == caller_oid and "attribution.yml" not in wf
        unit(ci_ok, "%s ci.yml drifted or missing" % short)

        unit(r["deleteBranchOnMerge"], "%s delete-branch-on-merge off" % short)

        desc = r["description"] or ""
        bad = []
        if not desc.strip() or "\n" in desc or desc.rstrip().endswith("."):
            bad.append("description")
        if not 3 <= r["repositoryTopics"]["totalCount"] <= 6:
            bad.append("%d topics" % r["repositoryTopics"]["totalCount"])
        if r["pkg"]:
            try:
                pdesc = json.loads(r["pkg"]["text"]).get("description")
            except ValueError:
                pdesc = None
                bad.append("package.json unreadable")
            if pdesc is not None and pdesc != desc:
                bad.append("package.json description")
        if r["py"]:
            m = re.search(r'(?m)^description\s*=\s*"(.*)"', r["py"]["text"])
            if m and m.group(1) != desc:
                bad.append("pyproject description")
        if gaming and not r["isPrivate"]:
            bad.append("gaming repo public")
        unit(not bad, "%s About: %s" % (short, ", ".join(bad)))

    archived = {r["nameWithOwner"].lower() for r in repos if r["isArchived"]}
    gaming_names = {r["nameWithOwner"].lower() for r in repos
                    if {t["topic"]["name"] for t in r["repositoryTopics"]["nodes"]} & GAMING}
    current = {r["nameWithOwner"] for r in repos}
    for owner, text in profiles.items():
        label = PROFILE_REPOS[owner] + " profile"
        if text is None:
            unit(False, label + ": README missing")
            continue
        links = set(re.findall(r"github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?=[/)\s\"'#?]|\.git|$)", text))
        links = {l for l in links if l.split("/")[0].lower() in ("bradley-t-t", "taylorurl")}
        bad = []
        for l in sorted(links):
            if l == PROFILE_REPOS[owner]:
                continue
            if l not in current:
                bad.append("stale link %s" % l)
            elif l.lower() in archived:
                bad.append("archived %s" % l)
            elif l.lower() in gaming_names:
                bad.append("gaming %s" % l)
        for r in live:
            nm = r["nameWithOwner"]
            if nm.split("/")[0] == owner and not r["isPrivate"] and nm not in PROFILE_REPOS.values() \
                    and nm not in links:
                bad.append("missing %s" % nm.split("/")[1])
        if "—" in text:
            bad.append("em dash")
        if re.search(r'align\s*=\s*"?center|<center', text, re.I):
            bad.append("centered")
        if text.lower().count("<details") < 2:
            bad.append("fewer than two spoilers")
        unit(not bad, "%s: %s" % (label, ", ".join(bad)[:80]))

    if len(misses) > 10:
        misses = misses[:9] + ["and %d more" % (len(misses) - 9)]
    return met, due, misses
