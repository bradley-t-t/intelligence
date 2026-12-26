"""Job Watch's sources for Vercel crons: the run records sites keep, and every cron that keeps none."""
import datetime
import json
import os
import re
import urllib.parse

import owner_config
from JobWatchConfig import NOW
from JobWatchCron import Cron
from JobWatchReadService import Unreadable, gh, http_json, management_token, rest, sql
from JobWatchTextUtility import clean_error, dotenv_value, local, span, tally, when
from JobWatchTicketService import finding, judged_since

# The (repository, cron path) pairs a source above reads run records for, filled as each one reads.
WATCHED = set()
# The pairs `site_runs` has a record for in jobs.json but could not read this run. It reports them unread
# itself, so `vercel` leaves them out rather than ticket a watched cron as one that keeps no record.
UNREAD = set()


def jobs(conf, notes):
    """A job in TaylorURL's job_runs (the billing reminders), against the crons in its vercel.json, whose last
    runs all failed, over half of whose runs in 24 h failed, or that stopped starting. The letters are due once a
    week and the cron's other hour closes clean having sent nothing, so a clean run and a failed one take turns
    and never reach either share: jobs.json therefore judges this source on its newest run alone."""
    ref, repo = conf["project"], conf["repo"]
    owner, name = repo.split("/")
    trees = " ".join('t%d: object(expression: "HEAD:%s") { ... on Tree { entries { name object { ... on Blob '
                     '{ text } } } } }' % (i, path) for i, path in enumerate(conf["routes"]))
    query = ('query { repository(owner: "%s", name: "%s") { vercel: object(expression: "HEAD:vercel.json") '
             '{ ... on Blob { text } } %s } }' % (owner, name, trees))
    found = gh("api", "graphql", "-f", "query=" + query)["data"]["repository"]
    crons = {c["path"].strip("/"): c["schedule"] for c in json.loads(found["vercel"]["text"]).get("crons", [])}
    found_jobs = []
    for i, (path, table) in enumerate(conf["routes"].items()):
        for entry in (found.get("t%d" % i) or {}).get("entries", []):
            text = (entry.get("object") or {}).get("text") or ""
            route = "%s/%s" % (path, entry["name"].rsplit(".", 1)[0])
            job = re.search(r"runJob\(\{[\s\S]{0,200}?job:\s*'([\w-]+)'", text)
            if route in crons and job:
                top = re.match(r"\s*(/\*\*[\s\S]*?\*/|(?://[^\n]*\n)+)", text)
                purpose = re.sub(r"\s+", " ", re.sub(r"^\s*(/\*\*|\*/|\*|//)", "", top.group(1), flags=re.M)
                                 if top else "").replace("*/", "").strip()
                found_jobs.append((table, job.group(1), route, crons[route], purpose or "a TaylorURL cron job"))
                WATCHED.add((repo, route))
    if not found_jobs:
        raise Unreadable("no cron in %s/vercel.json maps to a run table" % repo)

    settle = datetime.timedelta(minutes=conf["unfinished_after_minutes"])
    results = []
    for table, job, route, schedule, purpose in found_jobs:
        key = "taylorurl-%s" % job
        floor, fixed, ticket = judged_since(key, 24)
        since = floor.strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = rest(ref, table, "select=started_at,finished_at,error&job=eq.%s&order=started_at.desc&limit=12" % job)
        day = rest(ref, table, "select=started_at,finished_at,error&job=eq.%s&started_at=gte.%s&limit=2000"
                   % (job, since))

        def failed(run):
            return bool(run["error"]) or (not run["finished_at"] and NOW - when(run["started_at"]) > settle)

        settled = [r for r in recent if r["finished_at"] or NOW - when(r["started_at"]) > settle]
        # Failure is counted only over the runs since this job's last ticket closed, never the ones that
        # ticket was filed about.
        judged = [r for r in settled if when(r["started_at"]) > floor]
        if len(judged) < len(settled) and fixed:
            notes.append("jobs: `%s` is judged from the close of ticket #%d (%s): %s counted, %s before it "
                         "left out" % (job, ticket, local(fixed), tally(len(judged), "run", "runs"),
                                       tally(len(settled) - len(judged), "run", "runs")))
        streak = judged[:conf["failed_in_a_row"]]
        day_settled = [r for r in day if r["finished_at"] or NOW - when(r["started_at"]) > settle]
        day_failed = [r for r in day_settled if failed(r)]
        links = ["Route: https://github.com/%s/blob/main/%s.js (cron `%s`, UTC)" % (repo, route, schedule),
                 "Rows: `%s` where `job = '%s'` in the TaylorURL Supabase project" % (table, job)]
        last_start = when(recent[0]["started_at"]) if recent else None
        missed = Cron(schedule).fires(last_start or NOW - datetime.timedelta(hours=24),
                                      NOW - datetime.timedelta(minutes=conf["slack_minutes"]))
        if len(missed) >= conf["missed_starts"]:
            facts = (["The last run started %s (%s ago)." % (local(last_start), span((NOW - last_start).total_seconds()))]
                     if last_start else ["`%s` holds no run for this job at all." % table])
            facts.append("Its cron should have started it %d times since%s, and no run was recorded."
                         % (len(missed), "" if last_start else " this time yesterday"))
            results.append(finding(key, "TaylorURL job `%s` has stopped running" % job, purpose,
                                   facts, links, ["%s.js" % route]))
            continue
        losing = (len(streak) == conf["failed_in_a_row"] and all(failed(r) for r in streak)) or (
            len(day_settled) >= 3 and len(day_failed) * 2 > len(day_settled))
        if not losing:
            continue
        last = next((r for r in judged if failed(r)), None)
        error = clean_error(last["error"]) if last and last["error"] else "the run never finished"
        window = "since its last ticket closed %s" % local(fixed) if fixed and fixed > NOW - datetime.timedelta(
            hours=24) else "in the last 24 hours"
        facts = ["%d of its %d runs %s failed; the last %d in a row %s."
                 % (len(day_failed), len(day_settled), window, len(streak),
                    "all failed" if all(failed(r) for r in streak) else "did not all fail"),
                 "Last error: `%s`" % error]
        if last and last["error"]:
            prefix = re.sub(r"[*,()\"\\]", "", (last["error"] or "").splitlines()[0])[:60]
            first = rest(ref, table, "select=started_at&job=eq.%s&error=like.%s*&order=started_at.asc&limit=1"
                         % (job, urllib.parse.quote(prefix)))
            if first:
                start = when(first[0]["started_at"])
                total = rest(ref, table, "select=id&job=eq.%s&started_at=gte.%s" % (job, urllib.parse.quote(
                    first[0]["started_at"])), count=True)
                bad = rest(ref, table, "select=id&job=eq.%s&started_at=gte.%s&error=not.is.null" % (
                    job, urllib.parse.quote(first[0]["started_at"])), count=True)
                facts.append("This error first appeared %s; %d of the %d runs since then failed."
                             % (local(start), bad, total))
        results.append(finding(key, "TaylorURL job `%s` keeps failing" % job, purpose, facts, links,
                               ["%s.js" % route]))
    notes.append("jobs: %d scheduled jobs read" % len(found_jobs))
    return results


SITE_VERCEL = """query($o: String!, $n: String!) { repository(owner: $o, name: $n) {
  object(expression: "HEAD:vercel.json") { ... on Blob { text } } } }"""


def site_rows(entry, token_for, columns):
    """Every run the entry's record holds inside its window, newest first, and the newest of all, from a
    route the site serves itself or from a table in a Supabase project of the owner's."""
    ran_at, hours = entry["ran_at"], entry.get("window_hours", 24)
    # A route serves a site whose database is not Supabase and so cannot be reached from here at all; it
    # answers `{"runs": [...]}` behind the same bearer its crons take, and the vault holds that secret.
    if entry.get("url"):
        secret = entry["secret"]
        held = os.environ.get(secret["env"])
        if not held:
            raise Unreadable("%s is not set; run under with-credential.py with %s"
                             % (secret["env"], secret["credential"]))
        value = dotenv_value(held, secret["key"]) if secret.get("key") else held
        if not value:
            raise Unreadable("%s holds no %s" % (secret["credential"], secret.get("key")))
        since = (NOW - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        joiner = "&" if "?" in entry["url"] else "?"
        # Asked for this job's runs alone, so a job that runs every few minutes cannot crowd a daily one
        # out of the route's row cap; a route that predates `job` ignores it and the filter below holds.
        answer, _ = http_json("%s%ssince=%s&job=%s" % (entry["url"], joiner, urllib.parse.quote(since),
                                                       urllib.parse.quote(entry["job"])),
                              {"Authorization": "Bearer " + value})
        runs = (answer or {}).get("runs")
        if runs is None:
            raise Unreadable("%s answered no runs list" % entry["url"])
        mine = [r for r in runs if r.get("job") == entry["job"]]
        mine.sort(key=lambda r: r[ran_at], reverse=True)
        # The route is asked for the window and nothing before it, so the newest pass it knows of is
        # the newest inside the window; a job that stopped before it reads as a record with none.
        return mine, mine[:1]
    table, ref = entry["table"], entry["project"]
    # The management sign-in, because the service-role key this routine runs under reaches the TaylorURL
    # project and no other.
    token = token_for()
    rows = sql(token, ref, "select %s from %s where %s > now() - interval '%d hours' order by %s desc "
                           "limit %d" % (", ".join(columns), table, ran_at, hours, ran_at,
                                         entry.get("rows_read", 3000)))
    # The newest pass of all, so a job that stopped before the window is read as stopped rather
    # than as a table with nothing in it.
    newest = rows or sql(token, ref, "select %s from %s order by %s desc limit 1"
                         % (", ".join(columns), table, ran_at))
    return rows, newest


def site_runs(conf, notes):
    """A cron on one of the owner's sites other than TaylorURL (`jobs` reads that one), judged from the run
    record the site keeps itself where jobs.json says. Runs before `vercel`, which takes these as watched."""
    if not conf:
        return []
    held = {}

    def token_for():
        # Asked for only by an entry that needs it, so a run with none does not fail on the sign-in.
        if "token" not in held:
            held["token"] = management_token()
        return held["token"]

    results, unread, read = [], [], 0
    for entry in conf:
        repo, route = entry["repo"], entry["route"].strip("/")
        job = entry.get("job") or route.rsplit("/", 1)[-1]
        key = "site-%s-%s" % (repo.split("/")[1].lower(), job)
        site = entry.get("site") or repo.split("/")[1]
        # The entry names the column that says when a pass went and the one that says whether it came out clean.
        ran_at, ok_column = entry["ran_at"], entry.get("ok")
        error_column, done_column = entry.get("error"), entry.get("finished_at")
        hours = entry.get("window_hours", 24)
        settle = datetime.timedelta(minutes=entry.get("unfinished_after_minutes", 60))
        columns = [c for c in (ran_at, ok_column, error_column, done_column) if c]
        try:
            owner, name = repo.split("/")
            # The schedule is read from the repository's own vercel.json, so it is stated in one place only.
            text = ((gh("api", "graphql", "-f", "query=" + SITE_VERCEL, "-f", "o=" + owner, "-f", "n=" + name)
                     ["data"]["repository"] or {}).get("object") or {}).get("text") or ""
            crons = {c["path"].split("?", 1)[0].strip("/"): c["schedule"]
                     for c in json.loads(text).get("crons") or []}
            if route not in crons:
                raise Unreadable("%s/vercel.json has no cron for /%s" % (repo, route))
            schedule = crons[route]
            rows, newest = site_rows(entry, token_for, columns)
        except Unreadable as error:
            unread.append("%s /%s: %s" % (repo, route, error.args[0]))
            UNREAD.add((repo, route))
            continue
        # Read here means judged here: `vercel` must not call a route watched that this entry could not read.
        WATCHED.add((repo, route))
        read += 1

        def failed(row):
            if error_column and row.get(error_column):
                return True
            if ok_column and row.get(ok_column) is False:
                return True
            # A run that opened and never closed is a failure once it is past the time one takes.
            return bool(done_column) and not row.get(done_column) and NOW - when(row[ran_at]) > settle

        def over(row):
            return not done_column or row.get(done_column) or NOW - when(row[ran_at]) > settle

        where = ("Rows: `%s` in Supabase project `%s`" % (entry["table"], entry["project"])
                 if not entry.get("url") else "Rows: `%s` on the site itself" % entry["url"])
        links = ["Route: https://github.com/%s/blob/main/%s" % (repo, entry.get("file") or route), where,
                 "Schedule: https://github.com/%s/blob/HEAD/vercel.json (cron `%s`, UTC)" % (repo, schedule)]
        purpose = entry.get("purpose") or "a timed job on %s, whose record is the only place a failed pass shows" % site
        day = [r for r in rows if over(r)]
        floor, fixed, ticket = judged_since(key, hours)
        judged = [r for r in day if when(r[ran_at]) > floor]
        if len(judged) < len(day) and fixed:
            notes.append("site_runs: `%s` is judged from the close of ticket #%d (%s): %s counted, %s before it "
                         "left out" % (job, ticket, local(fixed), tally(len(judged), "pass", "passes"),
                                       tally(len(day) - len(judged), "pass", "passes")))
        last = when(newest[0][ran_at]) if newest else None
        # With no pass, judge the whole window, but never before `recording_since`: a job whose
        # table began this morning has missed nothing.
        began = when(entry["recording_since"]) if entry.get("recording_since") else None
        from_when = last or max(NOW - datetime.timedelta(hours=hours), began or NOW - datetime.timedelta(hours=hours))
        missed = Cron(schedule).fires(from_when,
                                      NOW - datetime.timedelta(minutes=entry.get("slack_minutes", 30)))
        if len(missed) >= entry.get("missed_starts", 3):
            facts = (["The last pass ran %s (%s ago)." % (local(last), span((NOW - last).total_seconds()))]
                     if last else ["The record holds no pass in the %d hours read." % hours])
            facts.append("Its cron should have started it %d times since%s, and no pass was recorded."
                         % (len(missed), "" if last else " this time yesterday"))
            results.append(finding(key, "%s job `%s` has stopped running" % (site, job), purpose, facts, links))
            continue
        streak = judged[:entry.get("failed_in_a_row", 3)]
        day_failed = [r for r in judged if failed(r)]
        losing = (len(streak) == entry.get("failed_in_a_row", 3) and all(failed(r) for r in streak)) or (
            len(judged) >= 3 and len(day_failed) * 2 > len(judged))
        if not losing:
            continue
        bad = next((r for r in judged if failed(r)), None)
        window = ("since its last ticket closed %s" % local(fixed) if fixed and len(judged) < len(day)
                  else "in the last %d hours" % hours)
        facts = ["%d of its %d passes %s came out bad; the last %d in a row %s."
                 % (len(day_failed), len(judged), window, len(streak),
                    "all did" if all(failed(r) for r in streak) else "did not all")]
        if bad is not None and error_column and bad.get(error_column):
            facts.append("Last error: `%s`" % clean_error(str(bad[error_column])))
        elif bad is not None and done_column and not bad.get(done_column):
            facts.append("The last bad pass opened %s and never closed." % local(when(bad[ran_at])))
        else:
            facts.append("The record says the pass was not clean; the site's own logs say why.")
        results.append(finding(key, "%s job `%s` keeps coming out bad" % (site, job), purpose, facts, links))
    notes.append("site_runs: %d of %d run records read" % (read, len(conf)))
    if unread:
        raise Unreadable("site_runs could not read %s" % "; ".join(unread), results)
    return results


VERCEL_REPOS = """query($o: String!, $after: String) { repositoryOwner(login: $o) { repositories(first: 100,
  after: $after, isArchived: false, ownerAffiliations: OWNER) { pageInfo { hasNextPage endCursor } nodes { nameWithOwner
  object(expression: "HEAD:vercel.json") { ... on Blob { text } } } } } }"""


def vercel(conf, notes):
    """Every cron in an owner repository's vercel.json that leaves no run record a source here reads. Runs
    after `jobs` and `site_runs`, whose watched routes it takes as read."""
    if not WATCHED:
        raise Unreadable("the jobs source read no watched route this run, so no cron can be judged unwatched")
    ignored = conf.get("ignore") or {}
    results, total, left = [], 0, 0
    for owner in owner_config.get("github.owners") or []:
        after = None
        while True:
            args = ["api", "graphql", "-f", "query=" + VERCEL_REPOS, "-f", "o=" + owner]
            if after:
                args += ["-f", "after=" + after]
            page = gh(*args)["data"]["repositoryOwner"]["repositories"]
            for repo in page["nodes"]:
                text = (repo.get("object") or {}).get("text") or ""
                if '"crons"' not in text:
                    continue
                name = repo["nameWithOwner"]
                try:
                    crons = json.loads(text).get("crons") or []
                except ValueError:
                    raise Unreadable("%s/vercel.json is not JSON" % name, results)
                total += len(crons)
                bare_paths = [(c.get("path") or "").split("?", 1)[0].strip("/") for c in crons]
                # Vercel keeps a cron's result only in its own logs: each is named on its repo's ticket until
                # a source reads its run row or `vercel.ignore` in jobs.json says, with why, it needs none.
                unwatched = [(path, c.get("schedule")) for path, c in zip(bare_paths, crons)
                             if (name, path) not in WATCHED | UNREAD and "%s /%s" % (name, path) not in ignored]
                if not unwatched:
                    continue
                left += len(unwatched)
                key = "vercel-unwatched-%s" % name.split("/")[1].lower()
                results.append(finding(
                    key, "%d Vercel cron job%s in %s leave%s no run record" % (
                        len(unwatched), "" if len(unwatched) == 1 else "s", name, "s" if len(unwatched) == 1 else ""),
                    "every timed job on Vercel leaves a run record that Job Watch reads, so one that fails on "
                    "every run is ticketed instead of failing with nobody told",
                    ["`/%s` on `%s` (UTC) writes no run record Job Watch reads." % (p, s) for p, s in unwatched]
                    + ["Vercel keeps a cron's result only in its own logs, which nothing on the Pi reads."],
                    ["Schedule: https://github.com/%s/blob/HEAD/vercel.json" % name,
                     "The pattern: TaylorURL/taylorurl-com `lib/services/jobs/JobRuntimeService.js` "
                     "(`runJob` opens a run row before the work and closes it with the error), read by the "
                     "`jobs` source of Job Watch through `jobs.routes` in `jobs.json`",
                     "A cron that needs no record (one that only keeps a function warm) goes under "
                     "`vercel.ignore` in `jobs.json` as `\"%s /<path>\": \"<why>\"`" % name]))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    notes.append("vercel: %d crons in vercel.json files, %d with a run record read, %d unread, %d ignored, %d unwatched"
                 % (total, len(WATCHED), len(UNREAD), len(ignored), left))
    return results
